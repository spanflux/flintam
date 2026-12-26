"""Learn a system of records by experimenting on it.

The loop: reset and read the whole start state once (reset is deterministic,
so it is kept). Then tries: each try resets, plans to the first reachable
target, makes the planned calls, and after each call reads back what the call
could have touched. Before each call Flint guesses the outcome with its
current rules; a wrong guess is a surprise, the call's rules are relearned
from all its calls, and the try ends there. At the end of each try every call
is relearned in hindsight. Learning stops when no target is reachable or the
budget is spent; a try cut short by the budget is kept as far as it went.
"""

from __future__ import annotations

import copy
import random
from collections import Counter
from collections.abc import Callable, Set
from dataclasses import dataclass, field, replace

from flint.adapters.base import Adapter, AdapterError, BudgetSpent, Counted, NothingThere, Overloaded, Refused
from flint.mind.trace import Trace
from flint.records.engine import broken, step
from flint.records.experiment import (
    Met,
    Planning,
    Target,
    alike,
    describe,
    domain,
    fresh_mix,
    never_worked,
    plan_search,
    targets,
)
from flint.records.lang import format_case, format_tests
from flint.records.learn import Learned, in_the_words_of, learn_call, predicts
from flint.records.memory import Memory, Read, episode_transitions
from flint.records.observe import Transition, as_before, left_by
from flint.records.orders import SEEN, candidates, differences, ends, found, lost, reach
from flint.records.rewrite import SAME, expect_search, invented, met, system_sequences
from flint.records.rules import Expect, World
from flint.records.schema import Call, Outcome, Ref, Schema, State

MAX_DEPTH = 6
MAX_ATTEMPTS = 3  # tries at one target before Flint gives it up
MAX_ALIKE = 6  # tries at targets that differ only in their numbers (3 is the most a run needed)
MIX_AFTER = 3  # refusals before a call that never worked is tried on fresh combinations
MAX_MIX = 12  # such tries for one call
MIX_AFTER_WORD = 2  # likewise for one word of a record (an income), where the call works for others
MAX_MIX_WORD = 4  # such tries for one word
PLAN_STATES = 500  # states one plan may search while learning (reached targets took under 100)
UNREACHABLE = f"unreachable in {MAX_DEPTH} calls"
NOT_FOUND = f"not found within {PLAN_STATES} plan states"
NOT_REACHED = f"not reached in {MAX_ATTEMPTS} tries"
ASKED_ENOUGH = f"asked {MAX_ALIKE} times with other numbers"
CHECK_SHARE = 0.60  # a run with memory checks remembered tries up to this share
LEARN_SHARE = 0.60  # learning starts no new try past this share of the budget
INVENT_SHARE = 0.85  # invented tests stop here when expects are left to search for
ORDER_SHARE = 0.5  # of the calls left after the tests, for making two steps in both orders
ORDER_KEPT = 0.15  # of the budget, for that when learning was cut short
LOOK_SHARE = 0.05  # of the budget, for reading records a call has no reason to change
UNLINKED_MOST = 10  # records of a type that nothing leads to are read around a call up to this many
START = "(start)"  # the call named by an expect broken in the reset state
LATER = {429, 502, 503, 504}  # too many requests, or it can't be reached: an answer about now, not about its rules
BY_HAND = "you stopped it"


class TooFew(ValueError):
    """The calls allowed can't even read the system's start."""


@dataclass
class Try:
    n: int
    calls: list[Call]
    outcomes: list[Outcome]
    start_call: int  # the adapter's calls_made when the try began


@dataclass
class Surprise:
    kind: str  # crash | exception | broken | order
    call: str
    text: str
    try_n: int
    at_call: int  # calls made before the call that shows it
    found_at: int = 0  # calls made when Flint first flagged it


@dataclass
class LearnResult:
    world: World
    learned: dict[str, Learned]
    tries: list[Try]
    transitions: list[Transition]
    surprises: list[Surprise]
    tests: list[int]  # tries kept as tests (invented tests that matched)
    dropped: list[tuple[str, str]]  # (target, why it was dropped), targets first, no repeats
    calls: int
    resets: int
    budget_spent: bool
    start: State
    stopped: str | None = None  # why the run ended early, when the system failed
    cut: frozenset[int] = frozenset()  # transitions whose read-back was cut short
    recalled: int = 0  # transitions recalled from memory
    checked: int = 0  # remembered tries replayed to check the system
    changed: frozenset[str] = frozenset()  # calls whose remembered rules no longer held
    check_calls: int = 0  # calls used by the start and the check (memory's rules back in use)
    further: dict[str, tuple[str, ...]] = field(default_factory=dict)  # call -> the types it changes unnamed
    makes: dict[str, tuple[str, ...]] = field(default_factory=dict)  # call -> the types it makes unnamed
    unchecked: tuple[Expect, ...] = ()  # expects whose records were never read after a call
    outdated: frozenset[int] = frozenset()  # those of `cut` that a call did before it changed
    # remembered try -> where it began and its last reads, when it is learned from only up to these
    beyond: dict[int, tuple[State, tuple[Read, ...]]] = field(default_factory=dict)
    unread: AdapterError | None = None  # why the start couldn't be read; `start` is not the whole start then

    @property
    def saw_nothing(self) -> bool:
        """Whether the system failed before it showed anything new. There is nothing to write down
        then, and what was written before is worth more than this."""
        return self.stopped is not None and len(self.transitions) == self.recalled


def _show(call: Call, state: State, schema: Schema) -> str:
    """`cancel on order#2 (status=shipped) as user#1`: record arguments with
    their word and bool fields, other arguments by name."""
    sig = schema.call(call.name)
    args = dict(call.args)
    parts = []
    for p in sig.params:
        v = args.get(p.name)
        if p.kind != "record":
            parts.append(f"{p.name}={_word(v)}")
            continue
        rec = state.get(p.type, {}).get(v)
        if rec is None:
            parts.append(f"{p.type}#{v} (gone)")
            continue
        shown = [f"{f.name}={_word(rec.get(f.name))}" for f in schema.record(p.type).fields
                 if f.kind in ("word", "bool")]
        parts.append(f"{p.type}#{v}" + (f" ({', '.join(shown)})" if shown else ""))
    text = call.name + (" on " + ", ".join(parts) if parts else "")
    return text + (f" as user#{call.caller}" if call.caller is not None else "")


def _names(calls: list[Call]) -> str:
    return ", ".join(c.name for c in calls)


def _word(v) -> str:
    if v is None:
        return "none"
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)



