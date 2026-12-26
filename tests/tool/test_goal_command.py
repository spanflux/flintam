"""`flint goal`: say what should be true in an app Flint has learned."""

import errno
import json
import re
import shutil
import signal
from dataclasses import replace
from pathlib import Path

import pytest

from flint.adapters.memory import MemoryAdapter
from flint.cli import main
from flint.records.goal import parse_goal, pursue
from flint.records.lang import parse
from flint.records.memory import read_memory
from flint.records.mind import _Mind, learn
from flint.tool import goal as goal_command
from flint.tool.goal import save
from flint.tool.rulesfile import read_evidence, read_rules, write_evidence, write_rules

from flint.hosted.sync import Copy, Remote

from test_commands import WORDS, learned_service, service_folder  # noqa: F401 (a fixture)
from toolworlds import ROOT, TINY, _load

orders = _load("tool_orders", ROOT / "records" / "test_orders.py")
doing = _load("tool_goal_doing", ROOT / "records" / "test_goal_doing.py")

TRUE = (TINY / "true.flint").read_text()
RESTOCK = "case u.role != staff -> 403\n  else                 -> 200, p.stock += n"
FULL_SHELF = TRUE.replace(RESTOCK, "case u.role != staff -> 403\n  case n > 4 -> 400\n  else -> 200, p.stock += n")
assert FULL_SHELF != TRUE


def files(folder):
    return (folder / "behaviour.flint").read_text(), (folder / "behaviour.evidence.jsonl").read_text()


