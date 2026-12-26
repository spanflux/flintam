"""A goal: what should be true of records that exist, and how to get there.

A goal is one or more conditions on named records, all true at the same time,
in the words of the rule language: `order 3: status = refunded`. Flint thinks
about it without touching the system: from the start state it imagines every
call, the shortest ways first, until the conditions hold. Where it made the
same calls from the same start before, or a call did something its rules don't
say, it goes by what happened then, and everywhere else by its learned rules.
Refused calls are thoughts too. When it knows no way, it thinks once more and
looks closely: only at the goal's records and those next to them, with the
numbers that stand there and what is between two of them. The same goal, memory
and start give the same thoughts.

Then it does it. It resets the system, makes the calls and compares what comes
back with what it expected. When something went differently and that keeps it
from the goal, it learns from it and thinks again. A goal is done only when
the system itself, read again, says so.

When it knows no way, it experiments: it makes the calls on the goal's records
and those next to them that it never saw fail when things looked the same, the
most promising first, and thinks again as soon as one does something new to it.
A way that got there once is remembered, and taken again the next time.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Callable, Container, Iterable, Iterator
from dataclasses import dataclass, replace

from flint.adapters.base import Adapter, AdapterError, BudgetSpent, Overloaded
from flint.records.engine import _compare, holds, step, value_of
from flint.records.experiment import Domain, _catalog, _choices, _looks, _make, _moves, _names, _used, domain
from flint.records.lang import _OPS, _PATH, RecordsParseError, _fmt_test, _fmt_value, _own_word, _parse_test
from flint.records.learn import in_the_words_of, learn_call, predicts
from flint.records.memory import Memory, outdated, transitions
from flint.records.mind import LearnResult, Surprise, _Mind
from flint.records.observe import Transition, binding, left_by, left_to_engine
from flint.records.rules import Expect, Path, Test, World
from flint.records.schema import Call, CallSig, FieldType, Param, Ref, Schema, State, Value

STEPS = 3  # how many calls ahead it looks
THOUGHTS = 250_000  # calls it imagines at most
MORE = 12  # numbers it reads on the records when it thinks once more
TRIES = 6  # times it goes after a goal for real
EXPERIMENTS = 20  # things it never tried that it tries when it knows no way
LOOKED_FROM = 3_000  # situations it looks for such things from
LOOKS = 100_000  # calls it looks at for that
SHOWN = 8  # numbers of records an answer lists

_WISH = re.compile(r"\s*([A-Za-z_]\w*)(?:\s*#\s*|\s+)(\d+)\s*:\s*(.+?)\s*", re.S)
_RECORD = re.compile(r"\s*([A-Za-z_]\w*)(?:\s*#\s*|\s+)(\d+)\s*")


@dataclass(frozen=True)
class Wish:
    """What should be true of one record."""

    type: str
    id: int
    tests: tuple[Test, ...]  # their paths start with the type

    @property
    def links(self) -> tuple[str, ...]:
        """The fields through which its conditions look at another record."""
        return tuple(path[1] for t in self.tests for path in (t.left, t.right) if isinstance(path, tuple) and len(path) > 2)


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
        """Whether it is all true. Nothing is true of a record that isn't there, also not of one
        that a condition leads to."""
        return all(self._there(w, state)
                   and all(holds(t, {w.type: w.id}, state, _alone(w.type), self.schema) for t in w.tests)
                   for w in self.wishes)

    def _there(self, w: Wish, state: State) -> bool:
        rec = state.get(w.type, {}).get(w.id)
        return rec is not None and all(rec.get(f) in state.get(self._target(w, f), {}) for f in w.links)

    def _target(self, w: Wish, link: str) -> str:
        return self.schema.record(w.type).field(link).target

    def lost(self, start: State, state: State) -> bool:
        """Whether a record it looks at was there at the start and is gone. A new one that gets
        its number later is another."""
        now = self.look(lambda ref: state.get(ref[0], {}).get(ref[1]))
        return any(rec is None and rid in start.get(typ, {}) for (typ, rid), rec in now.items())

    def look(self, read: Callable[[Ref], dict | None]) -> dict[Ref, dict | None]:
        """The records it looks at, as `read` gives them: its own, and those that its conditions
        lead to. None for one that is gone."""
        out: dict[Ref, dict | None] = {}

        def see(typ: str, rid: int | None) -> dict | None:
            if rid is not None and (typ, rid) not in out:
                out[typ, rid] = read((typ, rid))
            return out.get((typ, rid))

        for w in self.wishes:
            rec = see(w.type, w.id)
            for f in w.links if rec else ():
                see(self._target(w, f), rec.get(f))
        return out

    def numbers(self, state: State) -> list[int]:
        """The numbers that would make a condition true, and what each is away from the number
        there is now: a goal of 50 needs a 50, or the 47 that are missing. What is 10 too much
        needs a call that takes 10 away, or one that adds -10."""
        out: list[int] = []
        for w in self.wishes:
            bind, sig = {w.type: w.id}, _alone(w.type)
            for t in w.tests:
                now = value_of(t.left, bind, state, sig, self.schema)
                right = value_of(t.right, bind, state, sig, self.schema) if isinstance(t.right, tuple) else t.right
                for v in sorted(right, key=str) if t.op == "in" else (right,):
                    if _number(v) and t.op not in ("none", "notnone", "!="):
                        v += {">": 1, "<": -1}.get(t.op, 0)
                        there = [v, v - now, abs(v - now)] if _number(now) else [v]
                        out += there if t.op in ("=", "in") else reversed(there)  # the smallest step first
        return list(dict.fromkeys(out))

    @property
    def named(self) -> frozenset[tuple[str, Value]]:
        """The words, flags and records that its conditions ask for, each with its kind or type."""
        out = set()
        for w in self.wishes:
            for t in w.tests:
                f = _field(self.schema, w.type, t.left[1:])
                if t.op in ("=", "in") and not isinstance(t.right, tuple):
                    out |= {(f.target if f.kind == "ref" else f.kind, v) for v in (t.right if t.op == "in" else (t.right,))}
        return frozenset(out)

    @property
    def fields(self) -> frozenset[tuple[str, str]]:
        """The fields its conditions look at, each with the type of its record."""
        return frozenset((_field(self.schema, w.type, path[1:k]).target, path[k]) for w in self.wishes for t in w.tests
                         for path in (t.left, t.right) if isinstance(path, tuple) for k in range(1, len(path)))


@dataclass(frozen=True)
class Thoughts:
    """What thinking about a goal came to."""

    answer: str  # already | way | none | unsure
    way: tuple[Call, ...] = ()
    steps: int = 0  # so many steps ahead it looked at everything
    imagined: int = 0  # the calls it imagined
    known: bool = False  # it took this way before, and got there
    some_numbers: bool = False  # a call takes a number, and it can't look at every number there is

    @property
    def why(self) -> str:
        """What it isn't sure because of."""
        if self.answer != "unsure":
            return ""
        return f"{self.imagined:,} thoughts weren't enough to look at every first step"


