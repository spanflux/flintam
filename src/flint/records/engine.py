"""Runs a world of records: one call in, one outcome and a new state out."""

from __future__ import annotations

from flint.effort import Effort
from flint.records.rules import Effect, Expect, Test, World
from flint.records.schema import (
    Call,
    CallSig,
    Outcome,
    Param,
    Path,
    Schema,
    State,
    Value,
)


def _root_type(root: str, sig: CallSig, state: State) -> str | None:
    for p in sig.params:
        if p.name == root:
            return p.type if p.kind == "record" else None
    if sig.caller == root:
        return "user"
    return root if root in state else None


def _locate(path, bind, state, sig, schema):
    """The (type, id, field) a path of two or more steps points at, or None."""
    typ = _root_type(path[0], sig, state)
    rid = bind.get(path[0])
    for step in path[1:-1]:
        if typ is None or rid is None:
            return None
        rec = state.get(typ, {}).get(rid)
        if rec is None:
            return None
        if schema is None:
            raise ValueError("value_of needs the schema for a path through a reference")
        typ = schema.record(typ).field(step).target
        rid = rec.get(step)
    if typ is None or rid is None:
        return None
    return typ, rid, path[-1]


def value_of(path: Path, bind: dict[str, Value], state: State, sig: CallSig,
             schema: Schema | None = None) -> Value:
    """The value at a path. A record argument is its id; a missing record gives None.

    `schema` is needed only for paths that go through a reference."""
    if len(path) == 1:
        return bind.get(path[0])
    at = _locate(path, bind, state, sig, schema)
    if at is None:
        return None
    typ, rid, name = at
    rec = state.get(typ, {}).get(rid)
    return None if rec is None else rec.get(name)


def _compare(a: Value, op: str, b: Value) -> bool:
    if op == "=":
        return a == b
    if op == "!=":
        return a != b
    if a is None or b is None:
        return False
    try:
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    except TypeError:
        return False


def holds(test: Test, bind: dict[str, Value], state: State, sig: CallSig,
          schema: Schema | None = None) -> bool:
    left = value_of(test.left, bind, state, sig, schema)
    if test.op == "none":
        return left is None
    if test.op == "notnone":
        return left is not None
    if test.op == "in":
        return left in test.right
    right = test.right
    if isinstance(right, tuple):
        right = value_of(right, bind, state, sig, schema)
    return _compare(left, test.op, right)


def _operand(v, bind, state, sig, schema):
    if isinstance(v, tuple):
        return value_of(v, bind, state, sig, schema)
    return v


def _own(old: State, new: State, typ: str) -> dict:
    """The records of a type in `new`, copied from the old state the first time one changes."""
    recs = new.get(typ)
    if recs is None or recs is old.get(typ):
        recs = new[typ] = dict(recs or {})
    return recs


def _apply(effect: Effect, bind, old: State, new: State, sig: CallSig, schema: Schema):
    """Apply one effect to the new state; paths and right sides read the old one."""
    if effect.kind == "delete":
        rid = bind.get(effect.target[0])
        typ = _root_type(effect.target[0], sig, old)
        if typ is not None:
            if rid in new.get(typ, {}):
                _own(old, new, typ).pop(rid)
        return None
    if effect.kind == "new":
        recs = _own(old, new, effect.type)
        rid = max(recs, default=0) + 1
        values = {f.name: None for f in schema.record(effect.type).fields}
        for name, v in effect.fields:
            values[name] = _operand(v, bind, old, sig, schema)
        recs[rid] = values
        return (effect.type, rid)
    at = _locate(effect.target, bind, old, sig, schema)
    if at is None:
        return None
    typ, rid, name = at
    rec = new.get(typ, {}).get(rid)
    if rec is None:
        return None
    if rec is old.get(typ, {}).get(rid):
        rec = _own(old, new, typ)[rid] = dict(rec)
    v = _operand(effect.value, bind, old, sig, schema)
    if effect.kind == "set":
        rec[name] = v
    else:
        cur = rec.get(name) or 0
        delta = v or 0
        rec[name] = cur + delta if effect.kind == "add" else cur - delta
    return None


def step(world: World, state: State, call: Call) -> tuple[Outcome, State, int]:
    """Run one call. Returns the outcome, the new state and the deciding case index.
    The new state shares every record the call left alone with the old one, so
    neither may be changed in place."""
    sig = world.schema.call(call.name)
    bind: dict[str, Value] = dict(call.args)
    if sig.caller:
        if call.caller is None or call.caller not in state.get("user", {}):
            return Outcome(401), state, -1
        bind[sig.caller] = call.caller
    for p in sig.params:
        if p.kind == "record" and bind.get(p.name) not in state.get(p.type, {}):
            return Outcome(404), state, -1
    for i, case in enumerate(world.rules(call.name).cases):
        Effort.cases += 1
        if all(holds(t, bind, state, sig, world.schema) for t in case.tests):
            new = dict(state)
            created = None
            for eff in case.effects:
                made = _apply(eff, bind, state, new, sig, world.schema)
                created = made or created
            return Outcome(case.code, created=created), new, i
    return Outcome(500), state, -1  # unreachable for a parsed world: it ends with else


def broken(world: World, state: State) -> list[tuple[Expect, int]]:
    """Every (expect, record id) pair where the expectation does not hold."""
    found = []
    for ex in world.expects:
        sig = CallSig("", (Param(ex.type, "record", ex.type),))
        for rid in sorted(state.get(ex.type, {})):
            bind = {ex.type: rid}
            if not all(holds(t, bind, state, sig, world.schema) for t in ex.tests):
                found.append((ex, rid))
    return found
