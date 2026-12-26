"""Rerun a recorded try against a system and compare what it does.

Two things are compared after each call: the answer (its code, and the record
it names) and, when the evidence kept them, the records: what was read back
when the try was recorded is read back again. Records are compared up to the
first step that differs, since what follows may only be its result.

A service may give a new record another id than last time. A record is told by
the answer that names it, by the fields that point to it, and by what it
holds. Each step is sent with the ids its records have now, and what is read
back is compared under the recorded ones.

What the evidence did not read back can't be compared: a call that now also
changes some other record, or makes one more, matches.

Learning thinks between its calls and replaying doesn't, so a service that
refuses the same thing twice within a second can answer differently though
nothing changed. `Replays` makes a try that differs again, slowly. Another
service refuses a call only in the same second as the one before, and one run
in many goes on into the next second. So a try that differs slowly, too, is
made once more at once.

Some values are no call's doing: a time, the id of a row the schema leaves
out, a state that a job in the background changes a moment later. The slow run
shows them, and `Replays` leaves out the field. Of a state it leaves out only
the words it went through by itself: another word is still a call's doing.
What a call does to a field that is left out can't be compared, so the reports
name it.

Another installation may start with more rows than the one the evidence comes
from, or with another number in one. Such a row is not taken for a new one. A
field that is as it was at the start, both then and now, was left alone by the
calls, and matches.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace

from flint.adapters.base import Adapter, AdapterError, Unreadable
from flint.records.schema import Call, Outcome, Ref, Schema, State, Value

PAUSE = 2.0  # seconds before each call of a try made again
ANY = "any value"  # in place of one, for a field that is left out whatever it holds
Record = dict[str, Value]


@dataclass(frozen=True)
class RecordChange:
    """One field of a record that isn't as recorded, or its id when an answer
    names another record. With `field` None a record that is gone, there or
    unreadable when it was not."""

    type: str
    id: int  # as recorded
    field: str | None
    was: Value
    now: Value

    @property
    def unreadable(self) -> bool:
        return self.field is None and self.now not in ("there", "gone")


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
        """As recorded, as far as it was compared."""
        return same_outcome(self.want, self.got) and not self.records


def same_outcome(expected: Outcome | None, got: Outcome) -> bool:
    """The code, and for a created record its type (ids may differ). A call
    with no recorded outcome never matches."""
    if expected is None or expected.code != got.code:
        return False
    if (expected.created is None) != (got.created is None):
        return False
    return expected.created is None or expected.created[0] == got.created[0]


@dataclass
class Known:
    """What replaying has found out about the service as it is now."""

    recorded: State = field(default_factory=dict)  # what the evidence starts with
    filled: set[tuple[str, str]] = field(default_factory=set)  # (type, field) with something in it in some try
    start: dict[Ref, Record | Unreadable | None] | None = None  # the same records, as they start now
    strange: set[Ref] = field(default_factory=set)  # those it starts with now that the evidence doesn't have
    moving: set[tuple[str, str, Value]] = field(default_factory=set)  # (type, field, value) that are no call's doing
    jobs: set[str] = field(default_factory=set)  # types with a state that changed in a pause

    def left_out(self, typ: str, name: str, was: Value, now: Value) -> bool:
        return (typ, name, ANY) in self.moving or {(typ, name, was), (typ, name, now)} <= self.moving

    def start_changes(self) -> list[RecordChange]:
        """What the service starts with that isn't as the evidence starts."""
        out = [RecordChange(typ, now, None, "gone", "there") for typ, now in self.strange]
        for (typ, rid), now in (self.start or {}).items():
            was = self.recorded[typ][rid]
            if not isinstance(now, dict):
                out.append(RecordChange(typ, rid, None, "there", _state(now)))
                continue
            out += [RecordChange(typ, rid, name, was[name], now.get(name)) for name in was
                    if was[name] != now.get(name) and not self.left_out(typ, name, was[name], now.get(name))]
        return sorted(out, key=lambda ch: (ch.type, ch.id))


