import json
from dataclasses import replace
from pathlib import Path

import pytest

from flint.adapters.base import NoAnswer
from flint.adapters.memory import MemoryAdapter
from flint.bench.services.shop.app import seed
from flint.records import mind
from flint.records.goal import believes
from flint.records.lang import format_world, parse
from flint.records.memory import Memory, read_memory, transitions
from flint.records.mind import learn
from flint.records.schema import Call, Outcome
from flint.records.enumerate import small_states
from flint.tool.rulesfile import write_evidence
from test_goal_doing import call, go, remember  # noqa: F401 (a fixture)
from test_learn import ALL_RENEWED, LOANS, RENEWED, loans, told
from test_mind import bindings, same

SERVICES = Path(__file__).parents[2] / "src" / "flint" / "bench" / "services"
TRUE = (SERVICES / "shop" / "true.flint").read_text()
START = {typ: {row["id"]: {k.removesuffix("_id"): v for k, v in row.items() if k != "id"}
               for row in rows} for typ, rows in seed().items()}
CHANGED = TRUE.replace("case o.status = paid       -> 200, o.status = shipped",
                       "case o.status = unpaid     -> 200, o.status = shipped")


def _run(text, memory=None, max_calls=1000, start=START, say=lambda s: None):
    world = parse(text)
    return learn(MemoryAdapter(world, start), world.schema, seed=0, max_calls=max_calls,
                 memory=memory, say=say)


def _memory(result, tmp_path, name="e.jsonl") -> Memory:
    path = tmp_path / name
    write_evidence(result, path, schema=parse(TRUE).schema)
    return read_memory(path)


def match(world) -> float:
    """The share of small states and calls where `world` does what the true shop does."""
    true = parse(TRUE)
    ok = total = 0
    for state in small_states(true.schema, START, max_states=100):
        for sig in true.schema.calls:
            for call in bindings(sig, state, sorted(state["user"])):
                total += 1
                ok += same(true, world, state, call)
    return ok / total


@pytest.fixture(scope="module")
def first(tmp_path_factory):
    result = _run(TRUE)
    return result, _memory(result, tmp_path_factory.mktemp("m"))


def test_second_run_is_cheap(first):
    r1, mem = first
    r2 = _run(TRUE, memory=mem)
    assert r2.recalled == len([t for k, t in enumerate(r1.transitions) if k not in r1.cut])
    # the start and the check bring every remembered rule back in use; the calls after them
    # go to what run 1 left open
    assert 0 < r2.check_calls <= 0.2 * r1.calls, (r1.calls, r2.check_calls)
    assert match(r2.world) >= match(r1.world)
    assert r2.changed == frozenset()


def test_a_changed_rule_is_relearned(first):
    assert CHANGED != TRUE
    _, mem = first
    r2 = _run(CHANGED, memory=mem)
    assert "ship" in r2.changed
    ship = format_world(r2.world)
    assert "o.status = unpaid" in ship[ship.index("call ship"):ship.index("call ship") + 300]


def test_memory_is_deterministic(first):
    _, mem = first
    assert format_world(_run(TRUE, memory=mem).world) == format_world(_run(TRUE, memory=mem).world)


def test_tries_from_memory_come_first_and_are_kept(first, tmp_path):
    r1, mem = first
    r2 = _run(TRUE, memory=mem)
    learnable = [e for e in mem.episodes if e.learnable]
    assert [t.n for t in r2.tries] == list(range(1, len(r2.tries) + 1))
    assert [t.calls for t in r2.tries[:len(learnable)]] == [list(e.calls) for e in learnable]
    again = _memory(r2, tmp_path)
    assert len(again.episodes) == len(r2.tries)


def test_a_start_with_fewer_records_changes_nothing(first):
    _, mem = first
    fewer = {typ: dict(list(recs.items())[:1]) if typ != "user" else recs
             for typ, recs in START.items()}
    r2 = _run(TRUE, memory=mem, start=fewer)
    assert r2.stopped is None


