"""Choosing Flint's next experiment, and planning the calls that get there.

A target is a call and the tests that should hold when it is made: a call
never tried, a value never seen, a place where a case and one of its
alternatives disagree, or the two sides of a numeric boundary. `plan_to`
searches the learned model from the reset state for a short sequence of calls
that ends in the target call, best-first as the grid planner does, with the
estimate being how many of the target's tests don't hold yet.
"""

from __future__ import annotations

import heapq
import itertools
import random
from collections.abc import Container, Iterator
from dataclasses import dataclass, field, replace
from functools import lru_cache

from flint.effort import Effort
from flint.records.engine import holds, step, value_of
from flint.records.lang import format_tests
from flint.records.learn import Learned
from flint.records.observe import (
    PathInfo,
    Transition,
    binding,
    catalog,
    left_to_engine,
    linked,
    same,
)
from flint.records.rules import Case, Test, World
from flint.records.schema import Call, CallSig, Path, Ref, Schema, State, Value

MAX_STATES = 20_000  # states one plan may add to its search
MAX_BINDINGS = 5_000  # argument choices weighed for the target call
KEPT_STATES = 20_000  # states searches share before they start over
NO_RECORDS: dict = {}
MAX_VALUE_TARGETS = 6  # per case, to tell an effect's explanations apart
MAX_MIXED = 200  # argument choices weighed for a call that never worked
PAST_GATES = True  # value targets also negate the earlier one-test refusals

REASONS = ("untried", "mix", "shape", "value", "disagree", "boundary", "amount", "rewrite", "expect", "order")


@dataclass(frozen=True)
class Target:
    call: str
    tests: tuple[Test, ...]
    reason: str  # one of REASONS


def describe(target: Target) -> str:
    if not target.tests:
        return target.call
    return f"{target.call} when {format_tests(target.tests)}"


def never_worked(schema: Schema, transitions: list[Transition]
                 ) -> dict[tuple[str, tuple[Test, ...]], list[Transition]]:
    """What the system refused every time, each with its transitions: a call,
    or, for a call that worked otherwise, one word of a record it names (an
    income is refused where an expense is not). The word counts only while each
    refusal may have had another reason: something else about the call that was
    never seen to work (a hidden account)."""
    seen: dict[str, list[Transition]] = {}
    for t in transitions:
        if t.call.name and not left_to_engine(schema.call(t.call.name), t):
            seen.setdefault(t.call.name, []).append(t)
    out: dict[tuple[str, tuple[Test, ...]], list[Transition]] = {}
    for name, ts in seen.items():
        if all(400 <= t.code < 500 for t in ts):
            out[name, ()] = ts
            continue
        sig = schema.call(name)
        fine = set().union(*(_looks(t.call, t.before, schema) for t in ts if 200 <= t.code < 300))
        for pi in _catalog(sig, schema):
            if pi.kind != "word" or len(pi.path) != 2:
                continue
            by_word: dict[Value, list[Transition]] = {}
            for t in ts:
                by_word.setdefault(value_of(pi.path, binding(sig, t.call), t.before, sig, schema), []).append(t)
            out.update({(name, (Test(pi.path, "=", w),)): by_word[w] for w in pi.words
                        if w in by_word and all(400 <= t.code < 500
                                                and _looks(t.call, t.before, schema) - fine - {(pi.path, w)}
                                                for t in by_word[w])})
    return out


def _looks(call: Call, state: State, schema: Schema) -> frozenset:
    """What a call's arguments look like: each word and flag, each reference
    none or not or the same record as another argument, each argument number
    below, at or above zero."""
    sig = schema.call(call.name)
    bind, cat = binding(sig, call), _catalog(sig, schema)
    vals = {pi.path: value_of(pi.path, bind, state, sig, schema) for pi in cat}
    out = set()
    for pi in cat:
        v = vals[pi.path]
        if pi.kind in ("word", "bool"):
            out.add((pi.path, v))
        elif pi.kind == "int" and len(pi.path) == 1:
            out.add((pi.path, (v > 0) - (v < 0)))
        elif pi.kind == "ref" and len(pi.path) > 1:
            out.add((pi.path, "none" if v is None else "some"))
    refs = [pi for pi in cat if pi.kind == "ref"]
    for a, b in itertools.combinations(refs, 2):
        if a.target == b.target and 1 in (len(a.path), len(b.path)):
            out.add((a.path, b.path, vals[a.path] == vals[b.path]))
    return frozenset(out)