def test_it_does_what_was_asked(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    rules, evidence = files(folder)
    n = len(read_evidence(folder / "behaviour.evidence.jsonl"))
    assert main(["goal", "product 2: stock = 5"]) == 0
    out = capsys.readouterr().out
    assert running.shop.state["product"][2]["stock"] == 5
    assert "Goal: product 2: stock = 5\n" in out
    assert "restock(p=2, n=5) as user#2 -> 200: product 2: stock 0 -> 5" in out
    assert "Done after 1 try. The app itself says so: product 2: stock = 5.\n" in out
    assert not WORDS.search(out)
    # it went as it expected: one try more to remember, and the rules stay as they were
    after = files(folder)
    assert after[0] == rules
    assert after[1].startswith(evidence) and after[1].count("\n") == evidence.count("\n") + 1
    last = read_evidence(folder / "behaviour.evidence.jsonl")[-1]
    assert (last.n, [c.name for c in last.calls], last.test) == (n + 1, ["restock"], False)
    assert f"Try {n + 1} is in behaviour.evidence.jsonl now; the rules stay as they were.\n" in out


def test_asked_again_it_does_what_it_remembers(learned_service, capsys):
    running, folder, _ = learned_service
    goal = ["goal", "product 2: stock = 5", "product 1: stock = 2", "--config", str(folder)]
    assert main(goal) == 0
    first = re.search(r"imagined [\d,]+ calls and found a way:\n((?:  \d\. .*\n)+)", capsys.readouterr().out)[1]
    assert main([*goal, "--think"]) == 0
    assert f"It remembers a way that got there:\n{first}Nothing was done" in capsys.readouterr().out
    assert main(goal) == 0
    out = capsys.readouterr().out
    assert f"It remembers a way that got there:\n{first}" in out
    assert "Done after 1 try." in out


def test_when_it_is_there_before_the_last_step_it_stops_and_says_so(learned_service, capsys, monkeypatch):
    running, folder, _ = learned_service
    dispatch = running.shop.dispatch

    def both_at_once(method, path, headers, raw):
        answer = dispatch(method, path, headers, raw)
        if method == "POST" and path != "/__reset":
            running.shop.state["product"][1]["stock"], running.shop.state["product"][2]["stock"] = 2, 5
        return answer
    monkeypatch.setattr(running.shop, "dispatch", both_at_once)
    out = folder / "goal.jsonl"
    assert main(["goal", "product 2: stock = 5", "product 1: stock = 2", "--config", str(folder), "--out", str(out)]) == 0
    said = capsys.readouterr().out
    assert "The goal was reached after 1 of the 2 steps, so it stopped there.\nDone after 1 try." in said
    assert len(json.loads(out.read_text().splitlines()[-1])["way"]) == 1


def test_like_that_already(learned_service, capsys):
    running, folder, _ = learned_service
    before = files(folder)
    assert main(["goal", "product 1: stock = 3", "--config", str(folder)]) == 0
    assert "It is like that already, so there is nothing to do.\n" in capsys.readouterr().out
    assert files(folder) == before


def test_it_goes_by_what_it_did_before_and_says_so(learned_service, capsys, tmp_path):
    running, folder, _ = learned_service
    # 5 at once gave 5 twice and then 71, which no rule can explain
    evidence, five = folder / "behaviour.evidence.jsonl", {"name": "restock", "args": {"p": 2, "n": 5}, "caller": 2}
    n = max(t.n for t in read_evidence(evidence))
    with evidence.open("a") as f:
        for k, stock in enumerate((5, 5, 71), 1):
            read = {"after": {"product": {"2": {"price": 5, "stock": stock}}}, "touched": [["product", 2]], "cut": False}
            f.write(json.dumps({"try": n + k, "test": False, "calls": [five], "reads": [read],
                                "outcomes": [{"code": 200, "created": None}]}) + "\n")
    goal = ["goal", "product 2: stock = 71", "--config", str(folder)]
    plan = "  1. restock(p=2, n=5) as user#2 -> 200: product 2: stock 0 -> 71\n"
    assert main([*goal, "--think"]) == 0
    assert plan in capsys.readouterr().out
    # today 5 is just 5 again, so it takes 71
    path = tmp_path / "thoughts.jsonl"
    assert main([*goal, "--out", str(path)]) == 0
    out = capsys.readouterr().out
    assert plan in out and "That didn't get there. It learned from it and thinks again.\n" in out
    assert "Done after 2 tries." in out
    first = next(x for x in map(json.loads, path.read_text().splitlines()) if "try" in x)
    assert first["call"] == five
    assert (first["expected"]["changes"], first["changes"]) == \
        ({"product 2": {"stock": [0, 71]}}, {"product 2": {"stock": [0, 5]}})


def test_no_way(learned_service, capsys):
    running, folder, _ = learned_service
    before = files(folder)
    asked = len(running.shop.requests)
    assert main(["goal", "product 1: price = 5", "--config", str(folder), "--steps", "2", "--experiments", "0"]) == 1
    out = capsys.readouterr().out
    # a call takes any number, and it can't look at them all
    assert "It knows no way within 2 steps: it looked at every call that far, but only with some numbers, " in out
    assert "tried" not in out
    assert not [r for r in running.shop.requests[asked:] if r[0] != "GET" and "reset" not in r[1]]
    assert files(folder) == before


def _never(folder, call):
    """The same evidence without a single one of these calls."""
    path = folder / "behaviour.evidence.jsonl"
    lines = path.read_text().splitlines(keepends=True)
    path.write_text(lines[0] + "".join(x for x in lines[1:] if f'"{call}"' not in x))


def _never_restocked(folder):
    _never(folder, "restock")


def test_when_it_knows_no_way_it_tries_what_it_never_tried(learned_service, capsys):
    running, folder, _ = learned_service
    _never_restocked(folder)
    assert main(["goal", "product 1: stock = 4", "product 2: stock = 5", "--config", str(folder)]) == 0
    out = capsys.readouterr().out
    assert [running.shop.state["product"][p]["stock"] for p in (1, 2)] == [4, 5]
    assert re.search(r"It imagined [\d,]+ calls and knows no way within 3 steps\.\n"
                     r"There are \d+ things it never tried that might open one\. It tries them, the best first:\n", out)
    # a number that the goal names first, to see what it does
    assert "restock(p=1, n=4) as user#2 -> 200: product 1: stock 3 -> 7\nThat is new to it, so it thinks again.\n" in out
    assert ("and found a way:\n  1. restock(p=1, n=1) as user#2 -> 200: product 1: stock 3 -> 4\n"
            "  2. restock(p=2, n=5) as user#2 -> 200: product 2: stock 0 -> 5\n") in out
    assert "What it learned about restock:\n" in out
    assert not WORDS.search(out)


def test_what_an_experiment_got_there_with_it_does_again(learned_service, capsys):
    running, folder, _ = learned_service
    _never_restocked(folder)
    assert main(["goal", "product 2: stock > 0", "--config", str(folder)]) == 0
    out = capsys.readouterr().out
    assert ("restock(p=2, n=1) as user#2 -> 200: product 2: stock 0 -> 1\nThat gets there, so it does just that:\n"
            "  1. restock(p=2, n=1) as user#2 -> 200: product 2: stock 0 -> 1\n") in out
    assert "The app itself says so: product 2: stock > 0.\n" in out


def test_only_thinking_says_what_it_would_try(learned_service, capsys):
    running, folder, _ = learned_service
    _never_restocked(folder)
    asked = len(running.shop.requests)
    goal = ["goal", "product 2: stock = 5", "--config", str(folder), "--think"]
    assert main(goal) == 1
    out = capsys.readouterr().out
    assert "It knows no way within 3 steps: " in out
    assert "Never seen to work on such records: restock. There may be a way with it that FlintAM doesn't know.\n" in out
    assert re.search(r"Without --think it would try what it never tried, first restock\(p=2, n=\d\) as user#\d\.\n", out)
    assert main([*goal, "--experiments", "0"]) == 1
    assert "Without --think" not in capsys.readouterr().out
    assert len(running.shop.requests) == asked


def test_experiments_that_open_nothing(learned_service, capsys):
    running, folder, _ = learned_service
    _never_restocked(folder)
    n = len(read_evidence(folder / "behaviour.evidence.jsonl"))
    assert main(["goal", "product 1: price = 5", "--config", str(folder), "--steps", "1", "--experiments", "2"]) == 1
    out = capsys.readouterr().out
    assert "\n  1. " in out and "\n  2. " in out and "\n  3. " not in out
    assert "It tried 2 things it had never tried, and none opened a way.\n" in out
    assert "Guess: " not in out  # each is told in one line
    assert re.search(r"It could try \d+ more; allow that with --experiments\.\n", out)
    assert len(read_evidence(folder / "behaviour.evidence.jsonl")) == n + 2


def test_an_experiment_names_the_steps_before_it(learned_service, capsys):
    running, folder, _ = learned_service
    _never_restocked(folder)
    assert main(["goal", "product 1: price = 5", "--config", str(folder), "--steps", "2"]) == 1
    assert re.search(r"\n  \d+\. \w+\(.*\) as user#\d, after \w+\(.*\) as user#\d -> \d+: ", capsys.readouterr().out)


def test_not_sure_when_it_couldnt_look_far_enough(learned_service, capsys):
    running, folder, _ = learned_service
    assert main(["goal", "product 1: price = 5", "--config", str(folder), "--think", "--thoughts", "3"]) == 1
    assert ("It isn't sure: 3 thoughts weren't enough to look at every first step. "
            "Raise them with --thoughts, or name the records it may use with --only.\n") in capsys.readouterr().out


@pytest.mark.parametrize("more, thinks", [([], "flint.records.goal.think"), (["--think"], "flint.tool.goal.think_again"),
                                          (["--think"], "flint.tool.goal.believes"), ([], "flint.records.mind._Mind.recall")])
def test_stopped_while_it_thinks_it_says_only_that(learned_service, capsys, monkeypatch, more, thinks):
    running, folder, _ = learned_service

    def stopped(*_, **__):
        raise KeyboardInterrupt
    monkeypatch.setattr(thinks, stopped)
    assert main(["goal", "product 1: price = 5", "--config", str(folder), *more]) == 1
    assert capsys.readouterr().out.endswith("It isn't sure: you stopped it.\n")


def test_only_thinking_touches_nothing(learned_service, capsys):
    running, folder, _ = learned_service
    before = files(folder)
    asked = len(running.shop.requests)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder), "--think"]) == 0
    out = capsys.readouterr().out
    assert "It would do this:\n  1. restock(p=2, n=5) as user#2 -> 200: product 2: stock 0 -> 5\n" in out
    assert "Nothing was done" in out
    assert len(running.shop.requests) == asked
    assert files(folder) == before


def test_only_thinking_needs_no_token_and_no_running_app(learned_service, capsys, tmp_path):
    running, folder, _ = learned_service
    bare = tmp_path / "bare"
    bare.mkdir()
    for name in ("behaviour.flint", "behaviour.evidence.jsonl"):
        shutil.copy(folder / name, bare / name)
    assert main(["goal", "product 2: stock = 5", "--config", str(bare), "--think"]) == 0


TILLS = """
world tills
record user
  role {clerk}
record till
  left int
record bill
  till -> till
  amount int
  paid bool
call fill(till t, int n) as user u
  case n < 1 -> 400
  else -> 200, t.left += n
call pay(bill b) as user u
  case b.paid = false and b.amount < b.till.left -> 200, b.paid = true, b.till.left -= b.amount
  else -> 409
"""


LITTLE = {"user": {1: {"role": "clerk"}}, "till": {1: {"left": 100}},
          "bill": {1: {"till": 1, "amount": 250, "paid": False}, 2: {"till": 1, "amount": 80, "paid": False}}}


def _learned(text, start, folder):
    """The files of a small app in memory after a short lesson."""
    world = parse(text)
    r = learn(MemoryAdapter(world, start), world.schema, world.expects, seed=0, max_calls=40)
    write_rules(r, folder / "behaviour.flint", source=world.schema.world, seed=0)
    write_evidence(r, folder / "behaviour.evidence.jsonl", schema=world.schema)


