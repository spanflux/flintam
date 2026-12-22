"""Scoring the software benchmark.

Per service and bug type: bugs found and the median calls per bug found. For
Flint also the share of true rules it matched, and, for exception bugs, how
many show in its rules file without being flagged (reported, never counted).
Then repeatability across seeds, and the stop rule, judged on crash bugs only.
"""

from __future__ import annotations

import itertools
import statistics
from dataclasses import dataclass, field

from flint.records.engine import step
from flint.records.experiment import _bindings, _make, _names
from flint.records.rules import World
from flint.records.schema import State
from flint.tool.diff import compare_domain, compare_states

from flint.bench.software.findings import Finding, Judge
from flint.bench.software.services import bugs, label, true_world

TYPES = ("crash", "exception", "invariant")
NAMES = {"flint": "FlintAM", "fuzzer": "Schemathesis", "agent": "Coding agent"}
MATCH_STATES = 400  # states the true and learned rules are compared on
MATCH_BINDINGS = 40  # argument choices per call and state


@dataclass
class RunResult:
    agent: str  # flint | fuzzer | agent
    service: str
    seed: int
    calls: int  # through the proxy, reads included
    resets: int
    findings: list[Finding]
    cost: float  # US dollars
    incomplete: bool
    rules: World | None
    note: str = ""
    rules_text: str = ""  # Flint's rules file, for repeatability
    start: State | None = None  # the records Flint read at the start
    supporting: list[Finding] = field(default_factory=list)  # Flint's tries its rules predict
    found: dict[str, int] | None = None  # bug id -> calls when first found
    shown: dict[str, int] | None = None  # exception bug id -> shown in the rules file, not flagged
    matched: tuple[int, int] | None = None  # (true cases matched, true cases)


def judge(result: RunResult) -> None:
    """Fill in the bugs the run found and, for Flint, the exception bugs its
    rules file shows without flagging them."""
    if result.found is not None and result.shown is not None:
        return
    with Judge(result.service) as j:
        if result.found is None:
            result.found = j.found(result.findings)
        if result.shown is None:
            exceptions = {b["id"] for b in bugs(result.service) if b["type"] == "exception"}
            result.shown = {k: v for k, v in j.found(result.supporting, exceptions - set(result.found)).items()}


def rules_matched(learned: World, true: World, start: State) -> tuple[int, int]:
    """(true cases matched, true cases). A true case is matched when, on every
    call it decides across small variations of the start, the learned rules
    give the same code and the same records."""
    schema = true.schema
    states = compare_states(schema, start, MATCH_STATES)
    dom = compare_domain(schema, [true, learned], start)
    seen: set[tuple[str, int]] = set()
    wrong: set[tuple[str, int]] = set()
    for sig in schema.calls:
        for state in states:
            for bind in itertools.islice(_bindings(sig, _names(sig), state, dom), MATCH_BINDINGS):
                call = _make(sig, bind)
                ot, st, case = step(true, state, call)
                if case < 0:
                    continue
                ol, sl, _ = step(learned, state, call)
                seen.add((sig.name, case))
                if (ot.code, st) != (ol.code, sl):
                    wrong.add((sig.name, case))
    total = sum(len(r.cases) for r in true.calls)
    return len(seen - wrong), total


def _median(values: list[int]) -> str:
    return f"{statistics.median(values):g}" if values else "-"


@dataclass
class Table:
    lines: list[str]
    stop_rule: str

    def __str__(self) -> str:
        return "\n".join(self.lines + ["", self.stop_rule])