def _ask(ask: Callable, what):
    """Read or list. Refused for coming too fast, it is asked again after a
    pause; refused for another reason, the refusal is the answer."""
    for left in (3, 2, 1, 0):
        try:
            return ask(what)
        except Unreadable as e:
            if e.code != 429:
                return e
            if not left:
                raise
        time.sleep(PAUSE)


def _state(rec: Record | Unreadable | None) -> str:
    return "gone" if rec is None else f"unreadable ({rec.code})" if isinstance(rec, Unreadable) else "there"


class _Rerun:
    """One try made again: which record is which, and what is different. Ids
    are the recorded ones, but for those called `now`."""

    def __init__(self, adapter: Adapter, start: State, known: Known):
        self.adapter, self.schema = adapter, adapter.schema
        self.start, self.known = start, known
        self.now: dict[Ref, int] = {(typ, rid): rid for typ, recs in start.items() for rid in recs}
        self.then: dict[Ref, int] = {ref: ref[1] for ref in self.now}  # the other way round
        self.gone: set[Ref] = set()  # records that went away: a new one may get the id
        self.called: set[Ref] = set()  # the records the last call names
        self.seen: dict[Ref, Record | Unreadable | None] = {}  # what was read since the last call, by its id now
        self.listed: dict[str, list[int] | Unreadable] = {}  # and what was listed

    def look_at_start(self) -> None:
        self.known.recorded, self.known.start = self.start, {ref: self._read(*ref) for ref in self.now}
        self.known.strange = {(typ, now) for typ in self.start for now in self._list(typ)
                              if (typ, now) not in self.then}

    def call(self, c: Call) -> Outcome:
        """Make the call, with the ids its records have now."""
        self.seen, self.listed = {}, {}
        kinds = {p.name: p for p in self.schema.call(c.name).params}
        self.called = {(kinds[k].type, v) for k, v in c.args if kinds[k].kind == "record"}
        args = tuple((k, self.now.get((kinds[k].type, v), v) if kinds[k].kind == "record" else v) for k, v in c.args)
        return self.adapter.call(replace(c, args=args, caller=self.now.get(("user", c.caller), c.caller)))

    def named(self, want: Outcome | None, got: Outcome) -> tuple[RecordChange, ...]:
        """Follow the record that both answers name. It is a change when one
        of them names a record known already and the other doesn't."""
        if not (want and want.created and got.created):
            return ()
        (typ, rid), now = want.created, got.created[1]
        told = self._told(typ, rid, now)
        if told != rid:
            return (RecordChange(typ, rid, "id", rid, told),)
        self._pair(typ, rid, now)
        return ()

    def compare(self, read) -> tuple[RecordChange, ...]:
        """Read back what was read when the step was recorded, and compare."""
        want = {(typ, rid): read.after.get(typ, {}).get(rid) for typ, rid in read.touched}
        want.update({(typ, rid): rec for typ, recs in read.aside.items() for rid, rec in recs.items()})
        self._meet({ref: rec for ref, rec in want.items() if rec is not None})
        out: list[RecordChange] = []
        for ref, rec in sorted(want.items(), key=lambda kv: kv[0]):
            got = self._as_now(ref, rec)
            if isinstance(rec, dict) and isinstance(got, dict):
                out += self._differs(ref, rec, got)
            elif _state(rec) != _state(got):
                out.append(RecordChange(*ref, None, _state(rec), _state(got)))
        return tuple(out)

    def look(self, types: set[str] | None = None) -> None:
        """Leave out what changed since it was read, though nothing was
        called: of a state only the two words, else the whole field."""
        before = {ref: self.seen.pop(ref) for ref in list(self.seen) if types is None or ref[0] in types}
        for (typ, now), rec in before.items():
            if not isinstance(rec, dict) or not isinstance(got := self._read(typ, now), dict):
                continue
            for f in self.schema.record(typ).fields:
                was, value = rec.get(f.name), got.get(f.name)
                if was != value and f.kind == "word":
                    self.known.moving |= {(typ, f.name, was), (typ, f.name, value)}
                    self.known.jobs.add(typ)
                elif was != value:
                    self.known.moving.add((typ, f.name, ANY))

    # ------------------------------------------------- reading, once after each call

    def _read(self, typ: str, now: int) -> Record | Unreadable | None:
        if (typ, now) not in self.seen:
            self.seen[typ, now] = _ask(self.adapter.read, (typ, now))
        return self.seen[typ, now]

    def _list(self, typ: str) -> list[int]:
        if typ not in self.listed:
            self.listed[typ] = _ask(self.adapter.list, typ)
        return [] if isinstance(self.listed[typ], Unreadable) else self.listed[typ]

    def _as_now(self, ref: Ref, rec: Record | None) -> Record | Unreadable | None:
        """The record as it is now. Of one that was gone the evidence says
        only of those the call names that their id showed nothing. Another may
        just have left the list, as finished or archived ones do. So it counts
        as there again only when the list shows it."""
        typ = ref[0]
        if rec is not None and self._new(ref):  # looked for, and not found
            return self.listed[typ] if isinstance(self.listed.get(typ), Unreadable) else None
        if ref not in self.now:
            return None
        got = self._read(typ, self.now[ref])
        if rec is None and got is None:
            self.gone.add(ref)
        elif rec is None and isinstance(got, dict) and ref not in self.called and self.now[ref] not in self._list(typ):
            return self.listed[typ] if isinstance(self.listed[typ], Unreadable) else None
        return got

    # ------------------------------------------------------- which record is which

    def _new(self, ref: Ref) -> bool:
        """Not met yet, as far as the recorded id says."""
        return ref not in self.now or ref in self.gone

    def _new_now(self, typ: str, now: int) -> bool:
        return (typ, now) not in self.then or (typ, self.then[typ, now]) in self.gone

    def _pair(self, typ: str, rid: int, now: int) -> None:
        self.now.pop((typ, self.then.get((typ, now))), None)  # it went away, and its id is given again
        self.now[typ, rid], self.then[typ, now] = now, rid
        self.gone.discard((typ, rid))

    def _told(self, typ: str, was: int | None, now: int) -> Value:
        """The recorded id of a record of now. When neither that one nor `was`
        has been met, both were made out of sight, and they are the same one."""
        rid = self.then.get((typ, now))
        if was is not None and (rid == was or self._new((typ, was)) and self._new_now(typ, now)):
            return was
        return rid if rid is not None else now if now != was else "another"

    def _differs(self, ref: Ref, rec: Record, got: Record) -> list[RecordChange]:
        """The fields that aren't as recorded."""
        out: list[RecordChange] = []
        began, begins = self.start.get(ref[0], {}).get(ref[1]), self.known.start.get(ref)
        known_start = began is not None and isinstance(begins, dict)
        for f in self.schema.record(ref[0]).fields:
            was, now = rec.get(f.name), got.get(f.name)
            if f.name not in rec or self.known.left_out(ref[0], f.name, was, now):
                continue
            if known_start and (was, now) == (began.get(f.name), begins.get(f.name)):
                continue  # as it was at the start, then and now
            if f.kind == "ref" and now is not None:
                now = self._told(f.target, was, now)
            if was != now:
                out.append(RecordChange(*ref, f.name, was, now))
        return out

    def _meet(self, want: dict[Ref, Record]) -> None:
        """Find the records first read here among those there are now: the ones
        that known records point to, then one type after another, the type
        with the fewest to choose from first."""
        for ref in sorted(want):
            if not self._new(ref):
                self._follow(ref, want)
        left = {ref for ref in want if self._new(ref)}
        while left:
            typ = min(sorted({typ for typ, _ in left}), key=lambda typ: len(self._to_choose(typ)))
            mine = sorted((ref for ref in left if ref[0] == typ), reverse=True)
            for exactly in (True, False):
                for ref in mine:
                    now = self._find(ref, want[ref], exactly) if self._new(ref) else None
                    if now is not None:
                        self._pair(*ref, now)
                        self._follow(ref, want)
            left = {ref for ref in left if ref[0] != typ and self._new(ref)}

    def _follow(self, ref: Ref, want: dict[Ref, Record]) -> None:
        """Meet the records this one points to, and those they point to."""
        if ref not in want or not isinstance(got := self._read(ref[0], self.now[ref]), dict):
            return
        for f in self.schema.record(ref[0]).fields:
            was, now = want[ref].get(f.name), got.get(f.name)
            if f.kind == "ref" and was is not None and now is not None \
                    and self._new((f.target, was)) and self._new_now(f.target, now):
                self._pair(f.target, was, now)
                self._follow((f.target, was), want)

    def _to_choose(self, typ: str) -> list[int]:
        return [now for now in self._list(typ) if self._new_now(typ, now) and (typ, now) not in self.known.strange]

    def _find(self, ref: Ref, rec: Record, exactly: bool) -> int | None:
        """The record that holds the same, or else the one that holds the most
        of it. Of equals the one with the same id, or else the newest."""
        def unlike(now: int) -> int:
            got = self._read(ref[0], now)
            return len(self._differs(ref, rec, got)) if isinstance(got, dict) else 1000
        there = sorted(self._to_choose(ref[0]), key=lambda now: (now != ref[1], -now))
        if exactly:
            return next((now for now in there if not unlike(now)), None)
        return min(there, key=unlike, default=None)


