import copy
from pathlib import Path

import pytest

from flint.effort import Effort, work_seconds
from flint.records.engine import broken, holds, step, value_of
from flint.records.lang import parse
from flint.records.rules import Test
from flint.records.schema import Call

SHOP = (Path(__file__).parent / "fixtures" / "shop.flint").read_text()
SERVICES = Path(__file__).parents[2] / "src" / "flint" / "bench" / "services"


@pytest.fixture
def world():
    return parse(SHOP)


@pytest.fixture
def start():
    return {
        "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
        "product": {1: {"stock": 3, "price": 10}, 2: {"stock": 0, "price": 5}},
        "order": {
            1: {"status": "unpaid", "coupon": False, "items": 2, "product": 1},
        },
    }


def test_create_order_decrements_stock(world, start):
    out, new, idx = step(
        world, start, Call("create_order", (("p", 1), ("qty", 2), ("coupon", True)), caller=1)
    )
    assert (out.code, idx) == (201, 1)
    assert out.created == ("order", 2)
    assert new["product"][1]["stock"] == 1
    assert new["order"][2] == {"status": "unpaid", "coupon": True, "items": 2, "product": 1}


def test_cancel_restores_stock_through_reference(world, start):
    out, new, _ = step(world, start, Call("cancel", (("o", 1),), caller=1))
    assert out.code == 200
    assert new["order"][1]["status"] == "cancelled"
    assert new["product"][1]["stock"] == 5


def test_first_case_wins(world, start):
    # qty 0 also satisfies stock >= qty, but the first case decides
    out, new, idx = step(
        world, start, Call("create_order", (("p", 1), ("qty", 0), ("coupon", False)), caller=1)
    )
    assert (out.code, idx) == (400, 0)
    assert new == start


def test_else_case_decides(world, start):
    out, _, idx = step(
        world, start, Call("create_order", (("p", 2), ("qty", 1), ("coupon", False)), caller=1)
    )
    assert (out.code, idx) == (409, 2)


def test_missing_record_is_404(world, start):
    out, new, idx = step(world, start, Call("cancel", (("o", 99),), caller=1))
    assert (out.code, idx) == (404, -1)
    assert new == start


def test_deleted_record_is_404_afterwards():
    w = parse(
        "world w\nrecord user\n  role {a, b}\nrecord note\n  n int\n"
        "call drop(note x) as user u\n  else -> 200, delete x\n"
    )
    st = {"user": {1: {"role": "a"}}, "note": {1: {"n": 0}}}
    out, st2, _ = step(w, st, Call("drop", (("x", 1),), caller=1))
    assert out.code == 200 and st2["note"] == {}
    assert step(w, st2, Call("drop", (("x", 1),), caller=1))[0].code == 404


def test_unknown_caller_is_401(world, start):
    for caller in (None, 77):
        out, new, idx = step(world, start, Call("cancel", (("o", 1),), caller=caller))
        assert (out.code, idx) == (401, -1)
        assert new == start


def test_new_ids_are_counters(world, start):
    s = start
    for _ in range(2):
        out, s, _ = step(
            world, s, Call("create_order", (("p", 1), ("qty", 1), ("coupon", False)), caller=1)
        )
    assert [out.created] == [("order", 3)]
    assert sorted(s["order"]) == [1, 2, 3]
    # ids are not reused after a delete of the highest
    s = {**s, "order": {1: s["order"][1]}}
    out, s, _ = step(
        world, s, Call("create_order", (("p", 1), ("qty", 1), ("coupon", False)), caller=1)
    )
    assert out.created == ("order", 2)


def test_new_leaves_unspecified_fields_none():
    w = parse(
        "world w\nrecord user\n  role {a, b}\nrecord note\n  n int\n  tag {x, y}\n"
        "call make() as user u\n  else -> 201, new note(n=1)\n"
    )
    _, st, _ = step(w, {"user": {1: {"role": "a"}}}, Call("make", (), caller=1))
    assert st["note"][1] == {"n": 1, "tag": None}


def test_broken_expect_reports_record(world, start):
    assert broken(world, start) == []
    bad = copy.deepcopy(start)
    bad["product"][2]["stock"] = -1
    found = broken(world, bad)
    assert [(e.type, rid) for e, rid in found] == [("product", 2)]


def test_step_is_pure(world, start):
    before = copy.deepcopy(start)
    _, new, _ = step(world, start, Call("cancel", (("o", 1),), caller=1))
    assert start == before
    assert new is not start and new["product"] is not start["product"]


def test_effects_read_old_state_and_apply_in_order():
    w = parse(
        "world w\nrecord user\n  role {a, b}\nrecord box\n  n int\n  m int\n"
        "call go(box x) as user u\n  else -> 200, x.n = x.m, x.m = x.n, x.m += 1\n"
    )
    st = {"user": {1: {"role": "a"}}, "box": {1: {"n": 1, "m": 5}}}
    _, new, _ = step(w, st, Call("go", (("x", 1),), caller=1))
    # x.m = old n (1), then += 1 on the copy
    assert new["box"][1] == {"n": 5, "m": 2}


