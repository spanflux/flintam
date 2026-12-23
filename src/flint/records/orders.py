"""Two steps in both orders.

Two steps that both work should mostly end the same way whichever comes
first. When they don't, one of the steps often forgot something the other
does: signing completes a document once everyone has signed, but removing the
last person who hasn't signed doesn't. No single call looks wrong there, and
no rule about one call can say it, so Flint makes both orders and compares
what the second call left behind.

A difference is not a surprise when both steps write the field (the last one
wins) or when the learned rules give it in both orders (Flint knows why).
"""

from __future__ import annotations

from flint.records.engine import step
from flint.records.experiment import Domain, _bindings, _make, _names, _reads, domain
from flint.records.observe import Transition
from flint.records.rules import World
from flint.records.schema import Call, Ref, Schema, State

MAX_SINGLES = 200  # calls that work from the start, paired with each other
SEEN = 2  # times each order must have ended the same way before it counts
GONE = "gone"


def reach(call: Call, state: State, schema: Schema) -> list[Ref]:
    """The records a call names, then the ones they point at."""
    sig = schema.call(call.name)
    args = dict(call.args)
    out = [(p.type, args[p.name]) for p in sig.params if p.kind == "record"]
    for typ, rid in list(out):
        rec = state.get(typ, {}).get(rid) or {}
        out += [(f.target, rec[f.name]) for f in schema.record(typ).fields
                if f.kind == "ref" and rec.get(f.name) is not None]
    return list(dict.fromkeys(out))


def _writes(world: World, name: str) -> set[tuple[str, str]]:
    """The (type, field) pairs any case of the call writes."""
    rules = world.rules(name)
    out = set()
    for case in rules.cases:
        for e in case.effects:
            if e.kind not in ("delete", "new"):
                fields, _ = _reads(e.target, rules.sig, world.schema)
                out |= set(fields[-1:])
    return out


def _through(world: World, name: str) -> set[str]:
    """The record types a call changes through a reference, not by name."""
    rules = world.rules(name)
    return {_reads(e.target, rules.sig, world.schema)[0][-1][0]
            for case in rules.cases for e in case.effects
            if e.kind not in ("delete", "new") and len(e.target) > 2}


def _plain(call: Call, schema: Schema) -> tuple:
    kinds = {p.name: p.kind for p in schema.call(call.name).params}
    return tuple((n, v) for n, v in call.args if kinds[n] != "record")


def _singles(world: World, start: State, dom: Domain) -> list[tuple[Call, State]]:
    """Calls the rules let through from the start and that change something,
    one per caller-free choice of arguments (and one number per case)."""
    out, seen = [], set()
    for rules in world.calls:
        sig = rules.sig
        ints = {p.name for p in sig.params if p.kind == "int"}
        for bind in _bindings(sig, _names(sig), start, dom):
            call = _make(sig, bind)
            got, new, case = step(world, start, call)
            key = (sig.name, tuple((n, v) for n, v in call.args if n not in ints), case)
            if not 200 <= got.code < 300 or new == start or key in seen:
                continue
            seen.add(key)
            out.append((call, new))
    return out


def candidates(world: World, start: State, dom: Domain | None = None) -> list[tuple[Call, Call]]:
    """Pairs of steps worth making in both orders: each works from the start,
    they share a record, and neither deletes a record the other names. Pairs
    alike in every word and flag count once. First the pairs where one step
    changes a shared record it doesn't name, and one of each pair of names
    before the second of any."""
    schema = world.schema
    dom = dom or domain(schema, [], world, start=start)
    singles = _singles(world, start, dom)[:MAX_SINGLES]
    near = [reach(c, start, schema) for c, _ in singles]
    through = {rules.sig.name: _through(world, rules.sig.name) for rules in world.calls}
    named = [set(reach(c, {}, schema)) for c, _ in singles]
    out, seen, count = [], set(), {}
    for i, (a, after_a) in enumerate(singles):
        for j in range(i + 1, len(singles)):
            b, after_b = singles[j]
            shared = set(near[i]) & set(near[j])
            if not shared or a.name == b.name and a.args == b.args:
                continue
            if any(rid not in after_b.get(t, {}) for t, rid in named[i]) \
                    or any(rid not in after_a.get(t, {}) for t, rid in named[j]):
                continue
            alias: dict[Ref, int] = {}
            looks = tuple((t, alias.setdefault((t, rid), len(alias)), _look(start, t, rid, schema))
                          for t, rid in near[i] + near[j])
            key = (a.name, _plain(a, schema), b.name, _plain(b, schema), looks)
            if key in seen:
                continue
            seen.add(key)
            names = (a.name, b.name)
            nth = count[names] = count.get(names, -1) + 1
            types = {t for t, _ in shared}
            far = bool(types & (through[a.name] | through[b.name]))
            out.append(((a.name == b.name, not far, nth, len(out)), (a, b)))
    return [pair for _, pair in sorted(out, key=lambda x: x[0])]


