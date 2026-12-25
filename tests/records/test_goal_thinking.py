"""Thinking about a goal: from the learned rules alone, nothing is sent anywhere."""

import pytest

from flint.records.engine import step
from flint.records.goal import Goal, not_seen_to_work, parse_goal, parse_records, think
from flint.records.lang import parse
from flint.records.observe import Transition
from flint.records.schema import Call

# two orders, two people; small enough to count every thought by hand
SHOP = parse("""
world shop
record user
  role {customer, staff}
record product
  stock int
record order
  status {unpaid, paid, shipped, refunded}
  gift bool
  product -> product
  helper -> user

call pay(order o) as user u
  case o.status = unpaid -> 200, o.status = paid
  else -> 409
call ship(order o) as user u
  case u.role != staff -> 403
  case o.status = paid -> 200, o.status = shipped
  else -> 409
call refund(order o) as user u
  case o.status = shipped -> 200, o.status = refunded
  else -> 409
call restock(product p, int n) as user u
  case n < 1 -> 400
  else -> 200, p.stock += n
call close(order o) as user u
  else -> 422
""")
START = {
    "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
    "product": {7: {"stock": 3}},
    "order": {1: {"status": "unpaid", "gift": False, "product": 7, "helper": None},
              2: {"status": "paid", "gift": True, "product": 7, "helper": 2}},
}


def goal(*texts) -> Goal:
    return parse_goal(texts, SHOP.schema)


def order(rid, **fields):
    return {**START, "order": {**START["order"], rid: {**START["order"][rid], **fields}}}


# ------------------------------------------------------------------ the goal


def test_a_goal_holds_when_every_condition_does():
    g = goal("order 1: status = paid and gift = false", "product 7: stock >= 3")
    assert not g.holds(START)
    assert g.holds(order(1, status="paid"))
    assert not g.holds(order(1, status="paid", gift=True))


@pytest.mark.parametrize("text, true_at_the_start", [
    ("order 1: helper is none", True),
    ("order 2: helper is none", False),
    ("order 2: helper = 2", True),
    ("order 1: status in {paid, shipped}", False),
    ("order 2: status in {paid, shipped}", True),
    ("order 1: product.stock < 3", False),
    ("order 1: product.stock = 3", True),
    ("order#2: gift = true", True),
])
def test_conditions_are_those_of_the_rule_language(text, true_at_the_start):
    assert goal(text).holds(START) is true_at_the_start


def test_a_record_that_is_gone_meets_no_condition():
    gone = {**START, "order": {2: START["order"][2]}}
    assert not goal("order 1: helper is none").holds(gone)
    assert not goal("order 1: status != paid").holds(gone)


def test_a_goal_reads_back_as_it_was_written():
    texts = ("order 1: status = paid and gift = false", "order 2: helper is none", "product 7: stock >= 3")
    assert goal(*texts).texts == texts


@pytest.mark.parametrize("text, says", [
    ("order 1 is paid", "order 3: status = paid"),  # an example of how to write one
    ("parcel 1: status = paid", "no record type parcel; there are user, product and order"),
    ("order 1: state = paid", "order has no field 'state'"),
    ("order 1: status = payd", "status can be unpaid, paid, shipped or refunded, not payd"),
    ("order 1: status in {paid, sent}", "status can be unpaid, paid, shipped or refunded, not sent"),
    ("order 1: gift = 1", "gift can be true or false, not 1"),
    ("product 7: stock = many", "stock is a number, not many"),
    ("order 1: status > 3", "status can be unpaid, paid, shipped or refunded, not 3"),
    ("order 1: helper = ann", "helper is the number of a user, not ann"),
    ("order 1: status > paid", "status can only be compared with =, != or in"),
    ("order 1: status = order.gift", "status and order.gift are not the same kind of value"),
    ("order 1: status.name = paid", "status leads to no other record"),
])
def test_a_goal_that_makes_no_sense_says_why(text, says):
    with pytest.raises(ValueError) as e:
        goal(text)
    assert says in str(e.value)
    assert text in str(e.value)


def test_a_goal_about_a_record_that_isnt_there_says_which_are():
    with pytest.raises(ValueError, match="no order 9 at the start; there are 1 and 2"):
        goal("order 9: status = paid").check(START)
    goal("order 2: status = paid").check(START)


# ------------------------------------------------------------------ thinking


def test_it_is_like_that_already():
    t = think(SHOP, START, goal("order 2: status = paid"))
    assert (t.answer, t.way, t.imagined) == ("already", (), 0)


