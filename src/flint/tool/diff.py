"""`flint diff`: do the committed rules still describe the system?

Every recorded try is replayed. If every answer and every record read back
matches, the rules stand.
Otherwise Flint relearns the calls of the tries that no longer match (the
other calls keep their committed rules) and compares old and new rules by
what they do: each call, with every choice of arguments, on small variations
of a state that has a record of every type. Rules worded differently but
doing the same thing are not a change. When the service stops answering
during relearning, no rules are compared. Only a call that itself answered
differently, or left other records, in some try can be a changed rule; the try
shown is one where it did. Records left different are also listed as seen,
whatever the relearning makes of them.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from flint.adapters.base import Adapter
from flint.records.engine import step
from flint.records.enumerate import small_states
from flint.records.experiment import Domain, _bindings, _make, _names, domain
from flint.records.lang import format_case
from flint.records.mind import LearnResult, learn
from flint.records.rules import World
from flint.records.schema import Schema, State, Value
from flint.tool.replay import RecordChange, Replays, matches

MAX_STATES = 2_000  # states compared on
MAX_CALLS_PER_STATE = 200  # argument choices per call and state


@dataclass
class DiffResult:
    same: bool  # every recorded try matched
    changed: list[tuple[str, str, str, int]]  # (call, old case, new case, try that shows it)
    new_world: World
    mismatched: list[int] | None = None  # the tries that no longer match
    learned: LearnResult | None = None  # the relearning, when there was one
    # (call, what it leaves different, first try that shows it), each field once a call
    records: list[tuple[str, RecordChange, int]] = field(default_factory=list)
    slow: list[int] = field(default_factory=list)  # tries that matched only with a pause before each call


def _default(kind: str, words: tuple[str, ...]) -> Value:
    return {"word": words[0] if words else None, "bool": False, "int": 0}.get(kind)


def compare_states(schema: Schema, start: State, max_states: int = MAX_STATES) -> list[State]:
    """`small_states` of the start, with one made-up record of each type the
    start has none of (first word, false, 0, references to the first record
    of their type), so every call has a record to act on."""
    base: State = {typ: {rid: dict(rec) for rid, rec in recs.items()} for typ, recs in start.items()}
    for r in schema.records:
        base.setdefault(r.name, {})
    for r in schema.records:
        if not base[r.name]:
            base[r.name][1] = {f.name: _default(f.kind, f.words) for f in r.fields}
    for r in schema.records:
        for rec in base[r.name].values():
            for f in r.fields:
                if f.kind == "ref" and rec.get(f.name) is None and base.get(f.target):
                    rec[f.name] = min(base[f.target])
    return small_states(schema, base, max_states)


def compare_domain(schema: Schema, worlds: list[World], start: State) -> Domain:
    """Argument values for comparing: each world's thresholds, merged."""
    doms = [domain(schema, [], w, start=start) for w in worlds]
    ints: dict[str, list[int]] = {}
    for d in doms:
        for name, values in d.ints.items():
            ints[name] = sorted(set(ints.get(name, [])) | set(values))
    return Domain(ints, sorted(set().union(*(d.users for d in doms))))


def changed_cases(old: World, new: World, states: list[State], names: set[str],
                  dom: Domain | None = None) -> list[tuple[str, str, str]]:
    """(call, old case, new case) for each pair of cases that decide some call
    differently in the two worlds, on `states`, for the calls in `names`; in
    schema order, each pair once."""
    schema = old.schema
    dom = dom or compare_domain(schema, [old, new], states[0] if states else {})
    out: list[tuple[str, str, str]] = []
    for sig in schema.calls:
        if sig.name not in names:
            continue
        a_rules, b_rules = old.rules(sig.name), new.rules(sig.name)
        pairs: list[tuple[int, int]] = []
        for state in states:
            binds = itertools.islice(_bindings(sig, _names(sig), state, dom), MAX_CALLS_PER_STATE)
            for bind in binds:
                call = _make(sig, bind)
                oa, sa, ca = step(old, state, call)
                ob, sb, cb = step(new, state, call)
                if (oa.code, sa) != (ob.code, sb) and (ca, cb) not in pairs:
                    pairs.append((ca, cb))
        for ca, cb in pairs:
            text_a = format_case(a_rules.cases[ca]) if ca >= 0 else "(no case)"
            text_b = format_case(b_rules.cases[cb]) if cb >= 0 else "(no case)"
            out.append((sig.name, text_a, text_b))
    return out


def diff(adapter: Adapter, committed: World, tries, schema: Schema, seed: int = 0,
         max_calls: int = 500) -> DiffResult:
    """Replay every try; relearn and compare when some no longer match."""
    if committed.schema != schema:
        raise ValueError("the committed rules and the service's schema differ")
    mismatched = []
    differs: dict[str, int] = {}  # call -> the first try whose differing step is that call
    records: dict[tuple, tuple[str, RecordChange, int]] = {}
    again = Replays(adapter)
    for t in tries:
        steps = again(t)
        if not matches(t, steps):
            mismatched.append(t)
            for s in steps:
                if not s.same:
                    differs.setdefault(s.call.name, t.n)
                for ch in s.records:
                    records.setdefault((s.call.name, ch.type, ch.field), (s.call.name, ch, t.n))
    if not mismatched:
        return DiffResult(True, [], committed, [], slow=again.slow)
    names = frozenset(c.name for t in mismatched for c in t.calls)
    result = learn(adapter, schema, expects=committed.expects, seed=seed, max_calls=max_calls,
                   only=names, keep=committed)
    if result.stopped:  # a half-learned world says nothing about what changed
        return DiffResult(False, [], committed, [t.n for t in mismatched], result,
                          list(records.values()), again.slow)
    states = compare_states(schema, result.start)
    dom = compare_domain(schema, [committed, result.world], result.start)
    # a call counts as changed only if one of its own calls answered differently
    # and the relearned rules behave differently; the others were relearned only
    # because they share a try, so they keep their committed rules
    found = changed_cases(committed, result.world, states, set(differs), dom)
    changed = [(name, a, b, differs[name]) for name, a, b in found]
    keep = {name for name, _, _, _ in changed}
    new_world = World(schema, tuple(result.world.rules(r.sig.name) if r.sig.name in keep else r
                                    for r in committed.calls), committed.expects)
    return DiffResult(False, changed, new_world, [t.n for t in mismatched], result,
                      list(records.values()), again.slow)
