"""Learn the rules of a call from the calls Flint made.

This is the method of the grid learner (`flint.mind.select`) written for
records: rules are kept because they explain what was seen, simpler rules win
ties, and every rule keeps the transitions behind it.

1. Group the call's transitions by outcome: same code and one effect list that
   explains all of them (intersect each field's candidate sets; a transition
   that doesn't fit starts a new group).
2. The else group: the largest group with code >= 400, or the largest group
   if none.
3. Decision list: repeat until only the else group is left: for every
   remaining group, find the shortest conjunction (at most 3 tests, chosen
   greedily: the test that keeps all of the group's transitions and excludes
   the most of the other remaining groups' transitions; ties by fewer values
   in a set, then by order of `test_candidates`) that holds on all of the
   group and none of the other remaining groups. Take the group with the
   shortest such conjunction (ties: most transitions, then lowest code); it
   becomes the next case. A group no conjunction separates is split by its
   best single test and retried; after 3 splits it is folded into the else
   case.
4. Alternatives: for each case, every other conjunction of the same length
   that separates equally.
   When a call that worked is folded into a refusal, the list is made again
   with the largest group that worked as the else group and a case for each
   reason to refuse, and kept if fewer transitions are folded and no crash is.
   When something is still folded, both lists are made once more, splitting
   where a half separates the most transitions: the shortest conjunction can
   take them off one at a time until the splits are used up. Such a list is
   kept if no crash is folded and it needs less for what was seen, counting
   its cases and the transitions it folds: one odd answer gets no case of its
   own. A case under one whose tests are all among its own can never decide:
   it is left out, and its transitions belong to the one above. A draft,
   which is enough to explore by, goes without both.
5. Exceptions: a case B is an exception when another case A has the same code
   and effects, B has more tests than A, and B's support is at most a third
   of A's.
6. Crashes: cases with code >= 500.

Choices within the method:

- Transitions are grouped with the ones that changed the most first, so a
  call that changed nothing (an order already cancelled) joins the group whose
  effects leave it as it was.
- A field of a touched record that stayed the same rules out every effect
  that would have changed it; records the call did not touch say nothing.
- Groups with the same code and effects need not be told apart, so a case
  only has to exclude transitions with a different outcome.
- Splitting waits until no remaining group can be separated, and then splits
  one group (the largest) by the test whose halves separate best: both of
  them, then with the fewest tests.
- Calls the engine decides by itself (401 without a known caller, 404 for a
  record argument Flint believes is gone) are left to the engine.
- Each conjunction evaluated counts one unit in `Effort.cases`.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple

from flint.effort import Effort
from flint.records.engine import holds, step
from flint.records.observe import (
    Transition,
    binding,
    catalog,
    left_to_engine,
    same,
    values,
)
from flint.records.propose import (
    DIFFERENCE,
    LESS,
    TWICE,
    Change,
    changes,
    effect_key,
    raw_tests,
    set_size,
    spelled,
    value_key,
)
from flint.records.rules import CallRules, Case, Effect, Expect, Test, World
from flint.records.schema import CallSig, Schema

MAX_TESTS_IN_CASE = 3
MAX_SPLITS = 3
MAX_REASONS = 8  # splits when the refusals are the cases: one for each reason to refuse
MAX_SPLIT_TESTS = 60  # split tests tried per group
MAX_ALTERNATIVES = 32  # per case
MAX_TRIPLE_POOL = 40  # tests combined when looking for alternatives of three tests
UNTRIED_CODE = 200  # the else case of a call never seen


@dataclass
class Learned:
    rules: CallRules
    alternatives: dict[int, list[tuple[Test, ...]]]  # case index -> other conjunctions
    support: dict[int, list[int]]  # case index -> indices of the transitions behind it
    exceptions: list[int]
    crashes: list[int]
    rough: bool = False  # a draft that may be told better


@dataclass
class _Part:
    code: int
    slots: list[Change]
    members: list[int]  # positions in the call's own list
    splits: int = 0

    def effects(self) -> tuple[Effect, ...]:
        fields, rest = [], []
        for s in self.slots:
            if s.kind == "new":
                named = tuple((n, min(o, key=value_key)) for n, o in s.fields if o is not None)
                rest.insert(0, Effect("new", type=s.type, fields=named))
            elif s.options:
                eff = min(s.options, key=effect_key)
                (fields if s.kind == "field" else rest).append(eff)
        fields.sort(key=lambda e: len(e.target))  # an argument's own fields first
        return tuple(said for e in fields + rest for said in spelled(e))

    def outcome(self) -> tuple:
        return (self.code, self.effects())


class _Told(NamedTuple):
    """A decision list: its cases, each with the transitions it tells its group
    apart from; the group it ends in; the groups no case could be found for."""

    cases: list[tuple[tuple[Test, ...], _Part, int]]
    rest: _Part
    lost: list[_Part]


class _Call:
    """One call's transitions, their values, and the tests' truth on each."""

    def __init__(self, sig: CallSig, items: list[tuple[int, Transition]], schema: Schema):
        self.sig, self.schema = sig, schema
        self.cat = catalog(sig, schema)
        self.by_path = {pi.path: pi for pi in self.cat}
        self.index = [i for i, _ in items]
        self.trans = [t for _, t in items]
        self.vals = [values(t, sig, schema, self.cat) for t in self.trans]
        self.binds = [binding(sig, t.call) for t in self.trans]
        self.changes = [changes(t, sig, schema, self.cat, v) for t, v in zip(self.trans, self.vals)]
        self._masks: dict[Test, int] = {}

    def mask(self, test: Test) -> int:
        m = self._masks.get(test)
        if m is None:
            m = 0
            for k, t in enumerate(self.trans):
                if holds(test, self.binds[k], t.before, self.sig, self.schema):
                    m |= 1 << k
            self._masks[test] = m
        return m

    def members(self, mask: int) -> list[int]:
        return [k for k in range(len(self.trans)) if mask >> k & 1]

    def candidates(self, part: int, others: int, mode: str = "hold") -> list[Test]:
        group = [self.vals[k] for k in self.members(part)]
        other = [self.vals[k] for k in self.members(others)]
        tests = raw_tests(group, other, self.cat, mode)
        if mode == "hold":
            return [t for t in tests if self.mask(t) & part == part]
        return [t for t in tests if 0 != self.mask(t) & part != part]

    # ---------------------------------------------------------------- effects

    def consistent(self, e: Effect, k: int) -> bool:
        """False only when the transition shows the field this effect writes
        ending at another value than the effect would give."""
        t, vals = self.trans[k], self.vals[k]
        holder = e.target[:-1]
        rid = vals[holder]
        typ = self.by_path[holder].target
        if rid is None or (typ, rid) not in t.touched:
            return True
        before = t.before.get(typ, {}).get(rid)
        after = t.after.get(typ, {}).get(rid)
        name = e.target[-1]
        if before is None or after is None or name not in after:
            return True
        v = vals[e.value] if isinstance(e.value, tuple) else e.value
        if e.kind == "set":
            new = v
        else:
            cur = before.get(name) or 0
            by = 2 * (v or 0) if e.kind in TWICE else v or 0
            new = cur - by if TWICE.get(e.kind, e.kind) == "sub" else cur + by
            if e.kind == DIFFERENCE:
                new -= vals[dict(e.fields)[LESS]] or 0
        return same(new, after[name])

    def fit(self, slots: list[Change], k: int) -> list[Change] | None:
        """The group's slots narrowed to also explain transition k, or None."""
        found = self.changes[k]

        def meet(s: Change, ch: Change) -> Change | None:
            if s.kind != ch.kind:
                return None
            if s.kind != "new":
                both = s.options & ch.options
                return replace(s, options=both) if both else None
            if s.type != ch.type:
                return None
            fields = []
            for (name, a), (_, b) in zip(s.fields, ch.fields):
                both = b if a is None else a if b is None else a & b
                if both is not None and not both:
                    return None
                fields.append((name, both))
            return replace(s, fields=tuple(fields))

        def go(ci: int, taken: dict[int, Change]) -> list[Change] | None:
            if ci == len(found):
                out = []
                for si, s in enumerate(slots):
                    if si in taken:
                        out.append(taken[si])
                        continue
                    if s.kind != "field":
                        return None
                    keep = frozenset(e for e in s.options if self.consistent(e, k))
                    if not keep:
                        return None
                    out.append(replace(s, options=keep))
                return out
            for si, s in enumerate(slots):
                if si not in taken:
                    m = meet(s, found[ci])
                    if m is not None:
                        r = go(ci + 1, {**taken, si: m})
                        if r is not None:
                            return r
            return None

        return go(0, {}) if len(found) <= len(slots) else None

    def group(self) -> list[_Part]:
        parts: list[_Part] = []
        for k in sorted(range(len(self.trans)), key=lambda k: (-len(self.changes[k]), k)):
            code = self.trans[k].code
            for p in parts:
                if p.code == code:
                    slots = self.fit(p.slots, k)
                    if slots is not None:
                        p.slots = slots
                        p.members.append(k)
                        break
            else:
                parts.append(_Part(code, list(self.changes[k]), [k]))
        parts = self.dissolve(parts)
        for p in parts:
            p.members.sort()
        return parts

    def dissolve(self, parts: list[_Part]) -> list[_Part]:
        """Calls held together only because a number ended at the same value,
        or moved as far, go to the groups that explain each of them by the
        amounts at hand, when there is one for every call."""
        for p in sorted(parts, key=lambda p: len(p.members)):
            if len(p.members) < 2 or not any(self.chance(s) for s in p.slots):
                continue
            rest = [replace(q, slots=list(q.slots), members=list(q.members)) for q in parts
                    if q is not p and q.code == p.code and not any(self.chance(s) for s in q.slots)]
            for k in p.members:
                for q in rest:
                    slots = self.fit(q.slots, k)
                    if slots is not None and not any(self.chance(s) for s in slots):
                        q.slots = slots
                        q.members.append(k)
                        break
                else:
                    break
            else:
                kept = {q.members[0]: q for q in rest}
                parts = [kept.get(q.members[0], q) for q in parts if q is not p]
        return parts

    def chance(self, s: Change) -> bool:
        """A number set to, or moved by, one constant, and nothing else explains it."""
        return s.kind == "field" and all(type(e.value) is int for e in s.options)

    # ------------------------------------------------------------------ tests

    def separate(self, part: int, others: int) -> tuple[Test, ...] | None:
        """The greedy conjunction that keeps `part` and excludes `others`."""
        pool = self.candidates(part, others)
        left = others
        conj: list[Test] = []
        while left:
            if len(conj) == MAX_TESTS_IN_CASE:
                return None
            best, best_key = None, None
            for i, t in enumerate(pool):
                Effort.cases += 1
                gone = (left & ~self.mask(t)).bit_count()
                if gone:
                    key = (-gone, set_size(t), i)
                    if best_key is None or key < best_key:
                        best, best_key = t, key
            if best is None:
                return None
            conj.append(best)
            left &= self.mask(best)
        return tuple(conj)

    def alternatives(self, part: int, others: int, conj: tuple[Test, ...]) -> list[tuple[Test, ...]]:
        pool = [t for t in self.candidates(part, others) if others & ~self.mask(t)]
        if len(conj) == 3:
            pool = pool[:MAX_TRIPLE_POOL]
        out = []
        for combo in itertools.combinations(pool, len(conj)):
            Effort.cases += 1
            if set(combo) == set(conj):
                continue
            m = part | others
            for t in combo:
                m &= self.mask(t)
            if not m & others:
                out.append(combo)
                if len(out) == MAX_ALTERNATIVES:
                    break
        return out

    def split(self, part: int, others: int, biggest: bool = False) -> tuple[int, int] | None:
        """Cut a group in two by the test whose halves separate best: both of them, then with
        the fewest tests. With `biggest`, separating the most transitions comes before that."""
        best, best_key = None, None
        for i, t in enumerate(self.candidates(part, others, "split")[:MAX_SPLIT_TESTS]):
            halves = (part & self.mask(t), part & ~self.mask(t))
            conjs = [self.separate(h, others) for h in halves]
            ok = [c for c in conjs if c is not None]
            if not ok:
                continue
            most = sum(h.bit_count() for h, c in zip(halves, conjs) if c is not None) if biggest else 0
            key = (-len(ok), -most, sum(len(c) for c in ok) + MAX_TESTS_IN_CASE * (2 - len(ok)), i)
            if best_key is None or key < best_key:
                best, best_key = halves, key
        return best