def test_it_looked_at_everything_when_no_call_takes_a_number(tmp_path, capsys):
    _learned(TILLS[:TILLS.index("call fill")] + TILLS[TILLS.index("call pay"):], LITTLE, tmp_path)
    assert main(["goal", "bill 1: paid = true", "--config", str(tmp_path), "--think"]) == 1
    assert "It knows no way within 3 steps: it looked at everything that far, " in capsys.readouterr().out


def test_only_thinking_finds_the_number_that_is_missing_too(tmp_path, capsys):
    _learned(TILLS, LITTLE, tmp_path)
    out = tmp_path / "thoughts.jsonl"
    assert main(["goal", "bill 1: paid = true", "--config", str(tmp_path), "--think", "--out", str(out)]) == 0
    assert "  1. fill(t=1, n=151) as user#1 -> 200: till 1: left 100 -> 251\n" in capsys.readouterr().out
    lines = [json.loads(x) for x in out.read_text().splitlines()]
    assert len([x for x in lines if "from" in x]) == next(x for x in lines if "imagined" in x)["imagined"]


def test_when_the_app_does_something_else_it_learns_that(learned_service, capsys):
    running, folder, _ = learned_service
    rules, evidence = files(folder)
    running.shop.world = parse(FULL_SHELF)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    out = capsys.readouterr().out
    assert running.shop.state["product"][2]["stock"] == 5
    assert "surprise, 400" in out
    assert "That didn't get there. It learned from it and thinks again.\n" in out
    assert "What it learned about restock:\n" in out
    after = files(folder)
    assert after[1].startswith(evidence)
    new = read_rules(folder / "behaviour.flint")
    assert any(c.code == 400 for c in new.rules("restock").cases)
    assert [r.cases for r in new.calls if r.sig.name != "restock"] == \
        [r.cases for r in parse(rules).calls if r.sig.name != "restock"]
    # what else the rules file says is kept
    for line in (r"-- behaviour\.flint: learned by FlintAM .*", r"-- seed 0, ", r"--   \d+ invented tests? in .*"):
        assert re.findall(line, after[0]) == re.findall(line, rules) != []
    assert not WORDS.search(out)


def _write(rules, call, cases):
    """Give a call other cases in the rules file."""
    text = rules.read_text()
    old = re.search(rf"^call {call}\(.*\n((?:  .*\n)+)", text, re.M)[1]
    rules.write_text(text.replace(old, "".join(f"  {case}\n" for case in cases)))


def test_the_rules_it_learned_nothing_about_stay_word_for_word(learned_service, capsys):
    running, folder, _ = learned_service
    rules = folder / "behaviour.flint"
    made = "p.stock -= qty, new order(status=unpaid, coupon=coupon, items=qty, product=p)"
    # it says the same as the rule there, in other words
    _write(rules, "create_order", ["case qty < 1 -> 400", "case p.stock < qty -> 409", f"else -> 201, {made}"])
    before = read_rules(rules)
    running.shop.world = parse(FULL_SHELF)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    assert "What it learned about restock:\n" in capsys.readouterr().out
    now = read_rules(rules)
    assert [r.sig.name for r in now.calls if r.cases != before.rules(r.sig.name).cases] == ["restock"]
    block = re.search(r"^call create_order\(.*\n((?:  .*\n)+)", rules.read_text(), re.M)[1]
    assert len(re.findall(r"-- seen in tries [\d, ]+ \(\d+ calls?\)\. Rerun: flint replay \d+$", block, re.M)) == 3


def test_a_rule_in_the_file_that_its_memory_contradicts_doesnt_count(learned_service, capsys):
    running, folder, _ = learned_service
    _write(folder / "behaviour.flint", "restock", ["else -> 403"])
    assert main(["goal", "product 2: stock = 5", "--config", str(folder), "--think"]) == 0
    assert "restock(p=2, n=5) as user#2 -> 200" in capsys.readouterr().out


def test_it_thinks_with_the_words_of_the_file(learned_service, capsys):
    running, folder, _ = learned_service
    most = max(dict(c.args)["n"] for t in read_evidence(folder / "behaviour.evidence.jsonl")
               for c, o in zip(t.calls, t.outcomes) if c.name == "restock" and o.code == 200)
    goal = ["goal", f"product 2: stock = {most + 1}", "--config", str(folder), "--think"]
    assert main(goal) == 0
    assert f"n={most + 1})" in capsys.readouterr().out
    # a limit that it never went past fits all it remembers
    _write(folder / "behaviour.flint", "restock", ["case u.role = customer -> 403", f"case n > {most} -> 400", "else -> 200, p.stock += n"])
    assert main(goal) == 0
    out = capsys.readouterr().out
    assert f"n={most + 1})" not in out and out.count("restock(p=2, n=") == 2


def test_the_header_counts_its_calls_and_tries(learned_service, capsys):
    running, folder, _ = learned_service
    head = re.compile(r"^-- seed (\d+), (\d+) calls in (\d+) tries", re.M)
    seed, calls, tries = map(int, head.search(files(folder)[0]).groups())
    running.shop.world = parse(FULL_SHELF)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    now = list(map(int, head.search(files(folder)[0]).groups()))
    assert now[0] == seed and now[1] > calls
    assert now[2] == len(read_evidence(folder / "behaviour.evidence.jsonl")) > tries


def _cant_learn_from(n, evidence):
    """Take out what was read back in try n: it stays in the file, and is skipped."""
    lines = evidence.read_text().splitlines()
    line = json.loads(lines[n])
    assert line.pop("try") == n and line.pop("reads")
    evidence.write_text("\n".join([*lines[:n], json.dumps({"try": n, **line}, separators=(",", ":")), *lines[n + 1:]]) + "\n")


def test_every_try_the_rules_name_shows_what_they_say(learned_service, capsys):
    """Also when the evidence holds tries it can't learn from, which it skips."""
    running, folder, _ = learned_service
    path = folder / "behaviour.evidence.jsonl"
    _cant_learn_from(2, path)
    running.shop.world = parse(FULL_SHELF)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    tries = {t.n: t for t in read_evidence(path)}
    assert len(tries) == len(read_evidence(path))  # no number is used twice
    call = None
    named = 0
    for line in (folder / "behaviour.flint").read_text().splitlines():
        if m := re.match(r"call (\w+)", line):
            call = m[1]
        elif m := re.search(r"seen in tries ([\d, ]+) \(", line):
            for n in m[1].split(", "):
                assert call in [c.name for c in tries[int(n)].calls]
                named += 1
    assert named > 20


def test_two_tries_are_named_one_by_one(learned_service, capsys):
    running, folder, _ = learned_service
    n = len(read_evidence(folder / "behaviour.evidence.jsonl"))
    running.shop.world = parse(FULL_SHELF)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    assert (f"Tries {n + 1} and {n + 2} are in behaviour.evidence.jsonl now; behaviour.flint says what it learned.\n"
            in capsys.readouterr().out)