def _stop_rule(results: list[RunResult], kinds: dict[str, dict[str, str]]) -> str:
    head = "Stop rule (crash bugs, all services and seeds): "
    per = {}
    for agent in ("flint", "fuzzer"):
        runs = [r for r in results if r.agent == agent]
        calls = [at for r in runs for b, at in (r.found or {}).items()
                 if kinds[r.service].get(b) == "crash"]
        per[agent] = (runs, calls)
    if not per["flint"][0]:
        return head + "needs FlintAM runs."
    if not per["fuzzer"][0]:
        return head + "needs Schemathesis runs to compare with."
    (f_runs, f_calls), (s_runs, s_calls) = per["flint"], per["fuzzer"]
    incomplete = sum(r.incomplete for r in f_runs + s_runs)
    if incomplete:
        return head + f"can't be judged: {incomplete} runs incomplete."
    if {(r.service, r.seed) for r in f_runs} != {(r.service, r.seed) for r in s_runs}:
        return head + "FlintAM and Schemathesis ran on different services or seeds, so it can't be judged."
    fewer = bool(f_calls) and (not s_calls or statistics.median(f_calls) < statistics.median(s_calls))
    as_many = len(f_calls) >= len(s_calls)
    verdict = "met" if fewer and as_many else "not met"
    return (head + f"FlintAM found {len(f_calls)} in a median of {_median(f_calls)} calls; "
            f"Schemathesis found {len(s_calls)} in a median of {_median(s_calls)} calls: {verdict}.")


def score(results: list[RunResult], repeats: dict[str, bool] | None = None) -> Table:
    """`repeats`: service -> whether Flint's seed-0 run, made again, gave the
    identical rules file."""
    for r in results:
        judge(r)
        if r.agent == "flint" and r.matched is None and r.rules is not None and r.start is not None:
            r.matched = rules_matched(r.rules, true_world(r.service), r.start)
    services = list(dict.fromkeys(r.service for r in results))
    kinds = {s: {b["id"]: b["type"] for b in bugs(s)} for s in services}
    agents = [a for a in NAMES if any(r.agent == a for r in results)]
    lines = [f"{'service':10} {'bugs':10} {'agent':13} {'found':>7} {'median calls':>13}  notes"]
    for service in services:
        for kind in TYPES:
            ids = [b for b, t in kinds[service].items() if t == kind]
            for agent in agents:
                runs = [r for r in results if r.service == service and r.agent == agent]
                if not runs:
                    continue
                calls = [r.found[b] for r in runs for b in ids if b in r.found]
                notes = []
                if agent == "flint" and kind == "exception":
                    shown = sum(1 for r in runs for b in ids if b in (r.shown or {}))
                    notes.append(f"{shown} more shown in the rules file, not flagged")
                if any(r.incomplete for r in runs):
                    notes.append(f"{sum(r.incomplete for r in runs)} runs incomplete")
                lines.append(f"{label(service):10} {kind:10} {NAMES[agent]:13} "
                             f"{len(calls):>3}/{len(ids) * len(runs):<3} {_median(calls):>13}  "
                             + "; ".join(notes))
    lines += ["", "FlintAM, per service and seed: bugs found, rules matched, rules file"]
    for service in services:
        runs = sorted((r for r in results if r.service == service and r.agent == "flint"),
                      key=lambda r: r.seed)
        for r in runs:
            m = f"{r.matched[0]}/{r.matched[1]} rules matched" if r.matched else "rules matched -"
            lines.append(f"  {label(service):10} seed {r.seed}: {len(r.found or {})} bugs found, {m}, "
                         f"{r.calls} calls")
        by_seed: dict[int, set[str]] = {}
        for r in runs:
            by_seed.setdefault(r.seed, set()).add(r.rules_text)
        twice = {s: texts for s, texts in by_seed.items() if sum(x.seed == s for x in runs) > 1}
        if twice:
            same = all(len(t) == 1 for t in twice.values())
            lines.append(f"  {label(service):10} same seed run again: "
                         + ("identical rules files" if same else "the rules files differ"))
    for service, same in (repeats or {}).items():
        lines.append(f"  {label(service):10} seed 0 run again: "
                     + ("identical rules file" if same else "the rules file differs"))
    cost = sum(r.cost for r in results)
    if cost:
        lines.append(f"\nCoding agent spending: ${cost:.2f}")
    return Table(lines, _stop_rule(results, kinds))
