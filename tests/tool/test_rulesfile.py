import re
from collections import Counter
from pathlib import Path

import pytest

from flint.adapters.memory import MemoryAdapter
from flint.records.lang import parse
from flint.records.mind import learn
from flint.records.rules import Case, World
from flint.tool.replay import replay, replay_all
from flint.tool.rulesfile import (
    learned_from,
    read_evidence,
    read_rules,
    unexplained_line,
    write_evidence,
    write_rules,
)

SHOP = (Path(__file__).parents[1] / "records" / "fixtures" / "shop.flint").read_text()
START = {
    "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
    "product": {1: {"stock": 3, "price": 10}},
    "order": {},
}
CRASHING = SHOP.replace("  case o.status != unpaid -> 409\n", "  case o.status = paid -> 500\n"
                        "  case o.status != unpaid -> 409\n")


def run(text, seed=0, max_calls=500):
    world = parse(text)
    return world, learn(MemoryAdapter(world, START), world.schema, seed=seed, max_calls=max_calls)


@pytest.fixture(scope="module")
def shop():
    return run(SHOP)


@pytest.fixture(scope="module")
def crashing():
    return run(CRASHING, max_calls=300)


def write(result, tmp_path, name="behaviour.flint", seed=0):
    path = tmp_path / name
    write_rules(result, path, source="memory (shop)", seed=seed)
    return path


def test_rules_file_reads_back(shop, tmp_path):
    _, result = shop
    assert read_rules(write(result, tmp_path)) == result.world


def test_every_case_has_evidence_note(shop, tmp_path):
    _, result = shop
    text = write(result, tmp_path).read_text()
    for rules in result.world.calls:
        block = text.split(f"call {rules.sig.name}(")[1].split("\ncall ")[0]
        cases = [l for l in block.splitlines() if l.strip().startswith(("case", "else"))]
        assert len(cases) == len(rules.cases)
    assert re.search(r"-- seen in tries \d+(, \d+)* \(\d+ calls?\)\. Rerun: flint replay \d+", text)
    # every case line is followed by a note line
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith(("case", "else")):
            assert lines[i + 1].strip().startswith("--"), line


def test_header_and_wording(shop, tmp_path):
    _, result = shop
    text = write(result, tmp_path).read_text()
    assert text.startswith("-- behaviour.flint: learned by FlintAM ")
    assert "from memory (shop)" in text
    assert "Rerun: flint learn --seed 0" in text
    assert f"{result.calls} calls in {len(result.tries)} tries" in text
    assert not re.search(r"verify|audit|trust|confidence|provenance", text, re.I)
    assert ("budget ran out" in text) == result.budget_spent
    assert re.search(r"20\d\d-\d\d-\d\d", text) is None  # no date by default


def test_date_only_when_asked(shop, tmp_path):
    _, result = shop
    path = tmp_path / "b.flint"
    write_rules(result, path, source="x", seed=0, date="2026-12-10")
    assert "2026-12-10" in path.read_text()
    assert read_rules(path) == result.world


def test_budget_spent_header(shop, tmp_path):
    from dataclasses import replace
    _, result = shop
    text = write(replace(result, budget_spent=True), tmp_path).read_text()
    assert "-- the call budget ran out before learning finished" in text


def test_surprises_listed(crashing, tmp_path):
    _, result = crashing
    text = write(result, tmp_path).read_text()
    assert "-- surprises" in text
    crash = [s for s in result.surprises if s.kind == "crash"][0]
    assert re.search(rf"crash\s+pay: .*Rerun: flint replay {crash.try_n}", text)
    assert "surprise: crash" in text
    assert "-- tests" in text
    assert read_rules(tmp_path / "behaviour.flint") == result.world


def test_start_broken_has_no_rerun(shop, tmp_path):
    from dataclasses import replace
    from flint.records.mind import Surprise
    _, result = shop
    s = Surprise("broken", "(start)", "expect product.stock >= 0: at the start", 0, 0)
    text = write(replace(result, surprises=[s]), tmp_path).read_text()
    line = [l for l in text.splitlines() if "broken" in l and "at the start" in l][0]
    assert "Rerun" not in line


def test_inferred_case_says_not_seen_yet(shop, tmp_path):
    from dataclasses import replace
    _, result = shop
    name = result.world.calls[0].sig.name
    ld = result.learned[name]
    bare = replace(ld, support={})
    text = write(replace(result, learned={**result.learned, name: bare}), tmp_path).read_text()
    assert "-- not seen yet" in text


