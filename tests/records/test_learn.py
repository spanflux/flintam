import copy
import itertools
from dataclasses import replace
from pathlib import Path

from flint.adapters.memory import MemoryAdapter
from flint.effort import Effort
from flint.records.engine import step
from flint.records.lang import format_case, parse
from flint.records.learn import in_the_words_of, learn_call, learn_world, predicts
from flint.records.observe import Transition
from flint.records.propose import effect_candidates, test_candidates
from flint.records.rules import Effect, Test
from flint.records.schema import Call

SHOP = (Path(__file__).parent / "fixtures" / "shop.flint").read_text()
SERVICES = Path(__file__).parents[2] / "src" / "flint" / "bench" / "services"
STATUSES = ("unpaid", "paid", "shipped", "cancelled", "refunded")


def shop_state(status="unpaid", items=2, coupon=False, stock=3):
    return {
        "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
        "product": {1: {"stock": stock, "price": 10}},
        "order": {1: {"status": status, "coupon": coupon, "items": items, "product": 1}},
    }


def observe(world, before, call, try_n=0):
    """Make one call on a fresh MemoryAdapter and read back what it touched:
    the argument records, records one reference away, and the created record."""
    adapter = MemoryAdapter(world, before)
    schema = world.schema
    sig = schema.call(call.name)
    out = adapter.call(call)
    refs = set()
    roots = [(p.type, v) for p in sig.params if p.kind == "record" for n, v in call.args if n == p.name]
    if sig.caller and call.caller is not None:
        roots.append(("user", call.caller))
    for typ, rid in roots:
        refs.add((typ, rid))
        rec = before.get(typ, {}).get(rid) or {}
        for f in schema.record(typ).fields:
            if f.kind == "ref" and rec.get(f.name) is not None:
                refs.add((f.target, rec[f.name]))
    if out.created:
        refs.add(out.created)
    after = {}
    for typ, rid in sorted(refs):
        rec = adapter.read((typ, rid))
        if rec is not None:
            after.setdefault(typ, {})[rid] = rec
    return Transition(call, copy.deepcopy(before), out.code, after, frozenset(refs), try_n, 0)


def cancel_transitions(world, statuses=STATUSES, items=(1, 2, 3), coupons=(False, True)):
    ts = []
    for status, n, c in itertools.product(statuses, items, coupons):
        st = shop_state(status, items=n, coupon=c)
        ts.append(observe(world, st, Call("cancel", (("o", 1),), caller=1)))
    return ts


def same_outcome(a, b, state, call):
    oa, sa, _ = step(a, state, call)
    ob, sb, _ = step(b, state, call)
    return oa.code == ob.code and sa == sb


def test_learns_cancel_states():
    world = parse(SHOP)
    ts = cancel_transitions(world)
    learned = learn_call(world.schema.call("cancel"), ts, world.schema)
    w2 = parse(SHOP)
    w2 = type(w2)(w2.schema, tuple(learned.rules if r.sig.name == "cancel" else r for r in w2.calls))
    for status in STATUSES:
        for items in (1, 4, 7):
            st = shop_state(status, items=items)
            assert same_outcome(world, w2, st, Call("cancel", (("o", 1),), caller=1)), status
    assert all(predicts(w2, t) for t in ts)


def test_learns_stock_threshold():
    world = parse(SHOP)
    ts = [observe(world, shop_state(stock=3),
                  Call("create_order", (("p", 1), ("qty", q), ("coupon", False)), caller=1))
          for q in (1, 2, 3, 4)]
    learned = learn_call(world.schema.call("create_order"), ts, world.schema)
    first = learned.rules.cases[0]
    assert first.tests == (Test(("p", "stock"), ">=", ("qty",)),)
    assert first.code == 201
    assert Effect("sub", ("p", "stock"), ("qty",)) in first.effects
    new = next(e for e in first.effects if e.kind == "new")
    assert dict(new.fields)["items"] == ("qty",)
    assert dict(new.fields)["product"] == ("p",)
    assert learned.rules.cases[-1].tests == () and learned.rules.cases[-1].code == 409
    assert learned.support == {0: [0, 1, 2], 1: [3]}