def test_it_finds_the_shortest_way():
    t = think(SHOP, START, goal("order 1: status = shipped"))
    assert t.answer == "way"
    assert [(c.name, dict(c.args)) for c in t.way] == [("pay", {"o": 1}), ("ship", {"o": 1})]
    assert t.way[1].caller == 2  # only staff may ship


def test_all_conditions_must_be_true_at_the_same_time():
    t = think(SHOP, START, goal("order 1: status = paid", "order 2: status = shipped"))
    assert sorted(c.name for c in t.way) == ["pay", "ship"]


def test_no_way_says_how_far_it_looked():
    # nothing changes a gift, so there is none however far it looks
    t = think(SHOP, START, goal("order 1: gift = true"), steps=2)
    assert (t.answer, t.way, t.steps) == ("none", (), 2)


def test_a_way_longer_than_it_may_look_is_not_found():
    g = goal("order 1: status = refunded")  # pay, ship, refund
    assert think(SHOP, START, g, steps=2).answer == "none"
    assert len(think(SHOP, START, g, steps=3).way) == 3


def test_refused_calls_are_thoughts_too():
    # one step: pay 2 orders (its caller doesn't matter), ship 2 orders x 2 people, refund 2 orders,
    # restock 1 product with 0 to 3, and close once, since it answers the same whatever it is asked
    t = think(SHOP, START, goal("order 1: gift = true"), steps=1)
    assert t.imagined == 2 + 4 + 2 + 4 + 1


def test_out_of_thoughts_after_the_first_step_counts_only_whole_steps():
    t = think(SHOP, START, goal("order 1: gift = true"), steps=3, most=13 + 5)
    assert (t.answer, t.steps, t.imagined) == ("none", 1, 18)


def test_out_of_thoughts_within_the_first_step_is_not_sure():
    t = think(SHOP, START, goal("order 1: gift = true"), steps=3, most=12)
    assert (t.answer, t.steps, t.imagined) == ("unsure", 0, 12)


def test_the_last_thought_it_may_have_still_counts():
    t = think(SHOP, START, goal("order 1: gift = true"), steps=1, most=13)
    assert (t.answer, t.steps) == ("none", 1)


def test_a_number_in_the_goal_is_one_it_tries():
    t = think(SHOP, START, goal("product 7: stock = 50"))
    assert t.way == (Call("restock", (("p", 7), ("n", 47)), 1),)


@pytest.mark.parametrize("text, n", [("product 7: stock > 90", 88), ("product 7: stock >= 90", 87)])
def test_a_limit_in_the_goal_gives_the_number_just_past_it(text, n):
    assert dict(think(SHOP, START, goal(text)).way[0].args)["n"] == n


def test_the_missing_amount_is_worked_out_again_at_every_step():
    world = parse("""
world store
record user
  role {member}
record product
  stock int
  sold int
call sell(product p) as user u
  else -> 200, p.stock -= 5, p.sold += 1
call restock(product p, int n) as user u
  else -> 200, p.stock += n
""")
    start = {"user": {1: {"role": "member"}}, "product": {7: {"stock": 8, "sold": 0}}}
    t = think(world, start, parse_goal(["product 7: stock = 50 and sold = 1"], world.schema))
    assert [(c.name, dict(c.args)) for c in t.way] == [("sell", {"p": 7}), ("restock", {"p": 7, "n": 47})]


def test_only_some_records_means_only_calls_on_those():
    # order 1 alone: pay, ship x 2, refund, close; order 2 and the product stay out
    t = think(SHOP, START, goal("order 1: gift = true"), only=parse_records("order 1", SHOP.schema), steps=1)
    assert t.imagined == 1 + 2 + 1 + 1


def test_the_goals_own_records_are_always_among_them():
    g = goal("order 1: status = paid")
    assert think(SHOP, START, g, only=parse_records("product 7", SHOP.schema)).answer == "way"


def test_a_record_the_goal_points_at_may_be_used():
    world = parse("""
world desk
record user
  role {member}
record order
  helper -> user
call give(order o, user h) as user u
  else -> 200, o.helper = h
""")
    start = {"user": {1: {"role": "member"}, 2: {"role": "member"}, 3: {"role": "member"}},
             "order": {1: {"helper": None}, 2: {"helper": None}}}
    g = parse_goal(["order 1: helper = 3"], world.schema)
    t = think(world, start, g, only=parse_records("order 1", world.schema))
    assert (t.answer, dict(t.way[0].args), t.imagined) == ("way", {"o": 1, "h": 3}, 1)


