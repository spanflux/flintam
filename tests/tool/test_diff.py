import pytest

from flint.adapters.memory import MemoryAdapter
from flint.records.lang import parse
from flint.records.mind import learn
from flint.records.rules import World
from flint.tool.diff import diff
from flint.tool.replay import ANY

from toolworlds import SHOP, START, WIDENED


@pytest.fixture(scope="module")
def learned():
    world = parse(SHOP)
    return world, learn(MemoryAdapter(world, START), world.schema, seed=0, max_calls=500)


def test_diff_same_system(learned):
    world, result = learned
    r = diff(MemoryAdapter(world, START), result.world, result.tries, world.schema)
    assert r.same and r.changed == [] and r.new_world == result.world


def test_diff_shows_changed_rule(learned):
    world, result = learned
    r = diff(MemoryAdapter(parse(WIDENED), START), result.world, result.tries, world.schema)
    assert not r.same
    assert {name for name, _, _, _ in r.changed} == {"cancel"}
    name, old_case, new_case, try_n = r.changed[0]
    assert old_case != new_case and try_n >= 1
    assert r.new_world.rules("pay") == result.world.rules("pay")


def test_diff_compares_behaviour_not_text():
    from flint.tool.diff import changed_cases, compare_states
    world = parse(SHOP)
    reworded = parse(SHOP.replace(
        "  case o.status in {paid, unpaid} -> 200, o.status = cancelled, o.product.stock += o.items\n"
        "  else                            -> 409\n",
        "  case o.status in {cancelled, refunded, shipped} -> 409\n"
        "  else -> 200, o.status = cancelled, o.product.stock += o.items\n"))
    assert reworded != world
    states = compare_states(world.schema, START)
    assert any(s["order"] for s in states)  # an order is made up to compare calls on
    names = {c.sig.name for c in world.calls}
    assert changed_cases(world, reworded, states, names) == []
    widened = changed_cases(world, parse(WIDENED), states, names)
    assert [name for name, _, _ in widened] == ["cancel"]


def test_a_rule_that_differs_only_in_a_number_that_was_left_out_has_not_changed():
    """Relearned from a system that writes the time, a rule holds another time."""
    from flint.tool.diff import changed_cases, compare_states
    paid = "-> 200, o.status = paid"
    assert SHOP.count(paid) == 1
    then, now = (parse(SHOP.replace(paid, f"{paid}, o.product.price = {time}")) for time in (1001, 1207))
    states = compare_states(then.schema, START)
    assert [name for name, _, _ in changed_cases(then, now, states, {"pay"})] == ["pay"]
    assert changed_cases(then, now, states, {"pay"}, moving={("product", "price", ANY)}) == []


def test_a_rule_that_differs_in_a_word_that_was_left_out_has_not_changed():
    """A job moves a paid order on to shipped. A rule learned after it holds the other word."""
    from flint.tool.diff import changed_cases, compare_states
    paid = "-> 200, o.status = paid"
    then, now, other = (parse(SHOP.replace(paid, f"-> 200, o.status = {word}"))
                        for word in ("paid", "shipped", "refunded"))
    states = compare_states(then.schema, START)
    moving = {("order", "status", "paid"), ("order", "status", "shipped")}
    assert changed_cases(then, now, states, {"pay"}, moving=moving) == []
    assert [name for name, _, _ in changed_cases(then, other, states, {"pay"}, moving=moving)] == ["pay"]


def test_diff_with_rules_from_another_seed(learned):
    """Rules and evidence from different seeds: diff compares, never crashes."""
    world, result = learned
    other = learn(MemoryAdapter(world, START), world.schema, seed=3, max_calls=300)
    r = diff(MemoryAdapter(parse(WIDENED), START), other.world, result.tries, world.schema, seed=1)
    assert not r.same
    assert "cancel" in {name for name, _, _, _ in r.changed}


