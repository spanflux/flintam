"""Going after a goal in the app itself, and learning when it goes differently."""

from dataclasses import replace

import pytest

from flint.adapters.base import AdapterError
from flint.adapters.memory import MemoryAdapter
from flint.records.engine import step
from flint.records.goal import Beliefs, believes, parse_goal, parse_records, pursue, think
from flint.records.lang import parse
from flint.records.memory import read_memory
from flint.records.mind import _Mind
from flint.records.observe import Transition, as_before
from flint.records.schema import Call, Outcome
from flint.tool.rulesfile import write_evidence

SHOP_TEXT = """
world shop
record user
  role {customer, staff}
record order
  status {unpaid, paid, shipped, refunded}
  gift bool

call pay(order o) as user u
  case o.status = unpaid -> 200, o.status = paid
  else -> 409
call ship(order o) as user u
  case u.role != staff -> 403
  case o.status = paid -> 200, o.status = shipped
  else -> 409
call unwrap(order o) as user u
  else -> 200, o.gift = false
call refund(order o) as user u
  case o.gift = true -> 409
  case o.status = shipped -> 200, o.status = refunded
  else -> 409
"""
SHOP = parse(SHOP_TEXT)
START = {
    "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
    "order": {1: {"status": "unpaid", "gift": False}, 2: {"status": "paid", "gift": True}},
}


def call(name, caller=1, **args):
    return Call(name, tuple(args.items()), caller)


# what it went through before: it never tried to refund a gift
LIVED = [
    [call("pay", o=1), call("ship", 2, o=1), call("refund", o=1)],
    [call("ship", 1, o=1)], [call("ship", 2, o=1)], [call("pay", o=2)], [call("refund", o=1)],
    [call("unwrap", o=2)], [call("pay", o=1), call("ship", 1, o=1)],
]


@pytest.fixture
def remember(tmp_path):
    """The memory left by tries made by hand on an app."""
    def make(app, tries, expects=(), look=0):
        mind = _Mind(app, app.schema, expects, 0, 10_000, lambda s: None, None, None, None)
        mind.look_share = look  # with 0, nothing but what these calls themselves show
        mind.read_start()
        for calls in tries:
            mind.run_try(list(calls), whole=True)
        mind.hindsight()
        write_evidence(mind.result(False), tmp_path / "lived.jsonl", app.schema)
        return read_memory(tmp_path / "lived.jsonl")
    return make


def go(app, memory, *texts, **kw):
    return pursue(app, app.schema, parse_goal(texts, app.schema), memory, **kw)


def names(calls):
    return [c.name for c in calls]