def _look(state: State, typ: str, rid: int, schema: Schema) -> tuple:
    rec = state.get(typ, {}).get(rid) or {}
    return tuple(rec.get(f.name) for f in schema.record(typ).fields if f.kind in ("word", "bool"))


def _same_call(call: Call) -> tuple:
    return call.name, call.args, call.caller


def _left(ts: list[Transition]) -> dict[Ref, dict | None]:
    """The records read back after the last call of a try, as they were then."""
    last = ts[-1]
    return {(typ, rid): last.after.get(typ, {}).get(rid) for typ, rid in last.touched}


def ends(by_try: dict[int, list[Transition]]) -> dict[tuple, list[tuple[int, dict]]]:
    """For each try of exactly two calls that both worked: what it left,
    under its two calls in order."""
    out: dict[tuple, list[tuple[int, dict]]] = {}
    for n, ts in by_try.items():
        if len(ts) == 2 and all(200 <= t.code < 300 for t in ts):
            key = (_same_call(ts[0].call), _same_call(ts[1].call))
            out.setdefault(key, []).append((n, _left(ts)))
    return out


def differences(world: World, start: State, first: Call, second: Call,
                one: dict, other: dict) -> list[tuple[str, str, object, object]]:
    """What the two orders left different on the records both read back, as
    (type, field, after first-second, after second-first); field "" for a
    record only one of them left."""
    both = _writes(world, first.name) & _writes(world, second.name)
    guess_one, guess_other = _imagine(world, start, first, second), _imagine(world, start, second, first)
    out = []
    for ref in sorted(set(one) & set(other)):
        typ, rid = ref
        if rid not in start.get(typ, {}):
            continue  # made by one of the steps: its id says nothing across orders
        a, b = one[ref], other[ref]
        if a is None or b is None:
            if (a is None) != (b is None):
                out.append((typ, "", GONE if a is None else "kept", GONE if b is None else "kept"))
            continue
        for name in a:
            if a[name] == b.get(name) or (typ, name) in both:
                continue
            known = [g.get(typ, {}).get(rid, {}).get(name) for g in (guess_one, guess_other)]
            if known != [a[name], b.get(name)]:
                out.append((typ, name, a[name], b.get(name)))
    return list(dict.fromkeys(out))


def _imagine(world: World, state: State, *calls: Call) -> State:
    for call in calls:
        _, state, _ = step(world, state, call)
    return state


def _word(v) -> str:
    return "none" if v is None else str(v).lower() if isinstance(v, bool) else str(v)


def _step_text(call: Call, schema: Schema) -> str:
    plain = ", ".join(f"{n}={_word(v)}" for n, v in _plain(call, schema))
    return call.name + (f"({plain})" if plain else "")


def _side(diff: list[tuple], at: int) -> str:
    return " and ".join(f"{t}.{f} = {_word(d[at])}" if f else f"{t} {d[at]}"
                        for d in diff for t, f in [d[:2]])


def order_line(first: Call, second: Call, diff: list[tuple], schema: Schema) -> str:
    a, b = _step_text(first, schema), _step_text(second, schema)
    return f"{a} then {b}: {_side(diff, 2)}; {b} then {a}: {_side(diff, 3)}"