def test_learns_effect_through_reference():
    world = parse(SHOP)
    ts = cancel_transitions(world, statuses=("unpaid", "shipped"))
    learned = learn_call(world.schema.call("cancel"), ts, world.schema)
    ok = next(c for c in learned.rules.cases if c.code == 200)
    assert Effect("add", ("o", "product", "stock"), ("o", "items")) in ok.effects
    assert Effect("set", ("o", "status"), "cancelled") in ok.effects


def test_learns_role_permission():
    world = parse(SHOP)
    ts = [observe(world, shop_state(), Call("restock", (("p", 1), ("n", n)), caller=u))
          for u in (1, 2) for n in (1, 2, 5)]
    learned = learn_call(world.schema.call("restock"), ts, world.schema)
    texts = [format_case(c) for c in learned.rules.cases]
    assert any("u.role" in t for t in texts)
    w2 = type(world)(world.schema, tuple(learned.rules if r.sig.name == "restock" else r
                                         for r in world.calls))
    for u, n in itertools.product((1, 2), (3, 9)):
        assert same_outcome(world, w2, shop_state(stock=4), Call("restock", (("p", 1), ("n", n)), caller=u))


def test_exception_flagged():
    buggy = SHOP.replace(
        "  case o.status in {paid, unpaid} -> 200, o.status = cancelled, o.product.stock += o.items\n",
        "  case o.status in {paid, unpaid} -> 200, o.status = cancelled, o.product.stock += o.items\n"
        "  case o.status = shipped and o.coupon = true -> 200, o.status = cancelled, "
        "o.product.stock += o.items\n",
    )
    world = parse(buggy)
    ts = cancel_transitions(world, items=(1, 2, 3, 4))
    ts = [t for t in ts if not (t.before["order"][1]["status"] == "shipped"
                                and t.before["order"][1]["coupon"] and t.before["order"][1]["items"] > 2)]
    learned = learn_call(world.schema.call("cancel"), ts, world.schema)
    assert len(learned.exceptions) == 1
    narrow = learned.rules.cases[learned.exceptions[0]]
    assert narrow.code == 200
    assert Test(("o", "coupon"), "=", True) in narrow.tests
    assert len(learned.support[learned.exceptions[0]]) == 2


def test_crash_flagged():
    crashy = SHOP.replace("  case o.status != unpaid -> 409\n",
                          "  case o.status = shipped -> 500\n  case o.status != unpaid -> 409\n")
    world = parse(crashy)
    ts = [observe(world, shop_state(s), Call("pay", (("o", 1),), caller=1)) for s in STATUSES]
    learned = learn_call(world.schema.call("pay"), ts, world.schema)
    assert len(learned.crashes) == 1
    crash = learned.rules.cases[learned.crashes[0]]
    assert crash.code == 500 and crash.tests == (Test(("o", "status"), "=", "shipped"),)


def test_prefers_fewer_tests():
    world = parse(SHOP)
    ts = cancel_transitions(world)
    learned = learn_call(world.schema.call("cancel"), ts, world.schema)
    first = learned.rules.cases[0]
    # one set test, not three "!=" tests
    assert first.tests == (Test(("o", "status"), "in", frozenset({"unpaid", "paid"})),)


def test_alternatives_listed():
    world = parse(SHOP)
    ts = [observe(world, shop_state(stock=3),
                  Call("create_order", (("p", 1), ("qty", q), ("coupon", False)), caller=1))
          for q in (1, 2, 3, 4)]
    learned = learn_call(world.schema.call("create_order"), ts, world.schema)
    # with stock always 3, a threshold on qty separates the same calls
    assert (Test(("qty",), "<", 4),) in learned.alternatives[0]


def test_deterministic():
    world = parse(SHOP)
    ts = cancel_transitions(world)
    a = learn_call(world.schema.call("cancel"), ts, world.schema)
    b = learn_call(world.schema.call("cancel"), list(ts), world.schema)
    assert a == b


def test_missing_record_is_left_to_the_engine():
    world = parse(SHOP)
    ts = cancel_transitions(world, statuses=("unpaid", "paid", "shipped"))
    gone = observe(world, shop_state(), Call("cancel", (("o", 9),), caller=1))
    assert gone.code == 404
    learned = learn_call(world.schema.call("cancel"), ts + [gone], world.schema)
    w2 = type(world)(world.schema, tuple(learned.rules if r.sig.name == "cancel" else r
                                         for r in world.calls))
    assert predicts(w2, gone)
    assert all(len(ts) not in s for s in learned.support.values())