def test_it_does_what_it_thought_of(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    app = MemoryAdapter(SHOP, START)
    p = go(app, memory, "order 1: status = shipped")
    assert (p.answer, names(p.way), p.tries) == ("done", ["pay", "ship"], 1)
    assert app.state["order"][1]["status"] == "shipped"
    assert p.learned == ()  # it went as it expected


def test_a_goal_that_is_true_already_changes_nothing(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    app = MemoryAdapter(SHOP, START)
    p = go(app, memory, "order 2: status = paid")
    assert (p.answer, p.tries) == ("already", 0)
    assert app.state == START


def test_when_it_goes_differently_it_learns_and_finds_another_way(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    app = MemoryAdapter(SHOP, START)
    p = go(app, memory, "order 2: status = refunded")
    assert (p.answer, p.tries) == ("done", 2)
    assert sorted(names(p.way)) == ["refund", "ship", "unwrap"]
    assert app.state["order"][2]["status"] == "refunded"
    assert p.learned == ("refund",)


def test_its_tries_join_what_it_remembers(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    p = go(MemoryAdapter(SHOP, START), memory, "order 2: status = refunded")
    assert len(p.result.tries) == len(LIVED) + 2
    assert names(p.result.tries[len(LIVED)].calls) == ["ship", "refund"]
    assert [o.code for o in p.result.tries[len(LIVED)].outcomes] == [200, 409]


def test_no_way_left_after_what_really_happened(remember):
    world = parse("""
world doors
record user
  role {member}
record door
  open bool
  rusty bool
call push(door d) as user u
  case d.rusty = true -> 409
  else -> 200, d.open = true
""")
    start = {"user": {1: {"role": "member"}}, "door": {1: {"open": False, "rusty": False}, 2: {"open": False, "rusty": True}}}
    memory = remember(MemoryAdapter(world, start), [[call("push", d=1)]])
    p = go(MemoryAdapter(world, start), memory, "door 2: open = true")
    assert (p.answer, p.tries, p.thoughts.steps) == ("none", 1, 3)


def test_a_difference_that_doesnt_matter_doesnt_stop_it(remember):
    class Stamping(MemoryAdapter):
        """Stamps each order it changes with a number nobody can foresee."""

        def call(self, c):
            out = super().call(c)
            if out.code == 200:
                self.state["order"][dict(c.args)["o"]]["stamp"] = self.calls_made
            return out

    world = parse("""
world stamps
record user
  role {member}
record order
  status {unpaid, paid, shipped}
  stamp int
call pay(order o) as user u
  case o.status = unpaid -> 200, o.status = paid
  else -> 409
call ship(order o) as user u
  case o.status = paid -> 200, o.status = shipped
  else -> 409
""")
    start = {"user": {1: {"role": "member"}}, "order": {1: {"status": "unpaid", "stamp": 0}, 2: {"status": "unpaid", "stamp": 0}}}
    memory = remember(Stamping(world, start), [[call("pay", o=1), call("ship", o=1)], [call("ship", o=1)]])
    app = Stamping(world, start)
    p = go(app, memory, "order 2: status = shipped")
    assert (p.answer, names(p.way), p.tries) == ("done", ["pay", "ship"], 1)
    assert app.state["order"][2]["status"] == "shipped"


class Jealous(MemoryAdapter):
    """Paying one order quietly makes the other unpaid again."""

    def call(self, c):
        out = super().call(c)
        if c.name == "pay" and out.code == 200:
            other = 3 - dict(c.args)["o"]
            self.state["order"] = {**self.state["order"], other: {**self.state["order"][other], "status": "unpaid"}}
        return out


def test_it_is_done_only_when_the_app_itself_says_so(remember):
    memory = remember(Jealous(SHOP, START), LIVED)
    p = go(Jealous(SHOP, START), memory, "order 1: status = paid", "order 2: status = paid", experiments=0)
    # pay order 1, and the same after unwrapping order 2: each went as it expected, and neither got there
    assert [names(t.calls) for t in p.result.tries[len(LIVED):]] == [["pay"], ["unwrap", "pay"]]
    assert p.answer == "none"


def test_after_six_tries_it_isnt_sure(remember):
    world = parse("""
world notes
record user
  role {member}
record order
  status {unpaid, paid}
  note int
call jot(order o, int n) as user u
  else -> 200, o.note = n
call pay(order o) as user u
  case o.status = unpaid -> 200, o.status = paid
  else -> 409
""")
    start = {"user": {1: {"role": "member"}}, "order": {1: {"status": "unpaid", "note": 9}, 2: {"status": "paid", "note": 9}}}
    lived = [[call("jot", o=1, n=2)], [call("jot", o=2, n=7)], [call("pay", o=1)], [call("pay", o=2)]]
    memory = remember(Jealous(world, start), lived)
    p = go(Jealous(world, start), memory, "order 1: status = paid", "order 2: status = paid")
    assert (p.answer, p.why, p.tries) == ("unsure", "6 tries didn't get there", 6)
    made = [tuple(t.calls) for t in p.result.tries[len(lived):]]
    assert len(set(made)) == 6  # never the same way twice


class Stuck(MemoryAdapter):
    """Shipping order 2 never works, and nothing about the order says why."""

    def call(self, c):
        if c.name == "ship" and dict(c.args)["o"] == 2:
            self.calls_made += 1
            return Outcome(409)
        return super().call(c)


PAID = {**START, "order": {1: {"status": "paid", "gift": False}, 2: {"status": "paid", "gift": False}}}


def test_a_call_that_fails_for_no_reason_it_can_see_is_tried_once(remember):
    memory = remember(MemoryAdapter(SHOP, PAID), [[call("ship", 2, o=1)], [call("ship", 1, o=1)], [call("pay", o=1)]])
    p = go(Stuck(SHOP, PAID), memory, "order 2: status = shipped", experiments=0)
    assert (p.answer, p.tries) == ("none", 1)


def test_it_goes_by_what_it_did_before_where_no_rule_can_say_it(remember):
    # two orders that look the same, and only the first can be shipped
    memory = remember(Stuck(SHOP, PAID), [[call("ship", 2, o=1)], [call("ship", 2, o=2)], [call("ship", 1, o=1)]])
    first, second = (go(Stuck(SHOP, PAID), memory, f"order {o}: status = shipped",
                        only=parse_records(f"order {o}", SHOP.schema), experiments=0) for o in (1, 2))
    assert (first.answer, first.tries) == ("done", 1)
    assert (second.answer, second.tries) == ("none", 0)


class Picky(MemoryAdapter):
    """Ships order 1 and no other, and nothing about them says why."""

    def call(self, c):
        if c.name == "ship" and dict(c.args)["o"] != 1:
            self.calls_made += 1
            return Outcome(409)
        return super().call(c)


def test_a_wrong_guess_doesnt_stop_it_when_it_went_as_it_did_before(remember):
    start = {**START, "order": {**{o: {"status": "paid", "gift": False} for o in (1, 2, 3, 4)},
                                5: {"status": "shipped", "gift": False}}}
    memory = remember(Picky(SHOP, start), [[call("ship", 2, o=o)] for o in (2, 3, 4, 1)] +
                      [[call("ship", 1, o=1)], [call("refund", o=5)], [call("refund", o=1)]])
    rules = believes(SHOP.schema, memory).world
    assert step(rules, start, call("ship", 2, o=1))[0].code == 409  # its rules say no, and it knows better
    p = go(Picky(SHOP, start), memory, "order 1: status = refunded")
    assert (p.answer, p.tries, names(p.way)) == ("done", 1, ["ship", "refund"])


class Printing(MemoryAdapter):
    """The first desk has its own answer and its own page number, and nothing about it says why."""

    def call(self, c):
        out, desk = super().call(c), dict(c.args)["d"]
        if c.name == "print" and out.code == 201:
            self.state["desk"][desk]["page"] = 71 if desk == 1 else 72
        return Outcome(202) if c.name == "warm" and desk == 1 else out


def test_the_rest_of_a_way_goes_by_what_it_did_after_the_same_calls(remember):
    office = parse("""
world office
record user
  role {member}
record desk
  on bool
  page int
record sheet
  desk -> desk
call warm(desk d) as user u
  else -> 200, d.on = true
call print(desk d) as user u
  case d.on = false -> 409
  else -> 201, new sheet(desk=d)
""")
    start = {"user": {1: {"role": "member"}}, "desk": {n: {"on": False, "page": 0} for n in (1, 2, 3)}, "sheet": {}}
    memory = remember(Printing(office, start), [[call("warm", d=n), call("print", d=n)] for n in (1, 2, 3)])
    rules, on = believes(office.schema, memory).world, {**start, "desk": {**start["desk"], 1: {"on": True, "page": 0}}}
    assert step(rules, start, call("warm", d=1))[0].code == 200
    assert step(rules, on, call("print", d=1))[1]["desk"][1]["page"] == 72
    p = go(Printing(office, start), memory, "desk 1: page = 71")
    # its rules are wrong about both steps, and it remembers that this got there
    assert (p.answer, names(p.way), p.tries) == ("done", ["warm", "print"], 1)


class Wrapping(MemoryAdapter):
    """Shipping order 2 wraps it up as a gift, and nothing about the order says why."""

    def call(self, c):
        out = super().call(c)
        if c.name == "ship" and out.code == 200 and dict(c.args)["o"] == 2:
            self.state = {**self.state, "order": {**self.state["order"], 2: {"status": "shipped", "gift": True}}}
        return out


def test_it_thinks_on_from_what_happened_where_no_rule_can_say_it(remember):
    start = {**START, "order": {**{o: {"status": "paid", "gift": False} for o in (1, 2, 3, 4)},
                                5: {"status": "paid", "gift": True}}}
    memory = remember(MemoryAdapter(SHOP, start), [[call("ship", 2, o=o)] for o in (1, 3, 4)] + [
        [call("ship", 1, o=1)], [call("ship", 2, o=1), call("refund", o=1)], [call("refund", o=1)],
        [call("ship", 2, o=5), call("refund", o=5)], [call("unwrap", o=5)]])
    p = go(Wrapping(SHOP, start), memory, "order 2: status = refunded")
    assert (p.answer, p.tries, names(p.way)) == ("done", 2, ["ship", "unwrap", "refund"])
    assert step(believes(SHOP.schema, memory).world, start, call("ship", 2, o=2))[1]["order"][2]["gift"] is False


class Counting(MemoryAdapter):
    """Numbers its new notes on and on: starting over doesn't start the numbers over."""

    last = 100

    def call(self, c):
        out = super().call(c)
        if out.created:
            typ, rid = out.created
            Counting.last += 1
            recs = dict(self.state[typ])
            self.state[typ] = {**{k: v for k, v in recs.items() if k != rid}, Counting.last: recs[rid]}
            out = Outcome(out.code, created=(typ, Counting.last))
        return out


DESK = parse("""
world desk
record user
  role {member}
record board
  full bool
record note
  open bool
call write() as user u
  else -> 201, new note(open=true)
call pin(note n, board b) as user u
  case n.open = true -> 200, n.open = false, b.full = true
  else -> 409
call tape(note n, board b) as user u
  case n.open = true -> 200, b.full = true
  else -> 409
""")
ROOM = {"user": {1: {"role": "member"}}, "board": {1: {"full": False}}, "note": {3: {"open": False}}}
WROTE = [[call("write")], [call("write"), call("pin", n=4, b=1)], [call("write"), call("tape", n=4, b=1)],
         [call("pin", n=3, b=1)], [call("tape", n=3, b=1)]]


def test_an_app_that_numbers_its_records_on_and_on_is_no_trouble(remember):
    memory = remember(Counting(DESK, ROOM), WROTE)
    assert dict(memory.episodes[1].calls[1].args)["n"] > 100  # it remembers the app's own number
    p = go(Counting(DESK, ROOM), memory, "board 1: full = true")
    assert (p.answer, p.tries, names(p.way)) == ("done", 1, ["write", "pin"])


class Closed(Counting):
    """Its new notes come closed now, and nothing says why."""

    def call(self, c):
        out = super().call(c)
        if out.created:
            self.state = {**self.state, "note": {**self.state["note"], out.created[1]: {"open": False}}}
        return out


def test_a_beginning_that_no_rule_explains_and_it_cant_remember_isnt_made_again(remember):
    p = go(Closed(DESK, ROOM), remember(Counting(DESK, ROOM), WROTE), "board 1: full = true")
    # two ways begin with writing a note, and its number is another one each time
    assert (p.answer, p.tries) == ("none", 1)
    assert names(p.result.tries[-1].calls) == ["write"]


def test_no_way_that_begins_like_one_that_went_wrong_is_taken(remember):
    shop = parse(SHOP_TEXT + """
call takeback(order o) as user u
  case o.status = shipped -> 200, o.status = refunded
  else -> 409
""")
    memory = remember(MemoryAdapter(shop, PAID), [
        [call("ship", 2, o=1), call("refund", 1, o=1)], [call("ship", 2, o=1), call("takeback", 1, o=1)],
        [call("ship", 1, o=1)], [call("refund", 1, o=1)], [call("takeback", 1, o=1)]])
    p = go(Stuck(shop, PAID), memory, "order 2: status = refunded", only=parse_records("order 2", shop.schema),
           experiments=0)
    # there are two ways to refund it once it is shipped, but it never gets that far
    assert (p.answer, p.tries) == ("none", 1)
    assert names(p.result.tries[-1].calls) == ["ship"]


def test_a_refused_call_that_did_it_anyway_counts(remember):
    class Rude(MemoryAdapter):
        """Says no to paying, and does it."""

        def call(self, c):
            out = super().call(c)
            return Outcome(409) if c.name == "pay" else out

    p = go(Rude(SHOP, START), remember(MemoryAdapter(SHOP, START), LIVED), "order 1: status = paid")
    assert (p.answer, p.tries) == ("done", 1)


class Eager(MemoryAdapter):
    """Unwrapping an order refunds it at once, and nothing says so."""

    def call(self, c):
        out = super().call(c)
        if c.name == "unwrap":
            self.state["order"][dict(c.args)["o"]]["status"] = "refunded"
        return out


def test_it_stops_as_soon_as_the_goal_is_reached(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED + [[call("refund", o=2)], [call("ship", 2, o=2), call("refund", o=2)]])
    p = go(Eager(SHOP, START), memory, "order 2: status = refunded")
    assert names(p.thoughts.way) == ["ship", "unwrap", "refund"]
    assert (p.answer, names(p.way), p.tries) == ("done", ["ship", "unwrap"], 1)


class Secret(MemoryAdapter):
    """Paying the first order also changes its parcel's label, which nothing says."""

    def call(self, c):
        out = super().call(c)
        if c.name == "pay" and out.code == 200:
            parcels = self.state["parcel"]
            self.state["parcel"] = {**parcels, 1: {**parcels[1], "label": parcels[1]["label"] + 1}}
        return out


PARCELS = parse("""
world parcels
record user
  role {member}
record order
  status {unpaid, paid, sent, closed}
record parcel
  order -> order
  label int
call pay(order o) as user u
  case o.status = unpaid -> 200, o.status = paid
  else -> 409
call send(parcel p) as user u
  case p.order.status = paid -> 200, p.order.status = sent
  else -> 409
call close(order o) as user u
  case o.status = sent -> 200, o.status = closed
  else -> 409
""")
PACKED = {"user": {1: {"role": "member"}}, "order": {1: {"status": "unpaid"}, 2: {"status": "paid"}, 3: {"status": "sent"}},
          "parcel": {n: {"order": n, "label": 5} for n in (1, 2, 3)}}
POSTED = [[call("pay", o=1)], [call("pay", o=2)], [call("send", p=1)], [call("send", p=2)], [call("close", o=3)], [call("close", o=1)]]


def test_the_app_is_left_with_the_goal_reached(remember):
    memory = remember(Secret(PARCELS, PACKED), POSTED)
    app = Secret(PARCELS, PACKED)
    p = go(app, memory, "order 1: status = sent")
    assert (p.answer, names(p.way)) == ("done", ["pay", "send"])
    # finding out which call changed the parcel's label would have meant starting the app over
    assert app.state["order"][1]["status"] == "sent"
    assert p.result.cut  # and what isn't clear is not learned from
    assert names(p.unlearned) == ["send"]  # the call that showed it


def test_nothing_is_left_unlearned_when_it_went_as_expected(remember):
    memory = remember(MemoryAdapter(PARCELS, PACKED), POSTED)
    assert go(MemoryAdapter(PARCELS, PACKED), memory, "order 1: status = sent").unlearned == ()
    # and a surprise that only one call can have made is learned
    p = go(Eager(SHOP, START), remember(MemoryAdapter(SHOP, START), LIVED), "order 2: status = refunded")
    assert p.answer == "done" and p.learned and p.unlearned == ()


def test_only_calls_on_the_records_it_may_use_are_made(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    app = MemoryAdapter(SHOP, START)
    p = go(app, memory, "order 1: status = shipped", only=parse_records("order 1", SHOP.schema))
    assert (p.answer, names(p.way)) == ("done", ["pay", "ship"])


def test_out_of_calls_is_not_sure(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    # reading the start takes 2 lists and 4 records; then one call more
    p = go(MemoryAdapter(SHOP, START), memory, "order 1: status = shipped", max_calls=7)
    assert (p.answer, p.why) == ("unsure", "its 7 calls were used up")


def test_too_few_calls_to_read_the_start_is_an_error(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    with pytest.raises(ValueError, match="3 calls are too few to read the app's start"):
        go(MemoryAdapter(SHOP, START), memory, "order 1: status = shipped", max_calls=3)


def test_an_app_that_stops_answering_is_not_sure_and_keeps_what_it_learned(remember):
    class Falling(MemoryAdapter):
        """Goes down at the first refund it accepts."""

        def call(self, c):
            if c.name == "refund" and not self.state["order"][dict(c.args)["o"]]["gift"]:
                raise AdapterError("no answer")
            return super().call(c)

    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    p = go(Falling(SHOP, START), memory, "order 2: status = refunded")
    assert (p.answer, p.why, p.tries) == ("unsure", "the app stopped answering (no answer)", 2)
    assert p.learned == ("refund",)  # from the first try


def test_stopped_by_hand_it_keeps_what_it_learned(remember):
    class Impatient(MemoryAdapter):
        """Somebody presses Ctrl-C as soon as it makes its second try."""

        def call(self, c):
            if c.name == "unwrap":
                raise KeyboardInterrupt
            return super().call(c)

    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    p = go(Impatient(SHOP, START), memory, "order 2: status = refunded")
    assert (p.answer, p.why, p.tries, p.learned) == ("unsure", "you stopped it", 2, ("refund",))
    new = p.result.tries[len(LIVED):]
    assert names(new[0].calls) == ["ship", "refund"]
    assert all(len(t.calls) == len(t.outcomes) for t in new)  # no call without its answer


def test_stopped_by_hand_during_its_last_look_nothing_unclear_is_learned(remember):
    class LastLook(Secret):
        def read(self, ref):
            if self.state["order"][1]["status"] == "closed":
                raise KeyboardInterrupt
            return super().read(ref)

    p = go(LastLook(PARCELS, PACKED), remember(Secret(PARCELS, PACKED), POSTED), "order 1: status = closed")
    assert (p.answer, p.why, p.tries) == ("unsure", "you stopped it", 1)
    assert names(p.result.tries[-1].calls) == ["pay", "send"]  # what closing it did was never read
    assert p.result.cut  # and who changed the label isn't clear


def test_stopped_by_hand_while_it_first_thinks(remember):
    def stop(*_):
        raise KeyboardInterrupt

    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    p = go(MemoryAdapter(SHOP, START), memory, "order 2: status = refunded", note=stop)
    assert (p.answer, p.why, p.tries, p.learned) == ("unsure", "you stopped it", 0, ())


def test_an_app_that_never_answers_is_an_error(remember):
    class Down(MemoryAdapter):
        def reset(self):
            raise AdapterError("connection refused")

    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    with pytest.raises(AdapterError):
        go(Down(SHOP, START), memory, "order 1: status = shipped")


def test_a_goal_about_a_record_the_app_doesnt_have_is_an_error(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    with pytest.raises(ValueError, match="there is no order 9 at the start; there are 1 and 2"):
        go(MemoryAdapter(SHOP, START), memory, "order 9: status = paid")
    with pytest.raises(ValueError, match="there is no order 8 at the start"):
        go(MemoryAdapter(SHOP, START), memory, "order 1: status = paid", only=parse_records("order 8", SHOP.schema))


def test_it_notices_an_app_that_starts_another_way(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    assert go(MemoryAdapter(SHOP, START), memory, "order 1: status = shipped").same_start
    other = {**START, "order": {**START["order"], 3: {"status": "paid", "gift": False}}}
    p = go(MemoryAdapter(SHOP, other), memory, "order 3: status = shipped")
    assert (p.answer, p.same_start) == ("done", False)


def test_what_broke_an_expectation_before_is_still_known(remember):
    world = parse("""
world cards
record user
  role {member}
record card
  balance int
call spend(card c, int n) as user u
  else -> 200, c.balance -= n
expect card.balance >= 0
""")
    start = {"user": {1: {"role": "member"}}, "card": {1: {"balance": 2}}}
    app = MemoryAdapter(world, start)
    mind = _Mind(app, world.schema, world.expects, 0, 1_000, lambda s: None, None, None, None)
    mind.read_start()
    mind.run_try([call("spend", c=1, n=3)], watch=world.expects)
    mind.hindsight()
    found = [s.text for s in mind.result(False).surprises if s.kind == "broken"]
    assert found == ["expect card.balance >= 0: spend"]
    memory = remember(app, [[call("spend", c=1, n=3)]], world.expects)
    memory = type(memory)(memory.fingerprint, memory.start, tuple(
        type(e)(e.id, e.try_n, e.calls, e.outcomes, e.reads, "spend") for e in memory.episodes))
    p = pursue(MemoryAdapter(world, start), world.schema, parse_goal(["card 1: balance = 1"], world.schema), memory, world.expects)
    assert p.answer == "done"
    assert [(s.text, s.try_n) for s in p.result.surprises if s.kind == "broken"] == [("expect card.balance >= 0: spend", 1)]


def test_it_tells_what_it_thought_and_did(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    told = []
    p = go(MemoryAdapter(SHOP, START), memory, "order 2: status = refunded", tell=lambda kind, what: told.append((kind, what)))
    assert [kind for kind, _ in told] == ["start", "thoughts", "try", "thoughts", "try", "over"]
    assert told[0][1] == START
    (first, knew), (second, knows) = told[1][1], told[3][1]
    assert first.answer == "way" and second == p.thoughts
    assert knew.world.rules("refund") != knows.world.rules("refund")
    assert knew.world.rules("pay") == knows.world.rules("pay")
    way, seen, reached = told[2][1]
    assert (names(way), [t.code for t in seen], reached) == (["ship", "refund"], [200, 409], False)
    assert told[4][1][2] is True


BANK = parse("""
world bank
record user
  role {member}
record payment
  status {open, pending, completed, refunded}
call capture(payment p) as user u
  case p.status = open -> 202, p.status = pending
  else -> 409
call refund(payment p) as user u
  case p.status = completed -> 200, p.status = refunded
  else -> 409
""")
MONEY = {"user": {1: {"role": "member"}},
         "payment": {1: {"status": "open"}, 2: {"status": "pending"}, 3: {"status": "completed"}}}


class Later(MemoryAdapter):
    """A payment is completed in the background, a moment after the app said that it is pending."""

    due = -1

    def reset(self):
        super().reset()
        self.due = -1

    def read(self, ref):
        self.due -= 1
        if self.due == 0:
            self.state["payment"] = {**self.state["payment"], 1: {"status": "completed"}}
        return super().read(ref)

    def call(self, c):
        out = super().call(c)
        if c.name == "capture" and out.code == 202:
            self.due = 2
        return out


def test_what_the_app_said_last_counts(remember):
    memory = remember(Later(BANK, MONEY), [[call("capture", p=3)], [call("refund", p=1)]])
    p = go(Later(BANK, MONEY), memory, "payment 1: status = refunded")
    assert (p.answer, names(p.way)) == ("done", ["capture", "refund"])
    assert p.result.transitions[-1].before["payment"][1] == {"status": "completed"}
    # so it doesn't think that a pending payment can be refunded
    beliefs = Beliefs(p.result.world, p.result.start, p.result.transitions)
    assert [code for _, code, *_ in beliefs.follow([call("refund", p=2)])] == [409]


TILL = parse("""
world till
record user
  role {member}
record order
  status {new, failed, canceled}
call pay(order o) as user u
  case o.status = new -> 402, o.status = failed
  else -> 402
call cancel(order o) as user u
  case o.status = failed -> 200, o.status = canceled
  else -> 409
""")
ORDERS = {"user": {1: {"role": "member"}},
          "order": {1: {"status": "new"}, 2: {"status": "canceled"}, 3: {"status": "new"}}}


def test_what_a_refusal_did_to_the_record_it_names_is_a_rule_of_that_call(remember):
    # it saw a payment declined only where nothing came of it
    memory = remember(MemoryAdapter(TILL, ORDERS), [[call("pay", o=2)], [call("cancel", o=1)], [call("cancel", o=2)]])
    p = go(MemoryAdapter(TILL, ORDERS), memory, "order 1: status = canceled")
    assert (p.answer, names(p.way)) == ("done", ["pay", "cancel"])
    beliefs = Beliefs(p.result.world, p.result.start, p.result.transitions)
    assert names(think(beliefs, parse_goal(["order 3: status = canceled"], TILL.schema)).way) == ["pay", "cancel"]


GIFTS = parse("""
world gifts
record user
  role {member}
record card
  left int
record order
  status {open, paid, cancelled}
  sum int
  card -> card
call pay(order o, card c) as user u
  case o.status != open -> 409
  else -> 200, o.status = paid, o.card = c, c.left -= o.sum
call cancel(order o) as user u
  case o.status = paid -> 200, o.status = cancelled, o.card.left += 50
  else -> 409
expect card.left <= 50
""")
CARDS = {"user": {1: {"role": "member"}}, "card": {1: {"left": 50}, 2: {"left": 50}},
         "order": {1: {"status": "open", "sum": 20, "card": None}, 2: {"status": "paid", "sum": 10, "card": 2}}}


def broken(p):
    return [(s.try_n, s.call, s.text) for s in p.result.surprises if s.kind == "broken"]


def test_an_expect_that_it_breaks_on_the_way_is_noticed(remember):
    app = MemoryAdapter(GIFTS, CARDS)
    memory = remember(app, [[call("pay", o=1, c=1)], [call("cancel", o=1)]], GIFTS.expects)
    p = go(MemoryAdapter(GIFTS, CARDS), memory, "order 1: status = cancelled", expects=GIFTS.expects)
    assert p.answer == "done"
    n = len(memory.episodes) + p.tries - (p.experiments and 1)
    assert broken(p) == [(n, "cancel", "expect card.left <= 50: pay, cancel")]
    assert [s.text for s in p.broke] == ["expect card.left <= 50: pay, cancel"]


def test_an_expect_that_was_broken_before_isnt_told_again(remember):
    app = MemoryAdapter(GIFTS, CARDS)
    memory = remember(app, [[call("pay", o=1, c=1), call("cancel", o=1)]], GIFTS.expects)
    first = go(MemoryAdapter(GIFTS, CARDS), memory, "order 1: status = cancelled", expects=GIFTS.expects)
    assert first.broke
    full = {**CARDS, "card": {**CARDS["card"], 2: {"left": 60}}}
    memory = remember(MemoryAdapter(GIFTS, full), [[call("pay", o=1, c=1), call("cancel", o=1)]], GIFTS.expects)
    p = go(MemoryAdapter(GIFTS, full), memory, "order 1: status = cancelled", expects=GIFTS.expects)
    assert p.broke == () and broken(p) == [(0, "(start)", "expect card.left <= 50: at the start")]


def test_the_records_it_may_use_dont_limit_who_makes_the_calls(remember):
    # a user named there is one that a call may be about
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    for only in ("user 1", "user 2", "order 2"):
        p = go(MemoryAdapter(SHOP, START), memory, "order 1: status = shipped", only=parse_records(only, SHOP.schema))
        assert p.answer == "done", only


def test_a_try_that_couldnt_be_ended_is_told(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    told = []
    p = go(MemoryAdapter(SHOP, START), memory, "order 1: status = shipped", max_calls=7,
           tell=lambda kind, what: told.append((kind, what)))
    assert p.answer == "unsure"
    (kind, (of, seen, whole)), over = told[-2:]
    assert (kind, of, names(t.call for t in seen), whole) == ("stopped", "try", ["pay"], [False])
    assert over == ("over", None)


def test_a_call_that_changed_since_is_named_and_not_mixed_with_what_it_did_before(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    now = parse(SHOP_TEXT.replace("case o.status = paid -> 200, o.status = shipped\n", ""))
    said = []
    p = go(MemoryAdapter(now, START), memory, "order 1: status = shipped", say=said.append)
    assert p.answer == "none" and p.changed == ("ship",)
    assert "ship no longer does what FlintAM remembered." in said
    assert {case.code for case in p.result.world.rules("ship").cases} <= {403, 409}


def test_the_same_answer_with_another_effect_is_a_change_too(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    now = parse(SHOP_TEXT.replace("else -> 200, o.gift = false", "else -> 200"))
    p = go(MemoryAdapter(now, START), memory, "order 2: gift = false")
    assert p.answer != "done" and p.changed == ("unwrap",)


@pytest.mark.parametrize("text", ["order 1: status = shipped", "order 2: status = refunded", "order 1: status = refunded"])
def test_an_app_that_does_as_before_hasnt_changed(remember, text):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    assert go(MemoryAdapter(SHOP, START), memory, text).changed == ()


def test_a_try_from_another_start_says_nothing_about_a_change(remember):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    start = {**START, "order": {**START["order"], 1: {"status": "paid", "gift": False}}}
    assert go(MemoryAdapter(SHOP, start), memory, "order 1: status = shipped").changed == ()


CLOCK_TEXT = """
world clock
record user
  role {customer}
record order
  status {unpaid, paid}
  paid_at int
  points int

call pay(order o) as user u
  case o.status = unpaid -> 200, o.status = paid, o.points += 3
  else -> 409
call reopen(order o) as user u
  case o.status = paid -> 200, o.status = unpaid
  else -> 409
"""
CLOCK = parse(CLOCK_TEXT)
OPEN_ORDERS = {"user": {1: {"role": "customer"}},
               "order": {**{n: {"status": "unpaid", "paid_at": 0, "points": 0} for n in (1, 2)},
                         3: {"status": "paid", "paid_at": 5, "points": 3}}}
# the first order was paid twice, the others once
LIVED_CLOCK = [[call("pay", o=1)], [call("pay", o=1)], [call("pay", o=2)], [call("reopen", o=3), call("pay", o=3)]]


class Clocked(MemoryAdapter):
    """It writes down when an order was paid."""

    now = 1_703_500_000

    def call(self, c):
        out = super().call(c)
        if c.name == "pay" and out.code == 200:
            Clocked.now += 7
            self.state["order"][dict(c.args)["o"]]["paid_at"] = Clocked.now
        return out


@pytest.mark.parametrize("order", [1, 2])
def test_a_number_that_is_another_one_each_time_is_no_change(remember, order):
    memory = remember(Clocked(CLOCK, OPEN_ORDERS), LIVED_CLOCK)
    p = go(Clocked(CLOCK, OPEN_ORDERS), memory, f"order {order}: status = paid")
    assert (p.answer, p.tries, p.changed) == ("done", 1, ())
    assert p.learned == ()  # nor is the new number something it learned


def test_another_change_of_such_a_record_still_shows(remember):
    memory = remember(Clocked(CLOCK, OPEN_ORDERS), LIVED_CLOCK)
    now = parse(CLOCK_TEXT.replace("o.points += 3", "o.points += 2"))
    assert go(Clocked(now, OPEN_ORDERS), memory, "order 2: status = paid").changed == ("pay",)


def test_a_third_number_is_no_second_change(remember):
    # what it did before the change it remembers is set aside, and still tells that the number moves
    memory = remember(Clocked(CLOCK, OPEN_ORDERS), [[call("pay", o=1)], [call("pay", o=1)]])
    first, again = memory.episodes
    memory = replace(memory, episodes=(replace(first, reads=(replace(first.reads[0], cut=True, outdated=True),)), again))
    assert go(Clocked(CLOCK, OPEN_ORDERS), memory, "order 1: status = paid").changed == ()


def test_a_number_that_was_really_changed_twice_has_changed(remember):
    """Unlike a clock's, each of its numbers stayed the same for a while."""
    def gives(n):
        return MemoryAdapter(parse(CLOCK_TEXT.replace("o.points += 3", f"o.points += {n}")), OPEN_ORDERS)
    twice = [[call("pay", o=1)], [call("pay", o=1)]]
    before, since = remember(gives(2), twice), remember(gives(3), twice)
    past = tuple(replace(e, reads=(replace(e.reads[0], cut=True, outdated=True),)) for e in before.episodes)
    memory = replace(since, episodes=(*past, *since.episodes))
    assert go(gives(3), memory, "order 1: status = paid").changed == ()
    assert go(gives(4), memory, "order 1: status = paid").changed == ("pay",)


class Overloaded(MemoryAdapter):
    """Answers 503 to the first calls of a name and does nothing, as while an app is restarting."""

    def __init__(self, world, start, name, times):
        super().__init__(world, start)
        self.name, self.times = name, times

    def call(self, c):
        if c.name == self.name and self.times:
            self.times -= 1
            self.calls_made += 1
            return Outcome(503)
        return super().call(c)


@pytest.mark.parametrize("name", ["pay", "ship"])
def test_an_app_that_is_overloaded_once_teaches_nothing(remember, name):
    memory = remember(MemoryAdapter(SHOP, START), LIVED)
    said = []
    p = go(Overloaded(SHOP, START, name, 1), memory, "order 1: status = shipped", say=said.append)
    assert (p.answer, names(p.way), p.tries, p.learned, p.changed) == ("done", ["pay", "ship"], 1, (), ())
    assert not any(o.code == 503 for t in p.result.tries for o in t.outcomes)
    assert f"{name} answered 503, which it never did before, so FlintAM starts this try over." in said


def test_an_app_that_answers_so_twice_means_it(remember):
    memory = remember(MemoryAdapter(SHOP, START), [[call("pay", o=1)]])
    p = go(Overloaded(SHOP, START, "ship", 1_000), memory, "order 1: status = shipped")
    assert p.answer == "none" and "ship" in p.learned
    assert {o.code for t in p.result.tries for c, o in zip(t.calls, t.outcomes) if c.name == "ship"} == {503}


STAND_TEXT = """
world stand
record user
  role {member}
record shelf
  goods int
record basket
  status {open, paid}
  shelf -> shelf
call add(shelf s) as user u
  else -> 201, new basket(status=open, shelf=s)
call pay(basket b) as user u
  case b.status = open -> 200, b.status = paid, b.shelf.goods -= 1
  else -> 409
"""
STAND = parse(STAND_TEXT)
FULL_STAND = {"user": {1: {"role": "member"}}, "shelf": {1: {"goods": 3}}, "basket": {}}


def test_a_call_that_makes_nothing_any_more_has_changed(remember):
    memory = remember(MemoryAdapter(STAND, FULL_STAND), [[call("add", s=1), call("pay", b=1)]])
    now = parse(STAND_TEXT.replace("-> 201, new basket(status=open, shelf=s)", "-> 201"))
    p = go(MemoryAdapter(now, FULL_STAND), memory, "shelf 1: goods = 2")
    assert (p.answer, p.changed) == ("none", ("add",))


def test_a_record_it_sees_only_by_looking_closer_is_no_change():
    """Once it knows that a call makes records its answer doesn't name, it reads more after that call than before."""
    paid = {"basket": {1: {"status": "paid", "shelf": 1}}}
    before = {"basket": {1: {"status": "open", "shelf": 1}}}
    glance = Transition(call("pay", b=1), before, 200, paid, frozenset({("basket", 1)}), 1, 1)
    closer = replace(glance, after=paid | {"payment": {1: {"amount": 5}}}, touched=glance.touched | {("payment", 1)})
    assert as_before(glance, closer)
    assert not as_before(closer, glance)