def test_learning_again_remembers_what_a_goal_taught(learned_service, capsys):
    running, folder, _ = learned_service
    n = len(read_evidence(folder / "behaviour.evidence.jsonl"))
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    capsys.readouterr()
    assert main(["learn", str(folder), "--max-calls", "300"]) == 0
    assert f"in {n + 1} tries from memory" in capsys.readouterr().out


def test_an_app_that_starts_another_way_teaches_nothing(learned_service, capsys, monkeypatch):
    running, folder, _ = learned_service
    before = files(folder)
    reset = running.shop.reset

    def other_start():
        reset()
        running.shop.state["product"][1]["stock"] = 9
    monkeypatch.setattr(running.shop, "reset", other_start)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    assert ("The app no longer starts the way FlintAM remembers it, so nothing of this was kept. "
            f"flint learn {folder} --fresh starts over.\n") in capsys.readouterr().out
    assert files(folder) == before


@pytest.mark.parametrize("name", ["behaviour.evidence.jsonl", "behaviour.flint", "schema.flint", "flint.toml"])
def test_its_own_files_are_no_place_for_everything(learned_service, capsys, name):
    _, folder, _ = learned_service
    before = (folder / name).read_text()
    assert main(["goal", "product 2: stock = 5", "--config", str(folder), "--out", str(folder / "." / name)]) == 2
    assert capsys.readouterr().err == f"flint: --out would write over {name}\n"
    assert (folder / name).read_text() == before


def test_everything_goes_to_a_file(learned_service, capsys, tmp_path):
    running, folder, _ = learned_service
    path = tmp_path / "thoughts.jsonl"
    assert main(["goal", "product 2: stock = 5", "--only", "product 2", "--config", str(folder), "--out", str(path)]) == 0
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert lines[0]["goal"] == ["product 2: stock = 5"]
    assert (lines[0]["only"], lines[0]["steps"], lines[0]["thoughts"]) == (["product 2"], 3, 250_000)
    assert lines[1]["start"]["product"]["2"] == {"price": 5, "stock": 0}
    thoughts = [x for x in lines if "from" in x]
    came_to = next(x for x in lines if "imagined" in x)
    assert len(thoughts) == came_to["imagined"]
    assert (came_to["thinking"], came_to["answer"], "known" in came_to) == (1, "way", False)
    last = thoughts[-1]
    assert last["call"] == {"name": "restock", "args": {"p": 2, "n": 5}, "caller": 2} == came_to["way"][0]
    assert (last["from"], last["code"], last["changes"]) == (0, 200, {"product 2": {"stock": [0, 5]}})
    done = next(x for x in lines if "try" in x)
    assert (done["code"], done["changes"], done["expected"]) == \
        (200, {"product 2": {"stock": [0, 5]}}, {"code": 200, "changes": {"product 2": {"stock": [0, 5]}}})
    assert lines[-1] == {"answer": "done", "tries": 1, "experiments": 0, "way": came_to["way"], "learned": []}
    assert "experiment" not in done


def test_the_file_tells_experiments_from_the_way(learned_service, tmp_path):
    running, folder, _ = learned_service
    _never_restocked(folder)
    path = tmp_path / "thoughts.jsonl"
    assert main(["goal", "product 2: stock = 5", "--config", str(folder), "--out", str(path)]) == 0
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    made = [x for x in lines if "try" in x]
    assert made[0]["experiment"] is True and "experiment" not in made[-1]
    assert lines[0]["experiments"] == 20
    assert lines[-1]["experiments"] == len({x["try"] for x in made if "experiment" in x}) > 0


def test_the_file_says_what_each_step_was_expected_to_do_after_the_one_before(learned_service, tmp_path):
    running, folder, _ = learned_service
    # it filled up product 2 before, when nobody had ordered anything yet
    evidence, fill = folder / "behaviour.evidence.jsonl", {"name": "restock", "args": {"p": 2, "n": 5}, "caller": 2}
    read = {"after": {"product": {"2": {"price": 5, "stock": 5}}}, "touched": [["product", 2]], "cut": False}
    with evidence.open("a") as f:
        f.write(json.dumps({"try": max(t.n for t in read_evidence(evidence)) + 1, "test": False, "calls": [fill],
                            "outcomes": [{"code": 200, "created": None}], "reads": [read]}) + "\n")
    path = tmp_path / "thoughts.jsonl"
    assert main(["goal", "product 1: stock = 2", "product 2: stock = 5", "--config", str(folder), "--out", str(path)]) == 0
    steps = [x for x in map(json.loads, path.read_text().splitlines()) if "try" in x]
    assert [x["call"]["name"] for x in steps] == ["create_order", "restock"]
    assert [x["expected"] for x in steps] == [{"code": x["code"], "changes": x["changes"]} for x in steps]
    assert steps[1]["changes"] == {"product 2": {"stock": [0, 5]}}


def test_the_file_goes_by_what_the_same_steps_did_before(learned_service, tmp_path):
    running, folder, _ = learned_service
    evidence = folder / "behaviour.evidence.jsonl"
    n = max(t.n for t in read_evidence(evidence))
    fill = {"name": "restock", "args": {"p": 2, "n": 5}, "caller": 2}
    order = {"name": "create_order", "args": {"p": 1, "qty": 1, "coupon": False}, "caller": 1}

    def ordered(status):
        made = {"status": status, "coupon": False, "items": 1, "product": 1}
        return {"after": {"order": {"1": made}, "product": {"1": {"price": 10, "stock": 2}}},
                "touched": [["order", 1], ["product", 1]], "cut": False}
    # an order starts unpaid, but once, with product 2 filled up first, it started paid: no rule can say why
    alone = {"test": False, "calls": [order], "outcomes": [{"code": 201, "created": ["order", 1]}], "reads": [ordered("unpaid")]}
    filled = {"after": {"product": {"2": {"price": 5, "stock": 5}}}, "touched": [["product", 2]], "cut": False}
    both = {"test": False, "calls": [fill, order], "outcomes": [{"code": 200, "created": None}, *alone["outcomes"]],
            "reads": [filled, ordered("paid")]}
    with evidence.open("a") as f:
        f.writelines(json.dumps({"try": n + k, **x}) + "\n" for k, x in enumerate([alone, alone, alone, both], 1))
    path = tmp_path / "thoughts.jsonl"
    assert main(["goal", "product 1: stock = 2", "product 2: stock = 5", "--config", str(folder), "--out", str(path)]) == 0
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    step = [x for x in lines if "try" in x][1]
    assert step["expected"]["changes"]["order 1"]["status"] == [None, "paid"]
    assert step["changes"]["order 1"]["status"] == [None, "unpaid"]
    # and the file says that it remembered this way
    assert next(x for x in lines if "imagined" in x)["known"] is True


