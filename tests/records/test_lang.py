from dataclasses import replace
from pathlib import Path

import pytest

from flint.records.lang import (
    RecordsParseError,
    format_case,
    format_world,
    parse,
    parse_expects,
    parse_schema,
    strip_cases,
)
from flint.records.rules import Case, Effect, Test

SHOP = (Path(__file__).parent / "fixtures" / "shop.flint").read_text()


def test_parse_shop():
    world = parse(SHOP)
    order = world.schema.record("order")
    product = next(f for f in order.fields if f.name == "product")
    assert (product.kind, product.target) == ("ref", "product")
    cancel = world.rules("cancel")
    assert len(cancel.cases) == 2
    assert cancel.cases[0].tests[0] == Test(
        ("o", "status"), "in", frozenset({"unpaid", "paid"})
    )
    assert Effect("add", ("o", "product", "stock"), ("o", "items")) in cancel.cases[0].effects
    assert cancel.cases[1].tests == ()
    assert world.schema.call("restock").caller == "u"
    assert len(world.expects) == 1


def test_values_and_effects():
    world = parse(SHOP)
    create = world.rules("create_order")
    new = create.cases[1].effects[0]
    assert new.kind == "new" and new.type == "order"
    assert dict(new.fields) == {
        "status": "unpaid",
        "coupon": ("coupon",),
        "items": ("qty",),
        "product": ("p",),
    }
    assert create.cases[1].effects[1] == Effect("sub", ("p", "stock"), ("qty",))
    assert create.cases[0].tests == (Test(("qty",), "<", 1),)


def test_none_and_delete():
    text = """world w
record user
  role {a, b}
record item
  next -> item
  n int
call drop(item i) as user u
  case i.next is none and i.n >= 3 -> 200, delete i
  case i.next is not none -> 200, i.n = 0, i.next = none
  else -> 409
"""
    world = parse(text)
    cases = world.rules("drop").cases
    assert cases[0].tests == (Test(("i", "next"), "none"), Test(("i", "n"), ">=", 3))
    assert cases[0].effects == (Effect("delete", ("i",)),)
    assert cases[1].tests == (Test(("i", "next"), "notnone"),)
    assert cases[1].effects[1] == Effect("set", ("i", "next"), None)
    assert parse(format_world(world)) == world


OWN_NONE = """world w
record user
  role {a, b}
record order
  paid {none, part, full}
  open {true, false, maybe}
  next -> order
call pay(order o, {none, part, full} how) as user u
  case o.paid = none and how != none -> 200, o.paid = how
  case o.paid in {none, part} -> 200, o.paid = none, o.next = none
  case o.open = true -> 200, new order(paid=none, open=false, next=none)
  case o.paid is none -> 409
  else -> 400

expect order.paid != none
"""


def test_a_word_called_none_is_a_word():
    """An app can have its own word `none`, `true` or `false`; only elsewhere do they mean empty, yes and no."""
    world = parse(OWN_NONE)
    first, second, third, fourth, _ = world.rules("pay").cases
    assert first.tests == (Test(("o", "paid"), "=", "none"), Test(("how",), "!=", "none"))
    assert second.tests == (Test(("o", "paid"), "in", frozenset({"none", "part"})),)
    assert second.effects == (Effect("set", ("o", "paid"), "none"), Effect("set", ("o", "next"), None))
    assert third.tests == (Test(("o", "open"), "=", "true"),)
    assert dict(third.effects[0].fields) == {"paid": "none", "open": "false", "next": None}
    assert fourth.tests == (Test(("o", "paid"), "none"),)
    assert world.expects[0].tests == (Test(("order", "paid"), "!=", "none"),)
    assert parse(format_world(world)) == world


def test_a_field_with_the_word_none_can_be_emptied_too():
    world = parse(OWN_NONE)
    emptied = (Effect("set", ("o", "paid"), None), Effect("set", ("o", "next"), None),
               Effect("new", type="order", fields=(("paid", None), ("open", "true"), ("next", None))))
    pay = world.rules("pay")
    world = replace(world, calls=(replace(pay, cases=pay.cases[:-1] + (Case((), 200, emptied),)),))
    text = format_world(world)
    assert "-> 200, o.paid is none, o.next = none, new order(paid is none, open=true, next=none)" in text
    assert parse(text) == world


def test_round_trip():
    world = parse(SHOP)
    assert parse(format_world(world)) == world


def test_format_is_canonical():
    text = format_world(parse(SHOP), header=["a small shop"])
    assert format_world(parse(text), header=["a small shop"]) == text
    assert "  case qty < 1        -> 400" in text
    assert "case o.status in {paid, unpaid} -> 200" in text