# ------------------------------------------------------------------- reading


def parse_goal(texts: Iterable[str], schema: Schema) -> Goal:
    """One text per record, `TYPE NUMBER: CONDITION and CONDITION`."""
    texts, wishes = list(texts), []
    whole = " ".join(texts)
    if len(texts) > 1 and not all(map(_WISH.fullmatch, texts)) and (m := _WISH.fullmatch(whole)):
        apart = not _WISH.fullmatch(texts[0])  # by the shell; or there are several, and one is written wrongly
        try:
            whole, apart = _meant(m, _record(m, schema)[0], schema), True
        except ValueError:
            pass  # its own fault is told once it is in quotes
        if apart:
            raise ValueError(f'put the goal in quotes: "{whole}"')
    for text in texts:
        try:
            m = _WISH.fullmatch(text)
            if not m:
                raise ValueError('a goal is written like this, in quotes: "order 3: status = paid"')
            typ, rid = _record(m, schema)
            try:
                tests = tuple(_condition(part, typ, schema) for part in re.split(r"\s+and\s+", m[3]))
            except _Unreadable:
                raise ValueError(f'write it like this: "{_meant(m, typ, schema)}"') from None
        except ValueError as e:
            raise ValueError(f'"{text}": {e}') from None
        wishes.append(Wish(typ, rid, tests))
    return Goal(tuple(wishes), schema)


class _Unreadable(ValueError):
    """A condition that isn't written as the rule language writes it."""

    def __init__(self):
        super().__init__('a condition is written like this: status = paid. Several are joined with "and"')


# a condition as people may write it, and what they mean by it
_LOOSE = re.compile(rf"({_PATH})(?![\w.])\s*(==|=>|=<|<>|{_OPS}|:|is not\b|is\b|)\s*(.+)", re.S)
_MEANT = {"==": "=", "=>": ">=", "=<": "<=", "<>": "!=", ":": "=", "is not": "!=", "is": "=", "": "="}


def _meant(m: re.Match, typ: str, schema: Schema) -> str:
    """The goal as it has to be written. Says why when that isn't clear, or makes no sense either."""
    parts = []
    for part in re.split(r"\s+and\s+|\s*&&\s*|\s*,\s*(?![^{]*\})", m[3], flags=re.I):  # but not {paid, shipped}
        try:
            _condition(part, typ, schema)
        except _Unreadable:
            part = _one_field(re.split(r"\s+or\s+|\s*\|\|\s*", part, flags=re.I), typ, schema)
            _condition(part, typ, schema)
        parts.append(part)
    return f"{m[1]} {m[2]}: {' and '.join(parts)}"


def _one_field(either: list[str], typ: str, schema: Schema) -> str:
    """The condition that one of these is true, when they are about one field."""
    values, path, op = [], None, "="
    for text in either:
        c = _LOOSE.fullmatch(text)
        if c and c[1].split(".")[0] in {f.name for f in schema.record(typ).fields}:
            if path not in (None, c[1]) or len(either) > 1 and _MEANT.get(c[2], c[2]) != "=":
                raise ValueError('"or" can only stand between values of one field, as in: status in {paid, shipped}')
            path, op, text = c[1], _MEANT.get(c[2], c[2]), c[3]
        elif path is None:
            raise _Unreadable
        values.append(_value_of(_field(schema, typ, tuple(path.split("."))), path, text))
    return f"{path} in {{{', '.join(values)}}}" if len(values) > 1 else f"{path} {op} {values[0]}"


def _value_of(f: FieldType, name: str, text: str) -> str:
    """A value without the quotes around it, and a record as its number alone."""
    text = text.strip("\"' ")
    if f.kind == "ref" and (m := re.fullmatch(r"([A-Za-z_]+)\s*#?\s*(\d+)", text)):
        if m[1] != f.target:
            raise ValueError(f"{name} {_can(f)}, not {text}")
        return m[2]
    return text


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
        if re.match(r"line 0: bad (test|value)", str(e)):
            raise _Unreadable from None
        raise ValueError(str(e).removeprefix("line 0: ").replace(f"'{typ}.", "'")) from None
    test = _own_word(schema, typ, test)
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
                raise ValueError(f"{name} {_can(f)}, not {_fmt_value(v)}")
    if test.op in ("<", "<=", ">", ">=") and f.kind != "int":
        raise ValueError(f"{name} can only be compared with =, != or in")