def replay(adapter: Adapter, t, known: Known | None = None, slowly: bool = False) -> list[Step]:
    """Reset and make the try's calls again. A step unpacks as (call,
    expected, got); a call with no recorded outcome has `expected` None.
    `known` is passed on from try to try. `slowly` pauses before each call,
    and looks whether what was read before it has changed by itself."""
    adapter.reset()
    known = known or Known()
    reads, start = getattr(t, "reads", None), getattr(t, "start", None) or {}
    again = _Rerun(adapter, start, known)
    reading = reads is not None and len(reads) == len(t.calls)
    if reading and known.start is None:
        again.look_at_start()

    def wait() -> None:
        """Pause, and look what changes by itself. A job that moves a state may
        go through others on the way, so that is watched more closely."""
        jobs = set(known.jobs)
        for n in range(11, 1, -1) if jobs else ():  # after 1 ms, 2 ms, 4 ms, ... half a second
            time.sleep(PAUSE / 2**n)
            again.look(jobs)
        time.sleep(PAUSE / 2 if jobs else PAUSE)
        again.look()

    steps: list[Step] = []
    for i, c in enumerate(t.calls):
        want = t.outcomes[i] if i < len(t.outcomes) else None
        if slowly:
            wait()
        got = again.call(c)
        records = again.named(want, got)
        if not same_outcome(want, got) or not all(s.same for s in steps):
            records = ()
        elif reading and not records:
            records = again.compare(reads[i])
        steps.append(Step(c, want, got, records))
    if slowly:
        wait()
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
            tuple((ch.type, ch.field or ch.now) for ch in s.records))


