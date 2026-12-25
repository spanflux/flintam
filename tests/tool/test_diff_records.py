"""Replaying a try compares the records too, and follows records whose ids change."""

import dataclasses
import itertools

import pytest

from flint.adapters.base import AdapterError, Unreadable
from flint.adapters.memory import MemoryAdapter
from flint.records.lang import parse
from flint.records.mind import learn
from flint.records.schema import Outcome
from flint.tool.diff import diff
from flint.tool.replay import ANY, Replays, matches, replay, replay_all
from flint.tool.rulesfile import read_evidence, write_evidence

from toolworlds import SHOP, START, call, made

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


class Ticking(MemoryAdapter):
    """Reads back another price every time, as a time would be, or the id of a
    row the schema leaves out."""

    clock = 1000

    def read(self, ref):
        rec = super().read(ref)
        if rec is not None and ref[0] == "product":
            self.clock += 1
            rec["price"] = self.clock
        return rec


class Coloured(MemoryAdapter):
    """Every reset gives the products another colour."""

    def __init__(self, world, start, colours):
        self.colours = iter(colours)
        super().__init__(world, start)

    def reset(self):
        super().reset()
        colour = next(self.colours)
        for rec in self.state["product"].values():
            rec["colour"] = colour


class Repricing(MemoryAdapter):
    """A job in the background raises the price a moment after each order:
    once the product was read `moments` times, a number for each order."""

    def __init__(self, world, start, moments):
        super().__init__(world, start)
        self.moments = iter(moments)

    def reset(self):
        super().reset()
        self.left = None

    def call(self, c):
        out = super().call(c)
        if out.created:
            self.left = next(self.moments)
            self._job()
        return out

    def _job(self):
        if self.left == 0:
            self.state["product"][1]["price"] += 1
            self.left = None

    def read(self, ref):
        rec = super().read(ref)
        if ref == ("product", 1) and self.left:
            self.left -= 1
            self._job()
        return rec


NEVER = 10**9

OUTBOX = """world outbox
record user
  role {member, admin}
record message
  status {draft, queued, sent, cancelled}
call send(message m) as user u
  case m.status = draft -> 200, m.status = queued
  else                  -> 409
call cancel(message m) as user u
  case m.status in {draft, queued} -> 200, m.status = cancelled
  else                             -> 409
"""
MESSAGES = {"user": {1: {"role": "member"}}, "message": {1: {"status": "draft"}, 2: {"status": "draft"}}}


class Sending(MemoryAdapter):
    """A job in the background sends a queued message a moment later: once it was read."""

    def read(self, ref):
        rec = super().read(ref)
        if rec and rec.get("status") == "queued":
            self.state["message"][ref[1]]["status"] = "sent"
        return rec


PARCELS = """world parcels
record user
  role {member, admin}
record parcel
  status {new, paid, packed, shipped}
call pay(parcel p) as user u
  case p.status = new -> 200, p.status = paid
  else                -> 409
call ship(parcel p) as user u
  case p.status in {paid, packed} -> 200, p.status = shipped
  else                            -> 409
"""


LOST = PARCELS.replace("-> 200, p.status = shipped", "-> 200")  # shipping does nothing
PARCEL = {"user": {1: {"role": "member"}}, "parcel": {1: {"status": "new"}}}


class Packing(MemoryAdapter):
    """A job in the background packs a paid parcel within the pause, and at
    once after the first `quick` calls: before anything can be read."""

    def __init__(self, world, start, quick=0):
        super().__init__(world, start)
        self.quick = quick

    def pause(self, seconds):
        for rec in self.state["parcel"].values():
            if rec["status"] == "paid":
                rec["status"] = "packed"

    def call(self, c):
        out = super().call(c)
        if self.quick:
            self.quick -= 1
            self.pause(0)
        return out


BILLS = """world bills
record user
  role {member, admin}
record bill
  paid    bool
  paid_at int
call pay(bill b) as user u
  case b.paid = false -> 200, b.paid = true
  else                -> 409
"""


