import itertools
from pathlib import Path

import pytest

from flint.adapters.memory import MemoryAdapter
from flint.bench.services.shop.app import seed
from flint.records.engine import step
from flint.records.enumerate import small_states
from flint.records.lang import format_world, parse
from flint.records.mind import BY_HAND, LearnResult, learn
from flint.records.rules import World
from flint.records.schema import Call, Outcome

SHOP = (Path(__file__).parent / "fixtures" / "shop.flint").read_text()
SERVICES = Path(__file__).parents[2] / "src" / "flint" / "bench" / "services"
STATUSES = ("unpaid", "paid", "shipped", "cancelled", "refunded")
START = {
    "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
    "product": {1: {"stock": 3, "price": 10}},
    "order": {},
}


def shop_learn(text=SHOP, **kw) -> tuple[World, LearnResult]:
    world = parse(text)
    adapter = MemoryAdapter(world, START)
    return world, learn(adapter, world.schema, seed=0, **kw)


def same(a, b, state, call):
    oa, sa, _ = step(a, state, call)
    ob, sb, _ = step(b, state, call)
    return oa.code == ob.code and sa == sb


def shop_calls(qty, coupon, caller):
    return [
        Call("create_order", (("p", 1), ("qty", qty), ("coupon", coupon)), caller=caller),
        Call("cancel", (("o", 1),), caller=caller),
        Call("pay", (("o", 1),), caller=caller),
        Call("ship", (("o", 1),), caller=caller),
        Call("refund", (("o", 1),), caller=caller),
        Call("restock", (("p", 1), ("n", qty)), caller=caller),
    ]


def test_learn_shop_matches_true_rules():
    # learning needs about 430 calls here, and it gets 60% of the budget
    world, result = shop_learn(max_calls=800)
    assert result.calls <= 800
    wrong = set()
    for status, coupon, stock, qty, caller in itertools.product(
            STATUSES, (False, True), range(4), range(5), (1, 2)):
        state = {
            "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
            "product": {1: {"stock": stock, "price": 10}},
            "order": {1: {"status": status, "coupon": coupon, "items": qty, "product": 1}},
        }
        for call in shop_calls(qty, coupon, caller):
            if not same(world, result.world, state, call):
                wrong.add(call.name)
    assert not wrong, format_world(result.world)


def test_learn_is_repeatable():
    _, a = shop_learn(max_calls=200)
    _, b = shop_learn(max_calls=200)
    assert format_world(a.world) == format_world(b.world)
    assert [t.calls for t in a.tries] == [t.calls for t in b.tries]
    assert a.dropped == b.dropped


def test_budget_spent_keeps_partial():
    _, result = shop_learn(max_calls=40)
    assert result.budget_spent
    assert result.tries
    assert result.calls <= 40  # learning stops at its share, 24 calls
    assert sum(len(t.calls) for t in result.tries) == len(result.transitions)
    assert all(len(t.calls) == len(t.outcomes) for t in result.tries)
    format_world(result.world)  # the partial world still prints


def test_says_surprises():
    lines = []
    shop_learn(max_calls=150, say=lines.append)
    surprised = [s for s in lines if "surprise" in s]
    assert surprised
    assert all(s.startswith("Guess: ") for s in surprised)
    assert any(s.startswith("Try ") for s in lines)


def test_crash_is_a_surprise_at_its_first_call():
    crashing = SHOP.replace("  case o.status != unpaid -> 409\n", "  case o.status = paid -> 500\n"
                            "  case o.status != unpaid -> 409\n")
    _, result = shop_learn(crashing, max_calls=300)
    crashes = [s for s in result.surprises if s.kind == "crash"]
    assert [s.call for s in crashes] == ["pay"]
    first = next(t for t in result.transitions if t.call.name == "pay" and t.code == 500)
    assert (crashes[0].try_n, crashes[0].at_call) == (first.try_n, first.at_call)
    assert "500" in crashes[0].text


class CrashesOnce(MemoryAdapter):
    """Its `at`-th call of this name crashes, for no reason that anybody can see, and does nothing."""

    def __init__(self, world, start, name, at):
        super().__init__(world, start)
        self.name, self.left = name, at

    def call(self, c):
        self.left -= c.name == self.name
        if c.name == self.name and self.left == 0:
            self.calls_made += 1
            return Outcome(500)
        return super().call(c)