def test_effect_candidates_list_every_explanation():
    world = parse(SHOP)
    t = observe(world, shop_state(stock=3),
                Call("create_order", (("p", 1), ("qty", 2), ("coupon", False)), caller=1))
    cands = effect_candidates(t, world.schema.call("create_order"), world.schema)
    stock = next(c for c in cands if Effect("sub", ("p", "stock"), ("qty",)) in c)
    assert Effect("sub", ("p", "stock"), 2) in stock
    assert Effect("set", ("p", "stock"), 1) in stock
    news = next(c for c in cands if any(e.kind == "new" for e in c))
    assert all(e.type == "order" for e in news)


def test_candidate_tests_hold_on_the_group():
    world = parse(SHOP)
    ts = cancel_transitions(world, statuses=("unpaid", "paid"))
    sig = world.schema.call("cancel")
    tests = test_candidates(ts, sig, world.schema)
    assert Test(("o", "status"), "in", frozenset({"unpaid", "paid"})) in tests
    assert Test(("u", "role"), "=", "customer") in tests
    assert Test(("o", "status"), "!=", "shipped") in tests
    assert len(tests) <= 300


def test_learn_world_predicts_its_transitions():
    world = parse(SHOP)
    ts = cancel_transitions(world)
    ts += [observe(world, shop_state(s), Call("ship", (("o", 1),), caller=u))
           for s in STATUSES for u in (1, 2)]
    learned_world, learned = learn_world(world.schema, ts, world.expects)
    assert set(learned) == {c.name for c in world.schema.calls}
    assert learned_world.expects == world.expects
    assert all(predicts(learned_world, t) for t in ts)
    assert learned["pay"].rules.cases[-1].tests == ()  # untried calls still have an else


def test_rules_written_before_keep_their_words_while_they_are_right():
    world = parse(SHOP)
    ts = cancel_transitions(world)
    learned = learn_call(world.schema.call("cancel"), ts, world.schema)

    def written(cases):
        head, rest = SHOP.split("call cancel(order o) as user u\n")
        return parse(f"{head}call cancel(order o) as user u\n{cases}\n" + rest[rest.index("\ncall "):]).rules("cancel")
    done = "200, o.status = cancelled, o.product.stock += o.items"
    same = written(f"  case o.status in {{shipped, cancelled, refunded}} -> 409\n  else -> {done}")
    assert same.cases != learned.rules.cases
    kept = in_the_words_of(same, learned, ts, world.schema)
    assert kept.rules == same
    late = [i for i, t in enumerate(ts) if t.before["order"][1]["status"] not in ("unpaid", "paid")]
    assert kept.support == {0: late, 1: [i for i in range(len(ts)) if i not in late]}

    wrong = written(f"  case o.status = shipped -> 409\n  else -> {done}")
    assert in_the_words_of(wrong, learned, ts, world.schema) is learned
    # of a call it remembers nothing of, it goes by what it has seen: nothing
    untried = learn_call(world.schema.call("cancel"), [], world.schema)
    assert in_the_words_of(same, untried, [], world.schema) is untried


def test_learns_true_shop_cancel():
    world = parse((SERVICES / "shop" / "true.flint").read_text())
    ts = []
    for status, items, coupon, caller in itertools.product(STATUSES, (1, 3), (None, 1), (1, 2, 3)):
        st = {
            "user": {1: {"role": "customer"}, 2: {"role": "customer"}, 3: {"role": "staff"}},
            "product": {1: {"stock": 5, "active": True}},
            "coupon": {1: {"uses_left": 2}},
            "order": {1: {"status": status, "items": items, "product": 1, "customer": 1,
                          "coupon": coupon}},
        }
        ts.append(observe(world, st, Call("cancel", (("o", 1),), caller=caller)))
    before = Effort.cases
    learned = learn_call(world.schema.call("cancel"), ts, world.schema)
    assert Effort.cases > before
    w2 = type(world)(world.schema, tuple(learned.rules if r.sig.name == "cancel" else r
                                         for r in world.calls))
    assert all(predicts(w2, t) for t in ts)


NOTES = ("world w\nrecord user\n  role {a, b}\nrecord note\n  n int\n"
         "call drop(note x) as user u\n  case x.n >= 2 -> 200, delete x\n  else -> 409\n"
         "call ping() as user u\n  else -> 200\n")


