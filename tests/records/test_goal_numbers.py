"""The right amount: numbers that nobody told it, but that stand on the records it looks at."""

import pytest

from flint.adapters.memory import MemoryAdapter
from flint.records import experiment
from flint.records import goal as goal_module
from flint.records.engine import step
from flint.records.goal import Beliefs, believes, parse_goal, parse_records, think, think_again
from flint.records.lang import format_world, parse

from test_goal_doing import call, go, names, remember  # noqa: F401 (a fixture)
from test_goal_experiments import experiments

# a bill can only be paid when there is enough in its till
TILLS_TEXT = """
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
  case b.paid = true -> 409
  case b.amount <= b.till.left -> 200, b.paid = true, b.till.left -= b.amount
  else -> 409
"""
TILLS = parse(TILLS_TEXT)
SHORT = {"user": {1: {"role": "clerk"}}, "till": {1: {"left": 100}, 2: {"left": 9_000}},
         "bill": {1: {"till": 1, "amount": 250, "paid": False}, 2: {"till": 1, "amount": 80, "paid": False},
                  3: {"till": 2, "amount": 7_000, "paid": True}}}


def goal(*texts, world=TILLS):
    return parse_goal(texts, world.schema)


# ------------------------------------------------- thinking once more, closely


@pytest.mark.parametrize("enough, missing", [("<=", 150), ("<", 151)])
def test_the_number_missing_between_two_on_its_records_is_one_it_tries(enough, missing):
    tills = parse(TILLS_TEXT.replace("b.amount <=", f"b.amount {enough}"))
    beliefs = Beliefs(tills, SHORT)
    assert think(beliefs, goal("bill 1: paid = true")).answer == "none"
    assert think_again(beliefs, goal("bill 1: paid = true")).way == (call("fill", t=1, n=missing), call("pay", b=1))


def test_with_the_missing_number_it_gets_there(remember):
    memory = remember(MemoryAdapter(TILLS, SHORT), [[call("pay", b=2)], [call("pay", b=1)], [call("fill", t=1, n=2)]])
    app = MemoryAdapter(TILLS, SHORT)
    p = go(app, memory, "bill 1: paid = true")
    assert (p.answer, names(p.way), p.experiments) == ("done", ["fill", "pay"], 0)
    assert app.state["bill"][1]["paid"]


def test_what_it_finds_at_first_stays_as_it_is():
    beliefs, heard = Beliefs(TILLS, SHORT), []
    first = think(beliefs, goal("till 1: left = 170"))
    assert first.way == (call("fill", t=1, n=70),)
    assert think_again(beliefs, goal("till 1: left = 170"), note=lambda *a: heard.append(a)) == first
    assert len(heard) == first.imagined


def test_thinking_again_counts_a_call_once():
    beliefs, heard = Beliefs(TILLS, SHORT), []
    t = think_again(beliefs, goal("bill 3: paid = false"), steps=2, note=lambda *a: heard.append(a))
    # it looked at everything two steps ahead, and then once more at the calls on this bill and its till:
    # those it had looked at, so they don't count again
    assert (t.answer, t.steps) == ("none", 2)
    assert len(heard) > t.imagined == think(beliefs, goal("bill 3: paid = false"), steps=2).imagined
    # the same situation has the same number both times
    numbers = {}
    for _, _, _, to, _, after in heard:
        assert numbers.setdefault(to, after) == after
    assert len(numbers) == len({repr(after) for after in numbers.values()})
    # when the second look finds a way, it took both to find it
    heard.clear()
    t = think_again(beliefs, goal("bill 1: paid = true"), note=lambda *a: heard.append(a))
    assert (t.answer, t.imagined) == ("way", len(heard))