def fresh_mix(sig: CallSig, tried: list[Transition], start: State, dom: Domain, schema: Schema,
              rng: random.Random, tests: tuple[Test, ...] = ()) -> Call | None:
    """A call on the start's records, meeting `tests`, that looks least like those tried: the
    most pairs of looks not yet seen together. None when every look was tried."""
    def pairs(looks: frozenset) -> set:
        return set(itertools.combinations(sorted(looks, key=repr), 2))

    looks = {_looks(t.call, t.before, schema) for t in tried}
    seen = set().union(*(pairs(x) for x in looks))
    calls = [_make(sig, b) for b in itertools.islice(_bindings(sig, _names(sig), start, dom), MAX_BINDINGS)]
    calls = [c for c in calls if all(holds(t, binding(sig, c), start, sig, schema) for t in tests)]
    if len(calls) > MAX_MIXED:
        calls = rng.sample(calls, MAX_MIXED)
    best, most = None, -1
    for call in calls:
        x = _looks(call, start, schema)
        if x not in looks and (n := len(pairs(x) - seen)) > most:
            best, most = call, n
    return best


def alike(target: Target) -> tuple:
    """The target with its numbers left out: `amount = 49` and `amount = 50`
    ask the same kind of question."""
    return target.call, tuple(replace(t, right="number") if type(t.right) is int else t for t in target.tests)


@lru_cache(maxsize=256)
def _catalog(sig: CallSig, schema: Schema) -> tuple[PathInfo, ...]:
    return tuple(catalog(sig, schema))


def _pairs(call: Call, state: State, schema: Schema) -> set[tuple]:
    """The values a call would see: every non-reference path at its value, and
    whether each reference field is none."""
    sig = schema.call(call.name)
    bind = binding(sig, call)
    out = set()
    for pi in _catalog(sig, schema):
        v = value_of(pi.path, bind, state, sig, schema)
        if pi.kind != "ref":
            out.add((pi.path, type(v).__name__, v))
        elif len(pi.path) > 1:
            out.add((pi.path, "none", v is None))
    return out


@dataclass
class Domain:
    """The argument values the planner tries."""

    ints: dict[str, list[int]]  # int parameter name -> values
    users: list[int]  # callers
    seen: dict[str, set[tuple]] = field(default_factory=dict)  # call -> values it has seen
    refs: dict[str, set[tuple]] = field(default_factory=dict)  # call -> (argument, record id) tried

    def fresh_refs(self, call: Call, schema: Schema) -> int:
        """How many of the call's record arguments name a record it was never tried on.
        Breaks ties only: a record that looks like the others can still behave apart
        (a built-in project that holds no tasks), so the next try takes another one."""
        sig = schema.call(call.name)
        kinds = {p.name: p.kind for p in sig.params}
        tried = self.refs.get(call.name, set())
        named = _named_refs(call, kinds)
        return sum(1 for r in named if r not in tried) + (frozenset(named) not in tried)

    def novelty(self, call: Call, state: State, schema: Schema) -> int:
        """How many of the values this call would see are new for it."""
        return len(_pairs(call, state, schema) - self.seen.get(call.name, set()))

    def note(self, call: Call, state: State, schema: Schema) -> None:
        self.seen.setdefault(call.name, set()).update(_pairs(call, state, schema))


def _named_refs(call: Call, kinds: dict[str, str]) -> list[tuple]:
    """The records a call names, and its caller: who acts on what."""
    out = [(name, v) for name, v in call.args if kinds.get(name) == "record"]
    return out + [("@caller", call.caller)] if call.caller is not None else out


def _int_constant(v) -> bool:
    return type(v) is int


def domain(schema: Schema, transitions: list[Transition], world: World,
           start: State | None = None) -> Domain:
    """Each int parameter: 0, 1, 2, 3, every value seen as that argument, each
    learned threshold on it and ±1, and the values seen of a path it is
    compared with. Callers: the users in `start` and in the transitions."""
    ints: dict[str, set[int]] = {}
    for sig in schema.calls:
        for p in sig.params:
            if p.kind == "int":
                ints.setdefault(p.name, set()).update(range(4))
    for t in transitions:
        for name, v in t.call.args:
            if name in ints and _int_constant(v):
                ints[name].add(v)
    for rules in world.calls:
        sig = rules.sig
        names = {p.name for p in sig.params if p.kind == "int"}
        for case in rules.cases:
            for test in case.tests:
                sides = [(test.left, test.right)]
                if isinstance(test.right, tuple):
                    sides.append((test.right, test.left))
                for side, other in sides:
                    if len(side) != 1 or side[0] not in names:
                        continue
                    if _int_constant(other):
                        ints[side[0]].update((other - 1, other, other + 1))
                    elif isinstance(other, tuple):
                        ints[side[0]].update(_path_values(other, sig, schema, transitions, start))
    users: set[int] = set((start or {}).get("user", {}))
    seen: dict[str, set[tuple]] = {}
    refs: dict[str, set[tuple]] = {}
    for t in transitions:
        users.update(t.before.get("user", {}))
        seen.setdefault(t.call.name, set()).update(_pairs(t.call, t.before, schema))
        kinds = {p.name: p.kind for p in schema.call(t.call.name).params}
        named = _named_refs(t.call, kinds)
        refs.setdefault(t.call.name, set()).update(named + [frozenset(named)])
    return Domain({k: sorted(v) for k, v in sorted(ints.items())}, sorted(users), seen, refs)