def test_learns_delete():
    world = parse(NOTES)
    ts = [observe(world, {"user": {1: {"role": "a"}}, "note": {1: {"n": n}}},
                  Call("drop", (("x", 1),), caller=1)) for n in range(4)]
    learned = learn_call(world.schema.call("drop"), ts, world.schema)
    assert learned.rules.cases[0].effects == (Effect("delete", ("x",)),)
    assert learned.rules.cases[0].code == 200


def test_a_number_that_became_the_amount_given_was_set_to_it():
    """What was 120 and is 200 after a call that got 200 went up by 80 too, but nothing says 80."""
    world = parse("""world claims
record user
  role {employee}
record claim
  amount int
call change(claim c, int n) as user u
  else -> 200, c.amount = n
call add(claim c, int n) as user u
  else -> 200, c.amount += n
call discount(claim c, int n) as user u
  else -> 200, c.amount -= 5
""")

    def learned(name, amount, n):
        state = {"user": {1: {"role": "employee"}}, "claim": {1: {"amount": amount}}}
        t = observe(world, state, Call(name, (("c", 1), ("n", n)), caller=1))
        return told(learn_call(world.schema.call(name), [t], world.schema))
    assert learned("change", 120, 200) == learned("change", 120, 119) == ["else -> 200, c.amount = n"]
    assert learned("add", 120, 200) == learned("add", 0, 200) == ["else -> 200, c.amount += n"]
    assert learned("discount", 120, 200) == ["else -> 200, c.amount -= 5"]


def pinged(*codes):
    """One call, made again and again in the same situation, and what it answered."""
    world = parse(NOTES)
    t = observe(world, {"user": {1: {"role": "a"}}, "note": {}}, Call("ping", (), caller=1))
    return world.schema, [Transition(t.call, t.before, code, t.after, t.touched, 0, n) for n, code in enumerate(codes)]


def test_a_crash_that_nothing_tells_apart_is_left_over_where_most_calls_worked():
    """An app can crash once by chance. The rules say what most of the calls did."""
    schema, ts = pinged(200, 200, 500)
    learned = learn_call(schema.call("ping"), ts, schema)
    assert told(learned) == ["else -> 200"] and learned.crashes == []
    assert left_over(learned, ts) == [2]
    schema, ts = pinged(422, 422, 200, 200, 200, 500)
    learned = learn_call(schema.call("ping"), ts, schema)
    assert told(learned) == ["else -> 200"] and left_over(learned, ts) == [0, 1, 5]


def test_a_call_that_crashes_as_often_as_it_works_is_learned_as_crashing():
    schema, ts = pinged(200, 500)
    learned = learn_call(schema.call("ping"), ts, schema)
    assert told(learned) == ["else -> 500"] and learned.crashes == [0]


LOANS = """world loans
record user
  role {reader, librarian}
record loan
  status   {open, returned}
  place    {out, desk, shelf, lost}
  renewals int
  kept_for -> user
  reader   -> user
call renew(loan l) as user u
  case l.reader != u          -> 403
  case l.status != open       -> 409
  case l.kept_for is not none -> 409
  case l.renewals >= 2        -> 409
  else                        -> 200, l.renewals += 1
"""
# status, place, renewals, kept for, who asks: every loan is the one of reader 1
RENEWED = [("open", "out", 0, None, 1), ("open", "out", 1, None, 1), ("open", "out", 2, None, 1),
           ("open", "out", 0, 1, 1), ("open", "out", 0, 2, 1), ("returned", "lost", 0, None, 1),
           ("returned", "shelf", 0, None, 1), ("returned", "desk", 1, 1, 1),
           ("open", "out", 0, None, 2), ("open", "out", 0, 1, 2), ("returned", "out", 0, None, 2),
           ("returned", "shelf", 0, None, 2), ("open", "shelf", 0, 1, 2), ("open", "shelf", 1, 1, 2)]
# what explains them all
ALL_RENEWED = ["case l.status = returned and l.reader = u -> 409",
               "case l.reader = u and l.kept_for is none and l.renewals < 2 -> 200, l.renewals += 1",
               "case l.reader = u -> 409",
               "else -> 403"]


def loans(rows=RENEWED):
    return {"user": {1: {"role": "reader"}, 2: {"role": "reader"}},
            "loan": {n: {"status": status, "place": place, "renewals": done, "kept_for": kept, "reader": 1}
                     for n, (status, place, done, kept, _) in enumerate(rows, 1)}}


