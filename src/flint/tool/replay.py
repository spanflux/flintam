"""Rerun a recorded try against a system and compare what it does.

Two things are compared after each call: the answer (its code, and whether a
record was created) and, when the evidence kept them, the records: what was
read back when the try was recorded is read back again. Records are compared
up to the first step that differs, since what follows may only be its result.

A service may give a new record another id than last time. Each step is sent
with the id its record has now, and what is read back is compared under the
recorded id.

What the evidence did not read back can't be compared: a call that now also
changes some other record matches.

Learning thinks between its calls and replaying doesn't, so a service that
refuses the same thing twice within a second can answer differently though
nothing changed. `Replays` makes a try that differs again, slowly.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass, replace

from flint.adapters.base import Adapter
from flint.records.schema import Call, Outcome, Ref, Schema, Value

PAUSE = 2.0  # seconds before each call of a try made again


@dataclass(frozen=True)
class RecordChange:
    """One field of a record that isn't as recorded, or with `field` None a
    record that is gone, or there, when it was not."""

    type: str
    id: int  # as recorded
    field: str | None
    was: Value
    now: Value


@dataclass(frozen=True)
class Step:
    call: Call  # as recorded
    want: Outcome | None  # None when no outcome was recorded
    got: Outcome
    records: tuple[RecordChange, ...] = ()  # empty when the outcome itself differs

    def __iter__(self) -> Iterator:
        return iter((self.call, self.want, self.got))

    def __getitem__(self, i: int):
        return (self.call, self.want, self.got)[i]

    @property
    def same(self) -> bool:
        return same_outcome(self.want, self.got) and not self.records


def same_outcome(expected: Outcome | None, got: Outcome) -> bool:
    """The code, and for a created record its type (ids may differ). A call
    with no recorded outcome never matches."""
    if expected is None or expected.code != got.code:
        return False
    if (expected.created is None) != (got.created is None):
        return False
    return expected.created is None or expected.created[0] == got.created[0]


class _Ids:
    """Recorded ids and the ids the same records have now."""

    def __init__(self, schema: Schema, start: dict):
        self.schema = schema
        self.now: dict[Ref, int] = {(typ, rid): rid for typ, recs in start.items() for rid in recs}
        self.recorded: dict[Ref, int] = {ref: ref[1] for ref in self.now}

    def pair(self, typ: str, recorded: int, now: int) -> None:
        self.now[(typ, recorded)] = now
        self.recorded[(typ, now)] = recorded

    def current(self, typ: str, rid: int) -> int:
        return self.now.get((typ, rid), rid)

    def was(self, typ: str, now: int, recorded: Value) -> int:
        """The recorded id of the record a field points to now. When neither
        that record nor the one the field pointed to has been met, both were
        made out of sight, and they are the same one."""
        if recorded is not None and (typ, recorded) not in self.now and (typ, now) not in self.recorded:
            self.pair(typ, recorded, now)
        return self.recorded.get((typ, now), now)

    def call(self, c: Call) -> Call:
        """The call with the ids its records have now."""
        kinds = {p.name: p for p in self.schema.call(c.name).params}
        return replace(c, args=tuple(
            (k, self.current(kinds[k].type, v) if kinds[k].kind == "record" and v is not None else v)
            for k, v in c.args))

    def meet(self, adapter: Adapter, refs: list[Ref]) -> None:
        """Pair records first seen now, which no answer named, with the
        records the service has that are not paired yet, in order of id."""
        fresh: dict[str, list[int]] = {}
        for typ, rid in refs:
            if (typ, rid) not in self.now:
                fresh.setdefault(typ, []).append(rid)
        for typ, rids in fresh.items():
            there = [rid for rid in sorted(adapter.list(typ)) if (typ, rid) not in self.recorded]
            for recorded, now in zip(sorted(rids), there):
                self.pair(typ, recorded, now)


def _compare(adapter: Adapter, read, ids: _Ids) -> tuple[RecordChange, ...]:
    """Read back what was read when the step was recorded, and compare."""
    want = {(typ, rid): read.after.get(typ, {}).get(rid) for typ, rid in read.touched}
    want.update({(typ, rid): rec for typ, recs in read.aside.items() for rid, rec in recs.items()})
    ids.meet(adapter, [ref for ref, rec in want.items() if rec is not None])
    out = []
    for (typ, rid), rec in sorted(want.items(), key=lambda kv: kv[0]):
        got = adapter.read((typ, ids.current(typ, rid)))
        if rec is None or got is None:
            if rec is not got:
                out.append(RecordChange(typ, rid, None, "gone" if rec is None else "there",
                                        "gone" if got is None else "there"))
            continue
        for f in ids.schema.record(typ).fields:
            now = got.get(f.name)
            if f.kind == "ref" and now is not None:
                now = ids.was(f.target, now, rec.get(f.name))
            if f.name in rec and rec[f.name] != now:
                out.append(RecordChange(typ, rid, f.name, rec[f.name], now))
    return tuple(out)


def replay(adapter: Adapter, t, pause: float = 0) -> list[Step]:
    """Reset, make the try's calls again, with `pause` seconds before each. A
    step unpacks as (call, expected, got); a call with no recorded outcome has
    `expected` None."""
    adapter.reset()
    reads = getattr(t, "reads", None)
    ids = _Ids(adapter.schema, getattr(t, "start", None) or {})
    comparing = reads is not None and len(reads) == len(t.calls)
    steps = []
    for i, c in enumerate(t.calls):
        want = t.outcomes[i] if i < len(t.outcomes) else None
        if pause:
            time.sleep(pause)
        got = adapter.call(ids.call(c))
        if want and want.created and got.created and want.created[0] == got.created[0]:
            ids.pair(got.created[0], want.created[1], got.created[1])
        comparing = comparing and same_outcome(want, got) and not reads[i].cut
        records = _compare(adapter, reads[i], ids) if comparing else ()
        comparing = comparing and not records
        steps.append(Step(c, want, got, records))
    return steps


def matches(t, steps) -> bool:
    """Every call went as recorded, and no outcome is left over."""
    return len(t.outcomes) == len(t.calls) and all(s.same for s in steps)


def _difference(steps: list[Step]) -> tuple | None:
    """What the first step that differs shows: the same for every try that shows it."""
    s = next((s for s in steps if not s.same), None)
    if s is None:
        return None
    return (s.call.name, s.want and s.want.code, s.got.code, s.got.created and s.got.created[0],
            tuple((ch.type, ch.field) for ch in s.records))


class Replays:
    """Replays tries. One that differs is made again with a pause before each
    call, and counts as it went then, unless a try made slowly has shown the
    same difference already."""

    def __init__(self, adapter: Adapter):
        self.adapter = adapter
        self.slow: list[int] = []  # the tries that matched only with the pauses
        self._stays: set[tuple | None] = set()  # differences the pauses did not change

    def __call__(self, t) -> list[Step]:
        steps = replay(self.adapter, t)
        if matches(t, steps) or _difference(steps) in self._stays:
            return steps
        steps = replay(self.adapter, t, PAUSE)
        if matches(t, steps):
            self.slow.append(t.n)
        else:
            self._stays.add(_difference(steps))
        return steps


def replay_all(adapter: Adapter, tries) -> dict[int, bool]:
    """Try number -> whether every step went as recorded."""
    again = Replays(adapter)
    return {t.n: matches(t, again(t)) for t in tries}