def test_records_far_from_the_goal_cost_no_thoughts(monkeypatch):
    make, made = experiment._make, []
    monkeypatch.setattr(experiment, "_make", lambda *a: made.append(a) or make(*a))

    def closely(more):
        made.clear()
        far = {"till": {t: {"left": 5} for t in range(3, 3 + more)},
               "bill": {b: {"till": 2, "amount": 9, "paid": False} for b in range(4, 4 + more)}}
        start = {typ: recs | far.get(typ, {}) for typ, recs in SHORT.items()}
        t = think(Beliefs(TILLS, start), goal("bill 1: paid = true"), closely=True)
        return t.way, t.imagined, len(made)
    assert closely(40) == closely(0)


def test_the_calls_near_some_records_are_all_that_name_one_and_those_that_name_none():
    world = parse(TILLS_TEXT + """
call move(till a, till b, int n) as user u
  case a.left < n -> 409
  else -> 200, a.left -= n, b.left += n
call open_till(int n) as user u
  else -> 201, new till(left = n)
""")
    dom = experiment.domain(world.schema, [], world, start=SHORT)
    calls = list(experiment._moves(world, SHORT, dom))
    assert {c.name for c in calls} == {"fill", "pay", "move", "open_till"}
    for near in ({("till", 1)}, {("bill", 2)}, {("bill", 1), ("till", 2)}, {("till", 1), ("till", 2)}, set()):
        named = [goal_module._named(c, world.schema) for c in calls]
        assert list(experiment._moves(world, SHORT, dom, near)) == [
            c for c, refs in zip(calls, named) if not refs or not near.isdisjoint(refs)]


def test_the_numbers_are_those_of_the_records_it_may_use():
    beliefs, seen = Beliefs(TILLS, SHORT), set()
    only = parse_records("till 1", TILLS.schema)
    assert think_again(beliefs, goal("bill 1: paid = true"), only=only).way == (call("fill", t=1, n=150), call("pay", b=1))
    think_again(beliefs, goal("till 1: left < 0"), only=parse_records("bill 1", TILLS.schema), steps=1,
                note=lambda n, c, *_: seen.add(dict(c.args).get("n")))
    assert {250, 150, 151} <= seen and not {80, 20, 21} & seen  # bill 2 is next to the till, but it may not use that one


def test_it_reads_the_numbers_of_what_was_made_on_the_way():
    world = parse("""
world shop
record user
  role {clerk}
record order
  due int
  paid bool
record slip
  order -> order
  amount int
call write(order o) as user u
  else -> 201, new slip(order=o, amount=37)
call settle(slip s, int n) as user u
  case s.amount = n -> 200, s.order.paid = true
  else -> 409
""")
    start = {"user": {1: {"role": "clerk"}}, "order": {1: {"due": 5, "paid": False}}, "slip": {}}
    beliefs = Beliefs(world, start)
    assert think(beliefs, goal("order 1: paid = true", world=world)).answer == "none"
    assert think_again(beliefs, goal("order 1: paid = true", world=world)).way == (call("write", o=1), call("settle", s=1, n=37))


DESK = parse("""
world desk
record user
  role {clerk, chief}
record letter
  status {new, read, signed, sent}
call read(letter l) as user u
  case l.status = new -> 200, l.status = read
  else -> 409
call sign(letter l) as user u
  case l.status = read and u.role = chief -> 200, l.status = signed
  else -> 409
call send(letter l) as user u
  case l.status = signed -> 200, l.status = sent
  else -> 409
""")


def test_near_its_records_it_looks_further():
    # with this many letters, all it may imagine is used up before the third step
    start = {"user": {1: {"role": "clerk"}, 2: {"role": "chief"}}, "letter": {n: {"status": "new"} for n in range(1, 31)}}
    beliefs, sent = Beliefs(DESK, start), goal("letter 7: status = sent", world=DESK)
    first = think(beliefs, sent, most=2_000)
    assert (first.answer, first.steps) == ("none", 1)
    t = think_again(beliefs, sent, most=2_000)
    assert (t.answer, names(t.way), t.steps) == ("way", ["read", "sign", "send"], 1)


