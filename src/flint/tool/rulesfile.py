"""`behaviour.flint` and the evidence file beside it.

The rules file is the learned world in the rule language, with a comment
under every case saying which tries support it and how to rerun one, one
under a call naming the tries that its rules get wrong, a list of
surprises and a line about the invented tests. Every added line starts
with `--`, so `read_rules` parses the file back to the same world.
The evidence file starts with one JSON line holding the start state as
read after a reset (record fields only), then has one JSON line per try:
calls and outcomes, never response bodies or headers.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
from collections import Counter
from collections.abc import Set
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

from flint.records.engine import step
from flint.records.lang import format_tests, format_world, parse
from flint.records.learn import predicts
from flint.records.memory import (
    FORMAT,
    Read,
    began,
    episode_transitions,
    fingerprint,
    from_json,
    outdated,
    read_json,
    read_memory,
    transitions,
)
from flint.records.mind import LearnResult, Surprise
from flint.records.observe import Transition
from flint.records.rules import Expect, World
from flint.records.schema import Call, Outcome, Schema, State

EVIDENCE_NAME = "behaviour.evidence.jsonl"
NOT_SEEN = "not seen yet"


@dataclass
class Try:
    """One try as the evidence file keeps it."""

    n: int
    calls: list[Call]
    outcomes: list[Outcome]
    test: bool = False
    reads: tuple[Read, ...] | None = None  # what was read back after each call, when kept
    start: State = field(default_factory=dict)  # the state the try began in, when kept
    past: bool = False  # made before the system changed, so it can't go like this any more


def flint_version() -> str:
    try:
        import flint

        v = getattr(flint, "__version__", None)
        if v:
            return str(v)
    except ImportError:  # pragma: no cover
        pass
    try:
        return metadata.version("flint-am")
    except metadata.PackageNotFoundError:
        return "unknown"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _tries(ns: list[int]) -> str:
    return ", ".join(str(n) for n in ns)


def _header(result: LearnResult, source: str, seed: int, date: str | None) -> list[str]:
    stats = f"seed {seed}, {result.calls} calls in {len(result.tries)} tries"
    if date:
        stats += f", {date}"
    lines = [f"behaviour.flint: learned by FlintAM {flint_version()} from {source}",
             f"{stats}. Rerun: flint learn --seed {seed}"]
    if result.budget_spent:
        lines.append("the call budget ran out before learning finished")
    if result.stopped:
        lines.append("stopped early: " + " ".join(result.stopped.split()))
    return lines


def _where(ts: list[Transition]) -> str:
    """The tries of these calls, how many calls they are, and how to see the first again."""
    tries = sorted({t.try_n for t in ts})
    return f"{_tries(tries)} ({_plural(len(ts), 'call')}). Rerun: flint replay {tries[0]}"


def learned_from(result: LearnResult) -> list[Transition]:
    """The calls that the rules were learned from."""
    return [t for k, t in enumerate(result.transitions) if k not in result.cut]


def missed(world: World, t: Transition) -> str:
    """What these rules get wrong of a call that was seen: its answer, or what it changed. "" when nothing."""
    if predicts(world, t):
        return ""
    return f"{t.code}{' with other changes' if step(world, t.before, t.call)[0].code == t.code else ''}"


def _unexplained(world: World, seen: list[Transition]) -> dict[str, dict[str, list[Transition]]]:
    """Call -> what its rules get wrong -> where that was seen."""
    out: dict[str, dict[str, list[Transition]]] = {}
    for t in seen:
        if what := missed(world, t):
            out.setdefault(t.call.name, {}).setdefault(what, []).append(t)
    return out


def _notes(result: LearnResult) -> dict[tuple[str, int | None], list[str]]:
    notes: dict[tuple[str, int | None], list[str]] = {}
    for name, wrong in _unexplained(result.world, learned_from(result)).items():
        notes[(name, None)] = [f"not explained by these rules: {what} in "
                               f"{'try' if len({t.try_n for t in ts}) == 1 else 'tries'} {_where(ts)}"
                               for what, ts in sorted(wrong.items())]
    for rules in result.world.calls:
        name = rules.sig.name
        ld = result.learned.get(name)
        for i in range(len(rules.cases)):
            support = ld.support.get(i, []) if ld else []
            lines = []
            if not support:
                lines.append(NOT_SEEN)
            else:
                lines.append(f"seen in tries {_where([result.transitions[j] for j in support])}")
            if ld and i in ld.exceptions:
                lines.append(f"surprise: exception to the next case. Rerun: flint replay {_first_try(result, ld, i)}")
            if ld and i in ld.crashes:
                lines.append(f"surprise: crash. Rerun: flint replay {_first_try(result, ld, i)}")
            if name in result.further and 200 <= rules.cases[i].code < 300:
                lines.append(f"also changes {' and '.join(result.further[name])} records it doesn't name, "
                             "which no rule can say")
            if name in result.makes and 200 <= rules.cases[i].code < 300:
                lines.append(f"also makes {' and '.join(result.makes[name])} records, which no rule can say")
            notes[(name, i)] = lines
    return notes


def _first_try(result: LearnResult, ld, i: int) -> int:
    support = ld.support.get(i, [])
    return min((result.transitions[j].try_n for j in support), default=0)


def surprise_line(s: Surprise, where: str = "") -> str:
    """`where` is what the command needs to be told when it is typed outside the service's folder."""
    if s.kind == "broken" and s.try_n == 0 and s.call == "(start)":
        return f"{s.kind:<10} {s.text}"
    return f"{s.kind:<10} {s.text} (try {s.try_n}). Rerun: flint replay {s.try_n}{where}"