def _can(f: FieldType) -> str:
    """What the values of a field can be, in words."""
    return {"word": f"can be {_list(f.words, 'or')}", "bool": "can be true or false", "int": "is a number",
            "ref": f"is the number of {'an' if (f.target or '')[:1] in 'aeio' else 'a'} {f.target}"}[f.kind]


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
    effect it couldn't tell, and a try counts up to the first of these. Those in `outdated` do
    something else by now. The same calls count as the same up to a new record with a number
    nobody could foresee: the next time it gets another one."""

    def __init__(self, world: World, start: State, seen: Iterable[Transition] = (), unclear: Container[int] = (),
                 outdated: Container[int] = ()):
        self.world, self.start, self.seen, self.outdated = world, start, tuple(seen), outdated
        # a way from the start -> the situation before its last call, and what that call did
        self._did: dict[tuple[Call, ...], tuple[State, tuple[int, State]]] = {}
        times: dict[Call, list[tuple[Transition, State, dict[str, list[int]]]]] = {}
        self._below: set[tuple[str, str]] = set()  # the arguments that took a number below zero
        way: tuple[Call, ...] = ()
        clear, same, at = True, False, None
        for k, t in enumerate(self.seen):
            if t.try_n != at:
                way, clear, same, at = (), True, t.before == start, t.try_n
            way += (t.call,)
            clear, same = clear and k not in unclear, same and k not in outdated
            if not clear or k in outdated:
                continue
            after = left_by(t)
            new = _new_records(t.before, after)
            same = same and _next_numbers(t.before, new)
            if same:
                self._did[way] = t.before, (t.code, after)
            times.setdefault(t.call, []).append((t, after, new))
            if after != t.before:
                self._below |= _below_zero(t.call)
        # the calls that did more or something else than its rules say: every time, the last one first,
        # with the records it made then
        self._odd = {call: [(t, new) for t, _, new in reversed(ts)] for call, ts in times.items()
                     if any(not new and (t.code, after) != self._by_rules(call, t.before) for t, after, new in ts)}
        self._mentioned = {rules.sig.name: _used(rules) for rules in world.calls}
        self._refused: dict[tuple, list[Call]] = {}  # of these, those that did nothing, by what its rules mention of them
        for call, ts in self._odd.items():
            if any(t.before == left_by(t) for t, _ in ts):
                self._refused.setdefault(self._to_the_rules(call), []).append(call)

    def after(self, way: tuple[Call, ...], state: State) -> tuple[int, State]:
        """The code that the last call of `way` gives, and the situation it leaves; `state` is the
        one before it."""
        return self._saw(way, state) or self._by_rules(way[-1], state)

    def _by_rules(self, call: Call, state: State) -> tuple[int, State]:
        out, new, _ = step(self.world, state, call)
        return out.code, new

    def doubts(self, way: tuple[Call, ...], state: State) -> bool:
        """Whether nobody knows if the last call of `way` does here what its rules say: one that is
        the same to them did nothing, maybe for a person or a value that they don't mention. Or it
        has a number below zero where this never saw one do anything."""
        return self.dares(way[-1]) or any((saw := self._saw((*way[:-1], other), state)) and saw[1] == state
                                          for other in self._refused.get(self._to_the_rules(way[-1]), ()))

    def dares(self, call: Call) -> bool:
        return not _below_zero(call) <= self._below

    def _to_the_rules(self, call: Call) -> tuple:
        """What its rules see of a call."""
        by = (self.world.schema.call(call.name).caller, call.caller)
        return call.name, *(arg for arg in (*call.args, by) if arg[0] in self._mentioned[call.name])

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

    def opens(self, way: tuple[Call, ...], t: Transition, goal: Goal) -> bool:
        """Whether the last call of `way` did something this didn't expect, or didn't do what it
        expected. What it did to a record of the goal without naming it counts too, and what it did
        with a number below zero for the first time. Another refusal than the one it expected opens
        no way."""
        thought, after = self.after(way, t.before)[1], left_by(t)
        aside = [ref for ref in goal.look(lambda ref: after.get(ref[0], {}).get(ref[1])) if ref[1] in t.aside.get(ref[0], {})]
        return any(after.get(typ, {}).get(rid) != thought.get(typ, {}).get(rid) for typ, rid in aside) \
            or t.before != after and self.dares(t.call) \
            or not self.foresaw(way, t) and not t.before == after == thought

    def ways_to(self, goal: Goal) -> Iterator[tuple[Call, ...]]:
        """The ways it took before that got there. One of which a call does something else by now
        got nowhere: the next call began in another situation."""
        for way, (_, (_, after)) in self._did.items():
            if goal.holds(after) and all(self._did[way[:k]][1][1] == self._did[way[:k + 1]][0]
                                         and not goal.lost(self.start, self._did[way[:k + 1]][0]) for k in range(1, len(way))):
                yield way

    def _saw(self, way: tuple[Call, ...], state: State) -> tuple[int, State] | None:
        """The code and the situation after the last call of `way`, if it goes by what it saw."""
        before, did = self._did.get(way, (None, None))
        if did and before == state:
            return did
        call = way[-1]
        if call not in self._odd:
            return None
        beside = _beside(call, state, self.world.schema)
        alike = [(t, new) for t, new in self._odd[call] if all(
            t.before.get(typ, {}).get(rid) == state.get(typ, {}).get(rid)
            for typ, rid in beside | _read(t) if rid not in new.get(typ, ()))]  # what it made wasn't there yet
        if not alike:
            return None
        t, new = min(alike, key=lambda x: _apart(x[0].before, state))  # of several, the last time
        if new:
            return None  # it made a record then: what that will be, the rules say
        after = left_by(replace(t, before=state))
        return t.code, {typ: state[typ] if state.get(typ) == recs else recs for typ, recs in after.items()}


def _named(call: Call, schema: Schema) -> list[Ref]:
    """The records a call names."""
    args = dict(call.args)
    return [(p.type, args[p.name]) for p in schema.call(call.name).params if p.kind == "record"]


def _beside(call: Call, state: State, schema: Schema) -> set[Ref]:
    """The records a rule of the call could look at: those it names, its caller's, and the ones
    they point at."""
    own = _named(call, schema) + ([("user", call.caller)] if call.caller is not None else [])
    return {*own, *((f.target, rec[f.name]) for typ, rid in own if (rec := state.get(typ, {}).get(rid))
                    for f in schema.record(typ).fields if f.kind == "ref" and rec.get(f.name) is not None)}


def _read(t: Transition) -> set[Ref]:
    """The records read back after the call."""
    return t.touched | {(typ, rid) for typ, recs in t.aside.items() for rid in recs}


def _below_zero(call: Call) -> set[tuple[str, str]]:
    return {(call.name, n) for n, v in call.args if _number(v) and v < 0}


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


def believes(schema: Schema, memory: Memory, written: World | None = None) -> Beliefs:
    """What it thinks with after everything it remembers, in the words of the rules it wrote down
    where those are as good."""
    seen, old = transitions(memory), outdated(memory)
    holds = [t for k, t in enumerate(seen) if k not in old]
    learned = [learn_call(sig, holds, schema) for sig in schema.calls]
    if written:
        learned = [in_the_words_of(written.rules(ld.rules.sig.name), ld, holds, schema) for ld in learned]
    return Beliefs(World(schema, tuple(ld.rules for ld in learned)), memory.start, seen, outdated=old)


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
          note: Callable | None = None, looked_from: list | None = None,
          closely: bool = False, situations: _Situations | None = None) -> Thoughts:
    """The shortest way from the start to the goal by what it believes, at most `steps` calls
    long, found within `most` imagined calls. When it took one before that got there, it takes
    that again, unless it finds a shorter one.

    With `only`, the calls name just those records, the goal's own and any made on the way;
    who makes them it doesn't limit.
    `failed` holds the ways that went differently for real: none is taken again, nor any that
    begins like one. `note` hears of every thought: the number of the situation it starts from,
    the call, the code it expects, the number of the situation that leaves, and both situations.
    `looked_from` gets the first situations it looked on from, each with the way there.

    `closely` is how it thinks about it once more: only of calls on the goal's records and those
    next to them, with the numbers that stand there. `situations` has the numbers that situations
    got before."""
    start, world, schema = beliefs.start, beliefs.world, beliefs.world.schema
    if goal.holds(start):
        return Thoughts("already")
    dom = domain(schema, beliefs.seen, world, start=start)
    may = {sig.name for sig in schema.calls if only is None or any(p.kind == "record" for p in sig.params)}
    skip = _not_to_name(start, goal, only)
    failed = set(failed)

    def may_take(way: tuple[Call, ...]) -> bool:
        return len(way) <= steps and not any(way[:k] in failed for k in range(1, len(way) + 1)) and all(
            call.name in may and skip.isdisjoint(_named(call, schema)) for call in way)

    def ended(looked: int) -> Thoughts:
        """What it came to when it looked at everything so many steps ahead, and at more it can't."""
        if known:
            return Thoughts("way", known, looked, imagined, known=True)
        return Thoughts("none" if looked else "unsure", (), looked, imagined, some_numbers=any(
            p.kind == "int" for sig in schema.calls if sig.name in may for p in sig.params))

    def calls_from(state: State) -> Iterable[Call]:
        """The calls worth a thought in this situation."""
        allowed = _without(state, skip)
        if not closely:
            return _moves(world, allowed, _with_numbers(dom, goal, state))
        near = goal.records | _next_to(goal.records, allowed, schema)
        numbers = sorted({1, *goal.numbers(state), *_numbers_on(near, allowed, schema)})
        return _moves(world, allowed, replace(dom, ints=dict.fromkeys(dom.ints, numbers)), near)

    known = min(filter(may_take, beliefs.ways_to(goal)), key=len, default=())
    steps = len(known) - 1 if known else steps  # only a shorter one is worth looking for
    situations = situations or _Situations()
    came: dict[int, tuple[Call, ...]] = {situations.number(start): ()}  # a situation -> the first way to it
    layer, imagined = [(0, start)], 0
    for deep in range(1, steps + 1):
        after = []
        for n, state in layer:
            if looked_from is not None and len(looked_from) < LOOKED_FROM:
                looked_from.append((came[n], state))
            for call in calls_from(state):
                if call.name not in may:
                    continue
                way = came[n] + (call,)
                code, new = beliefs.after(way, state)
                if new is state:
                    continue
                if imagined == most:
                    return ended(deep - 1)
                imagined += 1
                to = situations.number(new)
                if note:
                    note(n, call, code, to, state, new)
                if to in came or way in failed or goal.lost(start, new) or beliefs.dares(call):
                    continue
                if goal.holds(new):
                    return Thoughts("way", way, deep - 1, imagined)
                came[to] = way
                if deep < steps:
                    after.append((to, new))
        layer = after
    return ended(steps)