def test_a_call_no_longer_in_the_schema_is_ignored(first):
    _, mem = first
    gone = [replace(e, calls=e.calls[:-1] + (Call("no_such_call", (), 1),))
            if e.calls and e.calls[-1].name == "restock" else e for e in mem.episodes]
    r2 = _run(TRUE, memory=replace(mem, episodes=tuple(gone)))
    assert all(t.call.name != "no_such_call" for t in r2.transitions)


def test_a_check_cut_short_keeps_the_remembered_rules(first):
    r1, mem = first
    lines = []
    r2 = _run(TRUE, memory=mem, max_calls=40, say=lines.append)
    # the few new tries can still tell a rule another way
    assert match(r2.world) > 0.99 * match(r1.world) > match(_run(TRUE, max_calls=40).world)
    assert any("check" in line and "cut short" in line for line in lines)


@pytest.fixture(scope="module")
def oversold(tmp_path_factory):
    """A shop that sells more than it has, and what a lesson there remembers: the try that broke the expect."""
    buggy = TRUE.replace("case p.stock >= qty        ->", "case qty >= 1              ->")
    assert buggy != TRUE
    world = parse(buggy)
    r = learn(MemoryAdapter(world, START), world.schema, world.expects, seed=1, max_calls=1000)
    assert any(s.kind == "broken" for s in r.surprises)
    mem = _memory(r, tmp_path_factory.mktemp("oversold"))
    assert any(e.broke for e in mem.episodes)
    return world, mem


def test_a_fixed_broken_expect_is_seen_as_a_change(oversold):
    _, mem = oversold
    fixed = parse(TRUE)
    r2 = learn(MemoryAdapter(fixed, START), fixed.schema, fixed.expects, seed=0, max_calls=300,
               memory=mem)
    assert "create_order" in r2.changed


class BusyOnce(MemoryAdapter):
    """Its first call of this name can't be answered just now."""

    def __init__(self, world, start, name, code=503):
        super().__init__(world, start)
        self.name, self.code = name, code

    def call(self, c):
        if c.name == self.name:
            self.name = None
            self.calls_made += 1
            return Outcome(self.code)
        return super().call(c)


def test_an_answer_about_now_doesnt_mean_that_a_remembered_call_changed(first):
    result, memory = first
    world, said = parse(TRUE), []
    again = learn(BusyOnce(world, START, "ship"), world.schema, seed=0, max_calls=300, memory=memory, say=said.append)
    assert sum(s.startswith("ship answered 503, which it never did before, so FlintAM makes try ") for s in said) == 1
    assert not again.changed and not again.outdated
    assert again.world.rules("ship") == result.world.rules("ship")
    assert 503 not in {t.code for t in again.transitions}
    # one that goes on answering so did change
    full = parse(TRUE.replace("-> 200, o.status = shipped", "-> 429"))
    assert learn(MemoryAdapter(full, START), world.schema, seed=0, max_calls=300, memory=memory).changed == {"ship"}


class StopsAt(MemoryAdapter):
    """Goes away after so many calls and reads."""

    def __init__(self, world, start, at):
        super().__init__(world, start)
        self.at = at

    def _there(self):
        if self.calls_made >= self.at:
            raise NoAnswer("no answer")

    def call(self, c):
        self._there()
        return super().call(c)

    def read(self, ref):
        self._there()
        return super().read(ref)


def test_an_app_that_goes_away_during_the_check_takes_no_surprise_with_it(oversold, tmp_path):
    world, mem = oversold
    r2 = learn(StopsAt(world, START, at=17), world.schema, world.expects, seed=0, max_calls=1000, memory=mem)
    assert r2.stopped == "no answer" and len(r2.transitions) > r2.recalled
    broke = [e.try_n for e in mem.episodes if e.broke]
    assert broke and [e.try_n for e in _memory(r2, tmp_path).episodes if e.broke] == broke


