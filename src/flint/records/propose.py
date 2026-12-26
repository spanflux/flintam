"""Candidate effects and tests for the learner.

Effects explain what one call changed: each changed field as a constant, a
copy of an argument or field, a step by a constant or by an argument or
field, by one amount less another, or by the same amount twice; a created record as `new TYPE(...)`
with each field explained the same way; a deleted record as `delete ARG`. Tests are the conditions a case could
use: a field at the values seen, a set of them, `is none`, comparisons with
another argument or field of the same kind, and thresholds between the
numbers seen.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from flint.records.engine import holds
from flint.records.observe import (
    PathInfo,
    Transition,
    binding,
    catalog,
    linked,
    same,
    values,
)
from flint.records.rules import Effect, Test
from flint.records.schema import CallSig, Path, Schema, Value

MAX_TESTS = 300  # candidate tests per group, in order
MAX_THRESHOLDS = 6  # per number path and operator
DIFFERENCE, LESS = "difference", "less"  # inside the learner only: `+= a, -= b` as one explanation
TWICE = {"add twice": "add", "sub twice": "sub"}  # likewise: the same amount added, or taken away, two times
MAX_NEW = 64  # whole `new` effects listed by effect_candidates


@dataclass(frozen=True)
class Change:
    """One observed change, with every effect that explains it.

    `field` and `delete` changes list whole effects; a `new` change lists, per
    field of the created record, every value or path that explains it (None
    when nothing does)."""

    kind: str  # field | new | delete
    options: frozenset = frozenset()
    type: str | None = None
    fields: tuple[tuple[str, frozenset | None], ...] = ()


def _sources(cat: list[PathInfo], vals: dict, kind: str, target: str | None, v: Value,
             exclude: Path = ()) -> list[Path]:
    """Paths of the given kind whose value before the call was `v`."""
    if v is None:
        return []
    return [pi.path for pi in cat
            if pi.kind == kind and (kind != "ref" or pi.target == target)
            and pi.path != exclude and same(vals[pi.path], v)]


def _field_change(cat, vals, target: Path, kind: str, ref_type, old: Value, new: Value):
    opts: set[Effect] = set()
    if kind != "ref" or new is None:
        opts.add(Effect("set", target, new))
    for src in _sources(cat, vals, kind, ref_type, new, target):
        opts.add(Effect("set", target, src))
    if kind == "int" and type(new) is int and (old is None or type(old) is int):
        delta = new - (old or 0)
        if delta:
            op = "add" if delta > 0 else "sub"
            opts.add(Effect(op, target, abs(delta)))
            for src in _sources(cat, vals, "int", None, abs(delta), target):
                opts.add(Effect(op, target, src))
            # an amount below zero moves the other way by the same rule
            for src in _sources(cat, vals, "int", None, -abs(delta), target):
                opts.add(Effect("sub" if delta > 0 else "add", target, src))
            # a new amount less the old one: one of the two is an argument of the call
            ints = [pi.path for pi in cat if pi.kind == "int" and pi.path != target
                    and type(vals[pi.path]) is int]
            opts.update(Effect(DIFFERENCE, target, a, fields=((LESS, b),))
                        for a, b in itertools.permutations(ints, 2)
                        if 1 in (len(a), len(b)) and vals[a] - vals[b] == delta)
            # what was taken away is given instead, or the other way round: an expense made an income
            opts.update(Effect(f"{way} twice", target, a) for way, by in (("add", delta), ("sub", -delta))
                        for a in ints if 2 * vals[a] == by)
    return opts


def changes(t: Transition, sig: CallSig, schema: Schema, cat: list[PathInfo],
            vals: dict[Path, Value]) -> list[Change]:
    """Every change the touched records show, each with all its explanations.
    A changed field that no path can name is left out: no rule can say it."""
    holders = [pi for pi in cat if pi.kind == "ref" and len(pi.path) <= 2]
    out: list[Change] = []
    for typ, rid in sorted(t.touched):
        before = t.before.get(typ, {}).get(rid)
        after = t.after.get(typ, {}).get(rid)
        if before is None and after is None:
            continue
        rec_type = schema.record(typ)
        if before is None:
            fields = []
            for f in rec_type.fields:
                v = after.get(f.name)
                if f.kind == "ref":
                    opts = {None} if v is None else set(_sources(cat, vals, "ref", f.target, v))
                else:
                    opts = {v} | set(_sources(cat, vals, f.kind, None, v))
                fields.append((f.name, frozenset(opts) if opts else None))
            out.append(Change("new", type=typ, fields=tuple(fields)))
            continue
        if after is None:
            opts = frozenset(Effect("delete", pi.path) for pi in holders
                             if len(pi.path) == 1 and pi.target == typ and same(vals[pi.path], rid))
            if opts:
                out.append(Change("delete", opts))
            continue
        targets = [pi.path for pi in holders if pi.target == typ and same(vals[pi.path], rid)]
        for f in rec_type.fields:
            if f.name not in after or same(after[f.name], before.get(f.name)):
                continue
            opts = set()
            for holder in targets:
                opts |= _field_change(cat, vals, holder + (f.name,), f.kind, f.target,
                                      before.get(f.name), after[f.name])
            if opts:
                out.append(Change("field", frozenset(opts)))
    return out


def value_key(v) -> tuple:
    """Preference among explanations: an argument, then a constant, then a field."""
    if isinstance(v, tuple):
        return (0 if len(v) == 1 else 2, len(v), ".".join(v))
    return (1, 0, repr(v))


def effect_key(e: Effect) -> tuple:
    """Preference among effects for one change: the shortest target, a step before a plain set
    before a difference before an amount twice, then `value_key`. A number that ends at an
    argument's was set to it: that comes before a step by a constant."""
    order = {"add": 1, "sub": 1, DIFFERENCE: 3, **dict.fromkeys(TWICE, 4)}.get(e.kind, 2)
    if isinstance(e.value, tuple) and (order == 1 or order == 2 and len(e.value) == 1):
        order = 0
    return (len(e.target), order, e.kind == "set", value_key(e.value), repr(e))