class Stamping(MemoryAdapter):
    """Writes the time when a bill is paid."""

    clock = 1000

    def call(self, c):
        out = super().call(c)
        if c.name == "pay" and out.code == 200:
            self.clock += 1
            self.state["bill"][1]["paid_at"] = self.clock
        return out


EXPORTS = """world exports
record user
  role {member, admin}
record export
  state   {queued, running, done, cancelled}
  starred bool
call start() as user u
  else -> 201, new export(state=queued, starred=false)
call star(export e) as user u
  else -> 200, e.starred = true
call cancel(export e) as user u
  else -> 200, e.state = cancelled
"""


class Exporting(MemoryAdapter):
    """A job in the background makes each export in two steps, `step` seconds
    after its start and as long again after that. Each request takes `tick`."""

    def __init__(self, world, start, tick, step):
        self.tick, self.step = tick, step
        super().__init__(world, start)

    def reset(self):
        super().reset()
        self.age = {}

    def pause(self, seconds):
        for rid, rec in self.state["export"].items():
            self.age[rid] = age = self.age.get(rid, -seconds) + seconds
            if rec["state"] != "cancelled":
                rec["state"] = "queued" if age < self.step else "running" if age < 2 * self.step else "done"

    def call(self, c):
        self.pause(self.tick)
        return super().call(c)

    def read(self, ref):
        self.pause(self.tick)
        return super().read(ref)


class Unmoved(MemoryAdapter):
    """Refuses a call in the same second as the one before: it writes the time
    in whole seconds, and nothing else would change. Each call takes 0.3."""

    def __init__(self, world, start, clock):
        super().__init__(world, start)
        self.clock, self.last = clock, None

    def reset(self):
        super().reset()
        self.last = None

    def call(self, c):
        self.clock.append(0.3)
        before, self.last = self.last, int(sum(self.clock))
        return Outcome(400, None, None) if self.last == before else super().call(c)


class Refusing(MemoryAdapter):
    """Answers a read with `code` when `refuses` says so of the record."""

    def __init__(self, world, start, code, refuses):
        super().__init__(world, start)
        self.code, self.refuses = code, refuses

    def read(self, ref):
        rec = super().read(ref)
        if self.refuses(ref, rec):
            raise Unreadable(f"reading {ref[0]} {ref[1]} answered {self.code}", self.code)
        return rec


def shown(adapter, tries):
    """What differs: (call, record, field)."""
    return {(s.call.name, ch.type, ch.field) for _, steps in Replays(adapter).all(tries)
            for s in steps for ch in s.records}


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


def test_a_number_that_is_different_on_every_run_is_not_a_change(shop, monkeypatch):
    world, result, tries = shop
    monkeypatch.setattr("time.sleep", lambda s: None)
    r = diff(Ticking(world, START), result.world, tries, world.schema, max_calls=20)
    assert r.same and r.slow == []
    assert r.moving == [("product", "price", ANY)]  # and the report can say what it left out
    assert r.start == []  # nor does the service start differently


def test_a_change_shows_beside_a_number_that_is_different_on_every_run(shop, monkeypatch):
    _, _, tries = shop
    monkeypatch.setattr("time.sleep", lambda s: None)
    again = Replays(Ticking(parse(KEEPS_STOCK), START))
    changed = {(s.call.name, ch.type, ch.field) for t in tries for s in again(t) for ch in s.records}
    assert changed == {("cancel", "product", "stock")}


def test_a_word_that_is_another_one_on_every_run_is_a_change(tmp_path):
    """Two runs that differ don't show that no call did it: a job may have met them at two moments."""
    text = SHOP.replace("  price int\n", "  price int\n  colour {red, green, blue, black}\n")
    world, start = parse(text), {**START, "product": {1: START["product"][1] | {"colour": "red"}}}
    result, tries = recorded(MemoryAdapter(world, start), world, tmp_path)
    colours = itertools.chain(["green"], itertools.cycle(["blue", "black"]))  # never again as at the start
    r = diff(Coloured(world, start, colours), result.world, tries, world.schema)
    assert not r.same and r.moving == []
    assert {(ch.type, ch.field, ch.was) for _, ch, _ in r.records} == {("product", "colour", "red")}