def _bits(members: list[int]) -> int:
    m = 0
    for k in members:
        m |= 1 << k
    return m


def _untried(sig: CallSig) -> Learned:
    return Learned(CallRules(sig, (Case((), UNTRIED_CODE),)), {}, {0: []}, [], [])


def _works(p: _Part) -> bool:
    return 200 <= p.code < 300


def _largest(some: list[_Part], parts: list[_Part]) -> _Part:
    return max(some, key=lambda p: (len(p.members), -p.code, -parts.index(p)))


def _crashes(parts: list[_Part]) -> bool:
    return any(p.code >= 500 for p in parts)


def _count(parts: list[_Part]) -> int:
    return sum(len(p.members) for p in parts)


def _cost(told: _Told) -> int:
    """What a list needs for what was seen: its cases, and the transitions no case explains."""
    return len(told.cases) + _count(told.lost)


def _tell(c: _Call, works: bool = False, biggest: bool = False) -> _Told:
    """The decision list that ends in the largest group that was refused (the largest of all
    when there is none); or, with `works`, in the largest that worked."""
    parts = c.group()
    some = [p for p in parts if (_works(p) if works else p.code >= 400)] or parts
    return _decide(c, parts, _largest(some, parts), MAX_REASONS if works else MAX_SPLITS, biggest)