def think_again(beliefs: Beliefs, goal: Goal, only: Iterable[Ref] | None = None,
                steps: int = STEPS, most: int = THOUGHTS, failed: Iterable[tuple[Call, ...]] = (),
                note: Callable | None = None, looked_from: list | None = None) -> Thoughts:
    """`think`, and when that knows no way, once more, closely. That leaves out most calls, so with
    a third of the thoughts it sees further, and it has numbers that nobody used before. How far it
    looked at everything, and at how many calls, is what the first time says. `looked_from` gets the
    situations of the second time, and of the first those one call away; the shortest ways come first."""
    situations, wide, near = _Situations(), [], []
    first = think(beliefs, goal, only, steps, most, failed, note, wide, situations=situations)
    if first.answer in ("already", "way"):
        return first
    again = think(beliefs, goal, only, steps, most // 3, failed, note, near, closely=True, situations=situations)
    if looked_from is not None:
        ways = {way for way, _ in near}
        near += [(way, state) for way, state in wide if len(way) < 2 and way not in ways]
        looked_from += sorted(near, key=lambda x: len(x[0]))
    if again.answer != "way":
        return first
    return replace(again, steps=first.steps, imagined=first.imagined + again.imagined)


def _not_to_name(start: State, goal: Goal, only: Iterable[Ref] | None) -> set[Ref]:
    """The records that no call may name: with `only`, all but those, new ones, the goal's own and
    those its conditions lead to."""
    kept = None if only is None else goal.records | set(only) | set(goal.look(lambda ref: start.get(ref[0], {}).get(ref[1])))
    return {(typ, rid) for typ, recs in start.items() for rid in recs if kept is not None and (typ, rid) not in kept}


def _without(state: State, skip: set[Ref]) -> State:
    if not skip:
        return state
    return {typ: {rid: rec for rid, rec in recs.items() if (typ, rid) not in skip} for typ, recs in state.items()}


def _with_numbers(dom: Domain, goal: Goal, state: State) -> Domain:
    more = goal.numbers(state)
    return replace(dom, ints={name: sorted({*known, *more}) for name, known in dom.ints.items()}) if more else dom


def _numbers_on(records: Iterable[Ref], state: State, schema: Schema) -> list[int]:
    """The numbers above zero that stand on these records, then what two of them are apart, then one
    more than that: a till of 100 that must hold 250 needs 150, or 151. At most MORE."""
    there = sorted({v for typ, rid in records for f in schema.record(typ).fields if f.kind == "int"
                    and (v := state.get(typ, {}).get(rid, {}).get(f.name)) and v > 0})
    apart = sorted({b - a for a, b in itertools.combinations(there, 2)})
    return list(dict.fromkeys([*there, *apart, *(v + 1 for v in apart)]))[:MORE]


def not_seen_to_work(schema: Schema, seen: Iterable[Transition], goal: Goal, only: Iterable[Ref] = ()) -> list[str]:
    """The calls that name a record of a type the goal (or `only`) is about, and that the app was
    never seen to accept: a way that needs one is out of sight."""
    types = {typ for typ, _ in goal.records | set(only or ())}
    worked = {t.call.name for t in seen if 200 <= t.code < 300}
    return [sig.name for sig in schema.calls if sig.name not in worked
            and any(p.kind == "record" and p.type in types for p in sig.params)]


class Untried:
    """What it could still try for a goal that it knows no way to.

    That is every call on a record of the goal, or on one next to it, that would do nothing there
    by its rules, though it never saw such a call do nothing when things looked the same; and one
    that its rules can't tell from a call that did nothing there, though they say it would. Calls
    that look the same are one question. A call that it could make right away, and never made, is
    a question of its own: the one that looked the same may have been refused for a number.

    Numbers make another question of it too, by what stands out about them (`_stands_out`): a
    payment of just what is due isn't like the others. When a call never had such numbers, that is
    worth a try whatever its rules say. And so is one that they refuse for a number between one
    that worked and those that were refused.

    `looked_from` holds the situations to look in, each with the way there, as `think_again` gives
    them. `asked` keeps the questions it gave out: none comes a second time, whatever came of it."""

    def __init__(self, beliefs: Beliefs, goal: Goal, looked_from: Iterable[tuple[tuple[Call, ...], State]],
                 only: Iterable[Ref] | None = None, asked: set | None = None):
        self._world, self._schema = beliefs.world, beliefs.world.schema
        self._goal, self._about = goal, goal.fields
        schema = self._schema
        self._asked = set() if asked is None else asked
        self._changes: dict[str, set[tuple[str, str]]] = {}  # the calls it saw do something -> the fields that changed
        self._vain: dict[str, set[frozenset]] = {sig.name: set() for sig in schema.calls}  # when they did nothing
        # of the calls that looked the same: what stood out about their numbers, and those of each that did
        # something, or nothing
        self._had: dict[tuple[str, frozenset], set[tuple]] = {}
        self._numbers: dict[tuple[str, frozenset, bool], list[dict[Path, int]]] = {}
        self._codes: dict[tuple[str, frozenset], set[int]] = {}  # what each kind of caller got
        self._made = {way[0] for way in beliefs._did if len(way) == 1}  # right from the start
        self._turns: Counter[str] = Counter()  # how often each call was the one to try
        self._open: dict[tuple, _Trial] = {}
        for t in (t for k, t in enumerate(beliefs.seen) if k not in beliefs.outdated):
            self._learn(t)
        skip = _not_to_name(beliefs.start, goal, only)
        dom = domain(schema, beliefs.seen, beliefs.world, start=beliefs.start)
        for way, state, wanted, far, call in _to_look_at(looked_from, goal, dom, skip):
            if call.caller is not None and call.caller not in state.get("user", {}):
                continue  # the way there removed this user, so the app turns the call away
            look, numbers = _looks(call, state, schema), _numbers_of(call, state, schema)
            new = [x for x in self._questions(call, not way, look, numbers, _stands_out(numbers, wanted))
                   if x[0] not in self._open and x[0] not in self._asked]
            to = way + (call,)
            nothing = not all(always for *_, always in new) and (
                beliefs.after(to, state)[1] == state or beliefs.doubts(to, state))
            for question, by_look, always in new:
                if always or nothing:
                    self._open[question] = _Trial(to, far, look, by_look)

    def _questions(self, call: Call, right_away: bool, look: frozenset, numbers: dict[Path, int],
                   special: frozenset) -> Iterator[tuple[tuple, bool, bool]]:
        """What nobody knows about a call here: each with whether it is about how things look, and
        whether it is worth a try whatever its rules say."""
        name = call.name
        if look not in self._vain[name]:
            yield (name, look, frozenset()), True, False
        elif right_away and call not in self._made:
            yield (name, call), False, False
        if new := special - self._had.get((name, look), set()):
            yield (name, look, new), False, True
        if between := self._in_between(name, look, numbers):
            yield (name, look, between), True, False

    def _in_between(self, name: str, look: frozenset, numbers: dict[Path, int]) -> frozenset[Test]:
        """The comparisons for which its rules refuse a call that looks like one that worked, when
        no number was refused that lies as near to the one that worked."""
        worked, refused = (self._numbers.get((name, look, did), ()) for did in (True, False))
        if not worked or not refused:
            return frozenset()
        tests = [t for case in self._world.rules(name).cases for t in case.tests if _apart_by(t, numbers) is not None]
        for then in worked:
            other = {t: sorted((_apart_by(t, numbers), _apart_by(t, then))) for t in tests if _apart_by(t, then) is not None
                     and _compare(_apart_by(t, numbers), t.op, 0) != _compare(_apart_by(t, then), t.op, 0)}
            if other and not any((x := _apart_by(t, no)) is not None and low <= x <= high
                                 for t, (low, high) in other.items() for no in refused):
                return frozenset(other)
        return frozenset()

    def __len__(self) -> int:
        return len(self._open)

    def tried(self, way: tuple[Call, ...], t: Transition) -> None:
        """The last call of `way` was made, and this is what happened."""
        self._learn(t)
        if len(way) == 1:
            self._open.pop((t.call.name, t.call), None)
        for question in [q for q in self._open if q[0] == t.call.name and len(q) == 3]:
            name, look, new = question
            if new <= self._had.get((name, look), set()) if new else look in self._vain[name]:
                del self._open[question]

    def _learn(self, t: Transition) -> None:
        name = t.call.name
        if left_to_engine(self._schema.call(name), t):
            return
        look, numbers = _looks(t.call, t.before, self._schema), _numbers_of(t.call, t.before, self._schema)
        after = left_by(t)
        self._had.setdefault((name, look), set()).update(_stands_out(numbers, self._goal.numbers(t.before)))
        self._numbers.setdefault((name, look, t.before != after), []).append(numbers)
        if t.before == after:
            self._vain[name].add(look)
        else:
            self._changes.setdefault(name, set()).update(_changed(t.before, after))
        self._codes.setdefault((name, self._who(name, look)), set()).add(t.code)

    def _who(self, name: str, look: frozenset) -> frozenset:
        """What a call's looks say of its caller."""
        caller = self._schema.call(name).caller
        return frozenset(x for x in look if any(path[0] == caller for path in x[:-1]))

    def next(self) -> tuple[Call, ...] | None:
        """The way to the call most worth trying now, with that call at its end; None when there is none.

        Callers like those it always turned away come last. The calls take turns, and one that it
        saw do something, but never to what the goal is about, waits for one. Then the goal's own
        records come before those next to them, and calls never seen to do anything before others.
        A call is tried once for how things look and once for its numbers, and so on. Each question
        gets its shortest way: the other steps of a longer one may be needless, and change what
        nobody asked for."""
        given = Counter(name for name, *_ in self._asked)

        def rank(question: tuple) -> tuple:
            x, name = self._open[question], question[0]
            turned_away = self._codes.get((name, self._who(name, x.look)), {0}) <= {401, 403}
            beside = name in self._changes and self._changes[name].isdisjoint(self._about)
            by_look = given[name] % 2 == 0
            return (turned_away, self._turns[name] + beside, x.far, name in self._changes, x.by_look != by_look, len(x.way))

        if not self._open:
            return None
        question = min(self._open, key=rank)
        way = self._open.pop(question).way
        self._asked.add(question)
        self._turns[way[-1].name] += 1
        return way


@dataclass(frozen=True)
class _Trial:
    """A call that would answer a question."""

    way: tuple[Call, ...]  # the call, after the way there
    far: int  # 0 on the goal's own records, 1 on those next to them
    look: frozenset
    by_look: bool  # whether the question is about how things look, and not about its numbers


def _numbers_of(call: Call, state: State, schema: Schema) -> dict[Path, int]:
    """The numbers a call has to do with: its own, and those on the records it names and the ones
    they point at."""
    sig = schema.call(call.name)
    bind = binding(sig, call)
    return {x.path: v for x in _catalog(sig, schema) if x.kind == "int"
            and _number(v := value_of(x.path, bind, state, sig, schema))}


def _stands_out(numbers: dict[Path, int], wanted: Container[int]) -> frozenset[tuple]:
    """What is special about the numbers of a call: which two are exactly the same, and which of its
    own is one that the goal needs, or more than one on the records. Zero says nothing."""
    out = {(a, "=", b) for (a, v), (b, w) in itertools.combinations(numbers.items(), 2) if v == w != 0}
    for a, v in numbers.items():
        if len(a) == 1 and v:
            out |= {(a, ">", b) for b, w in numbers.items() if len(b) > 1 and v > w > 0}
            if v in wanted:
                out.add((a, "wanted", v))
    return frozenset(out)


def _apart_by(t: Test, numbers: dict[Path, int]) -> int | None:
    """How far apart the two numbers of a comparison are; None when it compares no numbers."""
    left, right = numbers.get(t.left), numbers.get(t.right) if isinstance(t.right, tuple) else t.right
    return left - right if _number(left) and _number(right) else None


def _changed(before: State, after: State) -> set[tuple[str, str]]:
    """The fields that are different after a call, each with the type of its record."""
    return {(typ, f) for typ, recs in after.items() for rid, rec in recs.items()
            for f, v in rec.items() if (was := before.get(typ, {}).get(rid, {})) is not rec and was.get(f) != v}


def _next_to(records: Container[Ref], state: State, schema: Schema) -> set[Ref]:
    """The records that these point at, and those that point at them."""
    out: set[Ref] = set()
    for typ, recs in state.items():
        refs = [f for f in schema.record(typ).fields if f.kind == "ref"]
        for rid, rec in recs.items():
            for f in refs:
                to = f.target, rec.get(f.name)
                if (typ, rid) in records and to[1] is not None:
                    out.add(to)
                if to in records:
                    out.add((typ, rid))
    return {r for r in out if r not in records}


def _to_look_at(looked_from: Iterable[tuple[tuple[Call, ...], State]], goal: Goal, dom: Domain,
                skip: set[Ref]) -> Iterator[tuple[tuple[Call, ...], State, list[int], int, Call]]:
    """The calls that could be made in these situations on the goal's records, and on those next to
    them: the way there, the situation, the numbers the goal needs in it, whether the call is about
    a record next to it, and the call. Each kind of call gets the same share of the LOOKS."""
    schema, named = goal.schema, goal.named
    left = dict.fromkeys((sig.name for sig in schema.calls), LOOKS // len(schema.calls))
    for way, state in looked_from:
        wanted, there = goal.numbers(state), _without(state, skip)
        for far, refs in enumerate((goal.records, _next_to(goal.records, state, schema))):
            for sig in schema.calls:
                for call in itertools.islice(_calls_on(sig, refs, schema, there, dom, wanted, named), left[sig.name]):
                    left[sig.name] -= 1
                    yield way, state, wanted, far, call


def _calls_on(sig: CallSig, records: Iterable[Ref], schema: Schema, state: State, dom: Domain,
              wanted: Iterable[int], named: Container[tuple[str, Value]]) -> Iterator[Call]:
    """The calls that name one of these records, with every choice of the other arguments, what the
    goal has `named` first. A number is one that the goal needs, one of each sign, one that stands
    on the records at hand, or one more than that. Of several numbers it chooses one like that and
    leaves the others at one of each sign: two at once wouldn't tell which of them made the
    difference."""
    kinds = {p.name: p.type if p.kind == "record" else p.kind for p in sig.params}
    counts = [p.name for p in sig.params if p.kind == "int"]
    signs = [{(v > 0) - (v < 0): v for v in sorted(dom.ints[n], reverse=True)}.values() for n in counts]
    there = sorted((typ, rid) for typ, rid in records if rid in state.get(typ, {}))
    for p in sig.params:
        names = [n for n in _names(sig) if n != p.name and n not in counts]
        choices = [sorted(_choices(sig, n, state, dom), key=lambda v: (kinds.get(n), v) not in named) for n in names]
        for rid in [rid for typ, rid in there if p.kind == "record" and p.type == typ]:
            for combo in itertools.product(*choices):
                bind = {**dict(zip(names, combo)), p.name: rid}
                if not counts:
                    yield _make(sig, bind)
                here = counts and sorted({v for x in _catalog(sig, schema) if x.kind == "int" and len(x.path) > 1
                                          and _number(v := value_of(x.path, bind, state, sig, schema)) and v > 0})
                numbers = (some for k in range(len(counts)) for some in itertools.product(
                    *signs[:k], dict.fromkeys([*wanted, *signs[k], *here, *(v + 1 for v in here)]), *signs[k + 1:]))
                for some in dict.fromkeys(numbers):
                    yield _make(sig, bind | dict(zip(counts, some)))


# --------------------------------------------------------------------- doing


@dataclass
class Pursuit:
    """What came of going after a goal."""

    answer: str  # already | done | none | unsure
    thoughts: Thoughts  # the last ones
    way: tuple[Call, ...]  # the calls that got there, when it is done
    why: str  # what it isn't sure because of
    tries: int  # made for this goal, the experiments too
    learned: tuple[str, ...]  # the calls whose rules changed
    same_start: bool  # the system began as remembered, so the tries belong with the old ones
    result: LearnResult  # everything it remembers now
    experiments: int = 0  # the tries of something it had never tried
    untried: int = 0  # what it could still try
    broke: tuple[Surprise, ...] = ()  # the expects that a try for this goal broke
    changed: tuple[str, ...] = ()  # the calls that did something else than the memory says of the same tries
    doubted: tuple[int, ...] = ()  # those tries, one for each, counting the ones it can learn from
    unlearned: tuple[Call, ...] = ()  # surprises on the way there that an earlier call may have caused


def pursue(adapter: Adapter, schema: Schema, goal: Goal, memory: Memory, expects: tuple[Expect, ...] = (),
           only: Iterable[Ref] | None = None, steps: int = STEPS, most: int = THOUGHTS, seed: int = 0,
           max_calls: int = 1_000, say: Callable[[str], None] = lambda s: None, note: Callable | None = None,
           tell: Callable[[str, object], None] = lambda kind, what: None, experiments: int = EXPERIMENTS,
           written: World | None = None) -> Pursuit:
    """Go after a goal on the system behind `adapter`, with what `memory` holds, within
    `max_calls` calls (calls plus reads) and TRIES tries. When it knows no way, it tries what it
    never tried, `experiments` times at most, and thinks again as soon as one did something it
    didn't expect. An experiment is there to find out: when one gets there, it finds out which
    call did what, and then does the same again. When it is done, the system is left as it is,
    with the goal reached.

    `written` holds the rules it wrote down for this memory. It goes by them where they are as
    good as what it learns from the memory, and only those of calls that did something it didn't
    expect are other ones at the end.

    `tell` hears what happens, in order: ("start", the state), ("thoughts", (Thoughts, the
    Beliefs they came from)), ("try", (the way, its transitions, whether that got there)),
    ("untried", the Untried) before it experiments, and for each "experiment" the same as for a
    try. For one that couldn't be ended it hears ("stopped", ("try" or "experiment", its
    transitions, for each whether what it did was read whole)). Last comes ("over", None): no
    more calls, only putting in order what it learned. `note` is that of `think`."""
    mind = _Mind(adapter, schema, expects, seed, max_calls, say, None, None, None)
    mind.recall(memory, past_changes=True)
    if written:
        mind.go_by(written)
    mind.answered = {(c.name, o.code) for ep in memory.episodes for c, o in zip(ep.calls, ep.outcomes)}
    knew, rules = mind.world, dict(mind.learned)
    mind.read_start()
    goal.check(mind.start, only)
    tell("start", mind.start)
    failed: list[tuple[tuple[Call, ...], list[Transition], bool]] = []
    thoughts, way, answer, why, tries, asked, more = Thoughts("unsure"), (), "unsure", "", 0, 0, 0
    got_there: tuple[Call, ...] = ()  # by an experiment
    questions: set = set()  # those the experiments asked
    unlearned: tuple[Call, ...] = ()

    def make(kind: str, calls: tuple[Call, ...], whole) -> tuple[bool, list[Transition]]:
        """Make the calls for real, until the goal is reached. Whether it is, and what happened."""
        nonlocal unlearned
        there, lost, first = False, False, len(mind.transitions)

        def seek() -> tuple[dict[Ref, dict | None], bool]:
            nonlocal there, lost
            now = goal.look(mind.io.read)
            lost = lost or goal.lost(mind.start, _situation(now))
            there = not lost and goal.holds(_situation(now))
            return now, there

        try:
            tr, _ = mind.run_try(list(calls), whole=whole, seek=seek, stay=kind == "try")
        except Overloaded as e:
            mind.drop_unfinished()
            say(f"{e}, so FlintAM starts this try over.")
            return make(kind, calls, whole)
        except (BudgetSpent, AdapterError, KeyboardInterrupt):
            tell("stopped", (kind, mind.transitions[first:], [k not in mind.cut for k in range(first, len(mind.transitions))]))
            raise
        seen = mind.transitions[first:]
        tell(kind, (calls, seen, there))
        if there and kind == "try":  # with the app left as it is, it can't find out which call it was
            made = tuple(t.call for t in seen)
            unlearned = tuple(t.call for k, t in enumerate(seen)
                              if first + k in mind.cut and not beliefs.foresaw(made[:k + 1], t))
        if not there:
            failed.append((calls[:len(tr.calls)], seen, kind == "try" and len(tr.calls) == len(calls)))
            mind.hindsight()
        return there, seen

    def still_gets_there(state: State, left: list[Call]) -> bool:
        states = [state, *(after for *_, after in _now(mind).follow(left, state, tuple(mind.tries[-1].calls)))]
        return not any(goal.lost(mind.start, s) for s in states) and goal.holds(states[-1])

    try:
        while answer != "done":
            beliefs, looked_from = _now(mind), []
            thoughts = Thoughts("way", got_there, known=True) if got_there else \
                think_again(beliefs, goal, only, steps, most, _wrong(beliefs, failed), note, looked_from)
            tell("thoughts", (thoughts, beliefs))
            if thoughts.answer == "way":
                if not got_there and tries - asked >= TRIES:
                    answer, why = "unsure", f"{TRIES} tries didn't get there"
                    break
                tries, got_there = tries + 1, ()
                if make("try", thoughts.way, still_gets_there)[0]:
                    answer = "done"
                continue
            answer, why = thoughts.answer, thoughts.why
            if answer != "none" or not experiments:
                break
            new, surprised = Untried(beliefs, goal, looked_from, only, questions), False
            if new and asked < experiments:
                tell("untried", new)
            while not surprised and asked < experiments and (calls := new.next()):
                tries, asked = tries + 1, asked + 1
                there, seen = make("experiment", calls, True)
                if there:
                    got_there, surprised = calls[:len(seen)], True
                for k, t in enumerate(seen, 1):
                    new.tried(calls[:k], t)
                    surprised |= beliefs.opens(calls[:k], t, goal)
            more = len(new)
            if not surprised:
                break
        if answer == "done":
            way = tuple(mind.tries[-1].calls)
    except BudgetSpent:
        answer, why = "unsure", f"its {max_calls:,} calls were used up"
    except (AdapterError, KeyboardInterrupt) as e:
        answer, why = "unsure", f"the app stopped answering ({e})" if isinstance(e, AdapterError) else "you stopped it"
        if tries:
            mind.drop_unfinished()
    tell("over", None)
    mind.hindsight()
    surprised = _surprised_by(mind, knew)
    mind.go_back_to({name: ld for name, ld in rules.items() if name not in surprised})
    mind.note_broken()
    learned = tuple(new.sig.name for new, old in zip(mind.world.calls, knew.calls) if new.cases != old.cases)
    broke = tuple(s for s in mind.found if s.kind == "broken" and s.try_n > mind.recalled_tries)
    return Pursuit(answer, thoughts, way, why, tries, learned, mind.start == memory.start, mind.result(False), asked, more,
                   broke, tuple(sorted(mind.changed)), tuple(mind.doubted), unlearned)


def _surprised_by(mind: _Mind, knew: World) -> set[str]:
    """The calls that did something for this goal that it didn't expect, by all it knew before. Of
    the others nothing new was learned, though their rules could be worded in another way now."""
    before = Beliefs(knew, mind.start, mind.transitions[:mind.recalled], mind.cut - mind.outdated, mind.outdated)
    out, way, at = set(), (), 0
    for k, t in enumerate(mind.transitions[mind.recalled:], mind.recalled):
        way, at = (way if t.try_n == at else ()) + (t.call,), t.try_n
        if k not in mind.cut | mind.as_ever and not before.foresaw(way, t):
            out.add(t.call.name)
    return out


def _now(mind: _Mind) -> Beliefs:
    return Beliefs(mind.world, mind.start, mind.transitions, mind.cut - mind.outdated, mind.outdated)


def _wrong(beliefs: Beliefs, failed: list) -> set[tuple[Call, ...]]:
    """The ways not to take again: those made to their end, and the beginnings that it, after all
    that was learned, still gets wrong."""
    return {way for way, seen, whole in failed
            if whole or not all(beliefs.foresaw(way[:k], t) for k, t in enumerate(seen, 1))}


def _situation(now: dict[Ref, dict | None]) -> State:
    """The records that are there."""
    out: State = {}
    for (typ, rid), rec in now.items():
        if rec is not None:
            out.setdefault(typ, {})[rid] = rec
    return out