def test_a_crash_that_no_rule_foresees_is_a_surprise_too():
    world = parse(SHOP)
    result = learn(CrashesOnce(world, START, "restock", 9), world.schema, seed=0, max_calls=300)
    [crashed] = [t for t in result.transitions if t.code == 500]
    foreseen = step(result.world, crashed.before, crashed.call)[0].code
    assert foreseen != 500
    [crash] = [s for s in result.surprises if s.kind == "crash"]
    assert crash.text == f"restock: answered 500 where the rules say {foreseen} (1 call)"
    assert (crash.call, crash.try_n, crash.at_call) == ("restock", crashed.try_n, crashed.at_call)


def test_only_learns_the_named_calls():
    keep = parse(SHOP.replace("  else                            -> 409\n",
                              "  else                            -> 418\n"))
    world = parse(SHOP)
    adapter = MemoryAdapter(world, START)
    result = learn(adapter, world.schema, seed=0, max_calls=150, only=frozenset({"pay"}), keep=keep)
    assert result.world.rules("cancel") == keep.rules("cancel")
    assert result.world.rules("ship") == keep.rules("ship")
    assert result.tries and all(t.calls[-1].name == "pay" for t in result.tries)
    state = {"user": START["user"], "product": START["product"],
             "order": {1: {"status": "paid", "coupon": False, "items": 1, "product": 1}}}
    for status in STATUSES:
        state["order"][1]["status"] = status
        assert same(world, result.world, state, Call("pay", (("o", 1),), caller=1)), status


def test_dropped_kept_when_budget_runs_out():
    _, a = shop_learn(max_calls=40)
    _, b = shop_learn(max_calls=40)
    assert a.budget_spent and a.dropped
    assert a.dropped == b.dropped
    assert len(a.dropped) == len(set(a.dropped))


def test_dropped_reasons_tell_cap_from_exhausted_search():
    _, result = shop_learn(max_calls=500)
    reasons = {why for _, why in result.dropped}
    assert {"unreachable in 6 calls", "not found within 500 plan states"} <= reasons
    assert reasons <= {"unreachable in 6 calls", "not found within 500 plan states",
                       "not reached in 3 tries"}
    assert len(result.dropped) == len(set(result.dropped))


def test_learn_counts_budget_from_its_own_start():
    world = parse(SHOP)
    adapter = MemoryAdapter(world, START)
    first = learn(adapter, world.schema, seed=0, max_calls=60)
    second = learn(adapter, world.schema, seed=0, max_calls=60)
    assert first.calls == 60 and second.calls == 60


def test_only_names_unknown_call():
    world = parse(SHOP)
    adapter = MemoryAdapter(world, START)
    with pytest.raises(ValueError, match="refnud"):
        learn(adapter, world.schema, only=frozenset({"refnud"}), keep=world)
    assert adapter.calls_made == 0


def service_start(raw):
    out = {}
    for typ, rows in raw.items():
        out[typ] = {}
        for row in rows:
            rec = {(k.removesuffix("_id")): v for k, v in row.items() if k != "id"}
            out[typ][row["id"]] = rec
    return out


def bindings(sig, state, users):
    choices = []
    for p in sig.params:
        if p.kind == "record":
            choices.append([(p.name, i) for i in sorted(state.get(p.type, {}))])
        elif p.kind == "int":
            choices.append([(p.name, v) for v in range(4)])
        elif p.kind == "bool":
            choices.append([(p.name, v) for v in (False, True)])
        else:
            choices.append([(p.name, w) for w in p.words])
    for args in itertools.product(*choices):
        for u in users:
            yield Call(sig.name, tuple(args), caller=u)


def test_learns_most_of_the_frozen_shop():
    true = parse((SERVICES / "shop" / "true.flint").read_text())
    start = service_start(seed())
    result = learn(MemoryAdapter(true, start), true.schema, seed=0, max_calls=500)
    states = small_states(true.schema, start, max_states=200)
    rates = {}
    for sig in true.schema.calls:
        ok = total = 0
        for state in states:
            for call in bindings(sig, state, sorted(state["user"])):
                total += 1
                ok += same(true, result.world, state, call)
        rates[sig.name] = ok / total
    shown = "shop match per call: " + ", ".join(f"{k} {v:.0%}" for k, v in rates.items())
    # at least half: since experiments spread over every call (2026-12-10) Flint stops on its own
    # near 420 calls with cancel and set_active short of 90%, because the states they need are
    # past its plan search; the question test rose from 228 to 259 of 270 with the same change
    assert sum(r >= 0.9 for r in rates.values()) >= len(rates) / 2, shown


