"""Thinking about a goal: from the learned rules alone, nothing is sent anywhere."""

import pytest

from flint.records.engine import step
from flint.records.goal import Beliefs, Goal, not_seen_to_work, parse_goal, parse_records
from flint.records.goal import think as think_with
from flint.records.lang import parse
from flint.records.observe import Transition, left_by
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


def think(world, start, g, seen=(), **kw):
    return think_with(Beliefs(world, start, seen), g, **kw)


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


def test_a_word_that_is_also_the_name_of_its_record_is_a_word():
    office = parse("""
world office
record user
  role {user, admin}
call demote(user x) as user u
  else -> 200, x.role = user
""")
    start = {"user": {1: {"role": "admin"}, 2: {"role": "user"}}}
    g = parse_goal(["user 1: role = user"], office.schema)
    assert (g.holds(start), g.texts) == (False, ("user 1: role = user",))
    assert parse_goal(["user 1: role != user"], office.schema).holds(start)
    assert think(office, start, g).way == (call("demote", 1, x=1),)


def test_a_goal_reads_back_as_it_was_written():
    texts = ("order 1: status = paid and gift = false", "order 2: helper is none", "product 7: stock >= 3")
    assert goal(*texts).texts == texts


@pytest.mark.parametrize("text, says", [
    ("order 1 is paid", 'a goal is written like this, in quotes: "order 3: status = paid"'),  # an example of how to write one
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


@pytest.mark.parametrize("text, right", [
    ("order 1: status refunded", "order 1: status = refunded"),
    ("order 1: status: refunded", "order 1: status = refunded"),
    ("order 1: status == refunded", "order 1: status = refunded"),
    ("order 1: status is refunded", "order 1: status = refunded"),
    ("order 1: status is not refunded", "order 1: status != refunded"),
    ('order 1: status = "refunded"', "order 1: status = refunded"),
    ("order 1: product.stock => 4", "order 1: product.stock >= 4"),
    ("order 1: status = paid, gift = true", "order 1: status = paid and gift = true"),
    ("order 1: status in {paid, shipped}, gift = true", "order 1: status in {paid, shipped} and gift = true"),
    ("order#1: status = paid AND gift: true", "order 1: status = paid and gift = true"),
    ("order 1: status = paid or status = shipped", "order 1: status in {paid, shipped}"),
    ("order 1: status = paid or shipped", "order 1: status in {paid, shipped}"),
    ("order 1: helper = user 2", "order 1: helper = 2"),
    ("order 1: helper = user#2", "order 1: helper = 2"),
    ("order 1: helper = user 2 or user 3", "order 1: helper in {2, 3}"),
])
def test_a_goal_written_another_way_says_how_to_write_it(text, right):
    with pytest.raises(ValueError) as e:
        goal(text)
    assert str(e.value) == f'"{text}": write it like this: "{right}"'
    goal(right)


@pytest.mark.parametrize("text, says", [
    ("order 1: status == payd", "status can be unpaid, paid, shipped or refunded, not payd"),
    ("order 1: product = user 2", "product is the number of a product, not user 2"),
    ("order 1: status = paid or gift = true",
     '"or" can only stand between values of one field, as in: status in {paid, shipped}'),
    ("order 1: gift", 'a condition is written like this: status = paid. Several are joined with "and"'),
    ("order 1: status = paid = 3", 'a condition is written like this: status = paid. Several are joined with "and"'),
    ("order 1: product.stock = 4.5", 'a condition is written like this: status = paid. Several are joined with "and"'),
])
def test_a_goal_with_no_clear_meaning_says_what_stands_in_the_way(text, says):
    with pytest.raises(ValueError) as e:
        goal(text)
    assert str(e.value) == f'"{text}": {says}'


def test_a_goal_without_quotes_is_shown_with_them():
    for texts in (["order", "1:", "status", "=", "refunded"], ["order 1:", "status = refunded"]):
        with pytest.raises(ValueError) as e:
            goal(*texts)
        assert str(e.value) == 'put the goal in quotes: "order 1: status = refunded"'
    with pytest.raises(ValueError, match='put the goal in quotes: "order 1: status = refunded and gift = true"'):
        goal(*"order 1: status == refunded, gift = true".split())


@pytest.mark.parametrize("wrong, says", [
    ("order 2 status = shipped", 'a goal is written like this, in quotes: "order 3: status = paid"'),
    ("product.stock = 2", 'a goal is written like this, in quotes: "order 3: status = paid"'),
])
def test_of_several_goals_the_one_that_is_written_wrongly_is_named(wrong, says):
    for texts in (["order 1: status = paid", wrong], ["order 1: status = paid", wrong, "product 7: stock = 3"]):
        with pytest.raises(ValueError) as e:
            goal(*texts)
        assert str(e.value) == f'"{wrong}": {says}'
    # one goal that was taken apart is still put together
    with pytest.raises(ValueError, match='put the goal in quotes: "order 1: status = paid and gift = true"'):
        goal("order 1: status = paid", "and", "gift = true")


@pytest.mark.parametrize("text, numbers", [
    ("product 7: stock = 50", [50, 47]),
    ("product 7: stock < 1", [3, -3, 0]),
    ("product 7: stock in {9, 3}", [3, 0, 9, 6]),
    ("product 7: stock > 3 and stock != 8", [1, 4]),
    ("order 1: status = paid", []),
])
def test_the_number_a_goal_names_comes_first_and_for_less_or_more_the_smallest_step(text, numbers):
    assert goal(text).numbers(START) == numbers


def test_a_goal_is_about_the_fields_its_conditions_look_at():
    g = goal("order 1: gift = true and product.stock < 3", "product 7: stock > 0")
    assert g.fields == {("order", "gift"), ("order", "product"), ("product", "stock")}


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


def test_an_amount_it_used_before_is_one_it_tries():
    till = parse("""
world till
record user
  role {member}
record bill
  status {open, closed}
  total int
  paid int
call pay(bill b, int amount) as user u
  else -> 200, b.paid += amount
call close(bill b) as user u
  case b.paid >= b.total -> 200, b.status = closed
  else -> 409
""")
    start = {"user": {1: {"role": "member"}}, "bill": {b: {"status": "open", "total": 70, "paid": 0} for b in (1, 2)}}
    paid = Transition(call("pay", 1, b=2, amount=70), start, 200, {"bill": {2: {"status": "open", "total": 70, "paid": 70}}},
                      frozenset({("bill", 2)}), 1, -1)
    g = parse_goal(["bill 1: status = closed"], till.schema)
    assert think(till, start, g).answer == "none"
    assert think(till, start, g, [paid]).way == (call("pay", 1, b=1, amount=70), call("close", 1, b=1))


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


STORE = parse("""
world store
record user
  role {member}
record product
  stock int
call adjust(product p, int by) as user u
  else -> 200, p.stock += by
""")
SHELF = {"user": {1: {"role": "member"}}, "product": {1: {"stock": 50}}}


@pytest.mark.parametrize("text, by", [("product 1: stock = 40", -10), ("product 1: stock < 50", -2), ("product 1: stock = 60", 10)])
def test_a_number_below_zero_is_one_it_tries_where_the_app_took_one(text, by):
    took = Transition(call("adjust", 1, p=1, by=-2), SHELF, 200, {"product": {1: {"stock": 48}}}, frozenset({("product", 1)}), 1, -1)
    assert think(STORE, SHELF, parse_goal([text], STORE.schema), [took]).way == (call("adjust", 1, p=1, by=by),)


def test_what_is_too_much_is_taken_away_rather_than_added_below_zero():
    bank = parse("""
world bank
record user
  role {member}
record account
  balance int
call earn(account a, int n) as user u
  else -> 200, a.balance += n
call spend(account a, int n) as user u
  else -> 200, a.balance -= n
""")
    start = {"user": {1: {"role": "member"}}, "account": {1: {"balance": 50}}}
    assert think(bank, start, parse_goal(["account 1: balance = 40"], bank.schema)).way == (call("spend", 1, a=1, n=10),)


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


DESK = parse("""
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
OPEN = {"user": {1: {"role": "member"}}, "order": {1: {"done": False}}}


def test_the_records_that_its_conditions_lead_to_are_among_them_too():
    g = goal("order 1: product.stock = 5")
    assert think(SHOP, START, g, only=parse_records("order 1", SHOP.schema)).way == (call("restock", 1, p=7, n=2),)


def test_calls_that_name_no_record_are_left_out_when_only_some_records_count():
    heard = []
    think(DESK, OPEN, parse_goal(["order 1: done is none"], DESK.schema), steps=1,
          only=parse_records("order 1", DESK.schema), note=lambda *a: heard.append(a[1].name))
    assert heard == ["finish"]


def test_so_is_a_way_it_took_before_with_such_a_call():
    took = did((call("finish_all"), 200, {"order": {1: {"done": True}}}), start=OPEN)
    g = parse_goal(["order 1: done = true"], DESK.schema)
    assert names(think(DESK, OPEN, g, took)) == ["finish_all"]
    assert names(think(DESK, OPEN, g, took, only=parse_records("order 1", DESK.schema))) == ["finish"]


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


# ------------------------------------------------------- what it did before


def call(name, caller=1, **args):
    return Call(name, tuple(args.items()), caller)


def did(*calls, start=START, n=1):
    """A try it remembers: each call, the code it gave and the records read back after it."""
    out, state = [], start
    for c, code, after in calls:
        touched = frozenset((typ, rid) for typ, recs in after.items() for rid in recs)
        out.append(Transition(c, state, code, after, touched, n, -1))
        state = left_by(out[-1])
    return out


def read(rid, **fields):
    return {"order": {rid: {**START["order"][rid], **fields}}}


def names(t):
    return [c.name for c in t.way]


def test_what_it_did_before_counts_more_than_its_rules():
    g = goal("order 1: status = paid")
    refused = did((call("pay", 1, o=1), 409, {})) + did((call("pay", 2, o=1), 409, {}), n=2)
    assert think(SHOP, START, g, steps=1).answer == "way"
    assert think(SHOP, START, g, refused, steps=1).answer == "none"


def test_where_its_rules_were_wrong_a_call_does_the_same_again_on_records_that_look_the_same():
    g = goal("order 1: status = paid")
    refused = did((call("pay", 1, o=1), 409, {})) + did((call("pay", 2, o=1), 409, {}), n=2)
    # sending another order first makes no difference, but more of its own product might
    assert think(SHOP, START, g, refused, only=[("order", 2)]).answer == "none"
    assert names(think(SHOP, START, g, refused, only=[("product", 7)])) == ["restock", "pay"]


TEAMS = parse("""
world teams
record team
  plan {free, paid}
record user
  role {customer, staff}
  team -> team
record product
  stock int
record order
  status {unpaid, paid}
  gift bool
  product -> product
call pay(order o) as user u
  case o.status = unpaid -> 200, o.status = paid
  else -> 409
""")
THEN = {"team": {3: {"plan": "free"}}, "user": {1: {"role": "customer", "team": 3}},
        "product": {7: {"stock": 1}, 8: {"stock": 1}},
        "order": {1: {"status": "unpaid", "gift": False, "product": 7},
                  2: {"status": "unpaid", "gift": False, "product": 8}}}


def later(typ, rid, **fields):
    return {**THEN, typ: {**THEN[typ], rid: {**THEN[typ][rid], **fields}}}


@pytest.mark.parametrize("now, answer", [
    (later("order", 1, gift=True), "way"),  # the order itself, what it is for, who pays, and their team:
    (later("product", 7, stock=2), "way"),  # a rule could look at these, so one of them may be why
    (later("user", 1, role="staff"), "way"),
    (later("team", 3, plan="paid"), "way"),
    (later("order", 2, gift=True), "none"),
    (later("product", 8, stock=2), "none"),
])
def test_the_same_look_is_that_of_every_record_a_rule_could_look_at(now, answer):
    refused = did((call("pay", 1, o=1), 409, {}), start=THEN)
    assert think(TEAMS, now, parse_goal(["order 1: status = paid"], TEAMS.schema), refused, steps=1).answer == answer


@pytest.mark.parametrize("now, answer", [(later("product", 8, stock=2), "way"), (later("order", 2, gift=True), "none")])
def test_what_it_changed_out_of_sight_must_look_the_same_too(now, answer):
    # paying the first order paid the second one as well
    orders = {o: {**THEN["order"][o], "status": "paid"} for o in (1, 2)}
    both = Transition(call("pay", 1, o=1), THEN, 200, {"order": {1: orders[1]}}, frozenset({("order", 1)}), 1, -1,
                      {"order": {2: orders[2]}})
    g = parse_goal(["order 1: status = paid", "order 2: status = paid"], TEAMS.schema)
    assert think(TEAMS, now, g, [both], steps=1).answer == answer


def test_a_call_refused_as_before_is_a_thought_too():
    refused = did((call("pay", 1, o=1), 409, {}), start=order(2, status="shipped"))
    assert think(SHOP, START, goal("order 1: gift = true"), refused, steps=1).imagined == 13


def test_what_a_call_changed_then_it_changes_again():
    # paying it sent it at once, on a day when order 2 was on its way
    sent = did((call("pay", 1, o=1), 200, read(1, status="shipped")), start=order(2, status="shipped"))
    assert names(think(SHOP, START, goal("order 1: status = refunded"), sent)) == ["pay", "refund"]
    unclear = Beliefs(SHOP, START, sent, unclear={0})
    assert names(think_with(unclear, goal("order 1: status = refunded"))) == ["pay", "ship", "refund"]


def test_of_two_times_the_more_similar_one_counts_and_else_the_last():
    def day(two, seven):
        return {"user": {1: START["user"][1]}, "product": {7: {"stock": 3}, 8: {"stock": seven}},
                "order": {1: START["order"][1], 2: {**START["order"][2], "status": two}}}

    def pays(start, *seen):
        return think(SHOP, start, goal("order 1: status = paid"), sum(seen, []), steps=1).answer == "way"

    def worked(start, n):
        return did((call("pay", 1, o=1), 200, read(1, status="paid")), start=start, n=n)

    def refused(start, n):
        return did((call("pay", 1, o=1), 409, {}), start=start, n=n)

    assert pays(day("shipped", 9), worked(day("shipped", 5), 1), refused(day("paid", 5), 2))
    assert not pays(day("paid", 9), worked(day("shipped", 5), 1), refused(day("paid", 5), 2))
    assert not pays(day("paid", 9), worked(day("paid", 5), 1), refused(day("paid", 5), 2))
    assert pays(day("paid", 9), refused(day("paid", 5), 1), worked(day("paid", 5), 2))


def test_it_thinks_on_from_what_really_happened():
    # paying the order sent it at once, which its rules don't say
    sent = did((call("pay", 1, o=1), 200, read(1, status="shipped")))
    g = goal("order 1: status = refunded")
    assert names(think(SHOP, START, g)) == ["pay", "ship", "refund"]
    assert names(think(SHOP, START, g, sent)) == ["pay", "refund"]


def test_a_later_call_counts_after_the_same_calls():
    g, mine = goal("order 1: status = shipped"), parse_records("order 1", SHOP.schema)
    stuck = did((call("pay", 1, o=1), 200, read(1, status="paid")), (call("ship", 2, o=1), 409, {}))
    assert names(think(SHOP, START, g, only=mine, steps=2)) == ["pay", "ship"]
    assert think(SHOP, START, g, stuck, only=mine, steps=2).answer == "none"


def test_a_call_counts_only_after_the_same_calls():
    g = goal("order 1: status = paid")
    late = did((call("restock", 1, p=7, n=1), 200, {"product": {7: {"stock": 4}}}), (call("pay", 1, o=1), 409, {}))
    assert think(SHOP, START, g, late).way == (call("pay", 1, o=1),)


def test_a_try_from_another_start_doesnt_count():
    other = {**START, "product": {7: {"stock": 4}}}
    refused = did((call("pay", 1, o=1), 409, {}), start=other)
    assert think(SHOP, START, goal("order 1: status = paid"), refused).way == (call("pay", 1, o=1),)


def test_the_last_time_counts():
    then = did((call("pay", 1, o=1), 409, {}))
    now = did((call("pay", 1, o=1), 200, read(1, status="shipped")), n=2)
    assert names(think(SHOP, START, goal("order 1: status = shipped"), then + now)) == ["pay"]


def test_what_came_after_a_call_that_does_something_else_now_doesnt_count():
    sent = did((call("pay", 2, o=1), 200, read(1, status="paid")), (call("ship", 2, o=1), 200, read(1, status="shipped")))
    at_once = did((call("pay", 2, o=1), 200, read(1, status="shipped")), n=2)  # paying sends it now
    way = (call("pay", 2, o=1), call("ship", 2, o=1))
    assert [code for _, code, _, _ in Beliefs(SHOP, START, sent).follow(way)] == [200, 200]
    assert [code for _, code, _, _ in Beliefs(SHOP, START, sent + at_once).follow(way)] == [200, 409]


# a way it took to send order 1: user 2 paid it too, and it would think of user 1 first
SENT = did((call("pay", 2, o=1), 200, read(1, status="paid")), (call("ship", 2, o=1), 200, read(1, status="shipped")))
TOOK = (call("pay", 2, o=1), call("ship", 2, o=1))


def test_a_way_it_took_before_comes_before_another_as_long():
    g = goal("order 1: status = shipped")
    assert think(SHOP, START, g).way == (call("pay", 1, o=1), call("ship", 2, o=1))
    t = think(SHOP, START, g, SENT)
    assert (t.answer, t.way, t.known) == ("way", TOOK, True)


def test_a_shorter_way_by_its_rules_comes_before_the_one_it_took():
    detour = did((call("restock", 1, p=7, n=1), 200, {"product": {7: {"stock": 4}}}),
                 (call("pay", 2, o=1), 200, read(1, status="paid")))
    t = think(SHOP, START, goal("order 1: status = paid"), detour)
    assert (t.way, t.known) == ((call("pay", 1, o=1),), False)


def test_of_the_ways_it_took_the_shortest_comes_first():
    detour = did((call("restock", 2, p=7, n=5), 200, {"product": {7: {"stock": 8}}}),
                 (call("pay", 2, o=1), 200, read(1, status="paid")), (call("ship", 2, o=1), 200, read(1, status="shipped")))
    again = did(*((t.call, t.code, t.after) for t in SENT), n=2)
    g = goal("order 1: status = shipped")
    assert [len(way) for way in Beliefs(SHOP, START, detour + again).ways_to(g)] == [3, 2]
    assert think(SHOP, START, g, detour + again).way == TOOK


def test_it_remembers_a_way_when_its_thoughts_run_out():
    g = goal("order 1: status = shipped")
    assert think(SHOP, START, g, most=1).answer == "unsure"
    assert think(SHOP, START, g, SENT, most=1).way == TOOK


def test_it_looks_no_further_than_a_shorter_way_could_be():
    heard = []
    t = think(SHOP, START, goal("order 1: status = shipped"), SENT, note=lambda *a: heard.append(a))
    assert {a[0] for a in heard} == {0}  # only first steps
    assert (t.steps, t.imagined) == (1, len(heard))


@pytest.mark.parametrize("why_not", [
    {"failed": {TOOK}}, {"failed": {TOOK[:1]}}, {"steps": 1},
])
def test_a_way_it_took_before_isnt_taken_when_it_may_not(why_not):
    assert think(SHOP, START, goal("order 1: status = shipped"), SENT, **why_not).way != TOOK


def test_a_way_it_took_before_may_name_only_the_records_it_may():
    g = goal("order 1: status = paid")
    refused = did((call("pay", 1, o=1), 409, {})) + did((call("pay", 2, o=1), 409, {}), n=2)
    detour = did((call("restock", 2, p=7, n=5), 200, {"product": {7: {"stock": 8}}}),
                 (call("pay", 2, o=1), 200, read(1, status="paid")), n=3)
    assert think(SHOP, START, g, refused + detour).known
    assert think(SHOP, START, g, refused + detour, only=[("product", 7)]).known
    assert think(SHOP, START, g, refused + detour, only=[("order", 1)]).answer == "none"


def test_a_way_whose_first_call_does_something_else_now_got_nowhere():
    refused = did((call("pay", 2, o=1), 409, {}), n=2)
    t = think(SHOP, START, goal("order 1: status = shipped"), SENT + refused)
    assert (t.way, t.known) == ((call("pay", 1, o=1), call("ship", 2, o=1)), False)


def test_what_isnt_clear_doesnt_count():
    calls = did((call("pay", 1, o=1), 409, {}), (call("pay", 1, o=1), 200, read(1, status="shipped")))
    g = goal("order 1: status = paid")
    assert think_with(Beliefs(SHOP, START, calls, unclear={0}), g).way == (call("pay", 1, o=1),)
    # nor does anything after it
    twice = (call("pay", 1, o=1), call("pay", 1, o=1))
    clear, unclear = Beliefs(SHOP, START, calls), Beliefs(SHOP, START, calls, unclear={0})
    assert [code for _, code, _, _ in clear.follow(twice)] == [409, 200]
    assert [code for _, code, _, _ in unclear.follow(twice)] == [200, 409]


def test_the_same_records_are_the_same_situation_in_whatever_order_they_were_read():
    backwards = dict(reversed(START["order"][1].items()))
    refused, heard = did((call("pay", 1, o=1), 409, {"order": {1: backwards}})), []
    think(SHOP, START, goal("order 1: gift = true"), refused, steps=1, note=lambda *a: heard.append(a))
    assert [(a[2], a[3]) for a in heard if a[1] == call("pay", 1, o=1)] == [(409, 0)]


def test_a_new_record_with_a_number_nobody_could_foresee_is_left_to_the_rules():
    world = parse("""
world desk
record user
  role {member}
  done int
record note
  open bool
call write() as user u
  else -> 201, new note(open=true)
call shut(note n) as user u
  case n.open = true -> 200, n.open = false, u.done += 1
  else -> 409
""")
    start = {"user": {1: {"role": "member", "done": 0}}, "note": {3: {"open": False}}}
    g = parse_goal(["user 1: done = 1"], world.schema)
    for number, way in ((4, 4), (57, 4)):  # its own numbers start where they like
        wrote = did((call("write", 1), 201, {"note": {number: {"open": True}}}), start=start)
        assert think(world, start, g, wrote).way == (call("write", 1), call("shut", 1, n=way))


def test_a_way_is_followed_by_what_it_did_and_then_by_its_rules():
    sent = did((call("pay", 1, o=1), 200, read(1, status="shipped")))
    way = (call("pay", 1, o=1), call("refund", 1, o=1))
    steps = list(Beliefs(SHOP, START, sent).follow(way))
    assert [(c, code) for c, code, _, _ in steps] == [(way[0], 200), (way[1], 200)]
    assert steps[0][2] is START and steps[1][2] is steps[0][3]
    assert steps[0][3]["order"][1]["status"] == "shipped" and steps[1][3]["order"][1]["status"] == "refunded"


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


def test_a_call_that_made_a_record_most_times_does_so_again():
    rooms = parse("""
world rooms
record user
  role {member}
record room
  open bool
record note
  room -> room
call light(room r) as user u
  else -> 200, r.open = false
call book(room r) as user u
  else -> 201, new note(room=r)
""")
    start = {"user": {1: {"role": "member"}}, "room": {1: {"open": True}, 2: {"open": True}, 3: {"open": True}}, "note": {}}
    book, light = call("book", 1, r=1), lambda r: call("light", 1, r=r)
    dark = lambda *rs: {**start, "room": {r: {"open": r not in rs} for r in (1, 2, 3)}}
    made = lambda before, n: Transition(book, before, 201, {"note": {1: {"room": 1}}}, frozenset({("note", 1)}), n, -1)
    refused = Transition(book, dark(2), 409, {}, frozenset(), 1, -1)
    # it was refused once, nobody knows why, after the light went out in room 2
    lived = Beliefs(rooms, start, [refused, made(start, 2), made(dark(3), 3)])
    assert [code for _, code, *_ in lived.follow((light(3), book))] == [200, 201]
    assert [code for _, code, *_ in lived.follow((light(2), book))] == [200, 409]
    assert [code for _, code, *_ in Beliefs(rooms, start, [refused]).follow((light(3), book))] == [200, 409]
