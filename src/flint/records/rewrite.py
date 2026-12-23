"""Invent tests by rewriting learned rules, and look for broken expects.

This is the invention step of the grid mind (`flint.mind.rewrite`) applied to
the rules Flint learned about a system. Each rewrite changes one thing in one
case: drops a test, adds or removes one value of a set, moves a threshold by
one, flips `=` and `!=`, changes the code, or drops an effect. Where the
rewrite and the learned case would decide differently, Flint has a question
worth asking the system: the tests of that place become a target. A rewrite
that decides the same everywhere is the same as the learned rule.

`expect_search` looks in the learned model, breadth-first, for the shortest
sequence of calls that breaks each `expect`. `system_sequences` lists short
sequences to make on the system itself when the model finds none: one call per
case the model knows, from each state the model reaches.
"""

from __future__ import annotations

from dataclasses import replace

from flint.effort import Effort
from flint.records.engine import broken, holds, step
from flint.records.experiment import (
    MAX_STATES,
    Domain,
    Target,
    _catalog,
    _moves,
    _negate,
    contradictory,
)
from flint.records.lang import format_effect, format_tests
from flint.records.observe import Transition, binding, left_to_engine
from flint.records.orders import reach
from flint.records.rules import CallRules, Case, Expect, Test, World
from flint.records.schema import Call, CallSig, Schema, State

SAME = "same as the learned rule"
STRICT = {"<": "<=", "<=": "<", ">": ">=", ">=": ">"}
FLIP = {"=": "!=", "!=": "=", "none": "notnone", "notnone": "none"}


def _members(t: Test) -> frozenset | None:
    """The words a word test allows, for `=` a word and `in` a set."""
    if t.op == "in":
        return t.right
    if t.op == "=" and isinstance(t.right, str):
        return frozenset({t.right})
    return None


def _set_test(left, words: frozenset, order: tuple[str, ...]) -> Test:
    if len(words) == 1:
        return Test(left, "=", next(iter(words)))
    return Test(left, "in", frozenset(w for w in order if w in words))


def _changed(t: Test, new: Test) -> str:
    return f"{format_tests((t,))} becomes {format_tests((new,))}"


def _case_rewrites(case: Case, by_path: dict, codes: list[int]) -> list[tuple[str, Case]]:
    """(change, changed case) for one case, in the order `rewrites` gives."""
    tests = case.tests
    out: list[tuple[str, Case]] = []

    def swap(j: int, new: Test) -> Case:
        return replace(case, tests=tests[:j] + (new,) + tests[j + 1:])

    for j, t in enumerate(tests):
        out.append((f"drop {format_tests((t,))}", replace(case, tests=tests[:j] + tests[j + 1:])))
    for j, t in enumerate(tests):
        pi = by_path.get(t.left)
        words = _members(t)
        if pi is None or pi.kind != "word" or words is None:
            continue
        changes = [words | {w} for w in pi.words if w not in words]
        if len(words) > 1:
            changes += [words - {w} for w in pi.words if w in words]
        for ws in changes:
            new = _set_test(t.left, ws, pi.words)
            out.append((_changed(t, new), swap(j, new)))
    for j, t in enumerate(tests):
        if t.op not in STRICT:
            continue
        if type(t.right) is int:
            news = [Test(t.left, t.op, c) for c in (t.right - 1, t.right + 1)]
        elif isinstance(t.right, tuple):
            news = [Test(t.left, STRICT[t.op], t.right)]
        else:
            news = []
        out += [(_changed(t, new), swap(j, new)) for new in news]
    for j, t in enumerate(tests):
        if t.op in FLIP:
            new = Test(t.left, FLIP[t.op], t.right)
            out.append((_changed(t, new), swap(j, new)))
    out += [(f"code {case.code} becomes {c}", replace(case, code=c)) for c in codes if c != case.code]
    out += [(f"drop {format_effect(e)}",
             replace(case, effects=case.effects[:k] + case.effects[k + 1:]))
            for k, e in enumerate(case.effects)]
    return out


def rewrites(rules: CallRules, schema: Schema) -> list[tuple[str, int, Case]]:
    """Every one-change rewrite of the call's cases: (description, case index,
    changed case). Per case, in this order: drop one test; add or remove one
    value of a word set (`=` a word counts as a set of one); move a numeric
    threshold by one (for a threshold on another path, `<` and `<=` trade
    places); flip `=` and `!=` (and `is none`, `is not none`); change the
    code to another code the call has shown; drop one effect."""
    sig = rules.sig
    by_path = {pi.path: pi for pi in _catalog(sig, schema)}
    codes = sorted({case.code for case in rules.cases})
    out: list[tuple[str, int, Case]] = []
    seen: set[tuple[int, Case]] = set()
    for i, case in enumerate(rules.cases):
        name = f"{sig.name} case {i + 1}" if case.tests else f"{sig.name} else"
        for change, new in _case_rewrites(case, by_path, codes):
            if new != case and (i, new) not in seen:
                seen.add((i, new))
                out.append((f"{name}: {change}", i, new))
    return out