def _decide(c: _Call, parts: list[_Part], else_part: _Part, max_splits: int, biggest: bool) -> _Told:
    """The decision list that ends in `else_part`."""
    pool = []
    for p in parts:
        if p is not else_part and p.outcome() == else_part.outcome():
            else_part.members = sorted(else_part.members + p.members)
        else:
            pool.append(p)

    lost: list[_Part] = []
    chosen: list[tuple[tuple[Test, ...], _Part, int]] = []
    while len(pool) > 1:
        tried = []
        for p in pool:
            if p is else_part:
                continue
            others = _bits([k for q in pool if q.outcome() != p.outcome() for k in q.members])
            tried.append((p, others, c.separate(_bits(p.members), others)))
        ok = [x for x in tried if x[2] is not None]
        if ok:
            p, others, conj = min(ok, key=lambda x: (len(x[2]), -len(x[0].members), x[0].code,
                                                     pool.index(x[0])))
            chosen.append((conj, p, others))
            pool.remove(p)
            continue
        p, others, _ = max(tried, key=lambda x: (len(x[0].members), -pool.index(x[0])))
        halves = None
        if p.splits < max_splits and len(p.members) > 1:
            halves = c.split(_bits(p.members), others, biggest)
        at = pool.index(p)
        pool.remove(p)
        if halves is not None:  # retried; otherwise folded into the else case
            for h in reversed(halves):
                pool.insert(at, _Part(p.code, p.slots, c.members(h), p.splits + 1))
        else:
            lost.append(p)
    return _Told(chosen, else_part, lost)