def _path_values(path: Path, sig: CallSig, schema: Schema, transitions: list[Transition],
                 start: State | None) -> set[int]:
    """Int values a path has taken in this call's transitions, and the values
    of its field across the start state."""
    out = set()
    for t in transitions:
        if t.call.name == sig.name:
            v = value_of(path, binding(sig, t.call), t.before, sig, schema)
            if _int_constant(v):
                out.add(v)
    by_path = {pi.path: pi for pi in _catalog(sig, schema)}
    holder = by_path.get(path[:-1])
    if start and holder is not None and holder.target:
        for rec in start.get(holder.target, {}).values():
            if _int_constant(rec.get(path[-1])):
                out.add(rec[path[-1]])
    return out


# ------------------------------------------------------------------- targets


def _negate(t: Test, by_path: dict[Path, PathInfo]) -> Test | None:
    flip = {"=": "!=", "!=": "=", "<": ">=", ">=": "<", "<=": ">", ">": "<=",
            "none": "notnone", "notnone": "none"}
    if t.op in flip:
        return Test(t.left, flip[t.op], t.right)
    pi = by_path.get(t.left)
    if t.op == "in" and pi is not None and pi.kind == "word":
        rest = frozenset(w for w in pi.words if w not in t.right)
        return Test(t.left, "in", rest) if rest else None
    return None


def contradictory(tests: tuple[Test, ...], sig: CallSig, schema: Schema) -> bool:
    """True when the tests' constants can't all hold at once."""
    by_path = {pi.path: pi for pi in _catalog(sig, schema)}
    allowed: dict[Path, set] = {}
    bounds: dict[Path, list] = {}
    for t in tests:
        pi = by_path.get(t.left)
        if pi is None or isinstance(t.right, tuple):
            continue
        if pi.kind in ("word", "bool", "ref") or t.op in ("none", "notnone"):
            if pi.kind == "word":
                full = set(pi.words)
            elif pi.kind == "bool":
                full = {True, False}
            else:
                full = {"some"}
            cur = allowed.setdefault(t.left, full | ({None} if pi.kind == "ref" else set()))
            if t.op == "none":
                cur &= {None}
            elif t.op == "notnone":
                cur.discard(None)
            elif pi.kind == "ref":
                continue
            elif t.op == "=":
                cur &= {t.right}
            elif t.op == "!=":
                cur.discard(t.right)
            elif t.op == "in":
                cur &= set(t.right)
        elif pi.kind == "int" and _int_constant(t.right):
            lo, hi = bounds.setdefault(t.left, [-10**9, 10**9])
            c = t.right
            lo = max(lo, {"=": c, ">": c + 1, ">=": c}.get(t.op, lo))
            hi = min(hi, {"=": c, "<": c - 1, "<=": c}.get(t.op, hi))
            bounds[t.left] = [lo, hi]
    return any(not v for v in allowed.values()) or any(lo > hi for lo, hi in bounds.values())


def _value_targets(name: str, ld: Learned, sig: CallSig, schema: Schema,
                   transitions: list[Transition]) -> list[tuple[Test, ...]]:
    """Tests that tell apart the explanations of a case's effect values: when
    every supporting call had `o.items = 1`, `+= 1` and `+= o.items` both fit."""
    cat = _catalog(sig, schema)
    by_path = {pi.path: pi for pi in cat}
    out: list[tuple[Test, ...]] = []
    for i, case in enumerate(ld.rules.cases):
        sup = [transitions[k] for k in ld.support.get(i, [])]
        if not sup:
            continue
        slots = []
        for e in case.effects:
            if e.kind in ("set", "add", "sub") and e.target in by_path:
                slots.append((by_path[e.target].kind, e.target, e.value))
            elif e.kind == "new":
                rec = schema.record(e.type)
                slots += [(rec.field(n).kind, (), v) for n, v in e.fields]
        found: list[tuple[Test, ...]] = []
        for kind, target, v in slots:
            seen = []
            for t in sup:
                bind = binding(sig, t.call)
                seen.append(value_of(v, bind, t.before, sig, schema) if isinstance(v, tuple) else v)
            alts = []
            if isinstance(v, tuple) and len({repr(x) for x in seen}) == 1 and seen[0] is not None \
                    and kind != "ref":
                alts.append(Test(v, "!=", seen[0]))
            for pi in cat:
                if pi.kind != kind or pi.path in (v, target) or kind == "ref":
                    continue
                if all(same(value_of(pi.path, binding(sig, t.call), t.before, sig, schema), x)
                       for t, x in zip(sup, seen)):
                    alts.append(Test(v, "!=", pi.path) if isinstance(v, tuple)
                                else Test(pi.path, "!=", v))
            for a in alts:
                tests = case.tests + (a,)
                if tests not in found:
                    found.append(tests)
        out += found[:MAX_VALUE_TARGETS]
    return out