def test_with_too_many_records_for_a_first_step_it_looks_near_its_own():
    start = {"user": {1: {"role": "chief"}}, "letter": {n: {"status": "new"} for n in range(1, 31)}}
    beliefs, read = Beliefs(DESK, start), goal("letter 7: status = read", world=DESK)
    assert think(beliefs, read, most=5).answer == "unsure"
    assert think_again(beliefs, read, most=5).way == (call("read", l=7),)
    # and when that finds nothing either, it still isn't sure
    t = think_again(beliefs, goal("letter 7: status = sent", world=DESK), most=5, steps=1)
    assert (t.answer, t.steps, t.why) == ("unsure", 0, "5 thoughts weren't enough to look at every first step")


def test_thinking_again_gives_the_same_thoughts():
    def thoughts():
        heard = []
        return think_again(Beliefs(TILLS, SHORT), goal("bill 3: paid = false"), steps=2, note=lambda *a: heard.append(a)), heard
    assert thoughts() == thoughts()


def test_it_reads_no_more_than_a_dozen_numbers():
    schema = parse("world board\nrecord user\n  role {clerk}\nrecord row\n  n int\n").schema
    rows = {"row": {k: {"n": n} for k, n in enumerate((0, -4, 1, 10, 100, 1_000, 10_000, 1_000), 1)}}
    numbers = goal_module._numbers_on([("row", k) for k in rows["row"]], rows, schema)
    # first those that stand there, then what two of them are apart, the smallest first
    assert numbers == [1, 10, 100, 1_000, 10_000, 9, 90, 99, 900, 990, 999, 9_000]
    few = goal_module._numbers_on([("row", 3), ("row", 4)], rows, schema)
    assert few == [1, 10, 9]  # one more than that is 10 again


# ----------------------------------------------- numbers worth an experiment


def made(p, memory):
    """The last call of each experiment."""
    return [t.calls[-1] for t in p.result.tries[len(memory.episodes):]][:p.experiments]


CLAIMS = parse("""
world claims
record user
  role {member}
record claim
  amount int
call correct(claim c, int n) as user u
  case n < 10 -> 400
  else -> 200, c.amount = n
""")
CLAIMED = {"user": {1: {"role": "member"}}, "claim": {1: {"amount": 250}}}


def test_the_number_the_goal_names_is_the_first_it_tries(remember):
    memory = remember(MemoryAdapter(CLAIMS, CLAIMED), [[call("correct", c=1, n=n)] for n in (-1, 0, 1, 2, 3)])
    p = go(MemoryAdapter(CLAIMS, CLAIMED), memory, "claim 1: amount = 200")
    assert (p.answer, p.way, p.experiments) == ("done", (call("correct", c=1, n=200),), 1)


def test_a_small_number_is_still_worth_a_try(remember):
    low = parse("""
world low
record user
  role {member}
record shelf
  stock int
call restock(shelf s, int n) as user u
  case n > 4 -> 400
  else -> 200, s.stock += n
""")
    empty = {"user": {1: {"role": "member"}}, "shelf": {1: {"stock": 0}}}
    memory = remember(MemoryAdapter(low, empty), [[call("restock", s=1, n=9)]])
    p = go(MemoryAdapter(low, empty), memory, "shelf 1: stock = 6")
    # six at once is too many, but one works, and it goes on from there
    assert (p.answer, len(p.way) > 1) == ("done", True)
    assert made(p, memory)[:2] == [call("restock", s=1, n=0), call("restock", s=1, n=6)]


TAB = parse("""
world tab
record user
  role {member}
record customer
  balance int
call pay(customer c, int n) as user u
  case n < 1 -> 400
  else -> 200, c.balance -= n
call charge(customer c, int n) as user u
  case n < 1 -> 400
  else -> 200, c.balance += n
""")


