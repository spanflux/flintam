"""`flint bench --goals` on the sample services: goals that nobody picked, and what came of them.

Flint learns each service, its planted bugs in, on each seed. Then it gets a goal for every field
of every record: another word, the flag the other way, a number below and above what it is now.
Many of them can't be reached at all. Each goal starts from what the learning left, nothing else.

A goal comes out right when the service itself says that it is so, or when Flint says it knows no
way and there is none. The judge looks as many calls ahead as Flint did, by the service's true
rules and by what every seed learned there, which knows the planted bugs too, and makes each way
it finds for real. "Not sure" is never right.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from flint.adapters.base import Adapter
from flint.bench.software.questions import _read_all
from flint.bench.software.run_questions import _learn, _memory
from flint.bench.software.services import adapter_for, label, start_service, true_world
from flint.records.engine import step
from flint.records.experiment import _moves, domain
from flint.records.goal import STEPS, _Situations, _with_numbers, believes, parse_goal, pursue
from flint.records.lang import _fmt_value
from flint.records.rules import World
from flint.records.schema import Call, Schema, State
from flint.tool.commands import call_text


def make_goals(schema: Schema, start: State) -> list[str]:
    """Every way in which a field of a record could be otherwise. Links to other records have none."""
    out = []
    for typ, recs in start.items():
        for rid, rec in recs.items():
            for f in schema.record(typ).fields:
                now, ends = rec.get(f.name), []
                if f.kind == "word":
                    ends = [f"= {_fmt_value(v)}" for v in f.words if v != now]
                elif f.kind == "bool":
                    ends = [f"= {_fmt_value(not now)}"]
                elif f.kind == "int" and now is not None:
                    ends = [f"< {now}", f"> {now}"]
                out += [f"{typ} {rid}: {f.name} {end}" for end in ends]
    return out


def ways_by(world: World, start: State, goals: Iterable[str], steps: int = STEPS) -> dict[str, tuple[Call, ...]]:
    """By the rules of `world`: the goals that can be reached in at most `steps` calls, each with
    the shortest way."""
    left = {text: parse_goal([text], world.schema) for text in goals}
    dom = domain(world.schema, [], world, start=start)
    for goal in left.values():
        dom = _with_numbers(dom, goal, start)
    ways: dict[str, tuple[Call, ...]] = {}
    situations = _Situations()
    came, layer = {situations.number(start)}, [((), start)]
    for _ in range(steps):
        after = []
        for way, state in layer:
            for call in _moves(world, state, dom):
                new = step(world, state, call)[1]
                if new is state or (n := situations.number(new)) in came:
                    continue
                came.add(n)
                after.append((way + (call,), new))
                for text in [text for text, goal in left.items() if goal.holds(new)]:
                    ways[text] = way + (call,)
                    del left[text]
        layer = after
    return ways


def judge(adapter: Adapter, known: Iterable[dict[str, tuple[Call, ...]]], rows: Iterable[dict]) -> dict[str, list[str]]:
    """The goals that Flint knew no way to although one of the `known` ways, no longer than it
    looked, gets there for real: each with that way."""
    known, missed = list(known), {}
    for row in rows:
        goal = parse_goal([row["goal"]], adapter.schema)
        for way in (ways[row["goal"]] for ways in known if row["goal"] in ways):
            if row["answer"] != "none" or len(way) > row["steps"] or row["goal"] in missed:
                continue
            adapter.reset()
            for call in way:
                adapter.call(call)
            if goal.holds(_read_all(adapter, adapter.schema)):
                missed[row["goal"]] = [call_text(call) for call in way]
    return missed


def run_goals(services: tuple[str, ...], seeds: int, max_calls: int, say: Callable[[str], None] = print) -> dict:
    out: dict = {"services": {}}
    for service in services:
        world = true_world(service)
        memories = [_memory(_learn(service, seed, max_calls)[0], service) for seed in range(seeds)]
        start = memories[0].start
        goals = make_goals(world.schema, start)
        known = [ways_by(w, start, goals) for w in (world, *(believes(world.schema, m).world for m in memories))]
        runs = out["services"][service] = []
        with start_service(service) as svc:
            for seed, memory in enumerate(memories):
                rows = []
                for text in goals:
                    goal, adapter = parse_goal([text], world.schema), adapter_for(service, svc.url)
                    p = pursue(adapter, world.schema, goal, memory, world.expects)
                    rows.append({"goal": text, "answer": p.answer, "why": p.why, "way": [call_text(c) for c in p.way],
                                 "tries": p.tries, "experiments": p.experiments, "steps": p.thoughts.steps,
                                 "right": p.answer == "done" and goal.holds(_read_all(adapter, world.schema))})
                missed = judge(adapter_for(service, svc.url), known, rows)
                for row in rows:
                    if row["answer"] == "none":
                        row["right"] = row["goal"] not in missed
                        row["missed"] = missed.get(row["goal"])
                runs.append({"seed": seed, "goals": rows})
                say(f"{label(service)} seed {seed}: {sum(row['right'] for row in rows)} of {len(rows)} right")
    return out


def table(out: dict) -> str:
    lines = []
    for service, runs in out["services"].items():
        rows = [(run["seed"], row) for run in runs for row in run["goals"]]
        right = [row for _, row in rows if row["right"]]
        reached = sum(row["answer"] == "done" for row in right)
        lines.append(f"{label(service)}: {len(right)} of {len(rows)} goals came out right: {reached} reached, "
                     f"{len(right) - reached} that can't be")
        for seed, row in rows:
            if not row["right"]:
                what = f"it knew no way, but {' > '.join(row['missed'])} gets there" if row.get("missed") else \
                    row["why"] or f"it said {row['answer']}, and the service doesn't"
                lines.append(f"  wrong (seed {seed}): {row['goal']}: {what}")
    return "\n".join(lines)