def _shows(case: Case, by_path: dict[Path, PathInfo]) -> tuple[Test, ...]:
    """Tests under which every amount the case moves is something, and goes
    somewhere new. Nothing moved, or moved where it was, fits any rule.
    Empty when the case moves no amount."""
    steps = [e for e in case.effects if e.kind in ("add", "sub") and isinstance(e.value, tuple)]
    out: list[Test] = []
    for e in steps:
        less = [o.value for o in steps if o.kind == "sub" and o.target == e.target]
        if e.kind == "add" and less:
            out.append(Test(e.value, "!=", less[0]))  # a new amount less the old one
        elif e.kind == "add" or not any(o.kind == "add" and o.target == e.target for o in steps):
            out.append(Test(e.value, "!=", 0))
            if e.kind == "add":
                out.append(Test(e.target, "!=", 0))  # added to nothing, it looks the same as set
    if out:
        out += [Test(e.target, "!=", e.value) for e in case.effects
                if e.kind == "set" and isinstance(e.value, tuple)
                and e.target in by_path and by_path[e.target].kind == "ref"]
    return tuple(dict.fromkeys(out))


def _past(earlier: tuple[Case, ...], tests: tuple[Test, ...], sig: CallSig, schema: Schema) -> tuple[Test, ...]:
    """The tests, with one test of each earlier case turned around, so that
    none of those cases decides the call first."""
    by_path = {pi.path: pi for pi in _catalog(sig, schema)}
    for case in earlier:
        if contradictory(tests + case.tests, sig, schema):
            continue
        turned = [n for n in (_negate(t, by_path) for t in reversed(case.tests)) if n is not None]
        if any(n in tests for n in turned):
            continue
        tests += next(((n,) for n in turned if not contradictory(tests + (n,), sig, schema)), ())
    return tests


class Met:
    """How many calls met each target, kept between looks at growing evidence:
    only the calls made since the last look are weighed again."""

    def __init__(self):
        self._from: dict[str, list[Transition]] = {}  # call -> the evidence counted
        self._counts: dict[str, dict[tuple[Test, ...], tuple[int, int]]] = {}  # -> tests -> (looked at, met)

    def look(self, name: str, evidence: list[Transition]) -> None:
        old = self._from.get(name, [])
        if len(old) > len(evidence) or any(a is not b for a, b in zip(old, evidence)):
            self._counts.pop(name, None)  # some of it was set aside
        self._from[name] = evidence

    def reached(self, tests: tuple[Test, ...], need: int, sig: CallSig, schema: Schema,
                tried: list[tuple[dict, State]]) -> bool:
        counts = self._counts.setdefault(sig.name, {})
        at, met = counts.get(tests, (0, 0))
        for bind, before in tried[at:]:
            met += all(holds(x, bind, before, sig, schema) for x in tests)
        counts[tests] = (len(tried), met)
        return met >= need