def test_tries_that_the_rules_get_wrong_are_named_under_their_call(shop, tmp_path):
    from dataclasses import replace
    _, result = shop
    assert "not explained" not in write(result, tmp_path).read_text()
    # by these rules only an unpaid order can be cancelled, and nothing goes back on the shelf
    rules = parse(SHOP.replace("case o.status in {paid, unpaid} -> 200, o.status = cancelled, o.product.stock += o.items",
                               "case o.status = unpaid -> 200, o.status = cancelled"))
    assert rules.rules("cancel") != parse(SHOP).rules("cancel")
    text = write(replace(result, world=rules), tmp_path).read_text()
    [block] = [b for b in text.split("\n\n") if b.startswith("call cancel(")]
    assert text.count("not explained") == block.count("not explained") == 2

    def tries(status):
        ts = [t for t in result.transitions if t.call.name == "cancel" and t.code == 200
              and t.before["order"][dict(t.call.args)["o"]]["status"] == status]
        ns = sorted({t.try_n for t in ts})
        assert len(ns) > 1
        return f"tries {', '.join(map(str, ns))} ({len(ts)} calls). Rerun: flint replay {ns[0]}"
    assert block.splitlines()[-2:] == [f"  -- not explained by these rules: 200 in {tries('paid')}",
                                       f"  -- not explained by these rules: 200 with other changes in {tries('unpaid')}"]
    assert read_rules(tmp_path / "behaviour.flint") == rules


def test_the_calls_it_gets_wrong_most_are_named(shop):
    from dataclasses import replace
    _, result = shop
    ts = learned_from(result)
    assert unexplained_line(result.world, ts) == ""

    def wrong_about(*names, ts=ts):
        calls = tuple(replace(r, cases=(Case((), 418),)) if r.sig.name in names else r for r in result.world.calls)
        return unexplained_line(replace(result.world, calls=calls), ts)
    seen = Counter(t.call.name for t in ts)
    (a, x), (b, y), (c, z), *rest = sorted(seen.items(), key=lambda s: (-s[1], s[0]))
    assert wrong_about(b) == f"{y} of {y} {b} calls"
    assert wrong_about(b, ts=[next(t for t in ts if t.call.name == b)]) == f"1 of 1 {b} call"
    assert wrong_about(a, b) == f"{x} of {x} {a} calls and {y} of {y} {b} calls"
    assert wrong_about(*seen) == (f"{x} of {x} {a} calls, {y} of {y} {b} calls, {z} of {z} {c} calls "
                                  f"and {sum(n for _, n in rest)} more")


def test_file_is_byte_identical_for_same_seed(shop, tmp_path):
    _, a = shop
    _, b = run(SHOP)
    assert write(a, tmp_path, "a.flint").read_bytes() == write(b, tmp_path, "b.flint").read_bytes()
    write_evidence(a, tmp_path / "a.jsonl")
    write_evidence(b, tmp_path / "b.jsonl")
    assert (tmp_path / "a.jsonl").read_bytes() == (tmp_path / "b.jsonl").read_bytes()


def test_evidence_round_trip(shop, tmp_path):
    _, result = shop
    path = tmp_path / "e.jsonl"
    write_evidence(result, path)
    tries = read_evidence(path)
    assert [t.n for t in tries] == [t.n for t in result.tries]
    for got, want in zip(tries, result.tries):
        assert got.calls == want.calls
        assert [(o.code, o.created) for o in got.outcomes] == [(o.code, o.created) for o in want.outcomes]
        assert all(o.body is None for o in got.outcomes)
    assert {t.n for t in tries if t.test} == set(result.tests)
    text = path.read_text()
    assert "body" not in text and "header" not in text


def test_replay_matches_on_same_system(shop, tmp_path):
    world, result = shop
    path = tmp_path / "e.jsonl"
    write_evidence(result, path)
    tries = read_evidence(path)
    adapter = MemoryAdapter(world, START)
    results = replay_all(adapter, tries)
    assert set(results) == {t.n for t in tries}
    assert all(results.values())
    steps = replay(adapter, tries[-1])
    assert len(steps) == len(tries[-1].calls)
    assert all(exp.code == got.code for _, exp, got in steps)


def test_replay_shows_change(shop, tmp_path):
    world, result = shop
    path = tmp_path / "e.jsonl"
    write_evidence(result, path)
    tries = read_evidence(path)
    changed = parse(SHOP.replace("  case o.status != unpaid -> 409\n", "  case o.status = paid -> 500\n"
                                 "  case o.status != unpaid -> 409\n"))
    results = replay_all(MemoryAdapter(changed, START), tries)
    assert not all(results.values())
    bad = next(t for t in tries if not results[t.n])
    diffs = [(c, e, g) for c, e, g in replay(MemoryAdapter(changed, START), bad) if (e.code, g.code) and e.code != g.code]
    assert diffs


def test_replay_counts_missing_outcomes_as_mismatches(shop):
    from flint.tool.rulesfile import Try
    world, result = shop
    t = next(t for t in result.tries if len(t.calls) >= 2)
    short = Try(t.n, list(t.calls), list(t.outcomes[:-1]))
    steps = replay(MemoryAdapter(world, START), short)
    assert len(steps) == len(t.calls)
    assert steps[-1][1] is None
    assert replay_all(MemoryAdapter(world, START), [short]) == {t.n: False}
    extra = Try(t.n, list(t.calls[:-1]), list(t.outcomes))
    assert replay_all(MemoryAdapter(world, START), [extra]) == {t.n: False}


def test_evidence_keeps_the_start(shop, tmp_path):
    from flint.tool.rulesfile import read_start
    _, result = shop
    write_evidence(result, tmp_path / "e.jsonl")
    assert read_start(tmp_path / "e.jsonl") == result.start
    assert [t.n for t in read_evidence(tmp_path / "e.jsonl")] == [t.n for t in result.tries]