def _filled(evidence: Iterable) -> set[tuple[str, str]]:
    """The fields that were read with something in them after some recorded call."""
    return {(typ, name) for t in evidence for read in getattr(t, "reads", None) or ()
            for recs in (read.after, read.aside) for typ, by_id in recs.items()
            for rec in by_id.values() if rec for name, value in rec.items() if value}


def _moving(known: Known, schema: Schema, once: list[Step], again: list[Step]) -> set[tuple[str, str, Value]]:
    """The fields with one value in the evidence, another in one run of the
    try and a third in the next. A state is none of them: a job may have met
    the two runs at two moments, and what was recorded is still a call's doing.
    Nor is a field that was empty in all the evidence: a call has begun to
    write it. One that points to a record is only among the records of the
    start: the id of a new one may be new each time, and yet the wrong one."""
    first, second = ({(i, ch.type, ch.id, ch.field): ch for i, s in enumerate(steps) for ch in s.records}
                     for steps in (once, again))
    fields = {(r.name, f.name): f for r in schema.records for f in r.fields}
    out: set[tuple[str, str, Value]] = set()
    for where, ch in first.items():
        f, now = fields.get((ch.type, ch.field)), second.get(where, ch).now
        if f is None or f.kind == "word" or now == ch.now or not ch.was and (ch.type, ch.field) not in known.filled:
            continue
        if f.kind != "ref" or {ch.was, ch.now, now} <= known.recorded.get(f.target, {}).keys():
            out.add((ch.type, ch.field, ANY))
    return out