def targets(world: World, learned: dict[str, Learned], transitions: list[Transition],
            schema: Schema, need: int = 1, met: Met | None = None) -> list[Target]:
    """Experiments still worth making, in order: calls never tried; values
    never seen (each word or bool of a path, a reference field none or not,
    an argument below, at and above each other number, each word or bool
    again inside each case, and values that tell an effect's explanations
    apart); disagreements
    between a case and its alternatives; the two sides of each numeric test.
    A target `need` earlier calls already met is left out (one, unless a second pass
    asks for two), and so is one whose
    tests can't hold together. `met` keeps the counting of earlier looks."""
    met = met or Met()
    tried: dict[str, list[tuple[dict, State]]] = {sig.name: [] for sig in schema.calls}
    evidence: dict[str, list[Transition]] = {sig.name: [] for sig in schema.calls}
    for t in transitions:
        sig = schema.call(t.call.name)
        if not left_to_engine(sig, t):
            tried[sig.name].append((binding(sig, t.call), t.before))
            evidence[sig.name].append(t)
    for name, seen in evidence.items():
        met.look(name, seen)

    def worked(name: str) -> bool:
        return any(t.call.name == name and 200 <= t.code < 300 for t in transitions)

    untried, values, disagree, boundary, moves, deeper = [], [], [], [], [], []
    for sig in schema.calls:
        name = sig.name
        if not tried[name]:
            untried.append(Target(name, (), "untried"))
        cat = _catalog(sig, schema)
        by_path = {pi.path: pi for pi in cat}
        refs = [pi for pi in cat if pi.kind == "ref"]
        for a, b in itertools.combinations(refs, 2):  # the caller is the hold's user, or not
            if a.target == b.target and (len(a.path) == 1 or len(b.path) == 1):
                values += [Target(name, (Test(a.path, op, b.path),), "value") for op in ("=", "!=")]
        links = [Test(a, "=", b) for a, b in linked(cat)]
        for link in links:  # two records of the same third one, or not
            values += [Target(name, (Test(link.left, op, link.right),), "value") for op in ("=", "!=")]
        if links and not worked(name):
            # the match alone can meet another refusal (an invoice already paid), so each
            # value is tried with it until the call works once
            values += [Target(name, (link, Test(pi.path, "=", v)), "value") for link in links
                       for pi in cat if pi.kind in ("word", "bool")
                       for v in (pi.words if pi.kind == "word" else (False, True))]
        for pi in cat:
            if pi.kind in ("word", "bool"):
                for v in (pi.words if pi.kind == "word" else (False, True)):
                    values.append(Target(name, (Test(pi.path, "=", v),), "value"))
            elif pi.kind == "ref" and len(pi.path) == 2:
                values.append(Target(name, (Test(pi.path, "none"),), "value"))
                values.append(Target(name, (Test(pi.path, "notnone"),), "value"))
        ints = [pi.path for pi in cat if pi.kind == "int"]
        values += [Target(name, (Test(a, "=", 0),), "value") for a in ints if len(a) == 1]  # zero, the usual edge
        for a, b in itertools.combinations(ints, 2):
            if len(a) == 1 or len(b) == 1:  # an argument against a field or argument
                values += [Target(name, (Test(a, op, b),), "value") for op in ("<", "=", ">")]
        # an argument against a field of the same kind: a flag set to what the record
        # already has changes nothing, so the effect shows only when they differ
        pairs = [(a, b) for a, b in itertools.combinations([pi.path for pi in cat if pi.kind == "bool"], 2)
                 if len(a) == 1 or len(b) == 1]
        values += [Target(name, (Test(a, op, b),), "value") for a, b in pairs for op in ("=", "!=")]
        ld = learned.get(name)
        if ld is None:
            continue
        cases = ld.rules.cases
        edges = ([Test(a, "=", 0) for a in ints]  # fields too: an empty stock
                 + [Test(a, op, b) for a, b in itertools.combinations(ints, 2)
                    if len(a) == 1 or len(b) == 1 for op in ("<", "=", ">")]
                 + [Test(a, op, b) for a, b in pairs for op in ("=", "!=")])
        for case in cases[:-1]:  # each value again inside each case
            named = {t.left for t in case.tests}
            for pi in cat:
                if pi.kind in ("word", "bool") and pi.path not in named:
                    for v in (pi.words if pi.kind == "word" else (False, True)):
                        values.append(Target(name, case.tests + (Test(pi.path, "=", v),), "value"))
            # zero, numbers against each other, and flags against fields, inside the case:
            # a case like "staff only" hides them when only refused calls met them
            values += [Target(name, case.tests + (e,), "value") for e in edges if e not in case.tests]
        for i, case in enumerate(cases):  # each word again where the amounts the case moves can be seen to move
            shows = _shows(case, by_path)
            for pi in cat:
                if not shows or pi.kind != "word" or len(pi.path) != 2:
                    continue
                for v in pi.words:
                    asked = tuple(dict.fromkeys(case.tests + (Test(pi.path, "=", v),) + shows))
                    moves.append(Target(name, _past(cases[:i], asked, sig, schema), "amount"))
        if PAST_GATES:
            # each value again as a call the one-test refusals let through: a gate
            # like "not yours -> 403" hides what the call does with the value
            for pi in cat:
                if pi.kind not in ("word", "bool"):
                    continue
                gates = tuple(n for n in (_negate(e.tests[0], by_path) for e in cases[:-1]
                                          if len(e.tests) == 1 and e.code >= 400
                                          and e.tests[0].left != pi.path) if n is not None)
                if gates:
                    for v in (pi.words if pi.kind == "word" else (False, True)):
                        values.append(Target(name, (Test(pi.path, "=", v),) + gates, "value"))
        values += [Target(name, tests, "value")
                   for tests in _value_targets(name, ld, sig, schema, transitions)]
        if not worked(name):
            # never seen to succeed: two values more inside each case, to find the state it
            # needs
            words = [(pi.path, v) for pi in cat if pi.kind in ("word", "bool")
                     for v in (pi.words if pi.kind == "word" else (False, True))]
            for case in cases[:-1]:
                named = {t.left for t in case.tests}
                free = [w for w in words if w[0] not in named]
                for (a, va), (b, vb) in itertools.combinations(free, 2):
                    if a != b:
                        deeper.append(Target(name, case.tests + (Test(a, "=", va), Test(b, "=", vb)),
                                             "value"))
        for i, alts in sorted(ld.alternatives.items()):
            conj = cases[i].tests
            for alt in alts:
                for a in alt:
                    n = _negate(a, by_path)
                    if a not in conj and n is not None:
                        disagree.append(Target(name, conj + (n,), "disagree"))
                for c in conj:
                    n = _negate(c, by_path)
                    if c not in alt and n is not None:
                        disagree.append(Target(name, tuple(alt) + (n,), "disagree"))
        for k, case in enumerate(cases):
            # the earlier cases must not decide the call first: each one-test case is negated
            clear = tuple(n for n in (_negate(e.tests[0], by_path) for e in cases[:k]
                                      if len(e.tests) == 1) if n is not None)
            for t in case.tests:
                if t.op not in ("<", "<=", ">", ">="):
                    continue
                rest = tuple(x for x in case.tests if x != t) + clear
                low = t.op in ("<", ">=")
                if isinstance(t.right, tuple):
                    sides = [Test(t.left, "=", t.right), Test(t.left, "<" if low else ">", t.right)]
                elif _int_constant(t.right):
                    c = t.right
                    sides = [Test(t.left, "=", v) for v in ((c - 1, c) if low else (c, c + 1))]
                else:
                    continue
                boundary += [Target(name, rest + (s,), "boundary") for s in sides]

    out, keys = [], set()
    for tg in untried + values + disagree + boundary + moves + deeper:
        key = (tg.call, tg.tests)
        if key in keys:
            continue
        keys.add(key)
        sig = schema.call(tg.call)
        if tg.tests and contradictory(tg.tests, sig, schema):
            continue
        if tg.reason != "untried" and met.reached(tg.tests, need, sig, schema, tried[tg.call]):
            continue
        out.append(tg)
    return out