def test_calls_that_name_no_record_are_left_out_when_only_some_records_count():
    world = parse("""
world desk
record user
  role {member}
record order
  done bool
call finish_all() as user u
  else -> 200
call finish(order o) as user u
  else -> 200, o.done = true
""")
    start = {"user": {1: {"role": "member"}}, "order": {1: {"done": False}}}
    names = []
    think(world, start, parse_goal(["order 1: done is none"], world.schema), steps=1,
          only=parse_records("order 1", world.schema), note=lambda *a: names.append(a[1].name))
    assert names == ["finish"]


def test_a_record_made_on_the_way_may_be_used():
    world = parse("""
world notes
record user
  role {member}
record topic
  open bool
  best -> note
record note
  ready bool
  topic -> topic
call write(topic t) as user u
  else -> 201, new note(ready=false, topic=t)
call finish(note n) as user u
  else -> 200, n.ready = true
call praise(note n) as user u
  case n.ready = true -> 200, n.topic.best = n
  else -> 409
""")
    start = {"user": {1: {"role": "member"}}, "topic": {1: {"open": True, "best": None}, 2: {"open": True, "best": None}},
             "note": {5: {"ready": True, "topic": 2}}}
    g = parse_goal(["topic 1: best is not none"], world.schema)
    t = think(world, start, g, only=parse_records("topic 1", world.schema))
    assert [c.name for c in t.way] == ["write", "finish", "praise"]
    assert dict(t.way[2].args) == {"n": 6}


def test_a_way_that_failed_is_not_taken_again_but_another_to_the_same_place_is():
    world = parse("""
world doors
record user
  role {member}
record door
  open bool
call push(door d) as user u
  else -> 200, d.open = true
call pull(door d) as user u
  else -> 200, d.open = true
""")
    start = {"user": {1: {"role": "member"}}, "door": {1: {"open": False}}}
    g = parse_goal(["door 1: open = true"], world.schema)
    first = think(world, start, g)
    assert [c.name for c in first.way] == ["push"]
    second = think(world, start, g, failed={first.way})
    assert [c.name for c in second.way] == ["pull"]
    third = think(world, start, g, failed={first.way, second.way}, steps=1)
    assert third.answer == "none"


def test_the_same_goal_gives_the_same_thoughts():
    def thoughts():
        seen = []
        t = think(SHOP, START, goal("order 1: status = shipped"), note=lambda *a: seen.append(a))
        return t, seen
    (a, first), (b, second) = thoughts(), thoughts()
    assert a == b and first == second
    assert len(first) == a.imagined


def test_every_thought_is_told_with_what_it_expects():
    seen = []
    think(SHOP, START, goal("order 1: status = paid"), steps=1, note=lambda *a: seen.append(a))
    came_from, call, code, went_to, before, after = seen[0]
    assert (came_from, call.name, dict(call.args), code) == (0, "pay", {"o": 1}, 200)
    assert went_to == 1 and before is START and after["order"][1]["status"] == "paid"


def test_a_refused_thought_leads_nowhere_new():
    seen = []
    think(SHOP, START, goal("order 1: gift = true"), steps=1, note=lambda *a: seen.append(a))
    refused = [t for t in seen if t[1].name == "close"]
    assert [(t[2], t[3]) for t in refused] == [(422, 0)]


# ------------------------------------------------------------------ records


def test_records_are_read_from_a_list():
    assert parse_records("order 1, order#2,product 7", SHOP.schema) == {("order", 1), ("order", 2), ("product", 7)}


@pytest.mark.parametrize("text, says", [("parcel 1", "no record type parcel"), ("order", "order 3, product 1")])
def test_a_list_of_records_that_makes_no_sense_says_why(text, says):
    with pytest.raises(ValueError) as e:
        parse_records(text, SHOP.schema)
    assert says in str(e.value)


# -------------------------------------------------------- never seen to work


def tried(name, caller, **args):
    call = Call(name, tuple(args.items()), caller)
    out, after, _ = step(SHOP, START, call)
    return Transition(call, START, out.code, {}, frozenset(), 1, 0)


def test_the_calls_on_its_records_that_were_never_seen_to_work():
    seen = [tried("pay", 1, o=1), tried("ship", 1, o=2), tried("ship", 2, o=2), tried("close", 1, o=1)]
    # refund was never tried, close was always refused; restock is about products only
    assert not_seen_to_work(SHOP.schema, seen, goal("order 1: gift = true")) == ["refund", "close"]


def test_never_seen_to_work_counts_the_records_it_may_use_too():
    only = parse_records("product 7", SHOP.schema)
    seen = [tried("pay", 1, o=1), tried("ship", 2, o=2)]
    assert not_seen_to_work(SHOP.schema, seen, goal("order 1: gift = true"), only) == ["refund", "restock", "close"]