# --------------------------------------------------------------- disagreement


def _only(a: Test, b: Test, sig: CallSig, schema: Schema) -> tuple[Test, ...] | None:
    """Tests for where `a` holds and `b` doesn't (two tests on one path that
    differ by one change); None when there is no such place."""
    if b.op == FLIP.get(a.op) and a.right == b.right:
        return (a,)
    wa, wb = _members(a), _members(b)
    if wa is not None and wb is not None:
        rest = wa - wb
        if not rest:
            return None
        words = next(pi.words for pi in _catalog(sig, schema) if pi.path == a.left)
        return (_set_test(a.left, rest, words),)
    if isinstance(a.right, tuple) and a.right == b.right:  # `<` against `<=` another path
        return (Test(a.left, "=", a.right),) if a.op in ("<=", ">=") else None
    if type(a.right) is int and type(b.right) is int:
        lo, hi = min(a.right, b.right) - 2, max(a.right, b.right) + 2
        bind = {"x": 0}
        probe = CallSig("", ())
        hits = []
        for v in range(lo, hi + 1):
            bind["x"] = v
            if holds(Test(("x",), a.op, a.right), bind, {}, probe) \
                    and not holds(Test(("x",), b.op, b.right), bind, {}, probe):
                hits.append(v)
        return (Test(a.left, "=", hits[0]),) if len(hits) == 1 else None
    return None


def _regions(old: Case, new: Case, sig: CallSig, schema: Schema) -> list[tuple[Test, ...]]:
    """Where the rewritten case and the learned one decide differently, before
    the earlier cases are taken into account: the case's own tests for a
    changed outcome; for changed tests, where only one of the two holds."""
    if old.tests == new.tests:
        return [old.tests]
    if len(new.tests) == len(old.tests) - 1:
        gone = next(t for t in old.tests if t not in new.tests)
        n = _negate(gone, {pi.path: pi for pi in _catalog(sig, schema)})
        return [new.tests + (n,)] if n is not None else []
    j = next(k for k, (a, b) in enumerate(zip(old.tests, new.tests)) if a != b)
    rest = old.tests[:j] + old.tests[j + 1:]
    out = []
    for a, b in ((old.tests[j], new.tests[j]), (new.tests[j], old.tests[j])):
        only = _only(a, b, sig, schema)
        if only is not None:
            out.append(rest[:j] + only + rest[j:])
    return out


def _clear_of(earlier: list[Case], region: tuple[Test, ...], sig: CallSig,
              schema: Schema) -> tuple[Test, ...] | None:
    """The region with one test added per earlier case so that case doesn't
    hold (the first test of it whose opposite fits); None when an earlier case
    covers the whole region."""
    by_path = {pi.path: pi for pi in _catalog(sig, schema)}
    out = region
    for case in earlier:
        if contradictory(out + case.tests, sig, schema):
            continue  # it can't hold here anyway
        options = [n for n in (_negate(t, by_path) for t in case.tests) if n is not None]
        fit = next((n for n in options if not contradictory(out + (n,), sig, schema)), None)
        if fit is None:
            if options or not case.tests:
                return None
            continue
        out = out + (fit,)
    return out


def _matters(rules: CallRules, i: int, region: tuple[Test, ...], schema: Schema) -> bool:
    """Whether a state in the region, decided by the learned case or by the
    rewrite, could get another outcome: going down the later cases, one that
    may decide there has an outcome other than case i's before one that
    surely decides there."""
    sig = rules.sig
    by_path = {pi.path: pi for pi in _catalog(sig, schema)}
    case = rules.cases[i]
    for later in rules.cases[i + 1:]:
        if contradictory(region + later.tests, sig, schema):
            continue
        if (later.code, later.effects) != (case.code, case.effects):
            return True
        opposites = [_negate(t, by_path) for t in later.tests]
        if all(n is not None and contradictory(region + (n,), sig, schema) for n in opposites):
            return False  # every state of the region is decided here, the same way
    return False


