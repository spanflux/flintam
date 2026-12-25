"""A goal: what should be true of records that exist, and how to get there.

A goal is one or more conditions on named records, all true at the same time,
in the words of the rule language: `order 3: status = refunded`. Flint thinks
about it without touching the system: from the start state it imagines every
call, the shortest ways first, until the conditions hold. Where it made the
same calls from the same start before, or a call did something its rules don't
say, it goes by what happened then, and everywhere else by its learned rules.
Refused calls are thoughts too. The same goal, memory and start give the same
thoughts.

Then it does it. It resets the system, makes the calls and compares what comes
back with what it expected. When something went differently and that keeps it
from the goal, it learns from it and thinks again. A goal is done only when
the system itself, read again, says so.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Container, Iterable, Iterator
from dataclasses import dataclass, replace

from flint.adapters.base import Adapter, AdapterError, BudgetSpent
from flint.records.engine import holds, step, value_of
from flint.records.experiment import Domain, _moves, domain
from flint.records.lang import _PATH, RecordsParseError, _fmt_test, _fmt_value, _parse_test
from flint.records.learn import learn_call, predicts
from flint.records.memory import Memory, transitions
from flint.records.mind import LearnResult, _Mind
from flint.records.observe import Transition, left_by
from flint.records.rules import Expect, Test, World
from flint.records.schema import Call, CallSig, FieldType, Param, Ref, Schema, State

STEPS = 3  # how many calls ahead it looks
THOUGHTS = 250_000  # calls it imagines at most
TRIES = 6  # times it goes after a goal for real
SHOWN = 8  # numbers of records an answer lists

_WISH = re.compile(r"\s*([A-Za-z_]\w*)(?:\s*#\s*|\s+)(\d+)\s*:\s*(.+?)\s*", re.S)
_RECORD = re.compile(r"\s*([A-Za-z_]\w*)(?:\s*#\s*|\s+)(\d+)\s*")


@dataclass(frozen=True)
class Wish:
    """What should be true of one record."""

    type: str
    id: int
    tests: tuple[Test, ...]  # their paths start with the type


@dataclass(frozen=True)
class Goal:
    wishes: tuple[Wish, ...]
    schema: Schema

    @property
    def texts(self) -> tuple[str, ...]:
        return tuple(f"{w.type} {w.id}: " + " and ".join(_fmt_test(t).removeprefix(f"{w.type}.") for t in w.tests)
                     for w in self.wishes)

    @property
    def records(self) -> frozenset[Ref]:
        """The records it is about, and those it wants a reference to lead to."""
        out = {(w.type, w.id) for w in self.wishes}
        for w in self.wishes:
            for t in w.tests:
                f = _field(self.schema, w.type, t.left[1:])
                if f.kind == "ref" and t.op in ("=", "in") and not isinstance(t.right, tuple):
                    wanted = t.right if t.op == "in" else (t.right,)
                    out |= {(f.target, v) for v in wanted if v is not None}
        return frozenset(out)

    def check(self, start: State, only: Iterable[Ref] | None = None) -> None:
        """A goal, and what it may use, are records that are there from the start."""
        for typ, rid in [(w.type, w.id) for w in self.wishes] + sorted(only or ()):
            there = sorted(start.get(typ, {}))
            if rid not in there:
                raise ValueError(f"there is no {typ} {rid} at the start; there are {_ids(there)}")

    def holds(self, state: State) -> bool:
        """Whether it is all true. Nothing is true of a record that is gone."""
        return all(w.id in state.get(w.type, {})
                   and all(holds(t, {w.type: w.id}, state, _alone(w.type), self.schema) for t in w.tests)
                   for w in self.wishes)

    def numbers(self, state: State) -> set[int]:
        """The numbers that would make a condition true, and what each is away from the number
        there is now: a goal of 50 needs a 50, or the 47 that are missing."""
        out: set[int] = set()
        for w in self.wishes:
            bind, sig = {w.type: w.id}, _alone(w.type)
            for t in w.tests:
                now = value_of(t.left, bind, state, sig, self.schema)
                right = value_of(t.right, bind, state, sig, self.schema) if isinstance(t.right, tuple) else t.right
                for v in right if t.op == "in" else (right,):
                    if _number(v) and t.op not in ("none", "notnone", "!="):
                        v += {">": 1, "<": -1}.get(t.op, 0)
                        out |= {v, abs(v - now)} if _number(now) else {v}
        return out


@dataclass(frozen=True)
class Thoughts:
    """What thinking about a goal came to."""

    answer: str  # already | way | none | unsure
    way: tuple[Call, ...] = ()
    steps: int = 0  # so many steps ahead it looked at everything
    imagined: int = 0  # the calls it imagined

    @property
    def why(self) -> str:
        """What it isn't sure because of."""
        if self.answer != "unsure":
            return ""
        return f"{self.imagined:,} thoughts weren't enough to look at every first step"