# ------------------------------------------------------------------ planning


def _choices(sig: CallSig, name: str, state: State, dom: Domain) -> list[Value]:
    if name == sig.caller:
        return dom.users or sorted(state.get("user", {}))
    p = next(p for p in sig.params if p.name == name)
    if p.kind == "record":
        return sorted(state.get(p.type, {}))
    if p.kind == "int":
        return dom.ints.get(p.name, [0, 1, 2, 3])
    if p.kind == "bool":
        return [False, True]
    return list(p.words)


def _names(sig: CallSig) -> list[str]:
    return [p.name for p in sig.params] + ([sig.caller] if sig.caller else [])


def _bindings(sig: CallSig, names: list[str], state: State, dom: Domain):
    choices = [_choices(sig, n, state, dom) for n in names]
    for combo in itertools.product(*choices):
        yield dict(zip(names, combo))


def _make(sig: CallSig, bind: dict[str, Value]) -> Call:
    return Call(sig.name, tuple((p.name, bind[p.name]) for p in sig.params),
                bind.get(sig.caller) if sig.caller else None)


@lru_cache(maxsize=4096)
def _groups(tests: tuple[Test, ...], sig: CallSig) -> tuple[tuple[tuple[str, ...], tuple[Test, ...]], ...]:
    """The tests split so that no two groups name the same argument: (names, tests)
    each. The best choice for one group doesn't depend on the others."""
    names = set(_names(sig))
    groups: list[tuple[set[str], list[Test]]] = []
    for t in tests:
        named = {path[0] for path in (t.left, t.right) if isinstance(path, tuple)} & names
        kept, own = [], [t]
        for other, theirs in groups:
            if other & named:
                named |= other
                own = theirs + own
            else:
                kept.append((other, theirs))
        groups = kept + [(named, own)]
    return tuple((tuple(sorted(n)), tuple(ts)) for n, ts in groups)


@lru_cache(maxsize=4096)
def _tables(tests: tuple[Test, ...], sig: CallSig, names: tuple[str, ...], schema: Schema) -> tuple[str, ...]:
    """The record types the best choice for a group depends on."""
    types = {p.type for p in sig.params if p.kind == "record" and p.name in names}
    if sig.caller in names:
        types.add("user")
    for t in tests:
        for path in (t.left, t.right):
            if isinstance(path, tuple):
                types.update(_reads(path, sig, schema)[1])
    return tuple(sorted(types))