@pytest.mark.parametrize("less_or_more, name", [("< 1037", "pay"), ("<= 1036", "pay"), ("> 1037", "charge"), (">= 1038", "charge")])
def test_for_less_or_more_the_smallest_step_comes_first(remember, less_or_more, name):
    owes = {"user": {1: {"role": "member"}}, "customer": {1: {"balance": 1037}, 2: {"balance": 50}}}
    memory = remember(MemoryAdapter(TAB, owes), [[call("pay", c=2, n=0)], [call("charge", c=2, n=0)]])
    p = go(MemoryAdapter(TAB, owes), memory, f"customer 1: balance {less_or_more}")
    assert (p.answer, p.way) == ("done", (call(name, c=1, n=1),))


# one call has three numbers, and the one that gets there comes after it
LINES = parse("""
world lines
record user
  role {member, admin}
record product
  price int
  cost int
  stock int
record invoice
  status {draft, sent}
  total int
  tax int
  due int
call add_line(invoice i, product p, int qty, int price, int discount) as user u
  case i.status != draft -> 409
  case p.stock < qty -> 409
  else -> 200, i.total += price, i.due += price, p.stock -= qty
call send(invoice i) as user u
  case u.role != admin -> 403
  else -> 200, i.status = sent
""")
DRAFTS = {"user": {1: {"role": "member"}, 2: {"role": "admin"}},
          "product": {p: {"price": 90 + p, "cost": 40 + p, "stock": 10 + p} for p in range(1, 7)},
          "invoice": {i: {"status": "sent", "total": 700 + i, "tax": 60 + i, "due": 800 + i} for i in (1, 2)}}
DRAFTS["invoice"][1]["status"] = "draft"


def test_a_call_with_many_numbers_leaves_the_others_their_turn(remember, monkeypatch):
    monkeypatch.setattr(goal_module, "LOOKS", 2_000)
    memory = remember(MemoryAdapter(LINES, DRAFTS), [[call("add_line", i=2, p=1, qty=1, price=1, discount=1)],
                                                     [call("send", i=1)]])
    p = go(MemoryAdapter(LINES, DRAFTS), memory, "invoice 1: status = sent")
    assert (p.answer, p.way) == ("done", (call("send", 2, i=1),)) and p.experiments <= 3


def test_it_changes_one_number_at_a_time(remember):
    """Two at once wouldn't tell which of them made the difference."""
    never = parse(format_world(LINES).replace("i.status = sent", "i.tax = 0"))
    memory = remember(MemoryAdapter(never, DRAFTS), [[call("add_line", i=2, p=1, qty=1, price=1, discount=1)],
                                                     [call("send", i=1)]])
    p = go(MemoryAdapter(never, DRAFTS), memory, "invoice 1: total = 5000")
    lines = [dict(c.args) for c in made(p, memory) if c.name == "add_line"]
    assert len(lines) > 3
    assert all(sum(line[n] not in (0, 1) for n in ("qty", "price", "discount")) <= 1 for line in lines)


DEBTS = """
world debts
record user
  role {member}
record debt
  due int
  settled bool
call settle(debt d, int n) as user u
  case n = d.due -> 200, d.settled = true
  else -> 409
"""


def owing(due):
    return {"user": {1: {"role": "member"}}, "debt": {1: {"due": due, "settled": False}}}


def test_the_number_that_stands_on_the_record_is_one_it_tries(remember):
    debts = parse(DEBTS)
    memory = remember(MemoryAdapter(debts, owing(250)), [[call("settle", d=1, n=n)] for n in (0, 1, 2)])
    p = go(MemoryAdapter(debts, owing(250)), memory, "debt 1: settled = true")
    assert (p.answer, p.way, p.experiments) == ("done", (call("settle", d=1, n=250),), 1)


