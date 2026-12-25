"""Replaying a try compares the records too, and follows records whose ids change."""

import dataclasses

import pytest

from flint.adapters.memory import MemoryAdapter
from flint.records.lang import parse
from flint.records.mind import learn
from flint.records.schema import Outcome
from flint.tool.diff import diff
from flint.tool.replay import matches, replay, replay_all
from flint.tool.rulesfile import read_evidence, write_evidence

from toolworlds import SHOP, START

CANCEL = "-> 200, o.status = cancelled, o.product.stock += o.items"
assert SHOP.count(CANCEL) == 1
KEEPS_STOCK = SHOP.replace(CANCEL, "-> 200, o.status = cancelled")  # the same answer, another record


class FreshIds(MemoryAdapter):
    """Gives every new record an id never used before, across resets too, as a
    service does whose ids are made from the time."""

    def __init__(self, world, start):
        super().__init__(world, start)
        self.next = 1000

    def call(self, c):
        out = super().call(c)
        if out.created is None:
            return out
        typ, rid = out.created
        self.next += 1
        self.state[typ][self.next] = self.state[typ].pop(rid)
        return dataclasses.replace(out, created=(typ, self.next))


# every order gets a slip, which no answer names
SLIPS = SHOP.replace("record order\n", "record slip\n  used bool\nrecord order\n  slip -> slip\n")
assert SLIPS != SHOP


class Slips(FreshIds):
    def __init__(self, world, start, wrong=False):
        super().__init__(world, start | {"slip": {1: {"used": False}}})
        self.wrong = wrong  # hand out the slip that was already there instead of a new one

    def call(self, c):
        out = super().call(c)
        if out.created is not None:
            self.next += 1
            self.state["slip"][self.next] = {"used": False}
            self.state["order"][out.created[1]]["slip"] = 1 if self.wrong else self.next
        return out


class Guarded(MemoryAdapter):
    """Refuses the same call twice within a second, as some services do
    against double clicks. `thinks` is the time the caller takes before each
    call; the test's clock counts it, and the pauses."""

    def __init__(self, world, start, clock, thinks):
        super().__init__(world, start)
        self.clock, self.thinks, self.last = clock, thinks, {}

    def reset(self):
        super().reset()
        self.last = {}

    def call(self, c):
        self.clock.append(self.thinks)
        now = sum(self.clock)
        if now - self.last.get(c.name, -9) < 1:
            return Outcome(429, None, None)
        self.last[c.name] = now
        return super().call(c)


def recorded(adapter, world, tmp_path):
    result = learn(adapter, world.schema, seed=0, max_calls=500)
    write_evidence(result, tmp_path / "e.jsonl", world.schema)
    return result, read_evidence(tmp_path / "e.jsonl")


@pytest.fixture
def shop(tmp_path):
    world = parse(SHOP)
    return world, *recorded(MemoryAdapter(world, START), world, tmp_path)


def test_same_system_matches_with_its_records(shop):
    world, _, tries = shop
    assert any(t.reads for t in tries)
    assert all(replay_all(MemoryAdapter(world, START), tries).values())


def test_a_changed_record_behind_the_same_answer_is_a_mismatch(shop):
    _, _, tries = shop
    results = replay_all(MemoryAdapter(parse(KEEPS_STOCK), START), tries)
    assert not all(results.values())


def test_the_step_that_changed_the_record_is_the_one_named(shop):
    """Not the calls after it, which only find the record already different."""
    _, _, tries = shop
    system = MemoryAdapter(parse(KEEPS_STOCK), START)
    for t in tries:
        named = [s.call.name for s in replay(system, t) if s.records]
        assert named in ([], ["cancel"])


def test_diff_shows_the_changed_record(shop):
    world, result, tries = shop
    r = diff(MemoryAdapter(parse(KEEPS_STOCK), START), result.world, tries, world.schema)
    assert not r.same
    assert {name for name, _, _, _ in r.changed} == {"cancel"}
    (name, change, try_n), = r.records
    assert name == "cancel" and change.type == "product" and change.field == "stock"
    assert change.was != change.now and try_n in r.mismatched