def _once(told: _Told) -> _Told:
    """The list without the cases that can never decide, because the same tests stand above
    them: their transitions belong to the case above."""
    cases: list[tuple[tuple[Test, ...], _Part, int]] = []
    for conj, p, others in told.cases:
        for i, (tests, q, left) in enumerate(cases):
            if set(tests) <= set(conj):
                cases[i] = (tests, replace(q, members=sorted(q.members + p.members)), left)
                break
        else:
            cases.append((conj, p, others))
    return told._replace(cases=cases)


def _settle(c: _Call, told: _Told) -> _Told:
    """What a draft becomes when it is told for good."""
    told = _once(told)
    if told.lost:
        # something was seen that the list gets wrong: its reasons in another order may say it
        for works in (False, True):
            other = _once(_tell(c, works, biggest=True))
            if _cost(other) < _cost(told):  # a crash by chance may be left over for it
                told = other
    return told


def learn_call(sig: CallSig, transitions: list[Transition], schema: Schema, draft: bool = False) -> Learned:
    """Learn one call's cases from the transitions of that call in the list.
    Support lists indices into `transitions`. A `draft` is enough to explore
    by: it is told once."""
    items = [(i, t) for i, t in enumerate(transitions)
             if t.call.name == sig.name and not left_to_engine(sig, t)]
    if not items:
        return _untried(sig)
    c = _Call(sig, items, schema)
    told = _tell(c)
    if 400 <= told.rest.code < 500 and any(_works(p) for p in told.lost):
        # it was seen to work where the list says it is refused: working takes more tests than
        # a case may have. Told the other way round, the refusals are the cases. A crash is
        # never folded away for it.
        other = _tell(c, works=True)
        if _count(other.lost) < _count(told.lost) and not _crashes(other.lost):
            told = other
    rough = draft and (bool(told.lost) or len(_once(told).cases) < len(told.cases))
    if not draft:
        told = _settle(c, told)

    cases = [Case(conj, p.code, p.effects()) for conj, p, _ in told.cases]
    cases.append(Case((), told.rest.code, told.rest.effects()))
    sources = [p for _, p, _ in told.cases] + [told.rest]
    support = {i: [c.index[k] for k in p.members] for i, p in enumerate(sources)}
    alternatives = {i: c.alternatives(_bits(p.members), others, conj)
                    for i, (conj, p, others) in enumerate(told.cases)}
    return replace(_learned(sig, cases, alternatives, support), rough=rough)