def test_that_two_numbers_are_zero_says_nothing(remember):
    never = parse(DEBTS.replace("n = d.due", "n < d.due"))
    memory = remember(MemoryAdapter(never, owing(0)), [[call("settle", d=1, n=n)] for n in (0, 1)])
    p = go(MemoryAdapter(never, owing(0)), memory, "debt 1: settled = true")
    assert (p.answer, p.experiments) == ("none", 0)


def test_one_more_than_what_stands_there_is_worth_a_try_too(remember):
    grow = parse("""
world grow
record user
  role {member}
record order
  units int
  more bool
call resize(order o, int n) as user u
  case n > o.units -> 200, o.units = n, o.more = true
  else -> 409
""")
    small = {"user": {1: {"role": "member"}}, "order": {1: {"units": 7, "more": False}}}
    memory = remember(MemoryAdapter(grow, small), [[call("resize", o=1, n=n)] for n in (0, 1, 2, 3)])
    p = go(MemoryAdapter(grow, small), memory, "order 1: more = true")
    assert (p.answer, p.way) == ("done", (call("resize", o=1, n=8),))


# an order counts as paid when a payment of just what is due is taken in
DUE = parse("""
world due
record user
  role {clerk}
record order
  due int
  status {open, part, paid}
record payment
  order -> order
  amount int
  taken bool
call capture(payment p) as user u
  case p.taken = true -> 409
  case p.amount = p.order.due -> 200, p.taken = true, p.order.status = paid
  else -> 200, p.taken = true, p.order.status = part
""")
OWED = {"user": {1: {"role": "clerk"}}, "order": {n: {"due": 15, "status": "open"} for n in (1, 2, 3)},
        "payment": {1: {"order": 1, "amount": 4, "taken": False}, 2: {"order": 2, "amount": 9, "taken": False},
                    3: {"order": 3, "amount": 15, "taken": False}, 4: {"order": 3, "amount": 15, "taken": True}}}


def test_two_numbers_that_were_never_the_same_are_worth_a_try_whatever_its_rules_say(remember):
    memory = remember(MemoryAdapter(DUE, OWED), [[call("capture", p=1)] * 2, [call("capture", p=2)], [call("capture", p=4)]])
    # as far as it knows, whatever is taken in is a part
    assert step(believes(DUE.schema, memory).world, OWED, call("capture", p=3))[1]["order"][3]["status"] == "part"
    tried = []
    p = go(MemoryAdapter(DUE, OWED), memory, "order 3: status = paid",
           tell=lambda kind, what: tried.append(what[0]) if kind == "experiment" else None)
    # payment 4 was refused, and that was one of just what is due too; but it was taken in before
    assert (p.answer, p.way, tried) == ("done", (call("capture", p=3),), [(call("capture", p=3),)])


SHOP = parse("""
world shop
record user
  role {clerk}
record order
  due int
  status {open, part, paid}
record payment
  order -> order
  amount int
  taken bool
call pay(order o, int n) as user u
  case n < 1 -> 400
  else -> 201, new payment(order=o, amount=n, taken=false)
call capture(payment p) as user u
  case p.taken = true -> 409
  case p.amount = p.order.due -> 200, p.taken = true, p.order.status = paid
  else -> 200, p.taken = true, p.order.status = part
""")


def test_it_pays_just_what_is_due_with_a_payment_it_makes_on_the_way(remember):
    start = {"user": {1: {"role": "clerk"}}, "order": {1: {"due": 15, "status": "open"}}, "payment": {}}
    memory = remember(MemoryAdapter(SHOP, start), [
        [call("pay", o=1, n=1), call("capture", p=1), call("capture", p=1)], [call("pay", o=1, n=2), call("capture", p=1)],
        [call("pay", o=1, n=0)], [call("pay", o=1, n=3)]])
    assert think_again(believes(SHOP.schema, memory), goal("order 1: status = paid", world=SHOP)).answer == "none"
    app = MemoryAdapter(SHOP, start)
    p = go(app, memory, "order 1: status = paid")
    assert (p.answer, p.way) == ("done", (call("pay", o=1, n=15), call("capture", p=1)))
    assert app.state["order"][1]["status"] == "paid"