def test_a_field_that_changes_a_moment_later_by_itself_is_not_a_change(tmp_path):
    """The job was slow when the tries were recorded and is quick now."""
    world = parse(SHOP)
    result, tries = recorded(Repricing(world, START, itertools.repeat(NEVER)), world, tmp_path)
    assert not all(matches(t, replay(Repricing(world, START, itertools.repeat(1)), t)) for t in tries)
    r = diff(Repricing(world, START, itertools.repeat(1)), result.world, tries, world.schema)
    assert r.same and r.moving == [("product", "price", ANY)] and r.slow == []


def test_a_field_that_changes_by_itself_after_the_last_call_is_not_a_change(tmp_path):
    """The job was quicker when the tries were recorded, and no other call follows."""
    world = parse(SHOP)
    _, tries = recorded(Repricing(world, START, itertools.repeat(0)), world, tmp_path)
    ordered = [t for t in tries if len(t.calls) == 1 and t.outcomes[0].created]
    again = Replays(Repricing(world, START, itertools.repeat(1)))
    assert ordered and all(matches(t, again(t)) for t in ordered)
    assert again.known.moving == {("product", "price", ANY)}


def test_a_change_shows_beside_a_field_that_changes_by_itself(tmp_path):
    world = parse(SHOP)
    _, tries = recorded(Repricing(world, START, itertools.repeat(NEVER)), world, tmp_path)
    assert shown(Repricing(parse(KEEPS_STOCK), START, itertools.repeat(1)), tries) == {("cancel", "product", "stock")}


def test_a_change_shows_in_a_field_that_also_changes_by_itself(tmp_path):
    """The job moves a message from queued to sent. That cancelling no longer cancels is not its doing."""
    world, broken = parse(OUTBOX), parse(OUTBOX.replace("-> 200, m.status = cancelled", "-> 200"))
    tries = made(Sending(world, MESSAGES), tmp_path, [call("send", m=1), call("cancel", m=2)], [call("cancel", m=2)])
    assert shown(Sending(world, MESSAGES), tries) == set()
    assert shown(Sending(broken, MESSAGES), tries) == {("cancel", "message", "status")}
    again = Replays(Sending(broken, MESSAGES))
    assert not all(matches(t, steps) for t, steps in again.all(tries))
    assert again.known.moving == {("message", "status", "queued"), ("message", "status", "sent")}


@pytest.mark.parametrize("quick", [0, 4])
def test_a_change_shows_when_a_job_makes_two_runs_differ(tmp_path, monkeypatch, quick):
    """Shipping does nothing any more: one run leaves the parcel paid, and the
    next, after the job, packed. With 4 quick calls the first slow run doesn't
    show that a job is at work, and the second one does."""
    world = parse(PARCELS)
    tries = made(Packing(world, PARCEL), tmp_path, [call("pay", p=1)], [call("pay", p=1), call("ship", p=1)])
    for rules, differs in ((world, set()), (parse(LOST), {("ship", "parcel", "status")})):
        service = Packing(rules, PARCEL, quick)
        monkeypatch.setattr("time.sleep", service.pause)
        assert shown(service, tries) == differs


def test_a_change_shows_when_the_job_finds_its_work_at_the_start(tmp_path, monkeypatch):
    """The parcel is paid already, so nothing is seen to move: the job is done
    before the first call of a slow run, and not before that of a quick one."""
    world, start = parse(PARCELS), PARCEL | {"parcel": {1: {"status": "paid"}}}
    tries = made(MemoryAdapter(world, start), tmp_path, [call("ship", p=1)])
    for rules, differs in ((world, set()), (parse(LOST), {("ship", "parcel", "status")})):
        service = Packing(rules, start)
        monkeypatch.setattr("time.sleep", service.pause)
        assert shown(service, tries) == differs