def _fewest(tests: tuple[Test, ...], sig: CallSig, names: tuple[str, ...], state: State,
            dom: Domain, schema: Schema) -> int | None:
    """Tests not holding for the best choice of `names`; None when there is no choice."""
    best = None
    for bind in _bindings(sig, names, state, dom):
        miss = sum(not holds(t, bind, state, sig, schema) for t in tests)
        if best is None or miss < best:
            best = miss
            if not best:
                break
    return best


class Planning:
    """What the plans of one moment share: the states the learned model reaches,
    and how far each is from tests already asked about. It holds for one world
    and one domain only."""

    def __init__(self, world: World, dom: Domain):
        self.world, self.dom, self.schema = world, dom, world.schema
        self._empty()

    def _empty(self) -> None:
        self.ids: dict[tuple, int] = {}  # a state, as its tables' numbers -> its number
        self._next: dict[int, tuple[list, Iterator]] = {}
        self._fewest: dict[tuple, int | None] = {}
        self._texts: dict[str, int] = {}  # a table's text -> its number
        self._tables: dict[int, tuple[dict, int]] = {}  # a table's id -> the table (kept alive), its number

    def trim(self) -> None:
        """Start over when full. Called between searches, never during one."""
        if len(self.ids) > KEPT_STATES:
            self._empty()

    def number(self, state: State) -> int:
        return self.ids.setdefault(tuple((typ, self._table(recs)) for typ, recs in state.items()), len(self.ids))

    def _table(self, recs: dict) -> int:
        """The number of one type's records. A step shares the tables it leaves
        alone, so most were numbered before."""
        known = self._tables.get(id(recs))
        if known is None:
            # equal text means equal records; they stay in id order
            known = self._tables[id(recs)] = (recs, self._texts.setdefault(repr(recs), len(self._texts)))
        return known[1]

    def _made(self, state: State):
        for call in _moves(self.world, state, self.dom):
            _, new, _ = step(self.world, state, call)
            if new is not state:
                yield call, new, self.number(new)

    def after(self, n: int, state: State):
        """Every call that changes the state numbered `n`: the call, the state it
        leaves and that one's number. Worked out as far as somebody asks."""
        done, more = self._next.setdefault(n, ([], self._made(state)))
        i = 0
        while True:
            if i == len(done):
                item = next(more, None)
                if item is None:
                    return
                done.append(item)
            yield done[i]
            i += 1

    def missing(self, tests: tuple[Test, ...], sig: CallSig, state: State) -> int:
        total = 0
        for names, own in _groups(tests, sig):
            key = (sig.name, own, *(self._table(state.get(typ, NO_RECORDS))
                                    for typ in _tables(own, sig, names, self.schema)))
            if key not in self._fewest:
                self._fewest[key] = _fewest(own, sig, names, state, self.dom, self.schema)
            if self._fewest[key] is None:
                return len(tests)
            total += self._fewest[key]
        return total


def _final(target: Target, sig: CallSig, roots: list[str], state: State, schema: Schema,
           dom: Domain, rng: random.Random) -> Call | None:
    """The target call with arguments that meet its tests, preferring values
    the call hasn't seen yet."""
    rest = [n for n in _names(sig) if n not in roots]
    calls = []
    for bind in _bindings(sig, roots, state, dom):
        if not all(holds(t, bind, state, sig, schema) for t in target.tests):
            continue
        for more in _bindings(sig, rest, state, dom):
            calls.append(_make(sig, {**bind, **more}))
            if len(calls) >= MAX_BINDINGS:
                break
        if len(calls) >= MAX_BINDINGS:
            break
    if not calls:
        return None
    scores = [(dom.novelty(c, state, schema), dom.fresh_refs(c, schema)) for c in calls]
    top = max(scores)
    return rng.choice([c for c, s in zip(calls, scores) if s == top])


def _reads(path: Path, sig: CallSig, schema: Schema) -> tuple[list[tuple[str, str]], list[str]]:
    """The (type, field) pairs a path reads, and the record types it passes."""
    p = next((p for p in sig.params if p.name == path[0]), None)
    typ = p.type if p is not None and p.kind == "record" else "user" if path[0] == sig.caller else None
    fields, types = [], [typ] if typ else []
    for name in path[1:]:
        if typ is None:
            break
        fields.append((typ, name))
        f = schema.record(typ).field(name)
        typ = f.target if f.kind == "ref" else None
        if typ:
            types.append(typ)
    return fields, types