def test_reference_compares_with_caller_and_two_fields():
    w = parse(
        "world w\nrecord user\n  role {a, b}\nrecord show\n  free int\n  capacity int\n"
        "record o\n  owner -> user\n"
        "call own(o x) as user u\n  case x.owner != u -> 403\n  else -> 200\n"
        "expect show.free <= show.capacity\n"
    )
    st = {"user": {1: {"role": "a"}, 2: {"role": "a"}}, "o": {1: {"owner": 1}},
          "show": {1: {"free": 3, "capacity": 2}}}
    assert step(w, st, Call("own", (("x", 1),), caller=1))[0].code == 200
    assert step(w, st, Call("own", (("x", 1),), caller=2))[0].code == 403
    assert [(e.type, r) for e, r in broken(w, st)] == [("show", 1)]


def test_none_comparisons(world, start):
    sig = world.schema.call("cancel")
    st = copy.deepcopy(start)
    st["order"][1]["product"] = None
    bind = {"o": 1, "u": 1}
    assert value_of(("o", "product", "stock"), bind, st, sig, world.schema) is None
    for op in ("<", "<=", ">", ">="):
        assert not holds(Test(("o", "product", "stock"), op, 0), bind, st, sig, world.schema)
    assert holds(Test(("o", "product", "stock"), "none"), bind, st, sig, world.schema)
    assert holds(Test(("o", "product"), "=", None), bind, st, sig, world.schema)
    assert not holds(Test(("o", "product"), "!=", None), bind, st, sig, world.schema)


def test_cases_are_counted_in_effort(world, start):
    Effort.cases = 0
    step(world, start, Call("create_order", (("p", 2), ("qty", 1), ("coupon", False)), caller=1))
    assert Effort.cases == 3
    assert work_seconds() >= 3 / 1_000_000


STARTS = {
    "shop": (
        {"user": {1: {"role": "customer"}, 2: {"role": "staff"}},
         "product": {1: {"stock": 3, "active": True}},
         "coupon": {1: {"uses_left": 2}},
         "order": {1: {"status": "unpaid", "items": 1, "product": 1, "customer": 1,
                       "coupon": None}}},
        [Call("create_order", (("p", 1), ("qty", 2)), 1),
         Call("apply_coupon", (("o", 1), ("c", 1)), 1),
         Call("cancel", (("o", 1),), 1), Call("restock", (("p", 1), ("n", 1)), 2)],
    ),
    "booking": (
        {"user": {1: {"role": "member"}, 2: {"role": "admin"}},
         "show": {1: {"status": "open", "capacity": 2, "free": 2}},
         "seat": {1: {"status": "free", "show": 1, "holder": None, "next_hold": None}},
         "hold": {}},
        [Call("request_hold", (("s", 1),), 1), Call("place", (("h", 1),), 1),
         Call("confirm", (("h", 1),), 1), Call("cancel_booking", (("h", 1),), 2),
         Call("close_show", (("sh", 1),), 2)],
    ),
    "workspace": (
        {"user": {1: {"role": "member"}, 2: {"role": "member"}},
         "project": {}, "invitation": {}, "membership": {}},
        [Call("create_project", (("limit", 2),), 1),
         Call("invite", (("p", 1), ("v", 2), ("role", "editor")), 1),
         Call("accept", (("i", 1),), 2),
         Call("change_role", (("m", 1), ("role", "viewer")), 1),
         Call("remove_member", (("m", 1),), 1)],
    ),
}


@pytest.mark.parametrize("name", sorted(STARTS))
def test_sample_service_rules_run(name):
    w = parse((SERVICES / name / "true.flint").read_text())
    st, calls = STARTS[name]
    codes = []
    for c in calls:
        out, st, _ = step(w, st, c)
        codes.append(out.code)
    assert all(code < 500 for code in codes)
    assert broken(w, st) == []
    assert 201 in codes or 200 in codes


def test_a_step_copies_only_what_it_changes():
    world = parse("""world w
record user
  role {boss}
record box
  size int
record lid
  size int
call grow(box b) as user u
  case b.size < 3 -> 200, b.size += 1
  else            -> 409
call drop(box b) as user u
  else -> 204, delete b
call add(lid l) as user u
  else -> 201, new box(size=l.size)
""")
    start = {"user": {1: {"role": "boss"}}, "box": {1: {"size": 1}, 2: {"size": 3}}, "lid": {1: {"size": 9}}}
    kept = copy.deepcopy(start)
    for name, arg, i, boxes in (("grow", "b", 1, {1: {"size": 2}, 2: {"size": 3}}), ("grow", "b", 2, start["box"]),
                                ("drop", "b", 1, {2: {"size": 3}}),
                                ("add", "l", 1, {1: {"size": 1}, 2: {"size": 3}, 3: {"size": 9}})):
        _, new, _ = step(world, start, Call(name, ((arg, i),), caller=1))
        assert start == kept and new["box"] == boxes
        assert new["lid"] is start["lid"] and new["user"] is start["user"]
        assert new["box"].get(2) is start["box"][2]
