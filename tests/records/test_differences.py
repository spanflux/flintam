"""A changed amount moves a balance by the new amount less the old one."""

from pathlib import Path

import pytest

from flint.adapters.memory import MemoryAdapter
from flint.records import mind
from flint.records.engine import step
from flint.records.experiment import Target, targets
from flint.records.lang import format_world, parse
from flint.records.learn import learn_world, predicts
from flint.records.observe import Transition
from flint.records.rewrite import met
from flint.records.rules import Test
from flint.records.schema import Call

BANK = parse((Path(__file__).parent / "fixtures" / "bank.flint").read_text())


def start(amount, balance, opening):
    return {"user": {1: {"role": "boss"}},
            "account": {1: {"opening": opening, "balance": balance, "enabled": True},
                        2: {"opening": 10, "balance": 31, "enabled": True}},
            "transaction": {1: {"kind": "income", "amount": amount, "account": 1},
                            2: {"kind": "expense", "amount": amount, "account": 1}},
            "transfer": {1: {"amount": amount, "source": 2, "target": 1}}}


def seen(name, arg, i, amounts):
    out = []
    for n, (new, old, balance, opening) in enumerate(amounts, 1):
        before, call = start(old, balance, opening), Call(name, ((arg, i), ("amount", new)), caller=1)
        got, after, _ = step(BANK, before, call)
        refs = frozenset((t, r) for t in ("account", "transaction", "transfer") for r in before[t])
        records = {t: dict(after[t]) for t in ("account", "transaction", "transfer")}
        out.append(Transition(call, before, got.code, records, refs, n, n))
    return out


FEW = [(9, 4, 20, 3), (2, 7, 33, 5), (30, 11, 8, 6), (5, 5, 14, 1), (-1, 6, 50, 9), (17, 3, 21, 12)]
MORE = [(41, 8, 90, 2), (6, 28, 77, 13), (100, 1, 5, 40)]


@pytest.mark.parametrize("name, arg, i", [("set_amount", "t", 1), ("set_transfer_amount", "x", 1),
                                          ("set_opening", "a", 1)])
def test_the_difference_is_learned_from_a_few_calls(name, arg, i):
    world, learned = learn_world(BANK.schema, seen(name, arg, i, FEW))
    assert len(learned[name].rules.cases) == 2  # it works, or the amount is refused
    assert all(predicts(world, t) for t in seen(name, arg, i, MORE))
    assert parse(format_world(world)) == world  # said in the rule language as it is


def test_a_plain_step_is_still_said_plainly():
    amounts = [(9, 4, 20, 0), (2, 7, 33, 0), (30, 11, 8, 0)]  # nothing to take away: the opening was 0
    _, learned = learn_world(BANK.schema, seen("set_opening", "a", 1, amounts))
    assert "a.balance += amount" in format_world(learn_world(BANK.schema, seen("set_opening", "a", 1, amounts))[0])
    assert all(e.kind != "sub" for case in learned["set_opening"].rules.cases for e in case.effects)


def test_a_move_seen_for_one_kind_is_asked_for_the_other_where_it_shows():
    """An expense set to the amount it had moves nothing, so any rule fits it."""
    calls = seen("set_amount", "t", 1, FEW) + seen("set_amount", "t", 2, [(4, 4, 20, 3), (0, 0, 9, 2)])
    world, learned = learn_world(BANK.schema, calls)
    asked = [tg.tests for tg in targets(world, learned, calls, BANK.schema) if tg.call == "set_amount"]
    expense, moved = Test(("t", "kind"), "=", "expense"), {("amount",), ("t", "amount")}
    assert any(expense in tests and any(t.op == "!=" and {t.left, t.right} == moved for t in tests) for tests in asked)


def test_a_move_of_nothing_is_asked_again_with_something():
    """Moving an expense of 0 to another account shows no direction."""
    calls = []
    for kind, amount in (("income", 4), ("income", 9), ("expense", 0)):
        before = start(amount, 20, 3)
        call = Call("set_account", (("t", 1 if kind == "income" else 2), ("a", 2)), caller=1)
        got, after, _ = step(BANK, before, call)
        n = len(calls) + 1
        refs = frozenset((t, r) for t in after for r in after[t])
        calls.append(Transition(call, before, got.code, after, refs, n, n))
    world, learned = learn_world(BANK.schema, calls)
    asked = [tg.tests for tg in targets(world, learned, calls, BANK.schema) if tg.call == "set_account"]
    want = {Test(("t", "kind"), "=", "expense"), Test(("t", "amount"), "!=", 0), Test(("t", "account"), "!=", ("a",))}
    assert any(want <= set(tests) for tests in asked)


def test_calls_an_earlier_case_decided_do_not_answer_for_a_later_one():
    """Expenses only ever raised, or set to what they had, leave the last case
    unproven for an expense that is lowered."""
    raised = [(9, 0, 20, 3), (12, 0, 9, 2), (5, 0, 7, 1), (0, 0, 9, 2)]
    calls = seen("set_amount", "t", 1, FEW) + seen("set_amount", "t", 2, raised)
    world, learned = learn_world(BANK.schema, calls)
    asked = [Target("set_amount", tg.tests, "") for tg in targets(world, learned, calls, BANK.schema)
             if tg.call == "set_amount" and Test(("t", "kind"), "=", "expense") in tg.tests]
    lowered = seen("set_amount", "t", 2, [(4, 11, 20, 6)])
    assert any(met(tg, lowered, BANK.schema) and Test(("amount",), "!=", ("t", "amount")) in tg.tests for tg in asked)


def test_adding_to_nothing_is_asked_again_with_something_there():
    world, learned = learn_world(BANK.schema, calls := seen("set_amount", "t", 2, [(9, 0, 20, 3), (12, 0, 9, 2)]))
    e = next(e for case in learned["set_amount"].rules.cases for e in case.effects if e.target == ("t", "amount"))
    asked = [tg.tests for tg in targets(world, learned, calls, BANK.schema) if tg.call == "set_amount"]
    assert e.kind == "set" or any(Test(("t", "amount"), "!=", 0) in tests for tests in asked)


def test_balances_that_happen_to_match_are_not_a_rule():
    """Two calls end at 51 by chance; the others show what each kind does."""
    moved = [row for row in FEW if row[0] != row[1]]
    calls = (seen("set_amount", "t", 1, [(9, 4, 46, 3)]) + seen("set_amount", "t", 2, [(4, 9, 46, 3)])  # both end at 51
             + seen("set_amount", "t", 1, moved) + seen("set_amount", "t", 2, moved))
    world, learned = learn_world(BANK.schema, calls)
    assert len(learned["set_amount"].rules.cases) == 3
    assert all(predicts(world, t) for t in seen("set_amount", "t", 1, MORE) + seen("set_amount", "t", 2, MORE))


def test_follow_ups_about_amounts_wait_for_the_other_questions_of_every_call():
    run = mind._Mind(MemoryAdapter(BANK, start(4, 20, 3)), BANK.schema, (), 0, 400, lambda s: None,
                     None, None, None)
    ask = [Target("send", (), "amount"), Target("set_amount", (), "value"), Target("send", (), "disagree")]
    assert [tg.reason for tg in run.spread(ask)] == ["value", "disagree", "amount"]


def test_a_follow_up_names_each_condition_once():
    world, learned = learn_world(BANK.schema, calls := seen("set_amount", "t", 1, FEW) + seen("set_amount", "t", 2, FEW))
    asked = [tg.tests for tg in targets(world, learned, calls, BANK.schema, need=99) if tg.reason == "amount"]
    assert asked and all(len(set(tests)) == len(tests) for tests in asked)
