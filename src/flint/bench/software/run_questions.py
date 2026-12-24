"""`flint bench --questions` and `--memory` on the sample services.

--questions: Flint learns each service (its planted bugs in) on each seed,
then answers the question test from its rules alone.

--memory adds, per service and seed, a second run with the first run's
memory on the same service: the calls its check costs (the start and the
replayed tries) against the first run's calls, the calls it wrongly calls
changed, and its score on the question test. Then, on seed 0, a second run
on the service with one planted bug fixed, for each bug: whether it calls
the bug's call changed, apart for the bugs the first run had seen.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from flint.bench.software.proxy import CountingProxy
from flint.bench.software.questions import _read_all, answer, ask, make_questions, score
from flint.bench.software.services import adapter_for, bugs, start_service, true_world
from flint.records.memory import Memory, read_memory
from flint.records.mind import LearnResult, learn
from flint.tool.rulesfile import write_evidence

FIXED_BUDGET_SHARE = 0.2  # a second run on a fixed service gets this share of the first's budget


def _learn(service: str, seed: int, max_calls: int, memory: Memory | None = None,
           fixed: frozenset[str] = frozenset(), library=None) -> tuple[LearnResult, int]:
    with start_service(service, fixed) as svc, CountingProxy(svc.url, limit=max_calls) as proxy:
        adapter = adapter_for(service, proxy.url)
        result = learn(adapter, adapter.schema, true_world(service).expects, seed=seed,
                       max_calls=max_calls, memory=memory, library=library)
        return result, proxy.calls


def _memory(result: LearnResult, service: str) -> Memory:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "behaviour.evidence.jsonl"
        write_evidence(result, path, schema=true_world(service).schema)
        return read_memory(path)


def run_questions(services: tuple[str, ...], seeds: int, max_calls: int, memory: bool,
                  say: Callable[[str], None] = print) -> dict:
    out: dict = {"services": {}}
    for service in services:
        world = true_world(service)
        with start_service(service) as svc:
            adapter = adapter_for(service, svc.url)
            adapter.reset()
            start = _read_all(adapter, world.schema)
            questions = make_questions(world, start)
            truth = ask(adapter, world.schema, questions)
        row: dict = {"questions": len(questions), "runs": []}
        answers_by_seed = []
        first: LearnResult | None = None
        for seed in range(seeds):
            r1, c1 = _learn(service, seed, max_calls)
            first = first or r1
            a1 = [answer(r1.world, start, q) for q in questions]
            answers_by_seed.append(a1)
            run = {"seed": seed, "calls": c1, "score": score(a1, truth)}
            if memory:
                r2, _ = _learn(service, seed, max_calls, _memory(r1, service))
                run.update(check_calls=r2.check_calls, check_share=round(r2.check_calls / c1, 3),
                           wrongly_changed=sorted(r2.changed),
                           score_after=score([answer(r2.world, start, q) for q in questions], truth))
            row["runs"].append(run)
            say(f"{service} seed {seed}: {run}")
        row["same_on_every_seed"] = sum(len({a[i] for a in answers_by_seed}) == 1
                                        for i in range(len(questions)))
        if memory and first is not None:
            mem = _memory(first, service)
            seen = {s.call for s in first.surprises}
            budget = int(max_calls * FIXED_BUDGET_SHARE)
            fixes = []
            for b in bugs(service):
                r2, _ = _learn(service, 0, budget, mem, frozenset([b["id"]]))
                fixes.append({"bug": b["id"], "call": b["call"], "seen_in_run_1": b["call"] in seen,
                              "called_changed": b["call"] in r2.changed,
                              "others_called_changed": sorted(r2.changed - {b["call"]})})
                say(f"{service} {b['id']} fixed: {fixes[-1]}")
            row["fixed_bugs"] = fixes
        out["services"][service] = row
    return out


def table(out: dict) -> str:
    lines = []
    for service, row in out["services"].items():
        n = row["questions"]
        status = sum(r["score"][0] for r in row["runs"])
        whole = sum(r["score"][1] for r in row["runs"])
        total = n * len(row["runs"])
        lines.append(f"{service}: status {status}/{total}, whole answer {whole}/{total}, "
                     f"same answer on every seed {row['same_on_every_seed']}/{n}")
        if "check_share" in (row["runs"][0] if row["runs"] else {}):
            shares = [r["check_share"] for r in row["runs"]]
            after = sum(r["score_after"][1] for r in row["runs"])
            wrong = sum(len(r["wrongly_changed"]) for r in row["runs"])
            lines.append(f"  memory: check {min(shares):.0%} to {max(shares):.0%} of run 1's calls, "
                         f"whole answer after run 2 {after}/{total}, calls wrongly called changed {wrong}")
        if "fixed_bugs" in row:
            fx = row["fixed_bugs"]
            seen = [f for f in fx if f["seen_in_run_1"]]
            unseen = [f for f in fx if not f["seen_in_run_1"]]
            others = sum(len(f["others_called_changed"]) for f in fx)
            lines.append(f"  one bug fixed: found {sum(f['called_changed'] for f in seen)}/{len(seen)} "
                         f"seen in run 1, {sum(f['called_changed'] for f in unseen)}/{len(unseen)} "
                         f"unseen; other calls wrongly called changed {others}")
    return "\n".join(lines)


def _curve(service: str, seed: int, max_calls: int, lib, questions, truth, start) -> list[tuple[int, int]]:
    """(calls made, whole answers right) after each learning try."""
    points: list[tuple[int, int]] = []

    def watch(world, used):
        points.append((used, score([answer(world, start, q) for q in questions], truth)[1]))

    with start_service(service) as svc, CountingProxy(svc.url, limit=max_calls) as proxy:
        adapter = adapter_for(service, proxy.url)
        learn(adapter, adapter.schema, true_world(service).expects, seed=seed, max_calls=max_calls,
              library=lib, watch=watch)
    return points


def _calls_to(points: list[tuple[int, int]], bar: float) -> int | None:
    return next((used for used, right in points if right >= bar), None)


def run_experience(services: tuple[str, ...], seeds: int, max_calls: int,
                   say: Callable[[str], None] = print) -> dict:
    """Leave one service out: the rule shapes Flint learned on the others, as
    a library, against none, on the one left out. The calls to reach 95% of
    the best score Flint reaches there without the library, per seed."""
    from flint.records.shapes import library

    learned = {s: _learn(s, 0, max_calls)[0].world for s in services}
    out: dict = {"rotations": []}
    for left in services:
        lib = library([learned[s] for s in services if s != left])
        world = true_world(left)
        with start_service(left) as svc:
            adapter = adapter_for(left, svc.url)
            adapter.reset()
            start = _read_all(adapter, world.schema)
            questions = make_questions(world, start)
            truth = ask(adapter, world.schema, questions)
        for seed in range(seeds):
            blank = _curve(left, seed, max_calls, None, questions, truth, start)
            withlib = _curve(left, seed, max_calls, lib, questions, truth, start)
            best = max((r for _, r in blank), default=0)
            bar = 0.95 * best
            row = {"left_out": left, "seed": seed, "shapes": len(lib), "best_blank": best,
                   "best_with_library": max((r for _, r in withlib), default=0),
                   "calls_blank": _calls_to(blank, bar), "calls_with_library": _calls_to(withlib, bar)}
            out["rotations"].append(row)
            say(f"{row}")
    return out


def experience_table(out: dict) -> str:
    lines, halved = [], {}
    for r in out["rotations"]:
        b, w = r["calls_blank"], r["calls_with_library"]
        ok = b is not None and w is not None and w <= b / 2 and r["best_with_library"] >= r["best_blank"]
        halved.setdefault(r["left_out"], []).append(ok)
        lines.append(f"{r['left_out']} seed {r['seed']}: calls to 95% of {r['best_blank']}/30: "
                     f"blank {b}, with {r['shapes']} shapes {w}; best with library "
                     f"{r['best_with_library']}/30" + ("  halved" if ok else ""))
    passed = sum(all(v) for v in halved.values())
    lines.append(f"Rotations where the library at least halves the calls on every seed, with no "
                 f"loss: {passed} of {len(halved)} (the gate needs 2).")
    return "\n".join(lines)