def _frozen(tests: tuple[Test, ...], sig: CallSig, world: World) -> bool:
    """True when no call of the world can change what the tests read: no
    effect writes their fields, and no record of their types is created or
    deleted. Then the start state decides them for good."""
    schema = world.schema
    written: set[tuple[str, str]] = set()
    made: set[str] = set()
    for rules in world.calls:
        for case in rules.cases:
            for e in case.effects:
                if e.kind == "delete":
                    return False
                if e.kind == "new":
                    made.add(e.type)
                else:
                    fields, _ = _reads(e.target, rules.sig, schema)
                    if fields:
                        written.add(fields[-1])
    for t in tests:
        for path in (t.left, t.right) if isinstance(t.right, tuple) else (t.left,):
            fields, types = _reads(path, sig, schema)
            if written & set(fields) or made & set(types):
                return False
    return True


def _used(rules) -> set[str]:
    """The arguments (and caller) a call's rules read or write; the others
    can't change what the call does in this world."""
    roots: set[str] = set()
    for case in rules.cases:
        for t in case.tests:
            roots.add(t.left[0])
            if isinstance(t.right, tuple):
                roots.add(t.right[0])
        for e in case.effects:
            if e.target:
                roots.add(e.target[0])
            values = [e.value] + [v for _, v in e.fields]
            roots.update(v[0] for v in values if isinstance(v, tuple))
    return roots


def _moves(world: World, state: State, dom: Domain, near: Container[Ref] | None = None):
    """Every call the planner may make next: each choice of the arguments the
    call's rules use; the others take their first value. With `near`, only
    those that name one of these records, or no record at all."""
    for rules in world.calls:
        sig, used = rules.sig, _used(rules)
        names = _names(sig)
        choices = [_choices(sig, n, state, dom)[:None if n in used else 1] for n in names]
        for combo in itertools.product(*choices) if near is None else _naming(near, sig, choices):
            yield _make(sig, dict(zip(names, combo)))


def _naming(records: Container[Ref], sig: CallSig, choices: list[list[Value]]) -> Iterator[tuple[Value, ...]]:
    """Of all these choices of its arguments, in the same order, those that name one of these
    records. All of them when the call names no record."""
    named = [(k, p.type) for k, p in enumerate(sig.params) if p.kind == "record"]
    if not named:
        yield from itertools.product(*choices)
        return
    *others, (last, typ) = named
    for head in itertools.product(*choices[:last]):
        there = any((t, head[k]) in records for k, t in others)
        rids = [rid for rid in choices[last] if there or (typ, rid) in records]
        for rest in itertools.product(rids, *choices[last + 1:]):
            yield head + rest


def plan_to(world: World, start: State, target: Target, schema: Schema, dom: Domain,
            rng: random.Random, max_depth: int = 6,
            max_states: int = MAX_STATES) -> list[Call] | None:
    """Calls from `start` that end with the target call, its tests holding, in
    the learned model; None when no plan of at most `max_depth` calls is found
    within `max_states` states (at most MAX_STATES)."""
    return plan_search(world, start, target, schema, dom, rng, max_depth, max_states)[0]


def plan_search(world: World, start: State, target: Target, schema: Schema, dom: Domain,
                rng: random.Random, max_depth: int = 6,
                max_states: int = MAX_STATES,
                shared: Planning | None = None) -> tuple[list[Call] | None, str]:
    """`plan_to` with how the search ended: `found`, `exhausted` (no plan of
    at most `max_depth` calls exists in the model: the search ran out, or the
    tests can never hold) or `cap` (stopped at `max_states`). `shared` keeps
    what several searches of the same world and domain have in common; the
    plans are the same without it."""
    max_states = min(max_states, MAX_STATES)
    sig = schema.call(target.call)
    if contradictory(target.tests, sig, schema):
        return None, "exhausted"
    roots = [n for n in _names(sig)
             if any(t.left[0] == n or (isinstance(t.right, tuple) and t.right[0] == n)
                    for t in target.tests)]
    shared = shared or Planning(world, dom)
    shared.trim()
    at = shared.number(start)
    first = shared.missing(target.tests, sig, start)
    if first and _frozen(target.tests, sig, world):
        return None, "exhausted"
    frontier = [(first, 0, 0, at, start, [])]
    seen = {at}
    added = 0
    while frontier:
        miss, depth, _, at, state, calls = heapq.heappop(frontier)
        if miss == 0:
            last = _final(target, sig, roots, state, schema, dom, rng)
            if last is not None:
                return calls + [last], "found"
            continue
        if depth >= max_depth - 1:
            continue
        for call, new, to in shared.after(at, state):
            if to in seen:
                continue
            seen.add(to)
            added += 1
            Effort.states += 1
            if added > max_states:
                return None, "cap"
            m = shared.missing(target.tests, sig, new)
            heapq.heappush(frontier, (m, depth + 1, added, to, new, calls + [call]))
    return None, "exhausted"