class _Mind:
    """One learning run: the adapter behind its budget, and what Flint has
    seen and believes so far."""

    def __init__(self, adapter: Adapter, schema: Schema, expects: tuple[Expect, ...], seed: int,
                 max_calls: int, say: Callable[[str], None], trace: Trace | None,
                 only: frozenset[str] | None, keep: World | None, drafts: bool = False):
        if only is not None and keep is None:
            raise ValueError("learning only some calls needs the rules to keep for the others")
        names = {s.name for s in schema.calls}
        for name in sorted(only or ()):
            if name not in names:
                raise ValueError(f"learn: no call named {name!r} in the schema")
        self.io = Counted(adapter, max_calls)
        self.schema = schema
        self.expects = expects
        self.rng = random.Random(seed)
        self.say = say
        self.trace = trace
        self.only = only
        self.keep = keep
        self.resets0 = adapter.resets
        self.start: State = {}
        self.start_read = False
        self.transitions: list[Transition] = []
        self.cut: set[int] = set()  # transitions whose read-back the budget cut short, and the outdated ones
        self.outdated: set[int] = set()  # those remembered of a call that does something else by now
        self.beyond: dict[int, tuple[State, tuple[Read, ...]]] = {}  # see LearnResult
        self.answered: set[tuple[str, int]] | None = None  # for a goal: the codes that each call answered before
        self.did: dict[tuple[Call, ...], list[tuple[int, Transition]]] | None = None  # what the last of these calls did, as remembered
        self.doubted: list[int] = []  # the remembered tries of which a call did something else for a goal
        self.as_ever: set[int] = set()  # transitions as remembered, but for a number that is another one each time
        self.recalled = 0  # transitions recalled from memory come first
        self.prior: list[Target] = []  # experiments from the shapes of earlier systems, first
        self.watch: Callable[[World, int], None] | None = None
        self.recalled_tries = 0
        self.recalled_broke: dict[int, str] = {}  # remembered try -> call that broke an expect
        self.checked = 0
        self.check_calls = 0
        self.changed: set[str] = set()
        self.tries: list[Try] = []
        self.found: list[Surprise] = []  # surprises found after learning (broken expects)
        self.tests: list[int] = []
        self.broken: set[Expect] = set()  # expects found broken on the system
        self.dropped: list[tuple[str, str]] = []  # added after learning (invented tests)
        self.attempts: Counter = Counter()
        self.asked: Counter = Counter()  # tries at each kind of question, its numbers left out
        self.unreachable: dict[tuple, tuple[tuple, str]] = {}  # target -> (the world's effects, why)
        self.need = 1  # calls that must meet a target before it is done; 2 in the second pass
        self.flagged: dict[tuple[str, str], int] = {}  # (call, exception case) -> calls made then
        self.met = Met()
        self.own: set[tuple] = set()  # (call, code, type, field) changes the call was seen to make itself
        # call -> type -> the fields that tie the records it changes, unnamed, to its arguments
        # (None when nothing ties them)
        self.further: dict[str, dict[str, frozenset[str] | None]] = {}
        self.makes: dict[str, set[str]] = {}  # call -> the types it makes records of without saying so
        self.own_new: Counter = Counter()  # (call, code, type) -> records it was seen to make itself
        self.look_share = LOOK_SHARE
        self.max_calls = max_calls
        self.remembered: set[str] = set()  # calls an earlier run learned about
        self.looked = 0  # calls used for looking around
        self.looked_at: set[tuple] = set()  # what was looked around already
        self.unlinked = self._unlinked()
        self.unlinked_read: set[str] = set()  # those of them that were read after a call
        self.unlinked_cost = 0  # calls used for that while learning
        self.known: dict[str, tuple[list, Learned]] = {}  # call -> the evidence learned from, and what
        self.drafts = drafts  # its rules are drafts, until it settles
        self.world, self.learned = self._learn_all()
        self._flag()

    def _flag(self) -> None:
        """Note when each exception case is first flagged, by its call and text."""
        for name, ld in self.learned.items():
            for i in ld.exceptions:
                self.flagged.setdefault((name, format_case(ld.rules.cases[i])), self.io.calls_made)

    # ---------------------------------------------------------------- rules

    def learnable(self, name: str) -> bool:
        return self.only is None or name in self.only

    def _kept(self, name: str) -> Learned:
        rules = self.keep.rules(name)
        return Learned(rules, {}, {i: [] for i in range(len(rules.cases))}, [], [])

    def _build(self) -> World:
        return World(self.schema, tuple(self.learned[s.name].rules for s in self.schema.calls),
                     self.expects)

    def effects(self) -> tuple:
        """What the calls of the learned world can do. What the planner can
        reach changes mostly with these, so an unreachable target is planned
        again only when they change."""
        return tuple(tuple(case.effects for case in rules.cases) for rules in self.world.calls)

    def go_back_to(self, learned: dict[str, Learned]) -> None:
        """Go by these rules again."""
        self.learned = {**self.learned, **learned}
        self.world = self._build()

    def go_by(self, written: World) -> None:
        """Go by rules that were written down, where what it learned foresees no more than they do."""
        evidence = self.evidence()
        self.go_back_to({name: in_the_words_of(written.rules(name), learned, evidence, self.schema)
                         for name, learned in self.learned.items()})

    def _learn_all(self) -> tuple[World, dict[str, Learned]]:
        evidence = self.evidence()
        self.learned = {s.name: self._learn(s.name, evidence)
                        if self.learnable(s.name) else self._kept(s.name)
                        for s in self.schema.calls}
        return self._build(), self.learned

    def _learn(self, name: str, evidence: list[Transition]) -> Learned:
        """Learn one call, or give what was learned last time when nothing new
        was seen of it: the rules depend on that call's own transitions only."""
        own = [(i, t) for i, t in enumerate(evidence) if t.call.name == name]
        if name in self.known:
            old, learned = self.known[name]
            if len(old) == len(own) and all(i == j and a is b for (i, a), (j, b) in zip(old, own)):
                return learned
        learned = learn_call(self.schema.call(name), evidence, self.schema, self.drafts)
        self.known[name] = (own, learned)
        return learned

    def evidence(self) -> list[Transition]:
        """The transitions to learn from: a transition whose read-back the
        budget cut short stays in its place (support indices point into
        `transitions`) but under a call name no rule has, since what it shows
        is incomplete (a created record not yet read looks like none made)."""
        if not self.cut:
            return self.transitions
        return [replace(t, call=replace(t.call, name="")) if k in self.cut else t
                for k, t in enumerate(self.transitions)]

    def relearn(self, name: str) -> None:
        """Relearn one call from all its transitions."""
        if self.learnable(name):
            self.learned[name] = self._learn(name, self.evidence())
            self.world = self._build()
            self._flag()

    def hindsight(self) -> None:
        """Relearn every call from everything seen."""
        self.world, self.learned = self._learn_all()

    def settle(self) -> None:
        """Learn for good what is still a draft. While it explores a draft will do, since the next
        try can change it again."""
        self.drafts = False
        for name in [name for name, ld in self.learned.items() if ld.rough]:
            del self.known[name]
            self.relearn(name)

    # ------------------------------------------------------------ the system

    def read_start(self) -> None:
        try:
            self._read_start()
        except BudgetSpent:
            raise TooFew(f"{self.max_calls} calls are too few to read the app's start; "
                         "allow more with --max-calls") from None
        self.start_read = True

    def _read_start(self) -> None:
        self.io.reset()
        state: State = {r.name: {} for r in self.schema.records}
        self.start = state
        for r in self.schema.records:
            try:
                ids = self.io.list(r.name)
            except Refused as e:
                if any(recs for typ, recs in state.items() if typ != "user"):  # users can come from the tokens
                    e.only = r.name
                raise
            for rid in ids:
                rec = self.io.read((r.name, rid))
                if rec is not None:
                    state[r.name][rid] = rec
        self.say(f"Read the start: {sum(len(v) for v in state.values())} records.")
        if missing := [f"{typ}.{name}" for typ, name in self.io.missing_fields()]:
            many = len(missing) > 1
            named = " and ".join([", ".join(missing[:-1])] * many + missing[-1:])
            self.say(f"No answer has {named}, so FlintAM reads {'them' if many else 'it'} as empty. "
                     f"Check the name{'s' if many else ''} in schema.flint.")

    def _read_back(self, call: Call, before: State, out: Outcome):
        """Read the argument records, the records one reference away and the
        created record, and list a type when a record of it was created or
        went away. Returns what was read, the records read, the new believed
        state, and what cut it short on the way (the budget or a failed
        request), if anything."""
        schema = self.schema
        sig = schema.call(call.name)
        args = dict(call.args)
        roots: list[Ref] = []
        for p in sig.params:
            if p.kind == "record" and args.get(p.name) is not None and (p.type, args[p.name]) not in roots:
                roots.append((p.type, args[p.name]))
        after: State = {}
        touched: set[Ref] = set()
        state = copy.deepcopy(before)
        listed: list[str] = []

        def read(ref: Ref) -> None:
            typ, rid = ref
            rec = self.io.read(ref)
            touched.add(ref)
            if rec is None:
                if state.get(typ, {}).pop(rid, None) is not None and typ not in listed:
                    listed.append(typ)
            else:
                after.setdefault(typ, {})[rid] = rec
                state.setdefault(typ, {})[rid] = dict(rec)

        try:
            for ref in roots:
                read(ref)
            near: list[Ref] = []
            for typ, rid in roots:
                for rec in (before.get(typ, {}).get(rid), after.get(typ, {}).get(rid)):
                    for f in schema.record(typ).fields:
                        if rec and f.kind == "ref" and rec.get(f.name) is not None:
                            ref = (f.target, rec[f.name])
                            if ref not in roots and ref not in near:
                                near.append(ref)
            if out.created and out.created not in roots and out.created not in near:
                near.append(out.created)
            if not 400 <= out.code < 500:  # a refused call changes nothing beyond its arguments
                for ref in near:
                    read(ref)
            if out.created and out.created[0] not in listed:
                listed.append(out.created[0])
            for typ in listed:
                ids = self.io.list(typ)
                for rid in sorted(set(state.get(typ, {})) - set(ids)):
                    state[typ].pop(rid)
                    touched.add((typ, rid))
                for rid in ids:
                    if rid not in state.get(typ, {}):
                        read((typ, rid))
        except (BudgetSpent, AdapterError) as e:
            return after, touched, state, e
        return after, touched, state, None

    def run_try(self, calls: list[Call], watch: tuple[Expect, ...] = (),
                whole: bool | Callable[[State, list[Call]], bool] = False,
                seek: Callable[[], tuple[dict[Ref, dict | None], bool]] | None = None,
                stay: bool = False) -> tuple[Try, bool]:
        """Reset, then make the calls, guessing each outcome first. Stops at
        the first surprise. Returns the try and whether every guess held.
        After each call, the expects in `watch` are checked on the records as
        read back; a call that breaks one is a `broken` surprise, and the try
        ends there too. With `whole`, a wrong guess is relearned from and the
        try goes on: two steps in both orders need both steps. It can also be
        asked each time, with the state and the calls still to make.
        `seek` is for a goal: after each call it reads the goal's records,
        gives them as they are now, and says whether the goal is reached. The
        try ends as soon as it is. With `stay` the system is then left as it
        is: finding out which call made a change means starting it over, so
        the calls in doubt are left out of learning."""
        first = len(self.transitions)
        try:
            tr, held, there = self._make_try(calls, watch, whole, seek)
            if there and stay:
                self.cut |= {first + k for k, _ in self._doubts(first)}
                return tr, held
        except (BudgetSpent, AdapterError, KeyboardInterrupt):
            self.cut |= {first + k for k, _ in self._doubts(first)}
            raise
        return tr, not self._settle(first) and held

    def _make_try(self, calls: list[Call], watch: tuple[Expect, ...],
                  whole: bool | Callable[[State, list[Call]], bool],
                  seek: Callable[[], tuple[dict[Ref, dict | None], bool]] | None) -> tuple[Try, bool, bool]:
        held, there = True, False
        n = len(self.tries) + 1
        self.io.reset()
        tr = Try(n, [], [], self.io.calls_made)
        self.tries.append(tr)
        state = copy.deepcopy(self.start)
        planned = copy.deepcopy(self.start)  # the try as imagined when it was planned
        ids: dict[Ref, Ref] = {}  # a record the plan named -> the one the service made
        for call in calls:
            made, planned, _ = step(self.world, planned, call)
            call = self._as_made(call, ids)
            guess, guessed, _ = step(self.world, state, call)
            look = self._look_due(call, guess, state, guessed)
            if look and tr.calls and self._changed_around(call, state, set()):
                look = None  # an earlier call did that, unnoticed; its own look will tell
            at = self.io.calls_made
            try:
                out = self.io.call(call)
                self._unless_overloaded(call, out)
            except (BudgetSpent, Overloaded):
                if not tr.calls:  # it ended before the try made any call
                    self.tries.remove(tr)
                raise
            tr.calls.append(call)
            tr.outcomes.append(out)
            if made.created and out.created and made.created[0] == out.created[0]:
                ids[made.created] = out.created  # the service chose another id
            if 400 <= out.code < 500 and out.code == guess.code and guessed == state:
                # refused as guessed, with nothing changed: reading back would
                # only show the same records again
                after, touched, new_state, cut = {}, set(), copy.deepcopy(state), None
            else:
                after, touched, new_state, cut = self._read_back(call, state, out)
            aside: State = {}
            if cut is None and not 400 <= out.code < 500:
                if call.name in self.further or call.name in self.makes:
                    aside, cut = self._read_further(call, state, touched)
                if cut is None and look and 200 <= out.code < 300:
                    cut = self._look_around(call, state, touched, aside, look)
                if cut is None and self.unlinked and 200 <= out.code < 300:
                    cut = self._look_unlinked(call, state, new_state, touched, aside, watch)
            if cut is None and seek:
                read = Transition(call, state, out.code, copy.deepcopy(after), frozenset(touched), n, at,
                                  copy.deepcopy(aside))
                there, cut = self._look_at_goal(call, state, after, touched, aside, seek)
            t = Transition(call, state, out.code, after, frozenset(touched), n, at, aside)
            if aside or seek:
                new_state = left_by(t)
            self.transitions.append(t)
            ok = predicts(self.world, t)
            broke = bool(watch) and self._check(watch, new_state, tr, at)
            line = f"Guess: {call.name} -> {guess.code}. Trying {_show(call, state, self.schema)}... "
            if isinstance(cut, BudgetSpent):
                line += f"{out.code}; the budget ran out while reading back."
            elif cut is not None:
                line += f"{out.code}; reading back failed."
            elif ok:
                line += f"{out.code}, as guessed."
            elif out.code == guess.code:
                line += f"surprise, {out.code} with other changes."
            else:
                line += f"surprise, {out.code}."
            self.say(line)
            if self.trace is not None:
                self.trace.add("call", try_n=n, call=call.name, guess=guess.code, got=out.code,
                               surprise=not ok or broke)
            if cut is not None:
                self.cut.add(len(self.transitions) - 1)
                if isinstance(cut, AdapterError):
                    raise cut
                raise BudgetSpent("budget spent while reading back")
            if seek:
                self._compare(tuple(tr.calls), read, t)
            if not ok:
                self.relearn(call.name)
                left = [self._as_made(c, ids) for c in calls[len(tr.calls):]]
                if not (whole(new_state, left) if callable(whole) else whole):
                    return tr, False, there
                held = False
            if broke:
                return tr, False, there
            if there:
                break
            state = new_state
        return tr, held, there

    # ---------------------------------------------------- changes out of sight

    def _look_due(self, call: Call, guess: Outcome, state: State, guessed: State) -> tuple | None:
        """Whether to read what surrounds this call's records too, once it is
        made: the first time it works with these words and these changes, as
        long as the share of the budget for it lasts. What an earlier run
        found out is remembered."""
        if not 200 <= guess.code < 300 or call.name in self.remembered - self.changed:
            return None
        kinds = {p.name: p.kind for p in self.schema.call(call.name).params}
        words = tuple((n, v) for n, v in call.args if kinds[n] in ("word", "bool"))
        changes = frozenset((typ, f) for typ, recs in guessed.items() for rid, rec in recs.items()
                            for f in rec if rec[f] != state.get(typ, {}).get(rid, {}).get(f))
        key = (call.name, words, changes)
        around = self._around(call, state)
        cost = 2 * (len(around) + sum(len(ids) for ids in around.values()))
        if key in self.looked_at or not around or self.looked + cost > self.look_share * self.max_calls:
            return None
        return key

    def _unlinked(self) -> tuple[str, ...]:
        """The types with an expect that nothing leads to: no call names a
        record of theirs, or one that points at or from it. A call can change
        those too, such as the shelf the ordered goods lie on."""
        linked: set[str] = set()
        for sig in self.schema.calls:
            near = {p.type for p in sig.params if p.kind == "record"}
            near |= {f.target for typ in near for f in self.schema.record(typ).fields if f.kind == "ref"}
            linked |= near | {r.name for r in self.schema.records
                              if any(f.kind == "ref" and f.target in near for f in r.fields)}
        return tuple(typ for typ in dict.fromkeys(ex.type for ex in self.expects) if typ not in linked)

    def _around(self, call: Call, state: State) -> dict[str, list[int]]:
        """The records that point at one the call names, or at one of those
        beside it: type -> ids. A type that could have such records is there
        with none, since the call may make some."""
        near, out = set(reach(call, state, self.schema)), {}
        types = {typ for typ, _ in near}
        for r in self.schema.records:
            refs = [f for f in r.fields if f.kind == "ref" and f.target in types]
            if refs:
                out[r.name] = [rid for rid, rec in sorted(state.get(r.name, {}).items())
                               if any((f.target, rec.get(f.name)) in near for f in refs)]
        return out

    def _changed_around(self, call: Call, state: State, touched: set[Ref]) -> State:
        """Read the records around the call's own. Those that aren't as
        believed: changed, new, or None for gone."""
        used, out = self.io.used, {}
        try:
            for typ, rids in self._around(call, state).items():
                ids = self.io.list(typ)
                known = state.get(typ, {})
                for rid in rids + sorted(set(ids) - set(known)):
                    if (typ, rid) in touched:
                        continue
                    rec = self.io.read((typ, rid)) if rid in ids else None
                    if rec != known.get(rid):
                        out.setdefault(typ, {})[rid] = rec
        finally:
            self.looked += self.io.used - used
        return out

    def _look_around(self, call: Call, state: State, touched: set[Ref], aside: State, look: tuple):
        """Read what surrounds the call's records, and remember what it changes
        or makes there. What changed is added to `aside`. Returns what cut it
        short, if anything."""
        seen = touched | {(typ, rid) for typ, recs in aside.items() for rid in recs}
        try:
            changed = self._changed_around(call, state, seen)
        except (BudgetSpent, AdapterError) as e:
            return e
        self.looked_at.add(look)
        for typ, recs in changed.items():
            aside.setdefault(typ, {}).update(recs)
            for rid in recs:
                old = state.get(typ, {}).get(rid)
                if old is None:
                    self.makes.setdefault(call.name, set()).add(typ)
                else:
                    self._goes_further(call, typ, old)
        if changed:
            self.say(f"{call.name} also changes {' and '.join(sorted(changed))} records it doesn't name.")
        return None

    def _look_unlinked(self, call: Call, state: State, new: State, touched: set[Ref], aside: State,
                       watch: tuple[Expect, ...]):
        """Read the records that have an expect and that nothing leads to:
        after every call while that expect is searched for, and otherwise the
        first time a call makes these changes to records in this state, as
        long as a share of the budget lasts. What changed is added to `aside`.
        Returns what cut it short, if anything."""
        named = reach(call, state, self.schema)
        words = {typ: [f.name for f in self.schema.record(typ).fields if f.kind in ("word", "bool")]
                 for typ, _ in named}
        was = tuple(tuple(s.get(typ, {}).get(rid, {}).get(f) for f in words[typ])
                    for s in (state, new) for typ, rid in named)
        searched = {ex.type for ex in watch}
        for typ in self.unlinked:
            known = state.get(typ, {})
            left = [rid for rid in sorted(known) if (typ, rid) not in touched and rid not in aside.get(typ, {})]
            if len(known) > UNLINKED_MOST:
                continue
            if known and not left:
                self.unlinked_read.add(typ)
                continue
            key, cost = (typ, call.name, was), 1 + len(left)
            if typ not in searched:
                if key in self.looked_at or self.unlinked_cost + cost > self.look_share * self.max_calls:
                    continue
                self.unlinked_cost += cost
            try:
                ids = self.io.list(typ)
                for rid in left + sorted(set(ids) - set(known)):
                    if (typ, rid) in touched or rid in aside.get(typ, {}):
                        continue
                    rec = self.io.read((typ, rid)) if rid in ids else None
                    if rec == known.get(rid):
                        continue
                    aside.setdefault(typ, {})[rid] = rec
                    if rid in known:
                        self._goes_further(call, typ, known[rid])
                    else:
                        self.makes.setdefault(call.name, set()).add(typ)
            except (BudgetSpent, AdapterError) as e:
                return e
            self.looked_at.add(key)
            self.unlinked_read.add(typ)
        return None

    def _look_at_goal(self, call: Call, state: State, after: State, touched: set[Ref], aside: State,
                      seek: Callable[[], tuple[dict[Ref, dict | None], bool]]) -> tuple[bool, Exception | None]:
        """Read the goal's records. Of one that was read already, what the app
        says now counts: something may have gone on in the background. What a
        refusal did to a record that the call names is the call's own doing.
        What changed of the others is added to `aside`. Returns whether the
        goal is reached, and what cut it short, if anything."""
        try:
            now, there = seek()
        except (BudgetSpent, AdapterError) as e:
            return False, e
        named = {(p.type, dict(call.args).get(p.name)) for p in self.schema.call(call.name).params if p.kind == "record"}
        for (typ, rid), rec in now.items():
            old = state.get(typ, {}).get(rid)
            if (typ, rid) in touched or (typ, rid) in named and rec != old:
                touched.add((typ, rid))
                after.setdefault(typ, {}).pop(rid, None)
                if rec is not None:
                    after[typ][rid] = rec
                continue
            seen = rid in aside.get(typ, {})
            if rec == old and not seen:
                continue
            aside.setdefault(typ, {})[rid] = rec
            if seen:
                continue
            if old is None:
                self.makes.setdefault(call.name, set()).add(typ)
            else:
                self._goes_further(call, typ, old)
        return there, None

    def _compare(self, way: tuple[Call, ...], read: Transition, looked: Transition) -> None:
        """Whether the last call of `way` did what it did when the same calls were made from the
        same start before, by what was `read` back or by what it `looked` like a moment later. If
        not, the system changed, and what is remembered of that call is set aside."""
        if self.did is None:
            self.did, made, at = {}, (), None
            for k, t in enumerate(self.transitions[:self.recalled]):
                made, at = (made if t.try_n == at else ()) + (t.call,), t.try_n
                if k not in self.cut - self.outdated:
                    self.did.setdefault(made, []).append((k, t))
        before = [t for k, t in self.did.get(way, ()) if k not in self.outdated and t.before == read.before]

        def as_ever(moving: Set[tuple[str, str]] = frozenset()) -> bool:
            return any(as_before(t, now, moving) for t in before for now in (read, looked))

        name = read.call.name
        if not before or name in self.changed or as_ever():
            return
        if as_ever(self._moving(way, looked)):
            self.as_ever.add(len(self.transitions) - 1)
            return
        self.say(f"{name} no longer does what FlintAM remembered.")
        self.doubted.append(before[-1].try_n)
        self._set_aside(name)

    def _moving(self, way: tuple[Call, ...], now: Transition) -> set[tuple[str, str]]:
        """The fields with a number that is another one each time the same calls are made from the
        same start, such as a time: with two numbers in what it goes by, or with three, none of
        them twice, when what was set aside counts too, and what the last call of `way` did `now`."""
        numbers = {(r.name, f.name) for r in self.schema.records for f in r.fields if f.kind in ("int", "ref")}
        out: set[tuple[str, str]] = set()
        for made, runs in self.did.items():
            alike: list[list[tuple[Transition, bool]]] = []  # each with whether it goes by it
            for t, valid in [*((t, k not in self.outdated) for k, t in runs), *([(now, False)] if made == way else [])]:
                same = next((g for g in alike if (g[0][0].code, g[0][0].before) == (t.code, t.before)), None)
                if same is None:
                    alike.append(same := [])
                same.append((t, valid))
            for group in alike:
                held: dict[tuple[str, int, str], tuple[list, set]] = {}
                for t, valid in group:
                    for typ, rid in t.touched:
                        for f, v in (t.after.get(typ, {}).get(rid) or {}).items():
                            if (typ, f) in numbers and v is not None:
                                every, goes_by = held.setdefault((typ, rid, f), ([], set()))
                                every.append(v)
                                if valid:
                                    goes_by.add(v)
                out |= {(typ, f) for (typ, _, f), (every, goes_by) in held.items()
                        if len(goes_by) > 1 or len(every) > 2 and len(set(every)) == len(every)}
        return out

    def _set_aside(self, name: str) -> None:
        """The call changed: what is remembered of it stays in the memory and teaches nothing."""
        self.changed.add(name)
        self.outdated |= {k for k in range(self.recalled) if self.transitions[k].call.name == name}
        self.cut |= self.outdated

    def _tied(self, call: Call, typ: str, rec: dict) -> frozenset[str]:
        """The record's reference fields that name one of the call's arguments."""
        args = dict(call.args)
        named = {(p.type, args.get(p.name)) for p in self.schema.call(call.name).params if p.kind == "record"}
        return frozenset(f.name for f in self.schema.record(typ).fields
                         if f.kind == "ref" and rec.get(f.name) is not None and (f.target, rec[f.name]) in named)

    def _goes_further(self, call: Call, typ: str, rec: dict) -> None:
        """Remember that the call changes records like this one without naming them."""
        known, ties = self.further.setdefault(call.name, {}), self._tied(call, typ, rec)
        old = known.get(typ, frozenset())
        known[typ] = None if old is None or not ties else old | ties

    def _read_further(self, call: Call, before: State, touched: set[Ref]):
        """Read the records this call is known to change or make without naming them.
        Returns them (None for one that is gone) and what cut it short, if anything."""
        aside: State = {}
        try:
            for typ in sorted(self.makes.get(call.name, ())):
                for rid in self.io.list(typ):
                    if rid not in before.get(typ, {}) and (typ, rid) not in touched:
                        aside.setdefault(typ, {})[rid] = self.io.read((typ, rid))
            for typ, ties in sorted(self.further.get(call.name, {}).items()):
                for rid, rec in sorted(before.get(typ, {}).items()):
                    if (typ, rid) not in touched and (ties is None or ties & self._tied(call, typ, rec)):
                        aside.setdefault(typ, {})[rid] = self.io.read((typ, rid))
        except (BudgetSpent, AdapterError) as e:
            return aside, e
        return aside, None

    def _doubts(self, first: int) -> list[tuple[int, dict[Ref, int]]]:
        """The calls of the last try, from transition `first`, that show a
        change an earlier call of the try may have made: the record was not
        read after that call. Each with the records, and the first call that
        may have done it. A change seen where nothing else could have made it
        is the call's own from then on."""
        ts, out = self.transitions[first:], []
        for k, t in enumerate(ts):
            if first + k in self.cut:
                continue
            unsure = self._new_doubts(ts, k)
            for typ, rid in sorted(t.touched):
                old, new = t.before.get(typ, {}).get(rid), t.after.get(typ, {}).get(rid)
                if old is None or old == new:
                    continue
                names = ["(gone)"] if new is None else [f for f in new if new[f] != old.get(f)]
                keys = {(t.call.name, t.code, typ, f) for f in names}
                last = max((i for i in range(k) if (typ, rid) in ts[i].touched or rid in ts[i].aside.get(typ, {})),
                           default=-1)
                could = [i for i in range(last + 1, k) if not 400 <= ts[i].code < 500]
                if not could:
                    self.own |= keys
                elif not keys <= self.own:
                    unsure[typ, rid] = could[0]
            if unsure:
                out.append((k, unsure))
        return out

    @staticmethod
    def _made(t: Transition, out: Outcome) -> list[Ref]:
        """The records first seen after a call, but for the one it says it made."""
        refs = [(typ, rid) for typ, rid in t.touched if rid in t.after.get(typ, {})]
        refs += [(typ, rid) for typ, recs in t.aside.items() for rid, rec in recs.items() if rec is not None]
        return sorted((typ, rid) for typ, rid in refs
                      if rid not in t.before.get(typ, {}) and out.created != (typ, rid))

    def _new_doubts(self, ts: list[Transition], k: int) -> dict[Ref, int]:
        """The records first seen after call `k` that an earlier call of the
        try may have made: its type wasn't listed since. Each with the first
        call that may have."""
        outs, t = self.tries[-1].outcomes, ts[k]
        by_type: dict[str, list[Ref]] = {}
        for ref in self._made(t, outs[k]):
            if ref[1] not in t.aside.get(ref[0], {}):
                by_type.setdefault(ref[0], []).append(ref)
        unsure: dict[Ref, int] = {}
        for typ, refs in by_type.items():
            listed = [i for i in range(k) if outs[i].created and outs[i].created[0] == typ
                      or any(r[0] == typ for r in self._made(ts[i], outs[i]))]
            could = [i for i in range(max(listed, default=-1) + 1, k) if not 400 <= ts[i].code < 500]
            key = (t.call.name, t.code, typ)
            if not could:
                self.own_new[key] = max(self.own_new[key], len(refs))
            elif len(refs) > self.own_new[key]:
                unsure |= dict.fromkeys(refs, could[0])
        return unsure

    def _settle(self, first: int) -> bool:
        """Find out which call made each doubtful change of the last try, by
        making the calls before it again and looking in between. A change
        found earlier goes to the call that made it, which is read further
        from then on. Returns whether anything was looked at again."""
        looked = False
        while doubts := self._doubts(first):
            k, unsure = doubts[0]
            looked = True
            open_ = {first + j for j, _ in doubts}
            self.cut |= open_  # not learned from until they are settled
            blamed = self._look_again(first, k, unsure)
            self.cut -= open_ - {first + k}
            if blamed is None:
                self.say("The same calls went another way this time; leaving the last one out.")
                continue
            self.cut.discard(first + k)
            t = self.transitions[first + k]
            left: Counter = Counter()
            for typ, rid in unsure:
                if not any(rid in recs.get(typ, {}) for recs in blamed.values()):
                    if rid not in t.before.get(typ, {}):
                        left[t.call.name, t.code, typ] += 1
                        continue
                    new = t.after.get(typ, {}).get(rid)
                    old = t.before[typ][rid]
                    self.own |= {(t.call.name, t.code, typ, f)
                                 for f in (["(gone)"] if new is None else [f for f in new if new[f] != old.get(f)])}
            self.own_new |= left  # the most it was seen to make itself
            self._put_right(first, blamed)
        return looked

    def _look_again(self, first: int, k: int, unsure: dict[Ref, int]) -> dict[int, State] | None:
        """Make the calls before call `k` of the last try again, reading the
        doubtful records after each that may have changed them. Returns call ->
        the records it changed, as this try would have read them, or None when
        the system answered another way."""
        ts, outcomes = self.transitions[first:], self.tries[-1].outcomes
        prev = {ref: ts[k].before[ref[0]][ref[1]] for ref in unsure if ref[1] in ts[k].before.get(ref[0], {})}
        new = sorted(ref for ref in unsure if ref not in prev)
        made = [self._made(ts[i], outcomes[i]) for i in range(k)]
        ids_of = {typ: set(ts[0].before.get(typ, {})) for typ, _ in new + sum(made, [])}
        ids: dict[Ref, Ref] = {}
        blamed: dict[int, State] = {}
        fresh: list[tuple[int, Ref]] = []  # the new records, each with the call that made it
        self.io.reset()
        for i in range(k):
            out = self.io.call(self._as_made(ts[i].call, ids))
            if out.code != ts[i].code or bool(out.created) != bool(outcomes[i].created):
                return None
            if out.created:
                ids[outcomes[i].created] = out.created
                ids_of.get(out.created[0], set()).add(out.created[1])
            for typ, known in ids_of.items():
                if 400 <= out.code < 500:
                    break
                came = [(typ, rid) for rid in self.io.list(typ) if rid not in known]
                known |= {rid for _, rid in came}
                ids |= zip([r for r in made[i] if r[0] == typ], came)
                for ref, now in zip([r for r in new if r[0] == typ], came[sum(r[0] == typ for r in made[i]):]):
                    ids[ref] = now
                    new.remove(ref)
                    fresh.append((i, ref))
            back = {new: old for old, new in ids.items()}
            for _, ref in (f for f in fresh if f[0] == i):
                blamed.setdefault(i, {}).setdefault(ref[0], {})[ref[1]] = self._read_as(ids[ref], ref[0], back)
                self.makes.setdefault(ts[i].call.name, set()).add(ref[0])
                self.say(f"It was {ts[i].call.name} that made {ref[0]}#{ref[1]}, not {ts[k].call.name}.")
            for ref, since in unsure.items():
                if ref not in prev or i < since or 400 <= out.code < 500 or prev[ref] is None:
                    continue
                rec = self._read_as(ids.get(ref, ref), ref[0], back)
                if rec != prev[ref]:
                    blamed.setdefault(i, {}).setdefault(ref[0], {})[ref[1]] = rec
                    self._goes_further(ts[i].call, ref[0], prev[ref])
                    self.say(f"It was {ts[i].call.name} that changed {ref[0]}#{ref[1]}, not {ts[k].call.name}.")
                    prev[ref] = rec
        return blamed

    def _read_as(self, ref: Ref, typ: str, back: dict[Ref, Ref]) -> dict | None:
        """The record, its references told in the ids `back` gives for them."""
        rec = self.io.read(ref)
        if rec is None:
            return None
        kinds = {f.name: f for f in self.schema.record(typ).fields}
        return {f: back.get((kinds[f].target, v), (None, v))[1] if f in kinds and kinds[f].kind == "ref" else v
                for f, v in rec.items()}

    def _put_right(self, first: int, blamed: dict[int, State]) -> None:
        """Give each change to the call that made it, and every later call of
        the try the state it really met; relearn the calls this touches."""
        if not blamed:
            return
        state, names = self.transitions[first].before, set()
        for k in range(first, len(self.transitions)):
            t = self.transitions[k]
            aside = {typ: dict(recs) for typ, recs in t.aside.items()}
            for typ, recs in blamed.get(k - first, {}).items():
                aside.setdefault(typ, {}).update(recs)
            if aside != t.aside or state != t.before:
                t = self.transitions[k] = replace(t, before=state, aside=aside)
                names.add(t.call.name)
            state = left_by(t)
        for name in sorted(names):
            self.relearn(name)

    def _unless_overloaded(self, call: Call, out: Outcome) -> None:
        """For a goal, or a remembered try, a call that says "try again later" for the first time
        says nothing about the system's rules yet. The second time, it means it."""
        if out.code in LATER and self.answered is not None and (call.name, out.code) not in self.answered:
            self.answered.add((call.name, out.code))
            raise Overloaded(f"{call.name} answered {out.code}, which it never did before")

    def drop_unfinished(self) -> None:
        """Forget a call that was stopped before what it did was read back."""
        if len(self.tries) <= self.recalled_tries:
            return
        last = self.tries[-1]
        whole = sum(t.try_n == last.n for t in self.transitions)
        del last.calls[whole:], last.outcomes[whole:]
        if not last.calls:
            self.tries.pop()

    def _as_made(self, call: Call, ids: dict[Ref, Ref]) -> Call:
        """The call with each record the plan imagined creating replaced by the
        record the service really made: a service picks its own ids, so the
        next one is not always one past the largest it has."""
        if not ids:
            return call
        types = {p.name: p.type for p in self.schema.call(call.name).params if p.kind == "record"}
        args = tuple((n, ids.get((types[n], v), (None, v))[1]) if n in types else (n, v)
                     for n, v in call.args)
        return replace(call, args=args)

    # ------------------------------------------------------------- the loop

    def next_plan(self) -> tuple[Target, list[Call]] | None:
        """The first target Flint can plan to. A target found unreachable is
        not planned again until the world's effects change."""
        dom = domain(self.schema, self.transitions, self.world, start=self.start)
        effects, shared = self.effects(), Planning(self.world, dom)
        stuck = {what: ts for what, ts in never_worked(self.schema, self.evidence()).items()
                 if len(ts) >= (MIX_AFTER_WORD if what[1] else MIX_AFTER)}
        early = [tg for tg in self.prior if not met(tg, self.transitions, self.schema)]
        mixes = [Target(name, tests, "mix") for name, tests in stuck]
        for tg in early + self.spread(mixes + targets(self.world, self.learned, self.transitions, self.schema,
                                                      need=self.need, met=self.met)):
            if tg.reason == "mix":
                if self.learnable(tg.call) and self.asked[tg] < (MAX_MIX_WORD if tg.tests else MAX_MIX):
                    call = fresh_mix(self.schema.call(tg.call), stuck[tg.call, tg.tests], self.start, dom,
                                     self.schema, self.rng, tg.tests)
                    self.asked[tg] += 1 if call else MAX_MIX
                    if call:
                        return tg, [call]
                continue
            key = (tg.call, tg.tests)
            if not self.learnable(tg.call) or self.attempts[key] >= MAX_ATTEMPTS:
                continue
            if self.asked[alike(tg)] >= MAX_ALIKE:
                continue  # an effect no rule can say moves its threshold with every number tried
            if key in self.unreachable and self.unreachable[key][0] == effects:
                continue
            plan, how = plan_search(self.world, self.start, tg, self.schema, dom, self.rng,
                                    MAX_DEPTH, PLAN_STATES, shared)
            if plan is None:
                self.unreachable[key] = (effects, NOT_FOUND if how == "cap" else UNREACHABLE)
                continue
            self.unreachable.pop(key, None)
            self.attempts[key] += 1
            if alike(tg) != key:
                self.asked[alike(tg)] += 1
            return tg, plan
        return None

    def spread(self, tgs: list[Target]) -> list[Target]:
        """The targets with the least-tried calls first, keeping calls never
        tried at the front and, for one call, the order of its targets.
        Otherwise the calls first in the schema take the whole learning share
        before the last are looked at. Follow-ups about amounts come last."""
        made = Counter(t.call.name for t in self.transitions)
        return sorted(tgs, key=lambda tg: (tg.reason != "untried", tg.reason == "amount", made[tg.call]))

    def passed_over(self) -> list[tuple[str, str]]:
        """The targets still open that Flint gave up on or couldn't plan to,
        in target order: tried too often, or not planned the last time."""
        out = []
        for tg in targets(self.world, self.learned, self.transitions, self.schema):
            key = (tg.call, tg.tests)
            if not self.learnable(tg.call):
                continue
            if self.attempts[key] >= MAX_ATTEMPTS:
                out.append((describe(tg), NOT_REACHED))
            elif self.asked[alike(tg)] >= MAX_ALIKE:
                out.append((describe(tg), ASKED_ENOUGH))
            elif key in self.unreachable:
                out.append((describe(tg), self.unreachable[key][1]))
        return out

    def explore(self, share: int) -> bool:
        """Learn until no target is within reach (returns False) or a try
        would start past `share` calls of the budget (returns True: cut
        short)."""
        while True:
            found = self.next_plan()
            if found is None:
                self.say("Nothing left to find out within reach.")
                return False
            if self.io.used - self.looked >= share:  # looking around takes nothing from learning
                self.say(f"Learning stops at its share of the budget, {share} calls.")
                return True
            tg, plan = found
            self.say(f"Try {len(self.tries) + 1} ({tg.reason}): {describe(tg)}.")
            if self.trace is not None:
                self.trace.add("try", n=len(self.tries) + 1, reason=tg.reason, target=describe(tg),
                               calls=len(plan))
            self.run_try(plan)
            self.hindsight()
            if self.watch is not None:
                self.watch(self.world, self.io.used)

    def invent_tests(self) -> None:
        """Each rewrite of the learned rules, in order. A rewrite the same as
        the learned rule, or none of whose own targets could be met or
        planned, is dropped with its reason. A target some call already met
        is skipped. The others are planned and made as their own tries; a try
        whose every outcome the learned rules gave is kept as a test, and a
        surprise is relearned as in learning. The targets that cross a
        rewrite's place with another value are tried after every rewrite's
        own, and are not listed when they can't be planned."""
        items = invented(self.world, self.schema, self.only)
        left = Counter(desc for desc, tg, own in items if own)
        why: dict[str, str] = {}  # rewrite -> why its first target wasn't made
        made: set[str] = set()
        for desc, tg, own in items:
            if own:
                left[desc] -= 1
            if tg is None:
                why.setdefault(desc, SAME)
            elif met(tg, self.transitions, self.schema):
                made.add(desc)
            else:
                dom = domain(self.schema, self.transitions, self.world, start=self.start)
                plan, how = plan_search(self.world, self.start, tg, self.schema, dom, self.rng,
                                        MAX_DEPTH, PLAN_STATES)
                if plan is None:
                    why.setdefault(desc, NOT_FOUND if how == "cap" else UNREACHABLE)
                else:
                    made.add(desc)
                    self.say(f"Try {len(self.tries) + 1} (rewrite): {desc}; {describe(tg)}.")
                    if self.trace is not None:
                        self.trace.add("try", n=len(self.tries) + 1, reason="rewrite",
                                       target=describe(tg), calls=len(plan))
                    tr, ok = self.run_try(plan)
                    if ok:
                        self.tests.append(tr.n)
                    self.hindsight()
            if own and not left[desc] and desc not in made:
                self.dropped.append((desc, why[desc]))

    def recall(self, memory: Memory, past_changes: bool = False) -> None:
        """Take every learnable episode of `memory` as an earlier try, before
        any try of this run, and learn from them. An episode with a call the
        schema no longer has is left out. With `past_changes`, it goes by what
        came after a call that does something else by now too, for a run that
        doesn't learn the whole system again."""
        names = {s.name for s in self.schema.calls}
        for ep in memory.episodes:
            if not ep.learnable or any(c.name not in names for c in ep.calls):
                continue
            n = len(self.tries) + 1
            self.tries.append(Try(n, list(ep.calls), list(ep.outcomes), -1))
            if ep.broke:
                self.recalled_broke[n] = ep.broke
            if ep.doubt:
                self.doubted.append(n)
            first = len(self.transitions)
            self.transitions += episode_transitions(memory.start, ep, n, past_changes)
            if left := ep.reads[len(self.transitions) - first:]:
                self.beyond[n] = (memory.start if ep.start is None else ep.start, left)
            self.outdated |= {first + k for k, read in enumerate(ep.reads[:len(self.transitions) - first]) if read.outdated}
            self.cut |= self.outdated
            self._doubts(first)  # what each call was seen to change itself
            for t in (t for k, t in enumerate(self.transitions[first:], first) if k not in self.outdated):
                for typ, recs in t.aside.items():
                    for rid, rec in recs.items():
                        if rid not in t.before.get(typ, {}):
                            if rec is not None:
                                self.makes.setdefault(t.call.name, set()).add(typ)
                        elif rec != t.before[typ][rid]:
                            self._goes_further(t.call, typ, t.before[typ][rid])
        self.recalled = len(self.transitions)
        self.remembered = {t.call.name for k, t in enumerate(self.transitions) if k not in self.outdated}
        self.recalled_tries = len(self.tries)
        self.hindsight()
        self.say(f"Recalled {self.recalled} calls in {self.recalled_tries} tries from memory.")

    def still_there(self, was: State) -> None:
        """Raise NothingThere when none of the records it remembers from the start is there any
        more, nor any other of their types: more likely the app hasn't got its data back yet than
        that it was emptied. Its users don't count, since they can be known from its tokens alone."""
        types = [typ for typ, recs in was.items() if recs]
        types = [typ for typ in types if typ != "user"] or types
        if types and not any(self.start.get(typ) for typ in types):
            self.start_read = False
            raise NothingThere("it shows none of the records that FlintAM remembers")

    def check(self, share: int) -> None:
        """Replay the fewest remembered tries that cover every learned case, until
        `share` calls of the budget. A surprise means the system changed for
        that call: its remembered transitions are set aside (kept in memory,
        not learned from) and it is relearned from this run's calls."""
        covers: dict[int, set] = {}  # remembered try -> the cases it supports
        for s in self.schema.calls:
            for case, sup in self.learned[s.name].support.items():
                for k in sup:
                    if k < self.recalled:
                        covers.setdefault(self.transitions[k].try_n, set()).add((s.name, case))
        left = set().union(*covers.values()) if covers else set()
        picked: list[int] = []
        while left:  # fewest tries that still cover every case, ties to the earliest try
            n = max(sorted(covers), key=lambda m: len(covers[m] & left))
            picked.append(n)
            left -= covers[n]
        # those in doubt first, then the tries behind remembered surprises: a fixed bug changes them
        remembered = [s for s in self.surprises() if 0 < s.try_n <= self.recalled_tries]
        pairs = {s.try_n for s in remembered if s.kind == "order"}
        broke = self.recalled_broke
        surprised = [*self.doubted, *sorted(({s.try_n for s in remembered} | set(broke)) - set(self.doubted))]
        order = surprised + [n for n in sorted(picked) if n not in surprised]
        for n in order:
            if self.io.used >= share:
                self.check_calls = self.io.used
                self.say(f"Checked {self.checked} of {len(order)} remembered tries in "
                         f"{self.io.used} calls; the check was cut short at its share of the "
                         f"budget, {share} calls.")
                return
            self.checked += 1
            watch = self.expects if n in broke else ()
            found = len(self.found)
            tr, ok = self._make_again(n, watch, n in pairs or n in self.doubted)
            if n in broke and len(self.found) > found:
                continue  # it breaks an expect again, as remembered
            if n in broke and ok:  # the expect it broke holds now
                name = broke.pop(n)
                self.changed.add(name)
                self.say(f"{name} no longer breaks the expect FlintAM remembered.")
                continue
            if not ok or n in pairs or n in self.doubted:
                other = self._other_than(n, tr.n)
                if other is None:
                    continue  # it went as remembered: the rule was wrong, not the memory
                name = other
                self._set_aside(name)
                self.say(f"{name} no longer does what FlintAM remembered; relearning it.")
                self.relearn(name)
        self.check_calls = self.io.used
        self.say(f"Checked {self.checked} remembered tries in {self.io.used} calls"
                 + (f"; changed: {', '.join(sorted(self.changed))}." if self.changed else "; nothing changed."))

    def _make_again(self, n: int, watch: tuple[Expect, ...], whole: bool) -> tuple[Try, bool]:
        """Make a remembered try, and once more when a call only says "try again later"."""
        while True:
            try:
                return self.run_try(list(self.tries[n - 1].calls), watch=watch, whole=whole)
            except Overloaded as e:
                self.drop_unfinished()
                self.say(f"{e}, so FlintAM makes try {n} again.")

    def _other_than(self, old: int, new: int) -> str | None:
        """The first call of a replayed try that didn't go as remembered, or
        None. Some behaviour no rule can say, and then the guess is wrong each
        time though nothing changed."""
        was, now = ([t for t in self.transitions if t.try_n == n] for n in (old, new))
        for a, b in zip(was, now):
            if (a.code, a.after) != (b.code, b.after):
                return b.call.name
        return None

    def check_expects(self) -> None:
        """Look in the model for the shortest sequence breaking each expect
        and make it on the system. For the expects still not broken, make
        again the shortest try that was seen to break one, and then short
        sequences on the system itself, checking after each call."""
        if not self.expects:
            return
        with_expects = World(self.schema, self.world.calls, self.expects)
        for ex in dict.fromkeys(ex for ex, _ in broken(with_expects, self.start)):
            self._found_broken(ex, [], 0, self.io.calls_made)
        open_ = self._open()
        if not open_:
            return
        dom = domain(self.schema, self.transitions, self.world, start=self.start)
        model = World(self.schema, self.world.calls, open_)
        for ex, calls in expect_search(model, self.start, self.schema, dom):
            if ex in self.broken:
                continue
            self.say(f"Try {len(self.tries) + 1} (expect): the model breaks expect "
                     f"{format_tests(ex.tests)} with {_names(calls)}.")
            self._trace_try("expect", calls)
            self.run_try(calls, watch=self._open())
            self.hindsight()
        self._break_again()
        if not self._open():
            return
        model = World(self.schema, self.world.calls, self._open())
        dom = domain(self.schema, self.transitions, self.world, start=self.start)
        for calls in system_sequences(model, self.start, dom):
            watch = self._open()
            if not watch:
                return
            self.say(f"Try {len(self.tries) + 1} (expect): looking for a broken expect on the "
                     f"system with {_names(calls)}.")
            self._trace_try("expect", calls)
            self.run_try(calls, watch=watch)
            self.hindsight()

    def _break_again(self) -> None:
        """An expect can be seen to break while learning, on records no rule
        can speak of. Make the shortest such try again, to be sure of it."""
        world = World(self.schema, self.world.calls, self._open())
        seen: dict[Expect, list[Call]] = {}
        for ts in self._by_try().values():
            for k, t in enumerate(ts, 1):
                for ex in dict.fromkeys(ex for ex, _ in broken(world, left_by(t))):
                    if ex not in seen or k < len(seen[ex]):
                        seen[ex] = [t.call for t in ts[:k]]
        for ex, calls in seen.items():
            if ex in self.broken:
                continue
            self.say(f"Try {len(self.tries) + 1} (expect): {_names(calls)} was seen to break expect "
                     f"{format_tests(ex.tests)}; making it again.")
            self._trace_try("expect", calls)
            self.run_try(calls, watch=self._open(), whole=True)
            self.hindsight()

    def note_broken(self) -> None:
        """Take the expects that the start, a remembered try or one of its own
        broke as broken, for a run that makes no tries just to find them."""
        world = World(self.schema, self.world.calls, self.expects)
        own = range(self.recalled_tries + 1, len(self.tries) + 1)
        by_try = {0: [], **{n: [] for n in (*self.recalled_broke, *own)}}
        for k, t in enumerate(self.transitions):
            if t.try_n in by_try and k not in self.cut:
                by_try[t.try_n].append(t)
        for n, ts in by_try.items():
            for k in range(1 if n else 0, len(ts) + 1):
                state, calls = left_by(ts[k - 1]) if k else self.start, [t.call for t in ts[:k]]
                for ex in dict.fromkeys(ex for ex, _ in broken(world, state)):
                    if ex not in self.broken:
                        self.broken.add(ex)
                        self.found.append(self._broke(ex, calls, n, -1))

    def unchecked(self) -> tuple[Expect, ...]:
        """The expects that were searched for, but whose records were never
        read after a call: nothing can be said about them."""
        if self.only is not None:
            return ()
        read = set(self.unlinked_read)
        for t in self.transitions:
            read |= {typ for typ, _ in t.touched} | set(t.aside)
        return tuple(ex for ex in self._open() if ex.type not in read)

    def _open(self) -> tuple[Expect, ...]:
        return tuple(ex for ex in dict.fromkeys(self.expects) if ex not in self.broken)

    def _trace_try(self, reason: str, calls: list[Call]) -> None:
        if self.trace is not None:
            self.trace.add("try", n=len(self.tries) + 1, reason=reason, target=_names(calls),
                           calls=len(calls))

    def _check(self, watch: tuple[Expect, ...], state: State, tr: Try, at: int) -> bool:
        """A `broken` surprise for each watched expect the state breaks that
        wasn't found broken before. Returns whether there was one."""
        world = World(self.schema, self.world.calls, watch)
        new = [ex for ex in dict.fromkeys(ex for ex, _ in broken(world, state))
               if ex not in self.broken]
        for ex in new:
            self._found_broken(ex, tr.calls, tr.n, at)
        return bool(new)

    def _found_broken(self, ex: Expect, calls: list[Call], try_n: int, at: int) -> None:
        self.broken.add(ex)
        self.found.append(self._broke(ex, calls, try_n, at))
        self.say(f"Broken: {self.found[-1].text}.")

    @staticmethod
    def _broke(ex: Expect, calls: list[Call], try_n: int, at: int) -> Surprise:
        text = f"expect {format_tests(ex.tests)}: {_names(calls) if calls else 'at the start'}"
        return Surprise("broken", calls[-1].name if calls else START, text, try_n, at, at)

    # ------------------------------------------------------ two steps, two orders

    def _by_try(self) -> dict[int, list[Transition]]:
        """The transitions of each try whose every call was read back whole."""
        out: dict[int, list[Transition]] = {}
        for t in self.transitions:
            out.setdefault(t.try_n, []).append(t)
        for k in self.cut:
            out.pop(self.transitions[k].try_n, None)
        return out

    def _left(self, calls: list[Call]) -> list[dict]:
        """What each earlier try of these two calls left, when both worked."""
        key = tuple((c.name, c.args, c.caller) for c in calls)
        return [left for _, left in ends(self._by_try()).get(key, [])]

    def _in_order(self, calls: list[Call]) -> dict | None:
        """Make the two calls. What they left, or None when one was refused."""
        self.say(f"Try {len(self.tries) + 1} (order): {_names(calls)}.")
        self._trace_try("order", calls)
        tr, _ = self.run_try(calls, whole=True)
        if not all(200 <= o.code < 300 for o in tr.outcomes):
            return None
        return self._left(calls)[-1]

    def try_orders(self, share: int) -> None:
        """Make pairs of steps in both orders, until `share` calls are used. An
        order that is refused ends its pair. A pair that ends differently is
        made once more before it counts."""
        dom = domain(self.schema, self.transitions, self.world, start=self.start)
        pairs = candidates(self.world, self.start, dom)
        whole = self._by_try()  # from memory too; without the calls set aside as changed
        made = {tuple(t.call for t in ts) for ts in whole.values()}
        if self.recalled and not self.changed and any((a, b) in made and (b, a) in made for a, b in pairs):
            return  # an earlier run made pairs and nothing changed: a second run stays cheap
        if pairs:
            self.say("Making pairs of steps in both orders with part of the budget left.")
        done = 0
        for a, b in pairs:
            if self.io.used >= share:
                break
            there, back = self._left([a, b]), self._left([b, a])
            if (a, b) not in made:
                done += 1
                there += [self._in_order([a, b])]
            if None in there or not there:
                continue
            if (b, a) not in made:
                back += [self._in_order([b, a])]
            if None in back or not back:
                continue
            if self._lost(a, b) or self._lost(b, a):
                pass  # one step swallows what the other gives: make it once more, too
            elif not differences(self.world, self.start, a, b, there[0], back[0]):
                continue
            if len(there) < SEEN:
                self._in_order([a, b])
            if len(back) < SEEN:
                self._in_order([b, a])
        if done:
            self.hindsight()
            self.say(f"Tried {done} of {len(pairs)} pairs of steps.")

    def _lost(self, a: Call, b: Call) -> bool:
        return any(call == b for _, call, _, _ in lost(self.schema, self._by_try(), (a, b)))

    def orders(self) -> list[Surprise]:
        """What the tries say about two steps in both orders, from this run and
        from memory alike."""
        by_try = self._by_try()
        out = []
        for text, call, n, other in found(self.world, self.start, by_try):
            at = by_try[n][-1].at_call
            out.append(Surprise("order", call.name, f"{text}; the other order is try {other}", n, at, at))
        for text, call, n, other in lost(self.schema, by_try):
            at = by_try[n][-1].at_call
            out.append(Surprise("order", call.name, f"{text}; alone is try {other}", n, at, at))
        return out

    # ----------------------------------------------------------- the result

    def surprises(self) -> list[Surprise]:
        out = []
        for sig in self.schema.calls:
            ld = self.learned[sig.name]
            for kind, cases in (("crash", ld.crashes), ("exception", ld.exceptions)):
                for i in cases:
                    sup = ld.support.get(i, [])
                    first = self.transitions[sup[0]] if sup else None
                    case = format_case(ld.rules.cases[i])
                    text = f"{sig.name}: {case} ({len(sup)} calls)"
                    at = first.at_call if first else 0
                    found = self.flagged.get((sig.name, case), self.io.calls_made) \
                        if kind == "exception" else at
                    out.append(Surprise(kind, sig.name, text, first.try_n if first else 0, at, found))
            out += self._unforeseen_crashes(sig.name)
        return out + self.orders() + self.found

    def _unforeseen_crashes(self, name: str) -> list[Surprise]:
        """Those of this call that have no case, as one by chance: one line for each two codes."""
        seen: dict[tuple[int, int], list[Transition]] = {}
        for k, t in enumerate(self.transitions):
            if t.call.name == name and t.code >= 500 and k not in self.cut:
                foreseen = step(self.world, t.before, t.call)[0].code
                if foreseen != t.code:
                    seen.setdefault((t.code, foreseen), []).append(t)
        return [Surprise("crash", name, f"{name}: answered {code} where the rules say {foreseen} "
                         f"({len(ts)} call{'s' * (len(ts) != 1)})", ts[0].try_n, ts[0].at_call, ts[0].at_call)
                for (code, foreseen), ts in seen.items()]

    def result(self, budget_spent: bool, stopped: str | None = None) -> LearnResult:
        self.settle()
        dropped = []
        for item in self.passed_over() + self.dropped:
            if item not in dropped:
                dropped.append(item)
                if self.trace is not None:
                    self.trace.add("dropped", target=item[0], why=item[1])
        return LearnResult(self.world, self.learned, self.tries, self.transitions,
                           self.surprises(), self.tests, dropped,
                           self.io.used, self.io.resets - self.resets0,
                           budget_spent, self.start, stopped, frozenset(self.cut),
                           self.recalled, self.checked, frozenset(self.changed), self.check_calls,
                           {name: tuple(sorted(types)) for name, types in sorted(self.further.items())},
                           {name: tuple(sorted(types)) for name, types in sorted(self.makes.items())},
                           self.unchecked(), frozenset(self.outdated), self.beyond)