def spelled(e: Effect) -> tuple[Effect, ...]:
    """The effect as the rule language says it: a difference is two steps, and so is
    an amount twice."""
    if e.kind in TWICE:
        return (Effect(TWICE[e.kind], e.target, e.value),) * 2
    if e.kind != DIFFERENCE:
        return (e,)
    return Effect("add", e.target, e.value), Effect("sub", e.target, dict(e.fields)[LESS])


def effect_candidates(t: Transition, sig: CallSig, schema: Schema) -> list[frozenset[Effect]]:
    """Per changed field or created or deleted record, every effect that explains it."""
    cat = catalog(sig, schema)
    vals = values(t, sig, schema, cat)
    out = []
    for ch in changes(t, sig, schema, cat, vals):
        if ch.kind != "new":
            out.append(ch.options)
            continue
        named = [(n, sorted(o, key=value_key)) for n, o in ch.fields if o is not None]
        combos = itertools.islice(itertools.product(*(o for _, o in named)), MAX_NEW)
        out.append(frozenset(
            Effect("new", type=ch.type, fields=tuple(zip((n for n, _ in named), combo)))
            for combo in combos))
    return out


def set_size(t: Test) -> int:
    return len(t.right) if t.op == "in" else 1


def raw_tests(group: list[dict], others: list[dict], cat: list[PathInfo], mode: str) -> list[Test]:
    """Tests from the values seen. In `hold` mode, the tests that can hold on
    every transition of the group; in `split` mode, tests at each value seen,
    to cut a group in two. The learner keeps only tests that really hold."""
    out: list[Test] = []
    seen_tests: set[Test] = set()

    def add(t: Test) -> None:
        if t not in seen_tests:
            seen_tests.add(t)
            out.append(t)

    split = mode == "split"
    roots = [pi for pi in cat if pi.kind == "ref" and len(pi.path) == 1]
    for pi in cat:  # constants, sets and none
        p = pi.path
        gs = [g[p] for g in group]
        has_none = any(x is None for x in gs)
        if pi.kind in ("word", "bool"):
            domain = pi.words if pi.kind == "word" else (True, False)
            seen = [w for w in domain if any(same(x, w) for x in gs)]
            if split:
                for w in seen:
                    add(Test(p, "=", w))
            elif len(seen) == 1 and not has_none:
                add(Test(p, "=", seen[0]))
            if pi.kind == "word":
                for w in domain:
                    if split or w not in seen:
                        add(Test(p, "!=", w))
                if not split and not has_none and 2 <= len(seen) < len(domain):
                    add(Test(p, "in", frozenset(seen)))
        elif pi.kind == "ref" and len(p) > 1:
            some = any(x is not None for x in gs)
            if has_none and (split or not some):
                add(Test(p, "none"))
            if some and (split or not has_none):
                add(Test(p, "notnone"))
    for pi in cat:  # a reference against a record argument or the caller
        if pi.kind != "ref":
            continue
        for q in roots:
            if q.target != pi.target or q.path == pi.path:
                continue
            if len(pi.path) == 1 and cat.index(q) < cat.index(pi):
                continue
            add(Test(pi.path, "=", q.path))
            add(Test(pi.path, "!=", q.path))
    for a, b in linked(cat):  # two arguments' references against each other
        add(Test(a, "=", b))
        add(Test(a, "!=", b))
    for pi, qi in itertools.permutations(cat, 2):  # numbers and words against each other
        if pi.kind == "int" and qi.kind == "int":
            add(Test(pi.path, "<", qi.path))
            add(Test(pi.path, ">=", qi.path))
        elif (pi.kind == "word" and qi.kind == "word" and pi.words == qi.words
              and cat.index(pi) < cat.index(qi)):
            add(Test(pi.path, "=", qi.path))
            add(Test(pi.path, "!=", qi.path))
    ints = [pi for pi in cat if pi.kind == "int"]
    for pi in ints:  # thresholds between the numbers seen
        p = pi.path
        gs = sorted({g[p] for g in group if type(g[p]) is int})
        every = sorted({o[p] for o in group + others if type(o[p]) is int})
        if not gs:
            continue
        cuts = sorted(set(every) | {x + 1 for x in every})
        below = [c for c in cuts if split or c > gs[-1]][:MAX_THRESHOLDS]
        above = [c for c in reversed(cuts) if split or c <= gs[0]][:MAX_THRESHOLDS]
        for c in below:
            add(Test(p, "<", c))
        for c in above:
            add(Test(p, ">=", c))
    for pi in ints:  # a number at one value
        gs = sorted({g[pi.path] for g in group if type(g[pi.path]) is int})
        if split:
            for v in gs:
                add(Test(pi.path, "=", v))
        elif len(gs) == 1 and all(type(g[pi.path]) is int for g in group):
            add(Test(pi.path, "=", gs[0]))
    return out[:MAX_TESTS]


def test_candidates(group: list[Transition], sig: CallSig, schema: Schema,
                    others: list[Transition] = ()) -> list[Test]:
    """Tests that hold on every transition of the group, in order of preference.
    `others` (the transitions to tell apart) adds thresholds next to their values."""
    cat = catalog(sig, schema)
    gv = [values(t, sig, schema, cat) for t in group]
    ov = [values(t, sig, schema, cat) for t in others]
    return [test for test in raw_tests(gv, ov, cat, "hold")
            if all(holds(test, binding(sig, t.call), t.before, sig, schema) for t in group)]


test_candidates.__test__ = False  # not a pytest test
