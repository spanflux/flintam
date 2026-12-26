"""`flint bench --goals`: a goal for every field of every record in a sample service, and whether
what came of it is right. On the tiny `jar` fixture, never on the frozen sample services."""

import json
from pathlib import Path

from flint.bench.software.run_goals import judge, make_goals, run_goals, ways_by
from flint.bench.software.services import adapter_for, start_service, true_world
from flint.records.lang import parse

JAR = str(Path(__file__).parent / "fixtures" / "jar")
START = {"user": {1: {"role": "customer"}, 2: {"role": "staff"}},
         "item": {1: {"stock": 2, "open": True}, 2: {"stock": 0, "open": False}}}
REACHED = ["item 1: stock > 2", "item 1: stock < 2", "item 1: open = false", "item 2: stock > 0"]
NO_WAY = ["user 1: role = staff", "user 2: role = customer", "item 2: stock < 0", "item 2: open = true"]


def test_there_is_a_goal_for_every_field_of_every_record():
    assert make_goals(true_world(JAR).schema, START) == [
        "user 1: role = staff", "user 2: role = customer",
        "item 1: stock < 2", "item 1: stock > 2", "item 1: open = false",
        "item 2: stock < 0", "item 2: stock > 0", "item 2: open = true"]


def test_right_is_reached_for_real_or_no_way_when_there_is_none():
    [run] = run_goals((JAR,), 1, 300, say=lambda s: None)["services"][JAR]
    came = {row["goal"]: row for row in run["goals"]}
    assert sorted(g for g, row in came.items() if row["answer"] == "done") == sorted(REACHED)
    assert sorted(g for g, row in came.items() if row["answer"] == "none") == sorted(NO_WAY)
    assert all(row["right"] for row in came.values())


def _judge(rows, *worlds):
    known = [ways_by(world, START, [row["goal"] for row in rows]) for world in worlds or (true_world(JAR),)]
    with start_service(JAR) as svc:
        return judge(adapter_for(JAR, svc.url), known, rows)


def test_a_way_it_did_not_see_makes_no_way_wrong():
    rows = [{"goal": g, "answer": "none", "steps": 3} for g in ("item 2: stock > 0", "item 2: open = true")]
    assert _judge(rows) == {"item 2: stock > 0": ["refill(i=2, n=1) as user#2"]}


def test_a_way_longer_than_it_looked_does_not_count_against_it():
    goal = "item 1: stock = 0 and open = false"
    assert _judge([{"goal": goal, "answer": "none", "steps": 1}]) == {}
    assert len(_judge([{"goal": goal, "answer": "none", "steps": 2}])[goal]) == 2


def test_a_way_that_does_not_work_for_real_does_not_count_against_it():
    wrong = parse((Path(JAR) / "true.flint").read_text().replace("else                  -> 200, i.open = false",
                                                                 "else                  -> 200, i.open = true"))
    assert _judge([{"goal": "item 2: open = true", "answer": "none", "steps": 3}], wrong) == {}


def test_only_no_way_is_searched_for_a_way():
    assert _judge([{"goal": "item 2: stock > 0", "answer": answer, "steps": 3} for answer in ("done", "unsure")]) == {}


def test_the_command_prints_the_count_and_saves_every_goal(tmp_path, capsys):
    from flint.cli import main
    out = tmp_path / "goals.json"
    assert main(["bench", "--goals", "--seeds", "1", "--services", JAR, "--max-calls", "300", "--out", str(out)]) == 0
    assert "jar: 8 of 8 goals came out right: 4 reached, 4 that can't be" in capsys.readouterr().out
    [run] = json.loads(out.read_text())["services"][JAR]
    assert run["seed"] == 0 and len(run["goals"]) == 8 and all("way" in row for row in run["goals"])
