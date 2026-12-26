"""What Flint saw when it made one call, and the paths it can name in that call.

A transition keeps Flint's believed state before the call, the result code,
and the records the call touched as they were read back afterwards. The
learner reads the transition through paths: an argument (`qty`), an
argument's field (`o.status`), or one step through a reference
(`o.product.stock`), the same paths the rule language allows.
"""

from __future__ import annotations

import itertools
from collections import Counter
from collections.abc import Set
from dataclasses import dataclass, field

from flint.records.engine import value_of
from flint.records.schema import Call, CallSig, Path, Ref, Schema, State, Value


@dataclass(frozen=True)
class Transition:
    call: Call
    before: State  # Flint's believed state
    code: int
    after: State  # observed values of the touched records only
    touched: frozenset[Ref]
    try_n: int
    at_call: int  # the adapter's calls_made when the call was sent
    # records the call does not name, read because it is known to change such ones (None when
    # gone). They keep the belief right; no rule can say them, so none is learned from them.
    aside: dict = field(default_factory=dict)


def as_before(was: Transition, now: Transition, moving: Set[tuple[str, str]] = frozenset()) -> bool:
    """Whether a call did the same as another time, as far as both times show, but for the fields
    in `moving`, each the name of a type and of its field."""
    def seen(t: Transition, typ: str, rid: int) -> dict | None:
        rec = (t.after if (typ, rid) in t.touched else t.aside).get(typ, {}).get(rid)
        return rec and {f: v for f, v in rec.items() if (typ, f) not in moving}
    return (was.code == now.code and not _made(was) - _made(now)
            and all(seen(was, *ref) == seen(now, *ref) for ref in _read(was) & _read(now)))


def _read(t: Transition) -> set[Ref]:
    """The records that were read back after the call."""
    return t.touched | {(typ, rid) for typ, recs in t.aside.items() for rid in recs}


def _made(t: Transition) -> Counter[str]:
    """How many records of each type the call made, as far as it was looked at."""
    return Counter(typ for typ, rid in t.touched if rid not in t.before.get(typ, {}) and rid in t.after.get(typ, {}))


def left_by(t: Transition) -> State:
    """The believed state after the call: the records read back, and those
    read aside, replace their old values, and records found gone are dropped."""
    new = {typ: dict(recs) for typ, recs in t.before.items()}
    read = [(typ, rid, t.after.get(typ, {}).get(rid)) for typ, rid in t.touched]
    read += [(typ, rid, rec) for typ, recs in t.aside.items() for rid, rec in recs.items()]
    for typ, rid, rec in read:
        if rec is None:
            new.get(typ, {}).pop(rid, None)
        else:
            new.setdefault(typ, {})[rid] = dict(rec)
    return new


@dataclass(frozen=True)
class PathInfo:
    """A path the rules of one call can name, with what kind of value it holds."""

    path: Path
    kind: str  # int | bool | word | ref
    words: tuple[str, ...] = ()
    target: str | None = None  # the record type a ref path points at


def same(a: Value, b: Value) -> bool:
    """Equal values of the same kind (True is not 1)."""
    return type(a) is type(b) and a == b


def binding(sig: CallSig, call: Call) -> dict[str, Value]:
    bind: dict[str, Value] = dict(call.args)
    if sig.caller:
        bind[sig.caller] = call.caller
    return bind


def left_to_engine(sig: CallSig, t: Transition) -> bool:
    """True when the engine itself decides this call (401 or 404) from the
    believed state, so no case is needed for it."""
    bind = binding(sig, t.call)
    if sig.caller and bind.get(sig.caller) not in t.before.get("user", {}):
        return True
    return any(p.kind == "record" and bind.get(p.name) not in t.before.get(p.type, {})
               for p in sig.params)


def catalog(sig: CallSig, schema: Schema) -> list[PathInfo]:
    """Every path of the call: arguments first, then their fields, then one
    step through a reference."""
    roots = []
    for p in sig.params:
        if p.kind == "record":
            roots.append(PathInfo((p.name,), "ref", target=p.type))
        else:
            roots.append(PathInfo((p.name,), p.kind, words=p.words))
    if sig.caller:
        roots.append(PathInfo((sig.caller,), "ref", target="user"))
    two, three = [], []
    for root in roots:
        if root.kind != "ref":
            continue
        for f in schema.record(root.target).fields:
            two.append(PathInfo(root.path + (f.name,), f.kind, f.words, f.target))
            if f.kind == "ref":
                for g in schema.record(f.target).fields:
                    three.append(PathInfo(root.path + (f.name, g.name), g.kind, g.words, g.target))
    return roots + two + three


def linked(cat: list[PathInfo]) -> list[tuple[Path, Path]]:
    """Fields of two different arguments that point at one type of record: a
    credit's customer and an invoice's customer."""
    refs = [pi for pi in cat if pi.kind == "ref" and len(pi.path) == 2]
    return [(a.path, b.path) for a, b in itertools.combinations(refs, 2)
            if a.target == b.target and a.path[0] != b.path[0]]


def values(t: Transition, sig: CallSig, schema: Schema, cat: list[PathInfo]) -> dict[Path, Value]:
    """The value of every catalog path in the state before the call."""
    bind = binding(sig, t.call)
    return {pi.path: value_of(pi.path, bind, t.before, sig, schema) for pi in cat}
