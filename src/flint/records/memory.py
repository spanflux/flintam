"""Flint's memory of one system.

Two memories, as in a brain: episodes (fast memory), every try Flint made,
with what it read back after each call; and rules (slow memory), the rules
file, rewritten at the end of each run. The episodes live in the evidence
file beside the rules (`behaviour.evidence.jsonl`): its first line holds
the start state and the system's fingerprint, and each try line gains
`reads`, one entry per call with the records read back and the records
touched. From these the transitions Flint learned from are rebuilt
without calling the system.

A file written before memory existed has no `reads`: its tries load, can
be replayed, and are never learned from.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from flint.records.observe import Transition, left_by
from flint.records.schema import Call, Outcome, Schema, State


@dataclass(frozen=True)
class Read:
    after: State  # the records read back, as read
    touched: frozenset  # every record read or found gone
    cut: bool  # the read-back was cut short; not learned from
    aside: dict = field(default_factory=dict)  # records the call changes without naming them

    @classmethod
    def of(cls, d: dict) -> Read:
        aside = {typ: {int(rid): rec for rid, rec in recs.items()} for typ, recs in d.get("aside", {}).items()}
        return cls(_state(d["after"]), frozenset((typ, rid) for typ, rid in d["touched"]), d["cut"], aside)


@dataclass(frozen=True)
class Episode:
    id: str
    try_n: int
    calls: tuple[Call, ...]
    outcomes: tuple[Outcome, ...]
    reads: tuple[Read, ...] | None  # None for a file from before memory
    broke: str | None = None  # the call whose try broke an expect, if one did

    @property
    def learnable(self) -> bool:
        return self.reads is not None and len(self.reads) == len(self.calls)


@dataclass(frozen=True)
class Memory:
    fingerprint: str | None
    start: State
    episodes: tuple[Episode, ...]


def fingerprint(schema: Schema) -> str:
    """The system's identity: its record types, fields, calls and arguments,
    without any rules. The first 16 hex digits of a sha256."""
    shape = {
        "world": schema.world,
        "records": [[r.name, [[f.name, f.kind, list(f.words), f.target] for f in r.fields]]
                    for r in schema.records],
        "calls": [[c.name, c.caller, [[p.name, p.kind, p.type, list(p.words)] for p in c.params]]
                  for c in schema.calls],
    }
    text = json.dumps(shape, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _state_json(state: State) -> dict:
    return {typ: {str(rid): rec for rid, rec in sorted(recs.items())} for typ, recs in sorted(state.items())}


def _state(d: dict) -> State:
    return {typ: {int(rid): dict(rec) for rid, rec in recs.items()} for typ, recs in d.items()}


def read_json(t: Transition, cut: bool) -> dict:
    d = {"after": _state_json(t.after), "touched": sorted([typ, rid] for typ, rid in t.touched),
         "cut": cut}
    return {**d, "aside": _state_json(t.aside)} if t.aside else d


def _episode_id(line: dict) -> str:
    keep = {k: line.get(k) for k in ("try", "calls", "outcomes", "reads", "broke")}
    text = json.dumps(keep, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def read_memory(path: Path) -> Memory:
    fp, start, episodes = None, {}, []
    for raw in Path(path).read_text().splitlines():
        if not raw.strip():
            continue
        d = json.loads(raw)
        if "start" in d:
            start, fp = _state(d["start"]), d.get("fingerprint")
            continue
        if "try" not in d:
            continue
        calls = tuple(Call(c["name"], tuple(c["args"].items()), c["caller"]) for c in d["calls"])
        outcomes = tuple(Outcome(o["code"], None, tuple(o["created"]) if o["created"] else None)
                         for o in d["outcomes"])
        reads = None
        if "reads" in d:
            reads = tuple(Read.of(r) for r in d["reads"])
        episodes.append(Episode(_episode_id(d), d["try"], calls, outcomes, reads, d.get("broke")))
    return Memory(fp, start, tuple(episodes))


def transitions(memory: Memory) -> list[Transition]:
    """The transitions of every learnable episode, rebuilt from the start:
    each try begins at the start state, and after each call the records read
    back replace their old values and records found gone are dropped, as
    Flint's believed state moved during the run. A call whose read-back was
    cut short is left out, and so is the rest of its try. `at_call` is -1
    (the call was made in an earlier run)."""
    out: list[Transition] = []
    for ep in memory.episodes:
        if ep.learnable:
            out += episode_transitions(memory.start, ep, ep.try_n)
    return out


def episode_transitions(start: State, ep: Episode, try_n: int) -> list[Transition]:
    """One learnable episode's transitions from `start`, numbered `try_n`."""
    out: list[Transition] = []
    state = _copy(start)
    for call, outcome, read in zip(ep.calls, ep.outcomes, ep.reads):
        if read.cut:
            break
        out.append(Transition(call, state, outcome.code, read.after, read.touched, try_n, -1, read.aside))
        state = left_by(out[-1])
    return out


def _copy(state: State) -> State:
    return {typ: {rid: dict(rec) for rid, rec in recs.items()} for typ, recs in state.items()}