def test_a_call_that_begins_to_write_the_time_is_a_change(tmp_path):
    """In the evidence the field was always empty. Where it held a time, it is
    left out, also in a try that recorded it empty."""
    world, start = parse(BILLS), {"user": {1: {"role": "member"}}, "bill": {1: {"paid": False, "paid_at": 0}}}
    pay = call("pay", b=1)
    before = made(MemoryAdapter(world, start), tmp_path, [pay], [pay, pay])
    assert shown(Stamping(world, start), before) == {("pay", "bill", "paid_at")}
    stamped = made(Stamping(world, start), tmp_path, [pay], [pay, pay])
    assert shown(Stamping(world, start), stamped) == set()
    late = [dataclasses.replace(before[0], n=3), *stamped]  # a job had not written it yet
    assert shown(Stamping(world, start), late) == set()
    again = Replays(Stamping(world, start), late)
    assert [matches(t, steps) for t, steps in again.all(late[:1])] == [True]  # the try alone


def test_a_time_is_known_from_what_follows_a_change_too(tmp_path):
    """The one try that held the time isn't compared that far any more."""
    text = BILLS.replace("  paid    bool\n", "  paid    bool\n  late    bool\n")
    text += "call remind(bill b) as user u\n  else -> 200, b.late = true\n"
    world, broken = parse(text), parse(text.replace("-> 200, b.late = true", "-> 200"))
    start = {"user": {1: {"role": "member"}}, "bill": {1: {"paid": False, "late": False, "paid_at": 0}}}
    empty, = made(MemoryAdapter(world, start), tmp_path, [call("pay", b=1)])  # a job had not written it yet
    held, = made(Stamping(world, start), tmp_path, [call("remind", b=1), call("pay", b=1)])
    r = diff(Stamping(broken, start), world, [empty, dataclasses.replace(held, n=empty.n + 1)], world.schema)
    assert {(name, ch.field) for name, ch, _ in r.records} == {("remind", "late")}
    assert r.moving == [("bill", "paid_at", ANY)]


@pytest.mark.parametrize("step, tick", [(0.1, 0.001), (0.1, 0.02), (0.1, 0.07), (0.002, 0.00002)])
def test_what_a_job_goes_through_on_the_way_is_not_a_change(tmp_path, monkeypatch, step, tick):
    """When the tries were recorded, the second call met the export running."""
    world, start = parse(EXPORTS), {"user": {1: {"role": "member"}}, "export": {}}
    begin, star, cancel = call("start"), call("star", e=1), call("cancel", e=1)
    tries = made(Exporting(world, start, 0.6 * step, step), tmp_path, [begin, star], [begin, cancel])
    assert [r.after["export"][1]["state"] for r in tries[0].reads] == ["queued", "running"]
    broken = parse(EXPORTS.replace("-> 200, e.state = cancelled", "-> 200"))
    monkeypatch.setattr("flint.tool.replay.PAUSE", 2.0)  # on the service's own clock
    for rules, differs in ((world, set()), (broken, {("cancel", "export", "state")})):
        service = Exporting(rules, start, tick, step)
        monkeypatch.setattr("time.sleep", service.pause)
        assert shown(service, tries) == differs


def test_only_what_a_job_moves_is_watched_closely(tmp_path, monkeypatch):
    """Reading takes time, so the parcel's owner is looked at once in a pause."""
    def owned(text):
        return parse(text.replace("record parcel\n", "record parcel\n  owner -> user\n"))
    start = PARCEL | {"parcel": {1: {"status": "new", "owner": 1}}}
    tries = made(Packing(owned(PARCELS), start), tmp_path, [call("pay", p=1), call("ship", p=1)])
    service, pauses = Packing(owned(LOST), start), [(0, set())]  # how long, and the types read after it
    read = service.read

    def pause(seconds):
        service.pause(seconds)
        pauses.append((seconds, set()))

    monkeypatch.setattr("flint.tool.replay.PAUSE", 2.0)
    monkeypatch.setattr("time.sleep", pause)
    monkeypatch.setattr(service, "read", lambda ref: pauses[-1][1].add(ref[0]) or read(ref))
    assert shown(service, tries) == {("ship", "parcel", "status")}
    assert {typ for seconds, types in pauses[1:] if seconds < 1 for typ in types} == {"parcel"}
    assert pauses[-1] == (1, {"parcel", "user"})


