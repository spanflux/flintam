from flint.adapters.memory import MemoryAdapter
from flint.records.lang import parse
from flint.records.schema import Call
from flint.tool.why import why

from toolworlds import EXCEPTION, SHOP, START


def coupon_sequence(coupon: bool) -> list[Call]:
    return [
        Call("create_order", (("p", 1), ("qty", 1), ("coupon", coupon)), caller=1),
        Call("restock", (("p", 1), ("n", 2)), caller=2),  # has nothing to do with it
        Call("pay", (("o", 1),), caller=1),
        Call("ship", (("o", 1),), caller=2),
        Call("cancel", (("o", 1),), caller=1),
    ]


def test_why_isolates_coupon():
    world = parse(EXCEPTION)
    adapter = MemoryAdapter(world, START)
    r = why(adapter, world, coupon_sequence(True), expect=200)
    assert r.reproduced
    assert [c.name for c in r.calls] == ["create_order", "pay", "ship", "cancel"]
    assert r.call == "cancel" and r.said == r.code
    assert r.case == 1  # case o.status = shipped and o.coupon = true
    by_path = {t.left: (value, code) for t, value, code in r.deciding}
    assert by_path[("o", "coupon")] == (False, 409)  # without the coupon, cancel is refused
    assert ("o", "status") in by_path
    assert r.experiments == len(r.deciding) >= 2


def test_why_not_reproduced():
    world = parse(EXCEPTION)
    adapter = MemoryAdapter(world, START)
    r = why(adapter, world, coupon_sequence(False), expect=200)  # without a coupon: 409
    assert not r.reproduced
    assert r.deciding == [] and r.experiments == 0


def test_why_default_failure_is_an_error_code():
    world = parse(EXCEPTION)
    adapter = MemoryAdapter(world, START)
    r = why(adapter, world, coupon_sequence(False))
    assert r.reproduced  # 409 is an error code
    assert [c.name for c in r.calls][-1] == "cancel"
    assert "restock" not in [c.name for c in r.calls]


def test_why_says_when_the_rules_get_it_wrong():
    """With a coupon a shipped order can be cancelled, which the rules don't know."""
    r = why(MemoryAdapter(parse(EXCEPTION), START), parse(SHOP), coupon_sequence(True), expect=200)
    assert r.reproduced and (r.code, r.said) == (200, 409)
    assert [c.name for c in r.calls] == ["create_order", "pay", "ship", "cancel"]
    assert r.deciding == [] and r.experiments == 0  # no test of that case can explain it


OWNED = """world owned
record user
  role {customer, staff}
record order
  status {unpaid, paid}
  customer -> user
call create_order() as user u
  else -> 201, new order(status=unpaid, customer=u)
call pay(order o) as user u
  case o.customer = u -> 500
  else -> 403
"""
OWNED_START = {"user": {1: {"role": "customer"}, 2: {"role": "customer"}},
               "order": {1: {"status": "unpaid", "customer": 2}}}


def test_why_varies_a_compared_path_to_a_new_value():
    """o.customer = u: the experiment must change o.customer, not keep it at 2."""
    world = parse(OWNED)
    r = why(MemoryAdapter(world, OWNED_START), world, [Call("pay", (("o", 1),), caller=2)])
    assert r.reproduced and r.case == 0
    [(t, value, code)] = r.deciding
    assert t.left == ("o", "customer") and value != 2 and code == 403


def test_why_varies_the_other_side_when_the_record_cant_change():
    world = parse(OWNED.replace("call create_order() as user u\n  else -> 201, new order(status=unpaid, customer=u)\n", ""))
    r = why(MemoryAdapter(world, OWNED_START), world, [Call("pay", (("o", 1),), caller=2)])
    [(t, value, code)] = r.deciding
    assert t.left == ("u",) and value == 1 and code == 403  # the caller changed instead