def test_only_a_start_without_any_of_its_records_stops_a_lesson(first):
    _, mem = first
    for start, unread in ((START, False), ({**START, "order": {}}, False),
                          ({**START, "product": {}, "order": {}, "coupon": {}}, True), ({}, True)):
        r = _run(TRUE, memory=mem, start=start, max_calls=60)
        assert (r.unread is not None, r.saw_nothing) == (unread, unread)
    # nothing was there the last time either
    assert _run(TRUE, memory=Memory(mem.fingerprint, {typ: {} for typ in START}, ()), max_calls=60).unread is None


FULLER = {**START, "product": {**START["product"], 1: {"stock": 8, "active": True}}}
# an order for less than one is answered with another code, and that is all
RECODED = TRUE.replace("case qty < 1               -> 400", "case qty < 1               -> 422")


@pytest.fixture(scope="module")
def fuller(first, tmp_path_factory):
    """The app was learned again after it began with more in stock."""
    folder = tmp_path_factory.mktemp("fuller")
    return _memory(_run(TRUE, memory=first[1], start=FULLER, max_calls=100), folder), folder / "e.jsonl"


@pytest.fixture(scope="module")
def recoded(first, tmp_path_factory):
    """The app was learned again after one of its calls changed."""
    assert RECODED != TRUE
    result = _run(RECODED, memory=first[1], max_calls=400)
    return result, _memory(result, tmp_path_factory.mktemp("recoded"))


def _began(memory):
    out = {}
    for t in transitions(memory):
        out.setdefault(t.try_n, t.before)
    return out


def test_a_try_keeps_the_start_it_was_made_from(first, fuller):
    (r1, _), (again, _) = first, fuller
    assert again.start == FULLER
    began = _began(again)
    assert all(state == (START if n <= len(r1.tries) else FULLER) for n, state in began.items())
    assert set(began) > set(range(1, len(r1.tries)))
    # so nothing seems to have happened that didn't
    assert match(believes(parse(TRUE).schema, again).world) >= match(r1.world)


def test_only_what_began_differently_is_written_down(first, fuller, tmp_path):
    write_evidence(first[0], tmp_path / "e.jsonl", schema=parse(TRUE).schema)
    assert '"from"' not in (tmp_path / "e.jsonl").read_text()
    lines = [json.loads(line) for line in fuller[1].read_text().splitlines()]
    assert lines[1]["from"] == {"product": {"1": {"stock": 5, "active": True}}}
    assert "from" not in lines[0] and "from" not in lines[-1]


def test_a_try_goes_on_keeping_its_own_start(first, fuller, tmp_path):
    other = {**START, "coupon": {1: START["coupon"][1], 5: {"uses_left": 1}}}
    began = _began(_memory(_run(TRUE, memory=fuller[0], start=other, max_calls=60), tmp_path))
    assert began[1] == START and began[len(first[0].tries) + 1] == FULLER and began[max(began)] == other


def test_a_changed_call_doesnt_hide_the_calls_after_it(recoded):
    result, again = recoded
    assert result.changed == {"create_order"}
    assert len(transitions(again)) == len(result.transitions) - len(result.cut - result.outdated)
    beliefs = believes(parse(TRUE).schema, again)
    for name in ("pay", "ship", "cancel", "refund"):  # what comes after an order
        assert beliefs.world.rules(name).cases == result.world.rules(name).cases
    # what the changed call did before is not learned from
    none = [Call("create_order", (("p", p), ("qty", 0)), 1) for p in (1, 2)]
    assert {code for call in none for _, code, *_ in beliefs.follow([call])} == {422}


def test_learning_again_goes_by_a_try_up_to_the_changed_call(recoded):
    _, again = recoded
    known = sum(next((k for k, read in enumerate(ep.reads) if read.cut), len(ep.reads)) for ep in again.episodes if ep.learnable)
    assert _run(RECODED, memory=again, max_calls=30).recalled == known