def test_diff_reports_only_calls_whose_step_differs(monkeypatch):
    """A call relearned only because it sits in a mismatching try is not a change,
    and the try shown is one whose differing step is that call."""
    import types

    import flint.tool.diff as diffing
    from flint.records.schema import Call, Outcome
    from flint.tool.rulesfile import Try

    committed = parse(SHOP)
    widened = parse(WIDENED)
    create = Call("create_order", (("p", 1), ("qty", 1), ("coupon", False)), caller=1)
    tries = [
        Try(1, [create, Call("cancel", (("o", 1),), caller=1),
                Call("restock", (("p", 1), ("n", 1)), caller=2)],
            [Outcome(201, created=("order", 1)), Outcome(200), Outcome(500)]),  # restock differs
        Try(2, [create, Call("pay", (("o", 1),), caller=1), Call("ship", (("o", 1),), caller=2),
                Call("cancel", (("o", 1),), caller=1)],
            [Outcome(201, created=("order", 1)), Outcome(200), Outcome(200), Outcome(409)]),
    ]
    # the relearning got cancel right but create_order wrong (say, short of budget)
    broken_create = parse(WIDENED.replace("  case p.stock >= qty -> 201,", "  case p.stock >= 9 -> 201,"))
    relearned = World(widened.schema, tuple(
        broken_create.rules(r.sig.name) if r.sig.name == "create_order" else r
        for r in widened.calls), widened.expects)
    monkeypatch.setattr(diffing, "learn", lambda *a, **k: types.SimpleNamespace(
        world=relearned, start=START, stopped=None))
    r = diff(MemoryAdapter(widened, START), committed, tries, committed.schema)
    assert not r.same and r.mismatched == [1, 2]
    assert [(name, n) for name, _, _, n in r.changed] == [("cancel", 2)]
    assert r.new_world.rules("create_order") == committed.rules("create_order")
    assert r.new_world.rules("cancel") == widened.rules("cancel")


def test_diff_shows_the_changed_case_and_not_the_one_with_another_time_in_it(monkeypatch):
    """`pay` writes the time, so its rule holds another one each time it is
    learned. What changed is the refusal next to it."""
    import types

    import flint.tool.diff as diffing
    from flint.records.memory import Read
    from flint.records.schema import Call, Outcome
    from flint.tool.rulesfile import Try

    paid, refused = "-> 200, o.status = paid", "case o.status != unpaid -> 409"
    assert SHOP.count(paid) == SHOP.count(refused) == 1
    committed = parse(SHOP.replace(paid, f"{paid}, o.product.price = 1001"))
    relearned = parse(SHOP.replace(paid, f"{paid}, o.product.price = 1207").replace(refused, refused[:-3] + "400"))

    class Clock(MemoryAdapter):
        time = 1100

        def call(self, c):
            out = super().call(c)
            if c.name == "pay" and out.code == 200:
                self.time += 1
                self.state["product"][1]["price"] = self.time
            return out

    pay = Call("pay", (("o", 1),), caller=1)
    nothing = Read({}, frozenset(), False)
    product = Read({"product": {1: {"stock": 2, "price": 1001}}}, frozenset({("product", 1)}), False)
    t = Try(1, [Call("create_order", (("p", 1), ("qty", 1), ("coupon", False)), caller=1), pay, pay],
            [Outcome(201, created=("order", 1)), Outcome(200), Outcome(409)],
            reads=(nothing, product, nothing), start=START)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(diffing, "learn", lambda *a, **k: types.SimpleNamespace(
        world=relearned, start=START, stopped=None))
    r = diff(Clock(relearned, START), committed, [t], committed.schema)
    assert r.moving == [("product", "price", ANY)]
    assert r.changed == [("pay", "case o.status != unpaid -> 409", "case o.status != unpaid -> 400", 1)]


class FailingAfter(MemoryAdapter):
    """A memory adapter that stops answering after `at` calls and reads."""

    def __init__(self, world, start, at):
        super().__init__(world, start)
        self.at = at

    def _check(self):
        if self.calls_made + 1 > self.at:
            from flint.adapters.base import AdapterError
            raise AdapterError("no answer from the service")

    def call(self, c):
        self._check()
        return super().call(c)

    def read(self, ref):
        self._check()
        return super().read(ref)

    def list(self, type):
        self._check()
        return super().list(type)


def test_diff_reports_no_rules_when_the_service_stops_during_relearning(learned):
    world, result = learned
    replay_calls = sum(len(t.calls) for t in result.tries)
    adapter = FailingAfter(parse(WIDENED), START, at=replay_calls + 30)
    r = diff(adapter, result.world, result.tries, world.schema)
    assert not r.same and r.mismatched
    assert r.learned.stopped and "no answer" in r.learned.stopped
    assert r.changed == [] and r.new_world == result.world