def test_a_step_on_the_way_that_did_nothing_this_time_is_named(learned_service, capsys):
    running, folder, _ = learned_service
    _never(folder, "cancel")
    assert TRUE.count(", p.stock -= qty") == 1 and "case p.stock >= qty -> 201, new order(" in TRUE
    running.shop.world = parse(TRUE.replace("case p.stock >= qty -> 201, new order(status=unpaid, coupon=coupon, "
                                            "items=qty, product=p), p.stock -= qty", "case p.stock >= qty -> 202"))
    _starts_with(running, {"stock": 3, "price": 11})  # a start it doesn't remember, so there is nothing to compare it with
    assert main(["goal", "product 1: price = 5", "--config", str(folder), "--steps", "2"]) == 1
    assert re.search(r"\n  \d+\. cancel\(o=1\) .*, after create_order\(.*\) as user#\d -> \d+: .*\n"
                     r"create_order\(.*\) as user#\d did nothing this time\. That is new to it, so it thinks again\.\n",
                     capsys.readouterr().out)


def test_a_step_on_the_way_that_did_something_new_is_named(learned_service, capsys):
    running, folder, _ = learned_service
    _never(folder, "ship")
    assert "new order(status=unpaid" in TRUE
    running.shop.world = parse(TRUE.replace("new order(status=unpaid", "new order(status=paid"))  # today it starts paid
    assert main(["goal", "product 1: price = 5", "--config", str(folder), "--steps", "2"]) == 1
    out = capsys.readouterr().out
    assert re.search(r"\n  \d+\. ship\(o=1\) as user#1, after create_order\(.*\) as user#\d -> 403: nothing changes\n"
                     r"create_order\(.*\) as user#\d did something new to it: .*makes order 1 \(status=paid, .*\. "
                     r"It thinks again\.\n", out)


@pytest.mark.parametrize("argv, says", [
    (["goal", "product 2 has 5"], 'a goal is written like this, in quotes: "order 3: status = paid"'),
    (["goal", "product", "2:", "stock", "=", "5"], 'flint: put the goal in quotes: "product 2: stock = 5"\n'),
    (["goal", "product 2: stock == 5"], '"product 2: stock == 5": write it like this: "product 2: stock = 5"\n'),
    (["goal", "product 2: stock = 5", "--only", "product"], "records are written like this: order 3, product 1"),
    (["goal", "product 2: stock = 5", "--steps", "0"], "--steps needs at least 1"),
    (["goal", "product 2: stock = 5", "--thoughts", "0"], "--thoughts needs at least 1"),
    (["goal", "product 2: stock = 5", "--experiments", "-1"], "--experiments can't be below 0"),
])
def test_what_makes_no_sense_is_said_before_anything_is_done(learned_service, capsys, argv, says):
    running, folder, _ = learned_service
    asked = len(running.shop.requests)
    assert main([*argv, "--config", str(folder)]) == 2
    assert says in capsys.readouterr().err
    assert len(running.shop.requests) == asked


def test_a_record_that_isnt_there_is_said(learned_service, capsys):
    running, folder, _ = learned_service
    for think in ([], ["--think"]):
        assert main(["goal", "product 9: stock = 5", "--config", str(folder), *think]) == 2
        assert "there is no product 9 at the start; there are 1 and 2" in capsys.readouterr().err


def test_it_needs_something_learned(served, tmp_path, capsys):
    folder = service_folder(tmp_path, served().url)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 2
    assert f"run flint learn {folder} first" in capsys.readouterr().err


def test_evidence_of_another_schema_is_no_use(learned_service, capsys):
    running, folder, _ = learned_service
    schema = folder / "schema.flint"
    schema.write_text(schema.read_text().replace("  price int\n", ""))
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 2
    assert ("The schema changed since behaviour.evidence.jsonl was written; "
            f"run flint learn {folder} first") in capsys.readouterr().err


def test_nothing_answering_is_said_plainly(learned_service, capsys):
    running, folder, _ = learned_service
    before = files(folder)
    running.close()
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 2
    err = capsys.readouterr().err
    assert "the start of the app at http://127.0.0.1:" in err and "Is it running?" in err
    assert files(folder) == before


# ------------------------------------------------------- what a save must keep

CARDS = """
world cards
record user
  role {member}
record card
  balance int
  frozen bool
record shelf
  goods int
call spend(card c, int n) as user u
  else -> 200, c.balance -= n
call freeze(card c) as user u
  else -> 200, c.frozen = true
expect card.balance >= 0
expect shelf.goods >= 0
"""


def test_a_save_keeps_what_else_the_rules_file_said(tmp_path):
    world = parse(CARDS)
    start = {"user": {1: {"role": "member"}}, "card": {1: {"balance": 7, "frozen": False}},
             "shelf": {n: {"goods": n} for n in range(1, 13)}}  # too many to read around every call
    r = learn(MemoryAdapter(world, start), world.schema, world.expects, seed=3, max_calls=150)
    write_rules(r, tmp_path / "behaviour.flint", source="cards", seed=3)
    write_evidence(r, tmp_path / "behaviour.evidence.jsonl", schema=world.schema)
    old = (tmp_path / "behaviour.flint").read_text()
    assert "broken     expect card.balance >= 0: spend" in old and "-- not checked" in old
    _cant_learn_from(2, tmp_path / "behaviour.evidence.jsonl")

    # it never spent more than 3 at once, so that a card takes no more is news
    changed = parse(CARDS.replace("else -> 200, c.balance -= n", "case n > 3 -> 402\n  else -> 200, c.balance -= n"))
    memory = read_memory(tmp_path / "behaviour.evidence.jsonl")
    p = pursue(MemoryAdapter(changed, start), world.schema, parse_goal(["card 1: balance = 3"], world.schema),
               memory, world.expects)
    assert (p.answer, p.tries, p.learned) == ("done", 2, ("spend",))
    save(p, memory, tmp_path, "cards")
    new = (tmp_path / "behaviour.flint").read_text()
    assert "-> 402" in new and "-> 402" not in old
    for part in (r"--   broken .*", r"-- not checked\n--   .*", r"--   \d+ invented test.*", r"seed 3, ", r"-- the call budget ran out.*"):
        assert re.findall(part, new) == re.findall(part, old), part
    assert parse(new).expects == world.expects


def test_a_surprise_goes_on_naming_the_tries_of_the_file(tmp_path):
    r = orders.run(orders.Signing(fixed=False))
    schema = r.world.schema
    write_rules(r, tmp_path / "behaviour.flint", source="signing", seed=0)
    write_evidence(r, tmp_path / "behaviour.evidence.jsonl", schema=schema)
    _cant_learn_from(2, tmp_path / "behaviour.evidence.jsonl")
    old = (tmp_path / "behaviour.flint").read_text()
    memory = read_memory(tmp_path / "behaviour.evidence.jsonl")
    p = pursue(orders.Signing(fixed=False), schema, parse_goal(["person 1: signed = true"], schema), memory)
    assert p.answer == "done"
    save(replace(p, learned=("sign",)), memory, tmp_path, "signing")  # as if it had learned something
    new = (tmp_path / "behaviour.flint").read_text()
    named = r"--   order .*the other order is try .*"
    assert re.findall(named, new) == re.findall(named, old) != []