def _gains(t: Transition, schema: Schema) -> dict[tuple, int]:
    """The numbers a call raised on records it doesn't name: (type, id, field) -> by how much."""
    named = set(reach(t.call, {}, schema))
    out = {}
    for typ, rid in t.touched - named:
        old, new = t.before.get(typ, {}).get(rid), t.after.get(typ, {}).get(rid)
        if old and new:
            out |= {(typ, rid, f): new[f] - old[f] for f in new
                    if type(new[f]) is int and type(old.get(f)) is int and new[f] > old[f]
                    and any(x.name == f and x.kind == "int" for x in schema.record(typ).fields)}
    return out


def _own_changes(t: Transition, schema: Schema) -> dict[tuple, object]:
    """What a call changed on the records it names."""
    return {(typ, rid, f): v for typ, rid in reach(t.call, {}, schema)
            for f, v in (t.after.get(typ, {}).get(rid) or {}).items()
            if v != (t.before.get(typ, {}).get(rid) or {}).get(f)}


def lost(schema: Schema, by_try: dict[int, list[Transition]],
         only: tuple[Call, Call] | None = None) -> list[tuple[str, Call, int, int]]:
    """Two steps where the second does its own part as it does alone, but what
    it gives another record never arrives: paying after the wallet was closed
    marks the invoice paid and adds no credit. As (text, the second call, the
    try that shows it, a try that makes it alone). Seen the same way each time
    and, without `only`, at least twice."""
    alone: dict[tuple, list[Transition]] = {}
    pairs: dict[tuple, list[Transition]] = {}
    for ts in by_try.values():
        if 200 <= ts[0].code < 300:
            alone.setdefault(_same_call(ts[0].call), []).append(ts[0])
            if len(ts) == 2 and 200 <= ts[1].code < 300 and only in (None, (ts[0].call, ts[1].call)):
                pairs.setdefault((_same_call(ts[0].call), _same_call(ts[1].call)), []).append(ts[1])
    out, texts = [], set()
    for (a, b), after in pairs.items():
        first = alone.get(b, [])
        if not first or a == b or only is None and len(after) < SEEN:
            continue
        gains, does = _gains(first[0], schema), _own_changes(first[0], schema)
        if not does or any(_gains(t, schema) != gains or _own_changes(t, schema) != does for t in first) \
                or any(t.code != first[0].code or _own_changes(t, schema) != does for t in after):
            continue
        for (typ, rid, f), n in sorted(gains.items()):
            was = [(t.before.get(typ, {}).get(rid) or {}).get(f) for t in after]
            now = [(t.after.get(typ, {}).get(rid) or {}).get(f) for t in after]
            if None in was or was != now or len(set(was)) > 1:
                continue
            one, two = Call(*a), Call(*b)
            text = (f"{_step_text(one, schema)} then {_step_text(two, schema)}: {typ}.{f} stays {was[0]}; "
                    f"{_step_text(two, schema)} alone: {typ}.{f} += {n}")
            if text not in texts:
                texts.add(text)
                out.append((text, two, after[0].try_n, first[0].try_n))
    return out


def found(world: World, start: State,
          by_try: dict[int, list[Transition]]) -> list[tuple[str, Call, int, int]]:
    """Each difference the tries show, as (text, the second call, the try that
    shows it, the try of the other order). Both orders must have been made
    twice and ended the same way each time. One line for the same steps with
    the same difference."""
    made = ends(by_try)
    out, texts, done = [], set(), set()
    for key, tries in made.items():
        back = (key[1], key[0])
        if key in done or back not in made:
            continue
        done |= {key, back}
        others = made[back]
        if min(len(tries), len(others)) < SEEN \
                or any(left != tries[0][1] for _, left in tries) \
                or any(left != others[0][1] for _, left in others):
            continue
        first, second = (Call(*k) for k in key)
        diff = differences(world, start, first, second, tries[0][1], others[0][1])
        if not diff:
            continue
        text = order_line(first, second, diff, world.schema)
        if text not in texts:
            texts.add(text)
            out.append((text, second, tries[0][0], others[0][0]))
    return out