# ------------------------------------------------------------------- reading


def parse_goal(texts: Iterable[str], schema: Schema) -> Goal:
    """One text per record, `TYPE NUMBER: CONDITION and CONDITION`."""
    wishes = []
    for text in texts:
        try:
            m = _WISH.fullmatch(text)
            if not m:
                raise ValueError("a goal is written like this: order 3: status = paid")
            typ, rid = _record(m, schema)
            tests = tuple(_condition(part, typ, schema) for part in re.split(r"\s+and\s+", m[3]))
        except ValueError as e:
            raise ValueError(f'"{text}": {e}') from None
        wishes.append(Wish(typ, rid, tests))
    return Goal(tuple(wishes), schema)


def parse_records(text: str, schema: Schema) -> frozenset[Ref]:
    """Records named in a list: `order 5, card 1`."""
    out = set()
    for part in text.split(","):
        m = _RECORD.fullmatch(part)
        if not m:
            raise ValueError(f'"{part.strip()}": records are written like this: order 3, product 1')
        out.add(_record(m, schema))
    return frozenset(out)


def _record(m: re.Match, schema: Schema) -> Ref:
    types = [r.name for r in schema.records]
    if m[1] not in types:
        raise ValueError(f"there is no record type {m[1]}; there are {_list(types)}")
    return m[1], int(m[2])


def _condition(text: str, typ: str, schema: Schema) -> Test:
    path = re.match(_PATH, text.strip())
    if path:
        _field(schema, typ, tuple(path[0].split(".")))
    try:
        test = _parse_test(schema, {typ: typ}, f"{typ}.{text.strip()}", 0)
    except RecordsParseError as e:
        raise ValueError(str(e).removeprefix("line 0: ").replace(f"'{typ}.", "'")) from None
    _fits(test, typ, schema)
    return test


def _field(schema: Schema, typ: str, names: tuple[str, ...]) -> FieldType:
    """The field at the end of a path from a record; the record itself for an empty one."""
    f = FieldType(typ, "ref", target=typ)
    for i, name in enumerate(names):
        if f.kind != "ref":
            raise ValueError(f"{names[i - 1]} leads to no other record")
        fields = {g.name: g for g in schema.record(f.target).fields}
        if name not in fields:
            raise ValueError(f"{f.target} has no field {name!r}; it has {_list(fields)}")
        f = fields[name]
    return f


def _fits(test: Test, typ: str, schema: Schema) -> None:
    """Whether the condition can be true of its field at all; says why when it can't."""
    f, name = _field(schema, typ, test.left[1:]), ".".join(test.left[1:])
    if test.op in ("none", "notnone"):
        return
    if isinstance(test.right, tuple):
        other = _field(schema, typ, test.right[1:])
        if (other.kind, other.target) != (f.kind, f.target):
            raise ValueError(f"{name} and {'.'.join(test.right)} are not the same kind of value")
    else:
        for v in sorted(test.right, key=str) if test.op == "in" else (test.right,):
            if v is not None and not _can_be(v, f):
                can = {"word": f"can be {_list(f.words, 'or')}", "bool": "can be true or false", "int": "is a number",
                       "ref": f"is the number of {'an' if (f.target or '')[:1] in 'aeio' else 'a'} {f.target}"}[f.kind]
                raise ValueError(f"{name} {can}, not {_fmt_value(v)}")
    if test.op in ("<", "<=", ">", ">=") and f.kind != "int":
        raise ValueError(f"{name} can only be compared with =, != or in")