def renewals(world, rows=RENEWED):
    """Each loan is asked for once."""
    return [observe(world, loans(rows), Call("renew", (("l", n),), caller=row[-1])) for n, row in enumerate(rows, 1)]


def told(learned):
    return [format_case(c) for c in learned.rules.cases]


def left_over(learned, ts):
    """The calls no case was found for."""
    return sorted(set(range(len(ts))) - {i for behind in learned.support.values() for i in behind})


def test_calls_left_over_are_told_again_the_most_common_reason_first():
    """Refused for three reasons, and it works only when four things are right at once: taking the
    reasons off one call at a time, the shortest first, leaves three calls that no case explains."""
    world = parse(LOANS)
    ts = renewals(world)
    assert [t.code for t in ts] == [200, 200, 409, 409, 409, 409, 409, 409, 403, 403, 403, 403, 403, 403]
    learned = learn_call(world.schema.call("renew"), ts, world.schema)
    assert told(learned) == ALL_RENEWED
    assert not left_over(learned, ts)


def test_one_odd_answer_gets_no_case_of_its_own():
    """Asked for by somebody else, one loan answered 404 instead of 403. Two more cases could say
    so, by chance; it is left over instead."""
    world = parse(LOANS)
    ts = renewals(world, [("returned", "out", 0, 2, 2), ("returned", "out", 0, 1, 2), ("returned", "shelf", 0, 1, 2),
                          ("open", "out", 1, None, 2), ("open", "lost", 1, None, 1), ("open", "lost", 0, None, 2),
                          ("returned", "out", 1, 1, 2)])
    ts[1] = replace(ts[1], code=404)
    learned = learn_call(world.schema.call("renew"), ts, world.schema)
    assert told(learned) == ["case l.reader = u -> 200, l.renewals += 1", "else -> 403"]
    assert left_over(learned, ts) == [1]


def test_a_draft_is_told_once():
    world = parse(LOANS)
    renew, ts = world.schema.call("renew"), renewals(world)
    draft = learn_call(renew, ts, world.schema, draft=True)
    assert draft.rough and len(left_over(draft, ts)) == 3
    assert not learn_call(renew, ts, world.schema).rough
    # one that leaves nothing over is what is learned
    world = parse(SHOP)
    cancel, ts = world.schema.call("cancel"), cancel_transitions(world)
    draft = learn_call(cancel, ts, world.schema, draft=True)
    assert draft == learn_call(cancel, ts, world.schema) and not draft.rough


SHELVES = """world shelves
record user
  role {reader, librarian}
record shelf
  shut bool
record book
  kind  {novel, play, atlas}
  shelf -> shelf
call move(book b, shelf s) as user u
  case b.shelf = s         -> 409
  case b.kind = atlas      -> 409
  case s.shut = true       -> 409
  case b.shelf.shut = true -> 409
  else                     -> 200, b.shelf = s
"""


def test_a_case_that_can_never_decide_is_left_out():
    """A novel and a play are refused because the shelf is shut. They were told apart by their kind,
    but the second case would stand under the same test: its call belongs to the first."""
    world = parse(SHELVES)
    # its kind, whether its own shelf is shut and whether the other one is, and where it goes: 1 is its own
    rows = [("atlas", False, False, 2), ("novel", False, False, 2), ("play", False, False, 1),
            ("novel", True, True, 1), ("play", False, True, 2), ("play", True, False, 2), ("play", False, False, 2)]
    ts = [observe(world, {"user": {1: {"role": "reader"}}, "shelf": {1: {"shut": own}, 2: {"shut": other}},
                          "book": {1: {"kind": kind, "shelf": 1}}}, Call("move", (("b", 1), ("s", to)), caller=1))
          for kind, own, other, to in rows]
    learned = learn_call(world.schema.call("move"), ts, world.schema)
    assert told(learned) == ["case s.shut = true -> 409",
                             "case b.kind = atlas -> 409",
                             "case b.shelf.shut = true -> 409",
                             "case b.shelf = s -> 409",
                             "else -> 200, b.shelf = s"]
    assert learned.support == {0: [3, 4], 1: [0], 2: [5], 3: [2], 4: [1, 6]}
    assert (Test(("b", "shelf"), "=", ("s",)),) not in learned.alternatives[0]  # not of both
    assert learn_call(world.schema.call("move"), ts, world.schema, draft=True).rough