def invented(world: World, schema: Schema,
             calls: frozenset[str] | None = None) -> list[tuple[str, Target | None, bool]]:
    """Each rewrite with the targets where it and the learned case disagree,
    as (rewrite, target, whether it is the rewrite's own target), in a fixed
    order: every rewrite's own targets first (None for a rewrite that is the
    same as the learned rule), then each own target again with each word or
    bool value of a path it doesn't name. A target is listed once, under the
    first rewrite that gives it, so a rewrite whose places are all targets
    of earlier rewrites is not listed. With `calls`, only those calls."""
    plain: list[tuple[str, Target | None]] = []
    keys: set[tuple] = set()
    for rules in world.calls:
        sig = rules.sig
        if calls is not None and sig.name not in calls:
            continue
        for desc, i, new in rewrites(rules, schema):
            old = rules.cases[i]
            found = []
            for region in _regions(old, new, sig, schema):
                if contradictory(region, sig, schema):
                    continue
                if old.tests != new.tests and not _matters(rules, i, region, schema):
                    continue
                clear = _clear_of(list(rules.cases[:i]), region, sig, schema)
                if clear is not None and not contradictory(clear, sig, schema):
                    found.append(clear)
            if not found:
                plain.append((desc, None))
            for tests in found:
                if (sig.name, tests) not in keys:
                    keys.add((sig.name, tests))
                    plain.append((desc, Target(sig.name, tests, "rewrite")))
    crossed: list[tuple[str, Target]] = []
    for desc, tg in plain:
        if tg is None:
            continue
        sig = schema.call(tg.call)
        named = {t.left for t in tg.tests}
        for pi in _catalog(sig, schema):
            if pi.kind not in ("word", "bool") or pi.path in named:
                continue
            for v in (pi.words if pi.kind == "word" else (False, True)):
                tests = tg.tests + (Test(pi.path, "=", v),)
                if (tg.call, tests) in keys or contradictory(tests, sig, schema):
                    continue
                keys.add((tg.call, tests))
                crossed.append((desc, Target(tg.call, tests, "rewrite")))
    return [(d, tg, True) for d, tg in plain] + [(d, tg, False) for d, tg in crossed]


def rewrite_targets(world: World, schema: Schema) -> list[Target]:
    """The targets of every rewrite of the world's rules (reason `rewrite`):
    the tests under which a rewrite and the learned case disagree."""
    return [tg for _, tg, _ in invented(world, schema) if tg is not None]


def met(target: Target, transitions: list[Transition], schema: Schema) -> bool:
    """Whether a call Flint already made had the target's tests holding."""
    sig = schema.call(target.call)
    return any(t.call.name == target.call and not left_to_engine(sig, t)
               and all(holds(x, binding(sig, t.call), t.before, sig, schema) for x in target.tests)
               for t in transitions)


# --------------------------------------------------------------------- expects


def expect_search(world: World, start: State, schema: Schema, dom: Domain,
                  max_depth: int = 4, max_states: int = MAX_STATES) -> list[tuple[Expect, list[Call]]]:
    """The shortest sequence of calls that breaks each of the world's expects
    in the model, breadth-first from `start` (an expect broken at the start
    gets no calls). Expects with no such sequence of at most `max_depth`
    calls within `max_states` states are left out; the rest keep the world's
    order."""
    found: dict[Expect, list[Call]] = {}

    def check(state: State, calls: list[Call]) -> bool:
        for ex, _ in broken(world, state):
            found.setdefault(ex, calls)
        return len(found) == len(set(world.expects))

    done = check(start, [])
    frontier = [(start, [])]
    seen = {repr(start)}
    added = 0
    for _ in range(max_depth):
        if done or added >= max_states:
            break
        nxt = []
        for state, calls in frontier:
            for call in _moves(world, state, dom):
                _, new, _ = step(world, state, call)
                key = repr(new)
                if new is state or key in seen:
                    continue
                seen.add(key)
                added += 1
                Effort.states += 1
                seq = calls + [call]
                if check(new, seq) or added >= max_states:
                    done = True
                    break
                nxt.append((new, seq))
            if done:
                break
        frontier = nxt
    return [(ex, found[ex]) for ex in dict.fromkeys(world.expects) if ex in found]


def system_sequences(world: World, start: State, dom: Domain, max_depth: int = 3,
                     max_states: int = MAX_STATES) -> list[list[Call]]:
    """Short sequences to make on the system itself, shortest first: from each
    state the model reaches, one call for each case of each call (the first
    call the model decides by that case, on records that belong with those of
    the calls before it when there is one), the calls the model thinks change
    nothing included. A sequence another one extends is left out, since the
    longer one makes its calls too."""
    out: list[list[Call]] = []
    frontier = [(start, [])]
    seen = {repr(start)}
    for depth in range(max_depth):
        nxt = []
        for state, calls in frontier:
            cases: dict[tuple[str, int], tuple[Call, State]] = {}
            near = {ref for c in calls for ref in reach(c, start, world.schema)}
            tied: set[tuple[str, int]] = set()
            for call in _moves(world, state, dom):
                _, new, i = step(world, state, call)
                key = (call.name, i)
                if key in tied or key in cases and not near:
                    continue
                if near & set(reach(call, state, world.schema)):
                    tied.add(key)
                elif key in cases:
                    continue
                cases[key] = (call, new)
            for call, new in cases.values():
                seq = calls + [call]
                key = repr(new)
                if depth + 1 < max_depth and key not in seen and len(seen) < max_states:
                    seen.add(key)
                    Effort.states += 1
                    nxt.append((new, seq))
                else:
                    out.append(seq)
            if not cases and calls:
                out.append(calls)
        frontier = nxt
    return out