WALLET = parse("""
world wallet
record user
  role {member}
record customer
  credit int
record order
  customer -> customer
  paid bool
call pay(order o, int n) as user u
  case n = o.customer.credit -> 200, o.paid = true
  else -> 409
""")


def test_it_reads_no_numbers_on_records_that_it_may_not_use(remember):
    start = {"user": {1: {"role": "member"}}, "customer": {1: {"credit": 40}}, "order": {1: {"customer": 1, "paid": False}}}
    memory = remember(MemoryAdapter(WALLET, start), [[call("pay", o=1, n=n)] for n in (0, 1)])
    p = go(MemoryAdapter(WALLET, start), memory, "order 1: paid = true")
    assert (p.answer, p.way) == ("done", (call("pay", o=1, n=40),))
    p = go(MemoryAdapter(WALLET, start), memory, "order 1: paid = true", only=parse_records("order 1", WALLET.schema))
    assert p.answer == "none" and not {40, 41} & {dict(c.args)["n"] for c in made(p, memory)}


def test_once_they_were_the_same_there_is_nothing_new_in_it(remember):
    never = {**OWED, "payment": {n: {**p, "amount": 15} for n, p in OWED["payment"].items() if n < 4}}
    part = parse("""
world part
record user
  role {clerk}
record order
  due int
  status {open, part, paid}
record payment
  order -> order
  amount int
  taken bool
call capture(payment p) as user u
  case p.taken = true -> 409
  else -> 200, p.taken = true, p.order.status = part
""")
    memory = remember(MemoryAdapter(part, never), [[call("capture", p=1)], [call("capture", p=2)], [call("capture", p=1), call("capture", p=1)]])
    p = go(MemoryAdapter(part, never), memory, "order 3: status = paid")
    assert (p.answer, p.experiments) == ("none", 0)


DESKS = parse("""
world desks
record user
  role {boss}
record claim
  amount int
  status {new, approved, paid}
call approve(claim c) as user u
  case c.status = new -> 200, c.status = approved
  else -> 409
call pay(claim c) as user u
  case c.status = approved and c.amount < 200 -> 200, c.status = paid
  else -> 409
""")
ASKED = {"user": {1: {"role": "boss"}},
         "claim": {n: {"amount": amount, "status": "new"} for n, amount in enumerate((80, 250, 120, 249), 1)}}
APPROVED = [[call("approve", c=1), call("approve", c=1), call("pay", c=1), call("pay", c=1), call("approve", c=1)],
            [call("pay", c=1)], [call("approve", c=2), call("pay", c=2)]]


def test_a_number_between_what_worked_and_what_was_refused_is_worth_a_try(remember):
    memory = remember(MemoryAdapter(DESKS, ASKED), APPROVED)
    # 80 worked and 250 didn't, and its rules say no to everything above 80
    assert think(believes(DESKS.schema, memory), goal("claim 3: status = paid", world=DESKS)).answer == "none"
    p = go(MemoryAdapter(DESKS, ASKED), memory, "claim 3: status = paid")
    assert (p.answer, p.way) == ("done", (call("approve", c=3), call("pay", c=3)))
    assert experiments(p, memory)[-1] == ["approve", "pay"] and p.experiments <= 3


def test_a_number_beyond_one_that_was_refused_is_not(remember):
    dear = {**ASKED, "claim": {**ASKED["claim"], 4: {"amount": 260, "status": "new"}}}
    memory = remember(MemoryAdapter(DESKS, dear), APPROVED)
    p = go(MemoryAdapter(DESKS, dear), memory, "claim 4: status = paid")
    assert p.answer == "none" and ["approve", "pay"] not in experiments(p, memory)