def _learned(sig: CallSig, cases: Sequence[Case], alternatives: dict[int, list[tuple[Test, ...]]],
             support: dict[int, list[int]]) -> Learned:
    exceptions = sorted(
        b for b, cb in enumerate(cases)
        if any(a != b and (ca.code, ca.effects) == (cb.code, cb.effects)
               and len(cb.tests) > len(ca.tests)
               and 3 * len(support[b]) <= len(support[a])
               for a, ca in enumerate(cases)))
    crashes = [i for i, case in enumerate(cases) if case.code >= 500]
    return Learned(CallRules(sig, tuple(cases)), alternatives, support, exceptions, crashes)


def in_the_words_of(written: CallRules, learned: Learned, transitions: list[Transition], schema: Schema) -> Learned:
    """What was `learned` of a call from these transitions, in the words of rules that were
    written down before. When it foresees one that they don't, it stays as it is."""
    if written.cases == learned.rules.cases:
        return learned
    was, now = World(schema, (written,)), World(schema, (learned.rules,))
    support: dict[int, list[int]] = {i: [] for i in range(len(written.cases))}
    for i, t in enumerate(transitions):
        if t.call.name != written.sig.name or left_to_engine(written.sig, t):
            continue
        if predicts(was, t):
            support[step(was, t.before, t.call)[2]].append(i)
        elif predicts(now, t):
            return learned
    return _learned(written.sig, written.cases, {}, support) if any(support.values()) else learned


def learn_world(schema: Schema, transitions: list[Transition],
                expects: tuple[Expect, ...] = ()) -> tuple[World, dict[str, Learned]]:
    """Learn every call of the schema. A call never seen gets a lone else case."""
    learned = {sig.name: learn_call(sig, transitions, schema) for sig in schema.calls}
    world = World(schema, tuple(learned[sig.name].rules for sig in schema.calls), expects)
    return world, learned


def _matches(observed: dict, predicted: dict | None) -> bool:
    return predicted is not None and all(same(predicted.get(k), v) for k, v in observed.items())


def predicts(world: World, t: Transition) -> bool:
    """Whether the world gives the observed code and the observed touched
    records. Created records are compared by type and fields, not by id."""
    outcome, new, _ = step(world, t.before, t.call)
    if outcome.code != t.code:
        return False
    seen_new = []
    for typ, rid in sorted(t.touched):
        after = t.after.get(typ, {}).get(rid)
        if rid in t.before.get(typ, {}):
            predicted = new.get(typ, {}).get(rid)
            if after is None:
                if predicted is not None:
                    return False
            elif not _matches(after, predicted):
                return False
        elif after is not None:
            seen_new.append((typ, after))
    made = [(typ, rec) for typ in sorted(new) for rid, rec in sorted(new[typ].items())
            if rid not in t.before.get(typ, {})]
    if len(made) != len(seen_new):
        return False
    for typ, after in seen_new:
        hit = next((m for m in made if m[0] == typ and _matches(after, m[1])), None)
        if hit is None:
            return False
        made.remove(hit)
    return True