def test_ids_that_change_from_run_to_run_are_followed(tmp_path):
    world = parse(SHOP)
    system = FreshIds(world, START)
    _, tries = recorded(system, world, tmp_path)
    made = [t for t in tries if len(t.calls) > 1 and t.outcomes[0].created]
    assert made  # tries that use a record they made
    assert all(replay_all(system, tries).values())


def test_a_change_shows_when_ids_change(tmp_path):
    world = parse(SHOP)
    result, tries = recorded(FreshIds(world, START), world, tmp_path)
    r = diff(FreshIds(parse(KEEPS_STOCK), START), result.world, tries, world.schema)
    assert {name for name, _, _ in r.records} == {"cancel"}


def test_a_field_that_points_to_a_new_record_nobody_named_is_followed(tmp_path):
    world = parse(SLIPS)
    _, tries = recorded(Slips(world, START), world, tmp_path)
    assert any(o.created for t in tries for o in t.outcomes)
    assert all(replay_all(Slips(world, START), tries).values())  # the same ids again
    later = Slips(world, START)
    later.next = 5000  # as if made at another time
    assert all(replay_all(later, tries).values())


def test_a_field_that_points_to_an_old_record_instead_of_a_new_one_is_a_change(tmp_path):
    world = parse(SLIPS)
    _, tries = recorded(Slips(world, START), world, tmp_path)
    changed = {(s.call.name, ch.type, ch.field) for t in tries
               for s in replay(Slips(world, START, wrong=True), t) for ch in s.records}
    assert changed == {("create_order", "order", "slip")}


def test_a_service_that_refuses_the_same_call_twice_in_a_second_has_not_changed(tmp_path, monkeypatch):
    """Learning thinks between its calls, and replaying doesn't."""
    world, clock = parse(SHOP), []
    result, tries = recorded(Guarded(world, START, clock, thinks=5), world, tmp_path)
    fast = Guarded(world, START, clock, thinks=0.01)
    refused = [t.n for t in tries if not matches(t, replay(fast, t))]
    assert refused  # tries that differ when their calls come at once
    monkeypatch.setattr("flint.tool.replay.PAUSE", 2)
    monkeypatch.setattr("time.sleep", clock.append)
    r = diff(fast, result.world, tries, world.schema)
    assert r.same and r.slow == refused  # and the report can say which they were


def test_a_change_in_many_tries_costs_the_pause_once(shop, monkeypatch):
    world, result, tries = shop
    slept = []
    monkeypatch.setattr("flint.tool.replay.PAUSE", 2)
    monkeypatch.setattr("time.sleep", slept.append)
    r = diff(MemoryAdapter(parse(KEEPS_STOCK), START), result.world, tries, world.schema)
    assert len(r.mismatched) > 1 and {name for name, _, _ in r.records} == {"cancel"}
    assert 0 < len(slept) <= max(len(t.calls) for t in tries)


def test_evidence_without_reads_is_compared_by_answer_only(shop, tmp_path):
    world, result, _ = shop
    write_evidence(result, tmp_path / "old.jsonl")
    old = read_evidence(tmp_path / "old.jsonl")
    assert all(t.reads is None for t in old)
    assert all(replay_all(MemoryAdapter(parse(KEEPS_STOCK), START), old).values())


def test_a_record_that_should_be_gone_is_a_mismatch(shop):
    _, _, tries = shop
    t = next(t for t in tries if any(r.after.get("product") for r in t.reads))
    k = next(i for i, r in enumerate(t.reads) if r.after.get("product"))
    gone = dataclasses.replace(t.reads[k], after={**t.reads[k].after, "product": {}})
    told = dataclasses.replace(t, reads=t.reads[:k] + (gone,) + t.reads[k + 1:])
    steps = replay(MemoryAdapter(parse(SHOP), START), told)
    assert steps[k].records and not matches(told, steps)