def _can_be(v, f: FieldType) -> bool:
    if f.kind == "word":
        return v in f.words
    return isinstance(v, bool) if f.kind == "bool" else _number(v)


def _number(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _alone(typ: str) -> CallSig:
    """The conditions of one record read like the tests of a call on it."""
    return CallSig("", (Param(typ, "record", typ),))


def _list(names: Iterable, last: str = "and") -> str:
    names = [str(n) for n in names]
    return f" {last} ".join([", ".join(names[:-1])] * (len(names) > 1) + names[-1:])


def _ids(ids: list[int]) -> str:
    if not ids:
        return "none"
    return _list(ids) if len(ids) <= SHOWN else f"{len(ids)}, from {ids[0]} to {ids[-1]}"


# ------------------------------------------------------------------ thinking


class Beliefs:
    """What it thinks with: its rules, and what it did before.

    The same calls from the same start do the same again, so there it goes by what it saw,
    whatever its rules say. And a call that did more or something else than its rules say does
    that again when the records beside it look the same; of several such times, the one most like
    this counts. Only a call that makes a record is left to its rules there.

    `seen` holds the calls of its tries in order; the numbers in `unclear` are those whose
    effect it couldn't tell, and a try counts up to the first of these. The same calls count as
    the same up to a new record with a number nobody could foresee: the next time it gets another
    one."""

    def __init__(self, world: World, start: State, seen: Iterable[Transition] = (), unclear: Container[int] = ()):
        self.world, self.start, self.seen = world, start, tuple(seen)
        self._did: dict[tuple[Call, ...], tuple[int, State]] = {}
        times: dict[Call, list[tuple[Transition, State]]] = {}
        way: tuple[Call, ...] = ()
        clear, same, at = True, False, None
        for k, t in enumerate(self.seen):
            if t.try_n != at:
                way, clear, same, at = (), True, t.before == start, t.try_n
            way += (t.call,)
            clear = clear and k not in unclear
            if not clear:
                continue
            after = left_by(t)
            new = _new_records(t.before, after)
            same = same and _next_numbers(t.before, new)
            if same:
                self._did[way] = (t.code, after)
            if not new:
                times.setdefault(t.call, []).append((t, after))
        # the calls that did more or something else than its rules say: every time, the last one first
        self._odd = {call: [t for t, _ in reversed(ts)] for call, ts in times.items()
                     if any((t.code, after) != self._by_rules(call, t.before) for t, after in ts)}

    def after(self, way: tuple[Call, ...], state: State) -> tuple[int, State]:
        """The code that the last call of `way` gives, and the situation it leaves; `state` is the
        one before it."""
        return self._saw(way, state) or self._by_rules(way[-1], state)

    def _by_rules(self, call: Call, state: State) -> tuple[int, State]:
        out, new, _ = step(self.world, state, call)
        return out.code, new

    def follow(self, calls: Iterable[Call], state: State | None = None,
               made: tuple[Call, ...] = ()) -> Iterator[tuple[Call, int, State, State]]:
        """Each call with its code and the situations before and after it: from the start, or from
        `state` when `made` were made already."""
        state = self.start if state is None else state
        for call in calls:
            made += (call,)
            code, new = self.after(made, state)
            yield call, code, state, new
            state = new

    def foresaw(self, way: tuple[Call, ...], t: Transition) -> bool:
        """Whether the last call of `way` did what this expects of it."""
        saw = self._saw(way, t.before)
        return saw == (t.code, left_by(t)) if saw else predicts(self.world, t)

    def _saw(self, way: tuple[Call, ...], state: State) -> tuple[int, State] | None:
        """The code and the situation after the last call of `way`, if it goes by what it saw."""
        did, call = self._did.get(way), way[-1]
        if did or call not in self._odd:
            return did
        beside = _beside(call, state, self.world.schema)
        alike = [t for t in self._odd[call] if all(
            t.before.get(typ, {}).get(rid) == state.get(typ, {}).get(rid) for typ, rid in beside | _read(t))]
        if not alike:
            return None
        t = min(alike, key=lambda t: _apart(t.before, state))  # of several, the last time
        after = left_by(replace(t, before=state))
        return t.code, {typ: state[typ] if state.get(typ) == recs else recs for typ, recs in after.items()}


def _beside(call: Call, state: State, schema: Schema) -> set[Ref]:
    """The records a rule of the call could look at: those it names, its caller's, and the ones
    they point at."""
    args = dict(call.args)
    own = [(p.type, args[p.name]) for p in schema.call(call.name).params if p.kind == "record"]
    own += [("user", call.caller)] if call.caller is not None else []
    return {*own, *((f.target, rec[f.name]) for typ, rid in own if (rec := state.get(typ, {}).get(rid))
                    for f in schema.record(typ).fields if f.kind == "ref" and rec.get(f.name) is not None)}


def _read(t: Transition) -> set[Ref]:
    """The records read back after the call."""
    return t.touched | {(typ, rid) for typ, recs in t.aside.items() for rid in recs}


def _apart(a: State, b: State) -> int:
    """How many records are different, or there in only one of the two."""
    return sum(a.get(typ, {}).get(rid) != b.get(typ, {}).get(rid)
               for typ in {*a, *b} for rid in {*a.get(typ, {}), *b.get(typ, {})})


def _new_records(before: State, after: State) -> dict[str, list[int]]:
    """The numbers of the new records, by type."""
    new = {typ: sorted(recs.keys() - before.get(typ, {}).keys()) for typ, recs in after.items()}
    return {typ: rids for typ, rids in new.items() if rids}


def _next_numbers(before: State, new: dict[str, list[int]]) -> bool:
    """Whether the new records have the numbers that come next."""
    tops = {typ: max(before.get(typ, {}), default=0) for typ in new}
    return all(rids == list(range(tops[typ] + 1, tops[typ] + 1 + len(rids))) for typ, rids in new.items())


def believes(schema: Schema, memory: Memory) -> Beliefs:
    """What it thinks with after everything it remembers."""
    seen = transitions(memory)
    return Beliefs(World(schema, tuple(learn_call(sig, seen, schema).rules for sig in schema.calls)),
                   memory.start, seen)


class _Situations:
    """Numbers situations as they come up. The same records with the same values are the same
    situation, in whatever order they were read."""

    def __init__(self) -> None:
        self._ids: dict[frozenset, int] = {}
        self._parts: dict[frozenset, int] = {}
        self._known: dict[int, tuple[dict, int]] = {}  # a part's id -> the part (kept alive), its number

    def number(self, state: State) -> int:
        key = frozenset((typ, self._part(recs)) for typ, recs in state.items() if recs)
        return self._ids.setdefault(key, len(self._ids))

    def _part(self, part: dict) -> int:
        """The number of one record, or of all records of a type. A step shares those it leaves
        alone, so most were numbered before."""
        known = self._known.get(id(part))
        if known is None:
            key = frozenset((k, self._part(v) if isinstance(v, dict) else v) for k, v in part.items())
            known = self._known[id(part)] = (part, self._parts.setdefault(key, len(self._parts)))
        return known[1]


def think(beliefs: Beliefs, goal: Goal, only: Iterable[Ref] | None = None,
          steps: int = STEPS, most: int = THOUGHTS, failed: Iterable[tuple[Call, ...]] = (),
          note: Callable | None = None) -> Thoughts:
    """The shortest way from the start to the goal by what it believes, at most `steps` calls
    long, found within `most` imagined calls.

    With `only`, the calls name just those records, the goal's own and any made on the way.
    `failed` holds the ways that went differently for real: none is taken again, nor any that
    begins like one. `note` hears of every thought: the number of the situation it starts from,
    the call, the code it expects, the number of the situation that leaves, and both situations."""
    start, world, schema = beliefs.start, beliefs.world, beliefs.world.schema
    if goal.holds(start):
        return Thoughts("already")
    dom = domain(schema, beliefs.seen, world, start=start)
    may = {sig.name for sig in schema.calls if only is None or any(p.kind == "record" for p in sig.params)}
    kept = None if only is None else goal.records | set(only)
    skip = {(typ, rid) for typ, recs in start.items() for rid in recs if kept is not None and (typ, rid) not in kept}
    failed = set(failed)
    situations = _Situations()
    came: dict[int, tuple[Call, ...]] = {situations.number(start): ()}  # a situation -> the first way to it
    layer, imagined = [(0, start)], 0
    for deep in range(1, steps + 1):
        after = []
        for n, state in layer:
            for call in _moves(world, _without(state, skip), _with_numbers(dom, goal, state)):
                if call.name not in may:
                    continue
                way = came[n] + (call,)
                code, new = beliefs.after(way, state)
                if new is state:
                    continue
                if imagined == most:
                    return Thoughts("none" if deep > 1 else "unsure", (), deep - 1, imagined)
                imagined += 1
                to = situations.number(new)
                if note:
                    note(n, call, code, to, state, new)
                if to in came or way in failed:
                    continue
                if goal.holds(new):
                    return Thoughts("way", way, deep - 1, imagined)
                came[to] = way
                if deep < steps:
                    after.append((to, new))
        layer = after
    return Thoughts("none", (), steps, imagined)


def _without(state: State, skip: set[Ref]) -> State:
    if not skip:
        return state
    return {typ: {rid: rec for rid, rec in recs.items() if (typ, rid) not in skip} for typ, recs in state.items()}


def _with_numbers(dom: Domain, goal: Goal, state: State) -> Domain:
    more = goal.numbers(state)
    return replace(dom, ints={name: sorted({*known, *more}) for name, known in dom.ints.items()}) if more else dom


def not_seen_to_work(schema: Schema, seen: Iterable[Transition], goal: Goal, only: Iterable[Ref] = ()) -> list[str]:
    """The calls that name a record of a type the goal (or `only`) is about, and that the app was
    never seen to accept: a way that needs one is out of sight."""
    types = {typ for typ, _ in goal.records | set(only or ())}
    worked = {t.call.name for t in seen if 200 <= t.code < 300}
    return [sig.name for sig in schema.calls if sig.name not in worked
            and any(p.kind == "record" and p.type in types for p in sig.params)]


# --------------------------------------------------------------------- doing


@dataclass
class Pursuit:
    """What came of going after a goal."""

    answer: str  # already | done | none | unsure
    thoughts: Thoughts  # the last ones
    way: tuple[Call, ...]  # the calls that got there, when it is done
    why: str  # what it isn't sure because of
    tries: int  # made for this goal
    learned: tuple[str, ...]  # the calls whose rules changed
    same_start: bool  # the system began as remembered, so the tries belong with the old ones
    result: LearnResult  # everything it remembers now


def pursue(adapter: Adapter, schema: Schema, goal: Goal, memory: Memory, expects: tuple[Expect, ...] = (),
           only: Iterable[Ref] | None = None, steps: int = STEPS, most: int = THOUGHTS, seed: int = 0,
           max_calls: int = 1_000, say: Callable[[str], None] = lambda s: None, note: Callable | None = None,
           tell: Callable[[str, object], None] = lambda kind, what: None) -> Pursuit:
    """Go after a goal on the system behind `adapter`, with what `memory` holds, within
    `max_calls` calls (calls plus reads) and TRIES tries. When it is done, the system is left as
    it is, with the goal reached.

    `tell` hears what happens, in order: ("start", the state), ("thoughts", (Thoughts, the
    Beliefs they came from)) and ("try", (the way, its transitions, whether that got there)).
    `note` is that of `think`."""
    mind = _Mind(adapter, schema, expects, seed, max_calls, say, None, None, None)
    mind.recall(memory)
    knew = mind.world
    try:
        mind.read_start()
    except BudgetSpent:
        raise ValueError(f"{max_calls} calls are too few to read the app's start") from None
    goal.check(mind.start, only)
    tell("start", mind.start)
    failed: list[tuple[tuple[Call, ...], list[Transition], bool]] = []
    thoughts, way, answer, why, tries = Thoughts("unsure"), (), "unsure", "", 0
    try:
        while True:
            beliefs = _now(mind)
            thoughts = think(beliefs, goal, only, steps, most, _wrong(beliefs, failed), note)
            tell("thoughts", (thoughts, beliefs))
            if thoughts.answer != "way":
                answer, why = thoughts.answer, thoughts.why
                break
            if tries == TRIES:
                why = f"{TRIES} tries didn't get there"
                break
            tries += 1
            there, first = [False], len(mind.transitions)

            def reached() -> bool:
                there[0] = goal.holds(_as_it_is(goal, mind, schema))
                return there[0]

            def still_gets_there(state: State, left: list[Call]) -> bool:
                for *_, state in _now(mind).follow(left, state, tuple(mind.tries[-1].calls)):
                    pass
                return goal.holds(state)

            tr, _ = mind.run_try(list(thoughts.way), reached=reached, whole=still_gets_there)
            seen = mind.transitions[first:]
            tell("try", (thoughts.way, seen, there[0]))
            if there[0]:
                answer, way = "done", tuple(tr.calls)
                break
            failed.append((thoughts.way[:len(tr.calls)], seen, len(tr.calls) == len(thoughts.way)))
            mind.hindsight()
    except BudgetSpent:
        answer, why = "unsure", f"its {max_calls:,} calls were used up"
    except AdapterError as e:
        answer, why = "unsure", f"the app stopped answering ({e})"
    except KeyboardInterrupt:
        answer, why = "unsure", "you stopped it"
        if tries:
            mind.drop_unfinished()
    mind.hindsight()
    mind.remember_broken()
    learned = tuple(new.sig.name for new, old in zip(mind.world.calls, knew.calls) if new.cases != old.cases)
    return Pursuit(answer, thoughts, way, why, tries, learned, mind.start == memory.start, mind.result(False))


def _now(mind: _Mind) -> Beliefs:
    return Beliefs(mind.world, mind.start, mind.transitions, mind.cut)


def _wrong(beliefs: Beliefs, failed: list) -> set[tuple[Call, ...]]:
    """The ways not to take again: those made to their end, and the beginnings that it, after all
    that was learned, still gets wrong."""
    return {way for way, seen, whole in failed
            if whole or not all(beliefs.foresaw(way[:k], t) for k, t in enumerate(seen, 1))}


def _as_it_is(goal: Goal, mind: _Mind, schema: Schema) -> State:
    """The goal's records as the system gives them now, and those their conditions lead to."""
    state: State = {}

    def read(typ: str, rid: int | None) -> dict | None:
        if rid is not None and rid not in state.get(typ, {}):
            rec = mind.io.read((typ, rid))
            if rec is not None:
                state.setdefault(typ, {})[rid] = rec
        return state.get(typ, {}).get(rid)

    for w in goal.wishes:
        rec = read(w.type, w.id)
        for t in w.tests:
            for path in (t.left, t.right) if isinstance(t.right, tuple) else (t.left,):
                if rec and len(path) > 2:
                    read(schema.record(w.type).field(path[1]).target, rec.get(path[1]))
    return state