class Replays:
    """Replays tries. One that differs is made again with a pause before each
    call, and once more without, unless other tries have shown the same
    difference that way already. When none goes as recorded, it counts as it
    went slowly. What turns out to be no call's doing is left out
    from then on. `evidence` is all that was recorded, however few of its tries
    are made."""

    def __init__(self, adapter: Adapter, evidence: Iterable = ()):
        self.adapter = adapter
        self.known = Known(filled=_filled(evidence))
        self.slow: list[int] = []  # the tries that matched only with the pauses
        self.made = 0  # tries made by `all`
        self.error: AdapterError | None = None  # why it could not make the others
        self._shown: Counter[tuple | None] = Counter()  # differences the pauses did not change: in how many tries

    @property
    def stopped(self) -> str | None:
        return str(self.error) if self.error else None

    def __call__(self, t) -> list[Step]:
        while True:  # each time round leaves out something more
            left_out = len(self.known.moving)
            steps = replay(self.adapter, t, self.known)
            if matches(t, steps) or self._stays(steps):
                return steps
            again = replay(self.adapter, t, self.known, slowly=True)
            self.known.moving |= _moving(self.known, self.adapter.schema, steps, again)
            if len(self.known.moving) == left_out:
                break
        if matches(t, again):
            self.slow.append(t.n)
            return again
        at_once = replay(self.adapter, t, self.known)
        if matches(t, at_once):
            return at_once
        self._shown[_difference(again)] += 1
        return again

    def _stays(self, steps: list[Step]) -> bool:
        """Whether slow runs have shown enough of what differs here. Another
        answer is certain after one. Another record can be the work of a job
        that was done before the first look, and then a next run may show it."""
        what = _difference(steps)
        return self._shown[what] >= (3 if what and what[-1] else 1)

    def all(self, tries: Iterable) -> Iterator[tuple]:
        """Each try with its steps: those that match as they come, then the
        others. A later try may show what is to be left out, so these are
        then made again. When the service stops answering, `stopped` says why
        and the ones that differed until then still come."""
        differ: list[list] = []  # try, steps, how much was left out
        try:
            for t in tries:
                steps = self(t)
                self.made += 1
                if matches(t, steps):
                    yield t, steps
                else:
                    differ.append([t, steps, len(self.known.moving)])
            while early := [d for d in differ if d[2] < len(self.known.moving)]:
                for d in early:
                    d[1:] = self(d[0]), len(self.known.moving)
        except AdapterError as e:
            self.error = e
        yield from ((t, steps) for t, steps, _ in differ)


def replay_all(adapter: Adapter, tries) -> dict[int, bool]:
    """Try number -> whether every step went as recorded."""
    tries = list(tries)
    again = Replays(adapter, tries)
    out = {t.n: matches(t, steps) for t, steps in again.all(tries)}
    if again.stopped:
        raise again.error
    return out