def test_a_try_in_doubt_is_made_again_first(first):
    # more than two at once are refused now, and one remembered try alone shows it
    _, mem = first
    restock = "case n < 1                 -> 400\n  else                       -> 200, p.stock += n"
    fewer = TRUE.replace(restock, "case n < 1 -> 400\n  case n > 2 -> 409\n  else -> 200, p.stock += n")
    assert fewer != TRUE
    [shows] = [ep for ep in mem.episodes if any(
        c.name == "restock" and dict(c.args)["n"] > 2 and o.code == 200 for c, o in zip(ep.calls, ep.outcomes))]
    doubted = replace(mem, episodes=tuple(replace(ep, doubt=ep is shows) for ep in mem.episodes))
    assert _run(fewer, memory=mem, max_calls=60).changed == frozenset()
    assert _run(fewer, memory=doubted, max_calls=60).changed == {"restock"}
    said = []
    assert _run(TRUE, memory=doubted, max_calls=60, say=said.append).changed == frozenset()
    made = [line for line in said if line.startswith("Guess: ")][:len(shows.calls)]
    assert all(f"Trying {c.name} on " in line for c, line in zip(shows.calls, made, strict=True))


def test_another_lesson_keeps_what_came_after_a_changed_call(recoded, tmp_path):
    _, before = recoded
    result = _run(RECODED, memory=before, max_calls=60)
    after = _memory(result, tmp_path)
    assert result.changed == frozenset() and any(read.outdated for ep in before.episodes for read in ep.reads)
    assert [(ep.calls, ep.reads) for ep in after.episodes[:len(before.episodes)]] == [(ep.calls, ep.reads) for ep in before.episodes]


def test_a_try_whose_first_call_changed_keeps_its_own_start(first, tmp_path):
    _, mem = first
    ep = next(ep for ep in mem.episodes if len(ep.calls) > 1)
    gone = replace(ep, start=FULLER, reads=(replace(ep.reads[0], cut=True, outdated=True), *ep.reads[1:]))
    after = _memory(_run(TRUE, memory=replace(mem, episodes=(gone, *mem.episodes)), max_calls=60), tmp_path)
    assert (after.episodes[0].start, after.episodes[0].reads) == (FULLER, gone.reads)


def test_what_a_draft_leaves_over_is_told_again_in_the_end(remember, monkeypatch):  # noqa: F811
    """While it explores, its rules are drafts. What it says in the end explains every call it can."""
    app = MemoryAdapter(parse(LOANS), loans())
    memory = remember(app, [[call("renew", row[-1], l=n)] for n, row in enumerate(RENEWED, 1)])
    real, drafts = mind.learn_call, []
    monkeypatch.setattr(mind, "learn_call", lambda sig, ts, schema, draft: drafts.append(draft) or real(sig, ts, schema, draft))
    result = learn(app, app.schema, memory=memory, max_calls=18)  # just enough to read the start
    assert result.recalled == len(result.transitions) == len(RENEWED)
    assert told(result.learned["renew"]) == ALL_RENEWED
    assert result.world.rules("renew") == result.learned["renew"].rules
    assert drafts[-1:] == [False] and all(drafts[:-1])


def test_a_goal_goes_by_rules_that_explain_what_it_saw(remember):  # noqa: F811
    """Loan 15 was never asked for. Told once, the rules leave three refusals over and say it works."""
    app = MemoryAdapter(parse(LOANS), loans([*RENEWED, ("open", "out", 2, None, 1)]))
    memory = remember(app, [[call("renew", row[-1], l=n)] for n, row in enumerate(RENEWED, 1)])
    p = go(app, memory, "loan 15: renewals = 3", experiments=0)
    assert (p.answer, p.tries) == ("none", 0)