def unexplained_line(world: World, seen: list[Transition]) -> str:
    """How many of these calls the rules get wrong, the most of one name first, or "" when none."""
    made = Counter(t.call.name for t in seen)
    wrong = Counter({name: sum(map(len, ts.values())) for name, ts in sorted(_unexplained(world, seen).items())})
    most = wrong.most_common(3)
    parts = [f"{n} of {_plural(made[name], f'{name} call')}" for name, n in most]
    if more := wrong.total() - sum(n for _, n in most):
        parts.append(f"{more} more")
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def unchecked_line(ex: Expect) -> str:
    return f"expect {format_tests(ex.tests)}: no {ex.type} record was read after a call"


def _put(path: Path, text: str) -> None:
    """Write the file anew, or leave it as it was: never a part of it, as on a disk that is full."""
    path = Path(os.path.realpath(path))
    if path.exists() and not os.access(path, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
    beside = path.with_name(path.name + ".new")
    try:
        beside.write_text(text)
        if path.exists():
            shutil.copymode(path, beside)
        os.replace(beside, path)
    except OSError as e:
        beside.unlink(missing_ok=True)
        e.filename = str(path)
        if e.errno not in (errno.EACCES, errno.EPERM, errno.EBUSY):
            raise
        path.write_text(text)  # this file may be written, and nothing beside it


def write_rules(result: LearnResult, path: Path, source: str, seed: int, date: str | None = None) -> None:
    text = format_world(result.world, notes=_notes(result),
                        surprises=[surprise_line(s) for s in result.surprises],
                        header=_header(result, source, seed, date))
    if result.unchecked:
        text += "\n-- not checked\n" + "".join(f"--   {unchecked_line(ex)}\n" for ex in result.unchecked)
    n_tests = len(result.tests)
    text += "\n-- tests\n"
    text += (f"--   {_plural(n_tests, 'invented test')} in {EVIDENCE_NAME}, rerun all: flint replay --all\n")
    _put(path, text)


def read_rules(path: Path) -> World:
    return parse(Path(path).read_text())


# -------------------------------------------------------------------- evidence


def _call_json(c: Call) -> dict:
    return {"name": c.name, "args": {k: v for k, v in c.args}, "caller": c.caller}


def _outcome_json(o: Outcome) -> dict:
    return {"code": o.code, "created": list(o.created) if o.created else None}


def write_evidence(result: LearnResult, path: Path, schema: Schema | None = None) -> None:
    """With `schema`, the file is also Flint's memory of the system: the first
    line gains the schema's fingerprint and each try what was read back after
    each call (see flint.records.memory)."""
    head: dict = {"start": result.start}
    if schema is not None:
        head["fingerprint"], head["format"] = fingerprint(schema), FORMAT
    lines = [json.dumps(head, separators=(",", ":"), sort_keys=True)] + _try_lines(result, schema)
    _put(path, "".join(line + "\n" for line in lines))


def append_evidence(result: LearnResult, path: Path, schema: Schema, after: int) -> dict[int, int]:
    """Add the tries numbered past `after`, with the numbers that come next; every line that is
    there stays as it is. A try whose calls all did what they did the last time shows nothing new
    and isn't added. Returns the number under which each of these tries can be found now."""
    old = Path(path).read_text()
    lines = [json.loads(line) for line in old.splitlines() if line.strip()]
    top = max((line["try"] for line in lines if "try" in line), default=0)
    last = {calls: (did, line["try"]) for line in lines if "try" in line for calls, did in _shows(line)}
    found, new = {}, ""
    for line in map(json.loads, _try_lines(result, schema, after)):
        shows = _shows(line)
        if any(calls not in last or last[calls][0] != did for calls, did in shows):
            top += 1
            last.update({calls: (did, top) for calls, did in shows})
            new += json.dumps({**line, "try": top}, separators=(",", ":")) + "\n"
        found[line["try"]] = last[shows[-1][0]][1]
    if new:
        _put(path, old + "\n" * (not old.endswith("\n")) + new)
    return found


def doubt_evidence(path: Path, tries: Set[int]) -> None:
    """Ask the next `flint learn` to make these tries again first. Every other line stays as it is."""
    lines = Path(path).read_text().splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.strip() and (d := json.loads(line)).get("try") in tries:
            lines[i] = json.dumps({**d, "doubt": True}, separators=(",", ":")) + "\n"
    _put(path, "".join(lines))


def _shows(line: dict) -> list[tuple[str, str]]:
    """For each call of a try's line: the calls up to it, with where they began and whether what it
    did was read whole, and what they did."""
    calls, reads, broke = line["calls"], line.get("reads", []), line.get("broke")
    return [(json.dumps([line.get("from"), calls[:k], [read["cut"] for read in reads[k - 1:k]]], sort_keys=True),
             json.dumps([line["outcomes"][:k], reads[:k], broke if k == len(calls) else None], sort_keys=True))
            for k in range(1, len(calls) + 1)]


def _try_lines(result: LearnResult, schema: Schema | None, after: int = 0) -> list[str]:
    tests, lines = set(result.tests), []
    broke = {s.try_n: s.call for s in result.surprises if s.kind == "broken" and s.try_n}
    by_try: dict[int, list[dict]] = {}
    where = {n: start for n, (start, _) in result.beyond.items()}  # each try began
    for k, t in enumerate(result.transitions):
        by_try.setdefault(t.try_n, []).append(read_json(t, k in result.cut, k in result.outdated))
        where.setdefault(t.try_n, t.before)
    for n, (_, reads) in result.beyond.items():
        by_try.setdefault(n, []).extend(read_json(read, read.cut, read.outdated) for read in reads)
    for t in result.tries:
        if t.n <= after:
            continue
        line = {
            "try": t.n, "test": t.n in tests,
            "calls": [_call_json(c) for c in t.calls],
            "outcomes": [_outcome_json(o) for o in t.outcomes],
        }
        if schema is not None:
            line["reads"] = by_try.get(t.n, [])
            if t.n in broke:
                line["broke"] = broke[t.n]
            if other := from_json(result.start, where.get(t.n, result.start)):
                line["from"] = other
        lines.append(json.dumps(line, separators=(",", ":")))
    return lines


def read_evidence(path: Path) -> list[Try]:
    tries = []
    start = read_start(path)
    for line in Path(path).read_text().splitlines():
        if not line.strip():
            continue
        d = json.loads(line)
        if "try" not in d:
            continue
        calls = [Call(c["name"], tuple(c["args"].items()), c["caller"]) for c in d["calls"]]
        outcomes = [Outcome(o["code"], None, tuple(o["created"]) if o["created"] else None)
                    for o in d["outcomes"]]
        reads = tuple(Read.of(r) for r in d["reads"]) if "reads" in d else None
        past = "from" in d or any(read.outdated for read in reads or ())
        tries.append(Try(d["try"], calls, outcomes, d["test"], reads, began(start, d) or start, past))
    return tries


def seen_of(path: Path, names: Set[str]) -> list[Transition]:
    """What these calls did in the recorded tries, as far as they still do that."""
    memory = read_memory(path)
    past = outdated(memory)
    return [t for k, t in enumerate(transitions(memory)) if k not in past and t.call.name in names]


def missed_in(path: Path, n: int, world: World) -> list[str]:
    """The calls of one recorded try that these rules get wrong, by their place in it."""
    memory = read_memory(path)
    ep = next(ep for ep in memory.episodes if ep.try_n == n)
    seen = episode_transitions(memory.start, ep, n) if ep.learnable else []
    return [f"call {k} ({t.call.name}) answered {what}" for k, t in enumerate(seen, 1) if (what := missed(world, t))]


def read_start(path: Path) -> State:
    """The start state kept in the evidence file ({} if it has none)."""
    for line in Path(path).read_text().splitlines():
        if line.strip():
            d = json.loads(line)
            if "start" in d:
                return {typ: {int(rid): rec for rid, rec in recs.items()}
                        for typ, recs in d["start"].items()}
    return {}
