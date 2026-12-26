"""`flint why`: why did a call answer the way it did?

Flint reproduces the failure from a reset, shortens the calls while the
failure still happens, names the case of the learned rules that decided the
last call, and then varies what that case tests, one test at a time, by real
calls: each experiment plans (in the learned rules) from the state the
shortened calls leave to the same call with one test turned the other way, the
others still holding and the tested value changed (for a test comparing two
paths, the other path when the first can't change), then makes those calls on
the system.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from flint.adapters.base import Adapter
from flint.records.engine import step, value_of
from flint.records.experiment import MAX_STATES, Target, domain, plan_to
from flint.records.observe import binding
from flint.records.rules import Test, World
from flint.records.schema import Call, Outcome, Schema, State, Value

PLAN_DEPTH = 6
MIRROR = {"=": "=", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}  # a op b == b MIRROR[op] a


@dataclass
class WhyResult:
    reproduced: bool
    calls: list[Call]  # the shortened calls; the last one is the failing call
    case: int  # the deciding case of the learned rules, -1 if none (a missing record)
    call: str
    deciding: list[tuple[Test, Value, int]] = field(default_factory=list)  # (test, value tried, code)
    experiments: int = 0
    code: int = 0  # the failing code
    said: int = 0  # the code that the learned rules give; when it is another, their tests explain nothing
    original: int = 0  # how many calls the failure came with


def read_all(adapter: Adapter, schema: Schema) -> State:
    """Every record the system has now, as the adapter reads it."""
    state: State = {r.name: {} for r in schema.records}
    for r in schema.records:
        for rid in adapter.list(r.name):
            rec = adapter.read((r.name, rid))
            if rec is not None:
                state[r.name][rid] = rec
    return state


def _run(adapter: Adapter, world: World, calls: list[Call]) -> tuple[Outcome, State, Outcome, int]:
    """Reset, make every call but the last, read the records, make the last.
    Returns the last outcome, the state it was made in, and the outcome that
    the learned rules give it with the case they decide it by."""
    adapter.reset()
    for c in calls[:-1]:
        adapter.call(c)
    before = read_all(adapter, world.schema)
    out = adapter.call(calls[-1])
    said, _, case = step(world, before, calls[-1])
    return out, before, said, case


def _flip(t: Test, schema: Schema, world: World, call: Call) -> Test | None:
    """The test turned the other way, or None when it can't be."""
    flip = {"=": "!=", "!=": "=", "<": ">=", ">=": "<", "<=": ">", ">": "<=",
            "none": "notnone", "notnone": "none"}
    if t.op in flip:
        return Test(t.left, flip[t.op], t.right)
    words = _words_of(t.left, schema, world.schema.call(call.name))
    if t.op == "in" and words:
        rest = frozenset(w for w in words if w not in t.right)
        return Test(t.left, "in", rest) if rest else None
    return None


def _words_of(path, schema: Schema, sig) -> tuple[str, ...]:
    """The words a word-valued path can take, or ()."""
    p = next((p for p in sig.params if p.name == path[0]), None)
    if len(path) == 1:
        return p.words if p is not None and p.kind == "word" else ()
    typ = p.type if p is not None and p.kind == "record" else "user" if path[0] == sig.caller else None
    for name in path[1:-1]:
        if typ is None:
            return ()
        typ = schema.record(typ).field(name).target
    if typ is None:
        return ()
    f = schema.record(typ).field(path[-1])
    return f.words if f.kind == "word" else ()


def why(adapter: Adapter, world: World, calls: list[Call], expect: int | None = None) -> WhyResult:
    """Reproduce, shorten and explain the outcome of the last call. The
    failure is the code `expect`, or with `expect` None, any code of 400 or
    more."""
    if not calls:
        raise ValueError("why needs at least one call")
    schema = world.schema
    last = calls[-1]
    out, before, said, case = _run(adapter, world, calls)
    failed = out.code == expect if expect is not None else out.code >= 400
    if not failed:
        return WhyResult(False, list(calls), case, last.name, code=out.code, original=len(calls))
    code = out.code

    # shorten: drop one call at a time while the same case still gives the same code
    seq = list(calls)
    shortened = True
    while shortened:
        shortened = False
        for i in range(len(seq) - 1):
            trial = seq[:i] + seq[i + 1:]
            o, b, _, c = _run(adapter, world, trial)
            if o.code == code and c == case:
                seq, before, shortened = trial, b, True
                break

    result = WhyResult(True, seq, case, last.name, code=code, said=said.code, original=len(calls))
    if case < 0 or said.code != code:
        return result
    tests = world.rules(last.name).cases[case].tests
    dom = domain(schema, [], world, start=before)
    rng = random.Random(0)
    sig = schema.call(last.name)
    bind = binding(sig, last)
    for i, t in enumerate(tests):
        flipped = _flip(t, schema, world, last)
        if flipped is None:
            continue
        rest = tests[:i] + (flipped,) + tests[i + 1:]
        # vary the test's own path to a new value; when that can't be done and
        # the test compares two paths, vary the other path instead
        sides = [(t, t.left)]
        if isinstance(t.right, tuple):
            sides.append((Test(t.right, MIRROR[t.op], t.left), t.right))
        for shown, path in sides:
            was = value_of(path, bind, before, sig, schema)
            changed = Test(path, "notnone") if was is None else Test(path, "!=", was)
            plan = plan_to(world, before, Target(last.name, rest + (changed,), "value"), schema,
                           dom, rng, PLAN_DEPTH, MAX_STATES)
            if plan is None:
                continue
            state = before
            for c in plan[:-1]:
                _, state, _ = step(world, state, c)
            final = plan[-1]
            value = value_of(path, binding(sig, final), state, sig, schema)
            adapter.reset()
            for c in seq[:-1] + plan[:-1]:
                adapter.call(c)
            got = adapter.call(final)
            result.deciding.append((shown, value, got.code))
            result.experiments += 1
            break
    return result