def test_a_try_is_made_again_when_later_ones_show_what_changes_by_itself(tmp_path):
    """The job was too quick to be seen at first."""
    world = parse(SHOP)
    result, tries = recorded(Repricing(world, START, itertools.repeat(NEVER)), world, tmp_path)
    moments = itertools.chain([0] * 6, itertools.repeat(1))
    r = diff(Repricing(world, START, moments), result.world, tries, world.schema)
    assert r.same and r.moving == [("product", "price", ANY)]


def test_a_read_refused_for_coming_too_fast_is_made_again(shop, monkeypatch):
    world, result, tries = shop
    reads = itertools.count(1)
    r = diff(Refusing(world, START, 429, lambda ref, rec: next(reads) % 7 == 0), result.world, tries, world.schema)
    assert r.same and r.slow == [] and r.stopped is None


def test_a_service_that_refuses_every_read_stops_the_comparison(shop):
    world, result, tries = shop
    r = diff(Refusing(world, START, 429, lambda ref, rec: True), result.world, tries, world.schema)
    assert not r.same and r.compared == 0 and "429" in r.stopped


def test_a_record_that_can_no_longer_be_read_is_a_change(shop):
    world, result, tries = shop
    cancelled = Refusing(world, START, 500, lambda ref, rec: rec is not None and rec.get("status") == "cancelled")
    r = diff(cancelled, result.world, tries, world.schema)
    assert {(name, ch.type, ch.field, ch.was, ch.now) for name, ch, _ in r.records} \
        == {("cancel", "order", None, "there", "unreadable (500)")}
    assert not r.same and r.stopped is None and r.compared == len(tries)
    assert r.learned is None and r.changed == []


class StopsAfter(MemoryAdapter):
    """Goes away once it made this many calls."""

    left = NEVER

    def call(self, c):
        if self.left == 0:
            raise AdapterError("no answer from the service")
        self.left -= 1
        return super().call(c)


def test_what_was_found_before_the_service_stopped_is_told(shop):
    world, result, tries = shop
    first = next(i for i, t in enumerate(tries) if any(c.name == "cancel" for c in t.calls)
                 and not matches(t, replay(MemoryAdapter(parse(KEEPS_STOCK), START), t)))
    service = StopsAfter(parse(KEEPS_STOCK), START)
    service.left = sum(len(t.calls) for t in tries[:first + 1]) + 2 * len(tries[first].calls)  # made three times
    r = diff(service, result.world, tries, world.schema)
    assert r.stopped == "no answer from the service" and r.compared == first + 1
    assert r.mismatched == [tries[first].n] and {name for name, _, _ in r.records} == {"cancel"}
    assert not r.same and r.learned is None and r.changed == []


def test_a_call_the_rules_and_records_do_not_show_is_pointed_to(shop):
    """`cancel` leaves the stock alone; and one recorded answer of `pay` was another one."""
    world, result, tries = shop
    n, i = next((k, j) for k, t in enumerate(tries) if not any(c.name == "cancel" for c in t.calls)
                for j, c in enumerate(t.calls) if c.name == "pay" and t.outcomes[j].code == 200)
    wrong = [o if j != i else dataclasses.replace(o, code=202) for j, o in enumerate(tries[n].outcomes)]
    odd = tries[:n] + [dataclasses.replace(tries[n], outcomes=wrong)] + tries[n + 1:]
    r = diff(MemoryAdapter(parse(KEEPS_STOCK), START), result.world, odd, world.schema)
    assert {name for name, _, _ in r.records} == {"cancel"} and "pay" not in {c[0] for c in r.changed}
    assert r.unshown == [tries[n].n]
    assert diff(MemoryAdapter(parse(KEEPS_STOCK), START), result.world, tries, world.schema).unshown == []


def test_a_field_that_points_to_another_record_on_every_run_is_a_change(tmp_path, monkeypatch):
    """Its id is different each time because what it points to has changed."""
    world = parse(SLIPS)
    _, tries = recorded(Slips(world, START, wrong=True), world, tmp_path)
    monkeypatch.setattr("time.sleep", lambda s: None)
    again = Replays(Slips(world, START))
    changed = {(s.call.name, ch.type, ch.field) for t in tries for s in again(t) for ch in s.records}
    assert changed == {("create_order", "order", "slip")}