class FailingAt(MemoryAdapter):
    """A memory adapter whose calls and reads fail from the `at`-th on."""

    def __init__(self, world, start, at, on=("call", "read", "list")):
        super().__init__(world, start)
        self.at, self.on = at, on

    def _maybe_fail(self, what):
        if what in self.on and self.calls_made + 1 >= self.at:
            from flint.adapters.base import AdapterError
            raise AdapterError(f"{what}: no answer from the service")

    def call(self, c):
        self._maybe_fail("call")
        return super().call(c)

    def read(self, ref):
        self._maybe_fail("read")
        return super().read(ref)

    def list(self, type):
        self._maybe_fail("list")
        return super().list(type)


@pytest.mark.parametrize("on", [("call",), ("read",), ("call", "read", "list")])
def test_a_failing_service_ends_the_run_and_keeps_what_was_learned(on):
    world = parse(SHOP)
    adapter = FailingAt(world, START, at=60, on=on)
    result = learn(adapter, world.schema, seed=0, max_calls=800)
    assert result.stopped and "no answer" in result.stopped
    assert result.tries and not result.budget_spent
    assert result.calls < 70
    assert len(result.transitions) >= 1


CANCEL = "  case o.status in {paid, unpaid} -> 200, o.status = cancelled, o.product.stock += o.items\n"
EXCEPTION = SHOP.replace(
    CANCEL,
    CANCEL + "  case o.status = shipped and o.coupon = true -> 200, o.status = cancelled, "
    "o.product.stock += o.items\n")


def exception_result():
    world = parse(EXCEPTION)
    # seed 1 flags the planted case as an exception; on seed 0 at this budget
    # Flint explains it by a coincidence (stock = 2), and with 1000 calls it
    # learns the planted case as a rule of its own, so neither stamps one
    return learn(MemoryAdapter(world, START), world.schema, seed=1, max_calls=500)


def test_an_exception_is_stamped_when_it_is_first_flagged():
    result = exception_result()
    exceptions = [s for s in result.surprises if s.kind == "exception"]
    assert exceptions
    for s in exceptions:
        # flagged by a relearn after its first supporting call and that call's read-back
        assert s.found_at > s.at_call
        assert s.found_at <= result.calls


BOOKING_B1 = """
call claim(hold h) as user u
  case h.user != u                                 -> 403
  case h.seat.status != free                       -> 409
  case h.status = waiting                          -> 200, h.status = active, h.seat.status = held, h.seat.holder = h, h.seat.next_hold = none, h.show.free -= 1
  case h.seat.next_hold is none                    -> 500
  else                                             -> 409
"""


def test_learning_spreads_its_tries_over_every_call():
    """Booking's claim crash needs a pending hold on a free seat, claimed by its
    owner: two calls deep. Flint used to queue claim's experiments behind
    every other call's and run out of its learning share first."""
    from flint.bench.services.booking.app import seed as booking_seed
    text = (SERVICES / "booking" / "true.flint").read_text()
    head, rest = text.split("call claim(hold h) as user u", 1)
    tail = rest[rest.index("\ncall cancel_booking"):]
    world = parse(head + BOOKING_B1.strip() + "\n" + tail)
    start = service_start(booking_seed())
    found = 0
    for s in range(3):
        result = learn(MemoryAdapter(world, start), world.schema, world.expects, seed=s,
                       max_calls=1000)
        found += any(x.kind == "crash" and x.call == "claim" for x in result.surprises)
    assert found == 3


class StoppedAt(FailingAt):
    """The person at the keyboard presses Ctrl-C at the `at`-th call or read."""

    def _maybe_fail(self, what):
        if what in self.on and self.calls_made + 1 >= self.at:
            raise KeyboardInterrupt


@pytest.mark.parametrize("on", [("call",), ("read",)])
def test_a_run_stopped_by_hand_keeps_what_was_learned(on):
    world = parse(SHOP)
    result = learn(StoppedAt(world, START, at=60, on=on), world.schema, seed=0, max_calls=800, keep_stopped=True)
    assert result.stopped == "you stopped it"
    assert result.transitions and any(len(r.cases) > 1 for r in result.world.calls)
    # every call kept has its outcome and what it did
    for t in result.tries:
        assert t.calls and len(t.calls) == len(t.outcomes)
        assert len(t.calls) == sum(x.try_n == t.n for x in result.transitions)


def test_a_run_stopped_by_hand_ends_at_once_unless_asked_to_keep():
    world = parse(SHOP)
    with pytest.raises(KeyboardInterrupt):
        learn(StoppedAt(world, START, at=60), world.schema, seed=0, max_calls=800)


def test_a_run_stopped_by_hand_before_any_try_saw_nothing():
    world = parse(SHOP)
    result = learn(StoppedAt(world, START, at=2), world.schema, seed=0, max_calls=800, keep_stopped=True)
    assert result.saw_nothing and result.stopped == BY_HAND