def test_format_case():
    case = Case((Test(("qty",), "<", 1),), 400)
    assert format_case(case) == "case qty < 1 -> 400"
    assert format_case(Case((), 409)) == "else -> 409"


def test_two_step_path_rejected():
    bad = SHOP.replace("o.status != unpaid", "o.product.owner.role != unpaid")
    with pytest.raises(RecordsParseError) as err:
        parse(bad)
    assert err.value.line == bad.splitlines().index(
        "  case o.product.owner.role != unpaid -> 409"
    ) + 1
    assert f"line {err.value.line}" in str(err.value)


def test_missing_else_rejected():
    bad = SHOP.replace("  else                    -> 200, o.status = paid\n", "")
    with pytest.raises(RecordsParseError, match="else"):
        parse(bad)


def test_unknown_field_rejected():
    bad = SHOP.replace("o.status = paid", "o.colour = paid")
    with pytest.raises(RecordsParseError, match="colour"):
        parse(bad)


def test_user_needs_role():
    with pytest.raises(RecordsParseError, match="role"):
        parse_schema("world w\nrecord user\n  name int\n")


def test_strip_cases():
    stripped = strip_cases(SHOP)
    assert "case" not in stripped and "expect" not in stripped and "else" not in stripped
    schema = parse_schema(stripped)
    assert schema == parse(SHOP).schema
    assert [c.name for c in schema.calls] == [c.sig.name for c in parse(SHOP).calls]
    with pytest.raises(RecordsParseError):
        parse(stripped)


def test_notes_printed_under_case():
    world = parse(SHOP)
    text = format_world(
        world,
        notes={("cancel", 0): ["seen 3 times", "p.stock went up"]},
        surprises=["pay twice returned 200"],
    )
    lines = text.splitlines()
    i = next(n for n, l in enumerate(lines) if l.startswith("  case o.status in"))
    assert lines[i + 1] == "      -- seen 3 times"
    assert lines[i + 2] == "      -- p.stock went up"
    assert any("pay twice returned 200" in l and l.lstrip().startswith("--") for l in lines)
    assert parse(text) == world


def test_unknown_names_raise_key_error():
    world = parse(SHOP)
    with pytest.raises(KeyError):
        world.rules("nope")
    with pytest.raises(KeyError):
        world.schema.call("nope")
    with pytest.raises(KeyError):
        world.schema.record("nope")


MEMBERS = """world club
record user
  role {member, admin}
record project
  owner -> user
record show
  free     int
  capacity int
  host     -> user
call invite(project p, user v, {viewer, editor} level) as user u
  case p.owner != u -> 403
  case v = p.owner  -> 409
  case level = editor and p.owner is none -> 400
  else -> 200, p.owner = v
expect show.free <= show.capacity
"""


def test_record_comparisons_and_extra_params():
    world = parse(MEMBERS)
    sig = world.schema.call("invite")
    assert [(p.name, p.kind, p.type, p.words) for p in sig.params] == [
        ("p", "record", "project", ()),
        ("v", "record", "user", ()),
        ("level", "word", None, ("viewer", "editor")),
    ]
    cases = world.rules("invite").cases
    assert cases[0].tests == (Test(("p", "owner"), "!=", ("u",)),)
    assert cases[1].tests == (Test(("v",), "=", ("p", "owner")),)
    assert cases[2].tests[0] == Test(("level",), "=", "editor")
    assert cases[3].effects == (Effect("set", ("p", "owner"), ("v",)),)


def test_expect_compares_two_fields():
    world = parse(MEMBERS)
    assert world.expects[0].type == "show"
    assert world.expects[0].tests == (Test(("show", "free"), "<=", ("show", "capacity")),)


def test_round_trip_record_comparisons():
    world = parse(MEMBERS)
    assert parse(format_world(world)) == world
    assert "{viewer, editor} level" in format_world(world)
    assert parse_schema(strip_cases(MEMBERS)) == world.schema


ROLES = """
world roles
record user
  role {user, admin}
  boss -> user
call make_admin(user u)
  case u.role = user -> 200, u.role = admin
  else -> 409
expect user.role != user
expect user.boss != user
"""


def test_a_word_that_is_also_the_name_of_its_type_is_the_word_in_an_expect():
    world = parse(ROLES)
    assert [ex.tests for ex in world.expects] == [(Test(("user", "role"), "!=", "user"),),
                                                  (Test(("user", "boss"), "!=", ("user",)),)]  # nobody is their own boss
    assert parse(format_world(world)) == world
    assert parse_expects(ROLES) == world.expects