# another installation: a number in a seed row, such as when it was made, is another one there
ELSEWHERE = START | {"product": {1: START["product"][1] | {"price": 12}}}


def test_another_number_in_a_seed_row_is_not_a_change(shop):
    """No call touched it then, and none does now."""
    world, result, tries = shop
    r = diff(MemoryAdapter(world, ELSEWHERE), result.world, tries, world.schema, max_calls=20)
    assert r.same and r.moving == [] and r.slow == []


def test_a_change_to_that_number_shows_on_the_other_installation_too(shop, monkeypatch):
    _, _, tries = shop
    monkeypatch.setattr("time.sleep", lambda s: None)
    again = Replays(MemoryAdapter(parse(SHOP.replace(CANCEL, CANCEL + ", o.product.price += 1")), ELSEWHERE))
    changed = {(s.call.name, ch.type, ch.field, ch.was, ch.now) for t in tries for s in again(t) for ch in s.records}
    assert changed == {("cancel", "product", "price", 10, 13)}


def test_a_change_the_calls_no_longer_make_shows_on_the_other_installation_too(tmp_path, monkeypatch):
    """What was written then and is left as it was now."""
    raises = parse(SHOP.replace(CANCEL, CANCEL + ", o.product.price += 1"))
    _, tries = recorded(MemoryAdapter(raises, START), raises, tmp_path)
    monkeypatch.setattr("time.sleep", lambda s: None)
    again = Replays(MemoryAdapter(parse(SHOP), ELSEWHERE))
    changed = {(s.call.name, ch.type, ch.field, ch.was, ch.now) for t in tries for s in again(t) for ch in s.records}
    assert changed == {("cancel", "product", "price", 11, 12)}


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


def test_a_service_that_refuses_a_call_in_the_same_second_has_not_changed(tmp_path, monkeypatch):
    """One run can go on into the next second by chance, and a slow one always does."""
    clock, start = [], {"user": {1: {"role": "member"}}, "export": {}}
    service = Unmoved(parse(EXPORTS), start, clock)
    t, = made(service, tmp_path, [call("start"), call("star", e=1)])
    assert [o.code for o in t.outcomes] == [201, 400]
    monkeypatch.setattr("flint.tool.replay.PAUSE", 2)
    monkeypatch.setattr("time.sleep", clock.append)
    again = Replays(service)
    clock[:] = [0.6]  # the next second begins between the two calls
    assert not matches(t, replay(service, t))
    clock[:] = [0.6]
    assert matches(t, again(t)) and again.slow == []


def test_a_change_in_many_tries_costs_the_pause_three_times(shop, monkeypatch):
    world, result, tries = shop
    slept = []
    monkeypatch.setattr("flint.tool.replay.PAUSE", 2)
    monkeypatch.setattr("time.sleep", slept.append)
    r = diff(MemoryAdapter(parse(KEEPS_STOCK), START), result.world, tries, world.schema)
    assert len(r.mismatched) > 3 and {name for name, _, _ in r.records} == {"cancel"}
    slow = [len(t.calls) + 1 for t in tries if t.n in r.mismatched]  # and a look afterwards
    assert len(slept) == sum(slow[:3])


def test_an_answer_that_changed_in_many_tries_costs_the_pause_once(shop, monkeypatch):
    world, result, tries = shop
    slept = []
    monkeypatch.setattr("flint.tool.replay.PAUSE", 2)
    monkeypatch.setattr("time.sleep", slept.append)
    r = diff(MemoryAdapter(parse(SHOP.replace(CANCEL, CANCEL.replace("200", "202"))), START),
             result.world, tries, world.schema)
    assert len(r.mismatched) > 1 and {name for name, *_ in r.changed} == {"cancel"}
    assert len(slept) == next(len(t.calls) + 1 for t in tries if t.n in r.mismatched)


def test_a_field_added_to_the_schema_since_is_not_compared(shop):
    _, _, tries = shop
    assert all(replay_all(Slips(parse(SLIPS), START), tries).values())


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