def learn(adapter: Adapter, schema: Schema, expects: tuple[Expect, ...] = (), seed: int = 0,
          max_calls: int = 500, say: Callable[[str], None] = lambda s: None,
          trace: Trace | None = None, only: frozenset[str] | None = None,
          keep: World | None = None, memory: Memory | None = None,
          library: Counter | None = None,
          watch: Callable[[World, int], None] | None = None,
          keep_stopped: bool = False) -> LearnResult:
    """Learn the rules of the system behind `adapter` within `max_calls` calls
    (calls plus reads). With `only`, targets and relearning are limited to
    those calls, and every other call keeps its rules from `keep`.

    The budget is shared in phases: learning starts no new try past 60% of
    it; invented tests may use calls up to 85% (all of it when there are no
    expects to search for, or with `only`); the expect search uses the rest.
    When learning wasn't cut short, making two steps in both orders gets up to
    15% of the budget before that search and half of what is left after it,
    and meeting every target again gets the rest. When it
    was, the pairs come right after it, with up to 15% of the budget, and the
    invented tests get what is left of their share.
    `budget_spent` says learning or the invented tests were cut short; the
    expect search using up its share doesn't count.

    When the system fails (an AdapterError: no answer, or an answer the
    adapter can't use), the run ends there and the result keeps what was
    learned so far, with `stopped` saying why, and `unread` when it failed before
    its whole start was read. With `keep_stopped`, so does a run somebody stops with Ctrl-C."""
    mind = _Mind(adapter, schema, expects, seed, max_calls, say, trace, only, keep, drafts=True)
    mind.watch = watch
    if library:
        from flint.records.shapes import fit
        mind.prior = fit(library, schema)
        say(f"{len(library)} rule shapes from earlier systems give {len(mind.prior)} first experiments.")
    searching = bool(expects) and only is None
    invent_cap = int(max_calls * INVENT_SHARE) if searching else max_calls
    mind.io.max_calls = invent_cap
    spent = False
    stopped: str | None = None
    unread: AdapterError | None = None
    try:
        try:
            if memory is not None:
                mind.recall(memory)
            mind.read_start()
            if memory is not None:
                mind.still_there(memory.start)
                mind.answered = {(t.call.name, t.code) for t in mind.transitions}
                try:
                    mind.check(int(max_calls * CHECK_SHARE))
                except BudgetSpent:
                    say("The check was cut short: the budget ran out.")
                    raise
                finally:
                    mind.answered = None
            spent = mind.explore(int(max_calls * LEARN_SHARE))
        except BudgetSpent:
            spent = True
        mind.hindsight()
        try:
            if spent and only is None and mind.io.used < invent_cap:
                mind.try_orders(min(invent_cap, mind.io.used + int(max_calls * ORDER_KEPT)))
            mind.invent_tests()
            if searching and not spent and mind.io.used < max_calls:
                # the search for broken expects can use up all that is left
                mind.io.max_calls = max_calls
                mind.try_orders(min(max_calls, mind.io.used + int(max_calls * ORDER_KEPT)))
        except BudgetSpent:
            spent = True
            say(f"Invented tests stop at their share of the budget, {invent_cap} calls.")
        mind.hindsight()
        if searching:
            mind.io.max_calls = max_calls
            try:
                mind.check_expects()
            except BudgetSpent:
                say(f"Budget of {max_calls} calls spent.")
            mind.hindsight()
        if not spent and only is None and mind.io.used < max_calls:
            mind.io.max_calls = max_calls
            try:
                mind.try_orders(mind.io.used + int((max_calls - mind.io.used) * ORDER_SHARE))
            except BudgetSpent:
                say(f"Budget of {max_calls} calls spent.")
            mind.hindsight()
        if not spent and mind.io.used < max_calls:
            # budget left: meet every target a second time, in another state
            mind.io.max_calls = max_calls
            mind.need = 2
            mind.attempts.clear()
            mind.asked.clear()
            say("Every target was met once; meeting each again with the budget left.")
            try:
                mind.explore(max_calls)
            except BudgetSpent:
                say(f"Budget of {max_calls} calls spent.")
            mind.hindsight()
    except AdapterError as e:
        stopped, unread = str(e), None if mind.start_read else e
        say(f"Stopped early: {stopped}.")
        mind.hindsight()
        mind.note_broken()  # also those it remembers and didn't get to check
    except KeyboardInterrupt:
        if not keep_stopped:
            raise
        mind.drop_unfinished()
        stopped = BY_HAND
        if mind.start_read and len(mind.transitions) > mind.recalled:
            say("Stopping: keeping what was learned.")
            mind.hindsight()
        else:
            mind.recalled = len(mind.transitions)  # whatever it holds comes from its memory
    return replace(mind.result(spent, stopped), unread=unread)