def test_rules_that_foresaw_what_happened_stay_as_they_are(learned_service, capsys):
    # the same rules can be worded in more than one way, and new tries can bring up another
    running, folder, _ = learned_service
    rules = (folder / "behaviour.flint").read_text()
    assert main(["goal", "product 1: price = 5", "--config", str(folder)]) == 1
    out = capsys.readouterr().out
    assert "It tried 20 things it had never tried" in out
    assert "What it learned" not in out and out.endswith("the rules stay as they were.\n")
    assert (folder / "behaviour.flint").read_text() == rules


MORE_IN_STOCK = {"stock": 5, "price": 10}


def _starts_with(running, record):
    reset = running.shop.reset

    def fuller():
        reset()
        running.shop.state["product"][1] = dict(record)
    running.shop.reset = fuller
    fuller()


def test_a_start_that_changed_teaches_nothing_wrong(learned_service, capsys):
    running, folder, _ = learned_service
    _starts_with(running, MORE_IN_STOCK)
    assert main(["learn", str(folder), "--max-calls", "200"]) == 0
    rules = (folder / "behaviour.flint").read_text()
    capsys.readouterr()
    assert main(["goal", "product 1: stock = 4", "--config", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "Done after 1 try." in out and "What it learned" not in out
    assert (folder / "behaviour.flint").read_text() == rules


def test_a_call_that_changed_costs_the_others_nothing(learned_service, capsys):
    running, folder, _ = learned_service
    running.shop.world = parse((TINY / "true.flint").read_text().replace("case qty < 1        -> 400", "case qty < 1        -> 422"))
    assert main(["learn", str(folder), "--max-calls", "300"]) == 0
    assert "changed: create_order" in capsys.readouterr().out
    rules = (folder / "behaviour.flint").read_text()
    known = sum(sum(not read.cut or read.outdated for read in t.reads) for t in read_evidence(folder / "behaviour.evidence.jsonl"))
    assert main(["goal", "product 1: price = 5", "--config", str(folder)]) == 1
    out = capsys.readouterr().out
    assert f"Recalled {known} calls" in out
    assert "What it learned" not in out
    assert (folder / "behaviour.flint").read_text() == rules


def test_a_broken_expect_is_said_and_kept(learned_service, capsys):
    running, folder, _ = learned_service
    schema = folder / "schema.flint"
    schema.write_text(schema.read_text() + "\nexpect product.stock >= 0\n")
    assert main(["goal", "product 2: stock = -5", "--config", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "\nBroken: expect product.stock >= 0: restock.\n" in out
    assert out.endswith("behaviour.flint says what it learned.\n")
    lines = [json.loads(line) for line in (folder / "behaviour.evidence.jsonl").read_text().splitlines()]
    first = next(line["try"] for line in lines[1:] if [c["args"].get("n") for c in line["calls"]] == [-5])
    assert f"broken     expect product.stock >= 0: restock (try {first})" in (folder / "behaviour.flint").read_text()
    assert [line["try"] for line in lines[1:] if line.get("broke") == "restock"] == [first]


@pytest.mark.parametrize("calls", ["12", "60"])
def test_the_file_has_the_try_that_was_cut_short_too(learned_service, tmp_path, capsys, calls):
    running, folder, _ = learned_service
    _never_restocked(folder)
    n = max(t.n for t in read_evidence(folder / "behaviour.evidence.jsonl"))
    goal = ["product 1: stock = 2", "product 1: price = 5" if calls == "60" else "product 2: stock = 5"]
    main(["goal", *goal, "--config", str(folder), "--max-calls", calls, "--out", str(tmp_path / "out.jsonl")])
    lines = [json.loads(line) for line in (tmp_path / "out.jsonl").read_text().splitlines()]
    told: dict = {}
    for line in lines:
        if "try" in line:
            told.setdefault(line["try"], []).append((line["call"]["name"], *line["call"]["args"].items(), line["call"]["caller"]))
    kept = [[(c.name, *c.args, c.caller) for c in t.calls] for t in read_evidence(folder / "behaviour.evidence.jsonl") if t.n > n]
    # a try that is the beginning of another one shows nothing new
    assert kept and all(calls in kept or any(calls == k[:len(calls)] for k in kept) for calls in told.values())
    assert kept[-1] in told.values() and len(told) == lines[-1]["tries"]


def test_an_app_that_stops_answering_at_its_first_call_leaves_the_files_as_they_were(learned_service, capsys, monkeypatch):
    running, folder, _ = learned_service
    before = files(folder)
    dispatch = running.shop.dispatch

    def until_then(method, path, *more):
        running.shop.breaks_off = method == "POST" and "reset" not in path
        return dispatch(method, path, *more)
    monkeypatch.setattr(running.shop, "dispatch", until_then)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 1
    out = capsys.readouterr().out
    assert "It isn't sure: the app stopped answering" in out and "The app stays" not in out
    assert files(folder) == before and "behaviour.evidence.jsonl now" not in out


def test_a_file_that_cant_be_written_is_said_before_anything_is_done(learned_service, tmp_path, capsys):
    running, folder, _ = learned_service
    asked = len(running.shop.requests)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder), "--out", str(tmp_path)]) == 2
    assert capsys.readouterr().err == f"flint: can't write {tmp_path}: Is a directory\n"
    assert len(running.shop.requests) == asked


def test_an_app_that_changed_since_keeps_its_memory(learned_service, capsys):
    running, folder, _ = learned_service
    goal = ["goal", "product 2: stock = 5", "--config", str(folder)]
    assert main(goal) == 0
    before, _ = files(folder), capsys.readouterr()
    true = (TINY / "true.flint").read_text()
    running.shop.world = parse(true.replace("-> 200, p.stock += n", "-> 409"))
    assert main(goal) == 1
    out = capsys.readouterr().out
    assert out.endswith("restock no longer does what FlintAM remembered, so nothing of this was kept. "
                        f"flint learn {folder} finds out what changed.\n")
    assert "What it learned" not in out
    rules, evidence = files(folder)
    assert (rules, evidence.replace(',"doubt":true', "")) == before
    assert main(["replay", "--all", "--config", str(folder)]) == 1
    running.shop.world = parse(true)
    assert main(["replay", "--all", "--config", str(folder)]) == 0


def test_flint_learn_looks_first_where_a_goal_saw_a_change(learned_service, capsys):
    running, folder, _ = learned_service
    goal = ["goal", "product 2: stock = 5", "--config", str(folder)]
    assert main(goal) == 0
    rules, evidence = files(folder)
    running.shop.world = parse(FULL_SHELF)  # five at once are too many now
    assert main(goal) == 0
    out = capsys.readouterr().out
    assert "restock no longer does what FlintAM remembered, so nothing of this was kept." in out
    after = files(folder)
    assert after[0] == rules
    marked = [(json.loads(a), json.loads(b)) for a, b in zip(evidence.splitlines(), after[1].splitlines(), strict=True) if a != b]
    assert [{**a, "doubt": True} == b for a, b in marked] == [True]
    assert main(["learn", str(folder), "--max-calls", "300"]) == 0
    assert "changed: restock." in capsys.readouterr().out
    assert "doubt" not in files(folder)[1]
    # what it did now is kept, and remembered
    assert main(goal) == 0
    assert "no longer" not in capsys.readouterr().out
    assert main(goal) == 0
    out = capsys.readouterr().out
    assert "It remembers a way that got there:" in out and "Done after 1 try." in out


def test_a_surprise_it_cant_learn_from_is_said(service_of, capsys):
    folder = service_of(doing.Secret(doing.PARCELS, doing.PACKED), learned_from=MemoryAdapter(doing.PARCELS, doing.PACKED))
    goal = ["goal", "order 1: status = sent", "--config", str(folder)]
    for _ in range(2):  # asked again it is still not learned
        assert main(goal) == 0
        out = capsys.readouterr().out
        assert "with other changes" in out
        assert ("Done after 1 try. The app itself says so: order 1: status = sent.\n"
                "send(p=1) as user#1 did something else than expected. FlintAM didn't learn that, because "
                "an earlier call may have caused it.\n") in out
        assert not WORDS.search(out)


@pytest.fixture
def service_of(served, tmp_path, monkeypatch):
    """A folder with what FlintAM learned from one app, where another one answers."""
    def make(app, learned_from):
        folder = service_folder(tmp_path, served().url)
        result = learn(learned_from, app.schema, seed=0, max_calls=300)
        write_rules(result, folder / "behaviour.flint", source="parcels", seed=0)
        write_evidence(result, folder / "behaviour.evidence.jsonl", app.schema)
        service = goal_command._service
        monkeypatch.setattr(goal_command, "_service", lambda *a: (service(*a)[0], app.schema, (), app))
        return folder
    return make


def test_what_it_leaves_behind_is_said(learned_service, capsys):
    running, folder, _ = learned_service
    left = "The app stays as the last try left it, not as it started.\n"
    for goal, more, code, said in (("product 1: price = 5", ["--experiments", "2", "--steps", "1"], 1, True),
                                   ("product 1: price = 5", ["--experiments", "0", "--steps", "1"], 1, False),  # did nothing
                                   ("product 2: stock = 0", [], 0, False),
                                   ("product 2: stock = 5", [], 0, False)):
        if "2" in more:
            _never_restocked(folder)
        assert main(["goal", goal, "--config", str(folder), *more]) == code
        assert (left in capsys.readouterr().out) == said


def test_the_same_goal_again_adds_nothing(learned_service, capsys):
    running, folder, _ = learned_service
    goal = ["goal", "product 2: stock = 5", "--config", str(folder)]
    assert main(goal) == 0
    kept, _ = files(folder), capsys.readouterr()
    assert main(goal) == 0
    assert capsys.readouterr().out.endswith("It did nothing new, so its memory stays as it was.\n")
    assert files(folder) == kept


def test_what_the_last_time_didnt_show_is_new_again(learned_service, capsys):
    running, folder, _ = learned_service
    # 5 at once gave 5, and then once 71; today it is 5 again
    evidence, five = folder / "behaviour.evidence.jsonl", {"name": "restock", "args": {"p": 2, "n": 5}, "caller": 2}
    n = max(t.n for t in read_evidence(evidence))
    with evidence.open("a") as f:
        for k, stock in enumerate((5, 71), 1):
            read = {"after": {"product": {"2": {"price": 5, "stock": stock}}}, "touched": [["product", 2]], "cut": False}
            f.write(json.dumps({"try": n + k, "test": False, "calls": [five], "reads": [read],
                                "outcomes": [{"code": 200, "created": None}]}) + "\n")
    goal = ["goal", "product 2: stock = 71", "--config", str(folder)]
    assert main(goal) == 0
    assert "Done after 2 tries." in capsys.readouterr().out
    assert main(goal) == 0
    assert "Done after 1 try." in capsys.readouterr().out


def test_the_beginning_of_a_try_it_remembers_is_nothing_new(learned_service, capsys):
    running, folder, _ = learned_service
    order = {"name": "create_order", "args": {"p": 1, "qty": 1, "coupon": True}, "caller": 1}
    evidence = folder / "behaviour.evidence.jsonl"
    begun = [t for t in map(json.loads, evidence.read_text().splitlines()[1:]) if t["calls"][0] == order]
    # the budget ran out in the second one
    assert [(len(t["calls"]) > 1, t["reads"][0]["cut"]) for t in begun] == [(True, False), (False, True)]
    kept = files(folder)
    assert main(["goal", "product 1: stock = 2", "--config", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "  1. create_order(p=1, qty=1, coupon=true) as user#1 -> 201" in out
    assert out.endswith("It did nothing new, so its memory stays as it was.\n")
    assert files(folder) == kept


def test_only_the_tries_that_are_new_are_added(learned_service, capsys):
    running, folder, _ = learned_service
    _never_restocked(folder)
    n = max(t.n for t in read_evidence(folder / "behaviour.evidence.jsonl"))
    assert main(["goal", "product 1: stock = 4", "--config", str(folder)]) == 0
    out = capsys.readouterr().out
    lines = [json.loads(line) for line in (folder / "behaviour.evidence.jsonl").read_text().splitlines()][1:]
    new = [line for line in lines if line["try"] > n]
    assert [line["try"] for line in new] == list(range(n + 1, n + 1 + len(new)))
    seen = [json.dumps({k: v for k, v in line.items() if k != "try"}) for line in lines]
    assert len(set(seen[-len(new):])) == len(new)
    assert f"Tries {n + 1} to {n + len(new)} are in behaviour.evidence.jsonl now" in out


@pytest.mark.parametrize("think", [True, False])
def test_rules_that_cant_be_read_back_dont_stop_it(learned_service, capsys, think):
    # a rule that makes two records is written down and can't be read back
    running, folder, _ = learned_service
    rules = folder / "behaviour.flint"
    text = rules.read_text()
    made = re.search(r", new order\([^)]*\)", text)[0]
    rules.write_text(text.replace(made, made + made, 1))
    assert main(["goal", "product 2: stock = 5", "--config", str(folder), *["--think"] * think]) == 0
    assert ("Nothing was done" if think else "Done after 1 try.") in capsys.readouterr().out


class Store(Remote):
    """The shared memory of one system, in memory."""

    def __init__(self):
        super().__init__(None)
        self.copies = []

    def latest(self):
        return self.copies[-1] if self.copies else None

    def remember(self, rules, episodes):
        self.copies.append(Copy(len(self.copies) + 1, rules, episodes))
        return len(self.copies)


@pytest.fixture
def signed_in(monkeypatch):
    store = Store()
    monkeypatch.setattr("flint.hosted.sync.connect", lambda name, fp: store)
    return store


def test_a_goal_keeps_the_shared_memory_in_step(learned_service, signed_in, tmp_path, capsys):
    running, here, _ = learned_service
    (tmp_path / "b").mkdir()
    there = service_folder(tmp_path / "b", running.url)
    learn_there = ["learn", str(there), "--max-calls", "100", "--private"]
    assert main(["learn", str(here), "--max-calls", "100", "--private"]) == 0
    assert len(signed_in.copies) == 1
    capsys.readouterr()

    assert main(["goal", "product 2: stock = 5", "--config", str(here)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Hosted memory: up to date.\nGoal: ")
    assert out.endswith("Hosted memory: saved as version 2.\n")
    assert main(learn_there) == 0
    assert "Hosted memory: took version 2." in capsys.readouterr().out
    assert len(signed_in.copies) == 3

    assert main(["goal", "product 2: stock = 5", "--config", str(here)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Hosted memory: took version 3.\n")
    assert "It remembers a way that got there:" in out and "saved as" not in out
    assert len(signed_in.copies) == 3


def test_a_new_machine_goes_after_a_goal_with_the_shared_memory(learned_service, signed_in, tmp_path, capsys):
    running, here, _ = learned_service
    assert main(["learn", str(here), "--max-calls", "100", "--private"]) == 0
    (tmp_path / "b").mkdir()
    there = service_folder(tmp_path / "b", running.url)
    capsys.readouterr()
    assert main(["goal", "product 2: stock = 5", "--config", str(there)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Hosted memory: took version 1.\nGoal: ") and "Done after 1 try." in out


@pytest.mark.parametrize("more", ["--local", "--think"])
def test_a_goal_that_stays_here_asks_for_no_shared_memory(learned_service, signed_in, monkeypatch, capsys, more):
    running, folder, _ = learned_service
    monkeypatch.setattr("flint.hosted.sync.connect", lambda name, fp: pytest.fail("asked"))
    assert main(["goal", "product 2: stock = 5", "--config", str(folder), more]) == 0
    assert "Hosted" not in capsys.readouterr().out


def test_not_signed_in_a_goal_says_nothing_about_it(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.setattr("flint.hosted.sync.connect", lambda name, fp: None)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    assert "igned in" not in capsys.readouterr().out


def test_a_memory_kept_by_an_older_version_needs_a_lesson_first(learned_service, capsys):
    # it didn't say from where each try was made, so what those show can be misread
    _, folder, _ = learned_service
    goal = ["goal", "product 2: stock = 5", "--config", str(folder)]
    path = folder / "behaviour.evidence.jsonl"
    head, *tries = path.read_text().splitlines(keepends=True)
    older = {k: v for k, v in json.loads(head).items() if k in ("start", "fingerprint")}
    path.write_text(json.dumps(older) + "\n" + "".join(tries))
    before = files(folder)
    assert main(goal) == 2
    assert capsys.readouterr().err == ("flint: behaviour.evidence.jsonl was written by an older FlintAM; "
                                       f"run flint learn {folder} first\n")
    assert files(folder) == before
    assert main(["learn", str(folder), "--max-calls", "300"]) == 0
    assert main(goal) == 0


@pytest.mark.parametrize("changed", [False, True])
def test_a_full_disk_leaves_the_memory_as_it_was(learned_service, capsys, monkeypatch, changed):
    running, folder, _ = learned_service
    if changed:
        assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
        running.shop.world = parse(FULL_SHELF)
        capsys.readouterr()
    before, names = files(folder), sorted(p.name for p in folder.iterdir())

    def full(path, text, *_, **__):
        with open(path, "w") as f:
            f.write(text[:4096])
        raise OSError(errno.ENOSPC, "No space left on device", str(path))
    monkeypatch.setattr(Path, "write_text", full)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 2
    monkeypatch.undo()
    out = capsys.readouterr()
    assert ("Done after" in out.out, "restock no longer does what" in out.out) == (True, changed)
    assert out.err == "flint: this couldn't be kept in behaviour.evidence.jsonl: No space left on device\n"
    assert files(folder) == before and sorted(p.name for p in folder.iterdir()) == names


@pytest.mark.parametrize("name", ["behaviour.flint", "behaviour.evidence.jsonl"])
def test_a_file_it_cant_write_is_said_before_the_first_call(learned_service, capsys, name):
    running, folder, _ = learned_service
    asked = len(running.shop.requests)
    (folder / name).chmod(0o444)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 2
    assert capsys.readouterr().err == f"flint: {name} can't be written, so nothing of this could be kept\n"
    assert len(running.shop.requests) == asked
    assert main(["goal", "product 2: stock = 5", "--config", str(folder), "--think"]) == 0


@pytest.fixture
def ctrl_c():
    """Ctrl-C as in a terminal, also where the tests run in the background."""
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, before)


def test_ctrl_c_waits_while_it_keeps_what_it_learned(learned_service, capsys, monkeypatch, ctrl_c):
    _, folder, _ = learned_service
    n = len(read_evidence(folder / "behaviour.evidence.jsonl"))

    def pressed(*args, **kw):
        signal.raise_signal(signal.SIGINT)
        return save(*args, **kw)
    monkeypatch.setattr(goal_command, "save", pressed)
    assert main(["goal", "product 2: stock = 5", "--config", str(folder)]) == 0
    assert "Done after 1 try." in capsys.readouterr().out
    assert len(read_evidence(folder / "behaviour.evidence.jsonl")) == n + 1
    with pytest.raises(KeyboardInterrupt):  # and works as ever once that is done
        signal.raise_signal(signal.SIGINT)


def test_a_second_ctrl_c_loses_nothing(learned_service, capsys, monkeypatch, ctrl_c):
    running, folder, _ = learned_service
    n = len(read_evidence(folder / "behaviour.evidence.jsonl"))
    run_try, note_broken = _Mind.run_try, _Mind.note_broken
    made = []

    def stopped_in_the_third(mind, calls, **kw):
        made.append(calls)
        if len(made) == 3:
            signal.raise_signal(signal.SIGINT)
        return run_try(mind, calls, **kw)

    def pressed_again(mind):
        signal.raise_signal(signal.SIGINT)
        return note_broken(mind)
    monkeypatch.setattr(_Mind, "run_try", stopped_in_the_third)
    monkeypatch.setattr(_Mind, "note_broken", pressed_again)
    assert main(["goal", "product 1: price = 5", "--config", str(folder)]) == 1
    assert "It isn't sure: you stopped it." in capsys.readouterr().out
    assert len(made) == 3
    assert len(read_evidence(folder / "behaviour.evidence.jsonl")) > n
