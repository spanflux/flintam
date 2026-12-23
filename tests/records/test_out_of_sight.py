"""Three things a real bookkeeping app showed: a call that changes records it
does not name, a call that works on one combination only, and an amount that
counts twice."""

from pathlib import Path

import pytest

from flint.adapters.base import BudgetSpent
from flint.adapters.memory import MemoryAdapter
from flint.records.engine import step
from flint.records.experiment import never_worked
from flint.records.lang import format_world, parse
from flint.records.learn import learn_world, predicts
from flint.records.memory import Episode, Memory, Read, transitions
from flint.records.mind import _Mind, learn
from flint.records.observe import Transition
from flint.records.schema import Call, Outcome

LEDGER = parse((Path(__file__).parent / "fixtures" / "ledger.flint").read_text())
START = {"user": {1: {"role": "boss"}},
         "account": {1: {"balance": 4, "hidden": False}, 2: {"balance": 16, "hidden": False},
                     3: {"balance": 0, "hidden": False}, 4: {"balance": 0, "hidden": True}},
         "transaction": {1: {"kind": "opening", "amount": 20, "account": 2, "target": None},
                         2: {"kind": "income", "amount": 2, "account": 1, "target": None},
                         3: {"kind": "expense", "amount": 2, "account": 2, "target": None},
                         4: {"kind": "transfer", "amount": 2, "account": 2, "target": 1}}}


class Ledger(MemoryAdapter):
    """The ledger, where moving all really moves every transaction."""

    def call(self, c):
        out = super().call(c)
        if c.name == "move_all" and out.code == 200:
            a, b = dict(c.args)["a"], dict(c.args)["b"]
            for rec in self.state["transaction"].values():
                for side in ("account", "target"):
                    if rec[side] == a:
                        rec[side] = b
        return out


def call(name, **args):
    return Call(name, tuple(args.items()), 1)


def mind_with(*tries, calls=500):
    m = _Mind(Ledger(LEDGER, START), LEDGER.schema, (), 0, calls, lambda s: None, None, None, None)
    m.read_start()
    for t in tries:
        m.run_try(list(t))
    return m


def of(m, name):
    return [t for t in m.transitions if t.call.name == name]


MOVED = (call("move_all", a=1, b=2), call("set_account", t=2, a=2))


def test_a_change_made_earlier_is_not_blamed_on_the_refused_call():
    m = mind_with(MOVED)
    # the first surprise ends a try; go on until both steps were made in one
    while len([t for t in m.transitions if t.try_n == len(m.tries)]) < 2:
        m.run_try(list(MOVED))
    m.hindsight()
    refused = of(m, "set_account")[-1]
    assert refused.code == 400
    assert refused.before["transaction"][2]["account"] == 2  # it was there already
    assert all(not c.effects for c in m.world.rules("set_account").cases if c.code == 400)


def test_a_call_that_changes_others_is_read_further_from_then_on():
    # once with a move that works, too, so every change was seen to be its own
    m = mind_with(*[MOVED] * 3, *[[call("move_all", a=1, b=3), call("set_account", t=2, a=2)]] * 3)
    made, before = m.io.resets, len(m.transitions)
    m.run_try([call("move_all", a=1, b=3), call("set_account", t=2, a=2)])
    assert m.io.resets == made + 1  # no need to look again
    assert m.transitions[before + 1].before["transaction"][2]["account"] == 3
    assert m.transitions[before + 1].code == 200


def test_a_refused_call_that_does_change_something_is_still_caught():
    class Leaky(Ledger):
        def call(self, c):
            out = super().call(c)
            if c.name == "set_account" and out.code == 400:
                self.state["transaction"][dict(c.args)["t"]]["account"] = dict(c.args)["a"]
            return out
    m = _Mind(Leaky(LEDGER, START), LEDGER.schema, (), 0, 500, lambda s: None, None, None, None)
    m.read_start()
    for _ in range(4):
        m.run_try([call("hide", a=1), call("add_income", a=2, amount=1), call("set_account", t=2, a=4)])
    m.hindsight()
    assert any(c.code == 400 and c.effects for c in m.world.rules("set_account").cases)


def test_what_was_read_further_is_remembered(tmp_path):
    from flint.records.memory import read_json
    m = mind_with(*[MOVED] * 3)
    last = [t for t in m.transitions if t.try_n == len(m.tries)]
    reads = tuple(Read.of(read_json(t, False)) for t in last)
    again = transitions(Memory(None, START, (Episode(
        "x", 1, tuple(t.call for t in last), tuple(Outcome(t.code) for t in last), reads),)))
    assert [t.before for t in again] == [t.before for t in last]


def test_a_call_that_works_on_one_combination_only_is_found():
    r = learn(MemoryAdapter(LEDGER, START), LEDGER.schema, seed=0, max_calls=700)
    worked = [t for t in r.transitions if t.call.name == "set_target" and t.code == 200]
    assert worked
    assert any(c.code == 200 for c in r.world.rules("set_target").cases)


def seen(kind, new, rows):
    out = []
    for n, (amount, balance) in enumerate(rows, 1):
        before = {**START, "account": {**START["account"], 1: {"balance": balance, "hidden": False}},
                  "transaction": {2: {"kind": kind, "amount": amount, "account": 1, "target": None}}}
        c = call("set_kind", t=2, kind=new)
        got, after, _ = step(LEDGER, before, c)
        refs = frozenset({("transaction", 2), ("account", 1)})
        out.append(Transition(c, before, got.code, {t: {i: after[t][i]} for t, i in refs}, refs, n, n))
    return out


@pytest.mark.parametrize("kind, new, sign", [("expense", "income", "+="), ("income", "expense", "-=")])
def test_an_amount_that_counts_twice_is_said_as_two_steps(kind, new, sign):
    few, more = [(3, 20), (7, 11), (2, 50)], [(41, 8), (6, 28), (100, 1)]
    world, learned = learn_world(LEDGER.schema, seen(kind, new, few))
    assert len(learned["set_kind"].rules.cases) == 1
    assert all(predicts(world, t) for t in seen(kind, new, more))
    assert format_world(world).count(f"t.account.balance {sign} t.amount") == 2
    assert parse(format_world(world)) == world


def test_a_plain_amount_is_never_said_as_twice_another():
    """With 2 and 4 at hand, a step of 4 is the 4, not twice the 2."""
    before = {**START, "transaction": {}}
    c = call("add_income", a=1, amount=4)
    got, after, _ = step(LEDGER, before, c)
    refs = frozenset({("account", 1)} | {("transaction", i) for i in after["transaction"]})
    t = Transition(c, before, got.code, {k: dict(after[k]) for k in ("account", "transaction")}, refs, 1, 1)
    world, _ = learn_world(LEDGER.schema, [t])
    assert format_world(world).count("a.balance += amount") == 1


def test_a_change_left_unsettled_when_the_budget_ends_is_not_learned_from():
    """Two later calls each show a change the move made; the budget ends while
    the first is looked into, and neither may be blamed for it."""
    steps = [call("move_all", a=1, b=2), call("set_account", t=2, a=2), call("set_target", t=4, a=2)]
    m = mind_with()
    m.look_share = 0  # only the calls themselves count here
    room = m.io.used
    m._settle = lambda first: False
    m.run_try(steps, whole=True)
    ended = m.io.used - room
    m = mind_with(calls=room + ended + 1)
    m.look_share = 0
    with pytest.raises(BudgetSpent):
        m.run_try(steps, whole=True)
    assert [t.call.name for t in m.transitions] == [c.name for c in steps]
    assert m.cut == {1, 2}


@pytest.mark.parametrize("kind, sign", [("income", "+="), ("expense", "-=")])
def test_an_amount_below_zero_moves_a_balance_by_the_same_rule(kind, sign):
    """A real app takes an income of -4: the balance goes down, and the rule
    is still that the amount is added."""
    def made(rows):
        out = []
        for n, (amount, balance) in enumerate(rows, 1):
            before = {"user": START["user"], "account": {1: {"balance": balance, "hidden": False}}, "transaction": {}}
            rec = {"kind": kind, "amount": amount, "account": 1, "target": None}
            left = balance + amount if kind == "income" else balance - amount
            out.append(Transition(call("add_income", a=1, amount=amount), before, 200,
                                  {"account": {1: {"balance": left, "hidden": False}}, "transaction": {9: rec}},
                                  frozenset({("account", 1), ("transaction", 9)}), n, n))
        return out
    world, learned = learn_world(LEDGER.schema, made([(3, 20), (-4, 11), (-9, 50), (7, 2)]))
    assert len(learned["add_income"].rules.cases) == 1
    assert f"a.balance {sign} amount" in format_world(world)
    assert all(predicts(world, t) for t in made([(-41, 8), (6, 28), (-1, 1)]))


def test_a_kind_refused_for_other_reasons_is_tried_plainly_too():
    """Expenses move and incomes were refused, each time because of something
    else: that is not yet a rule about incomes."""
    m = _Mind(MemoryAdapter(LEDGER, START), LEDGER.schema, (), 0, 2000, lambda s: None, None, None, None)
    m.read_start()
    for _ in range(2):
        m.run_try([call("set_account", t=3, a=1)])  # an expense, moved
        m.run_try([call("set_account", t=2, a=1)])  # an income, where it already is
        m.run_try([call("set_account", t=2, a=4)])  # an income, to a hidden account
    m.hindsight()
    asked = []
    for _ in range(40):
        tg, plan = m.next_plan()
        if tg.reason == "mix" and tg.call == "set_account":
            asked.append(plan[0])
        m.run_try(plan)
        m.hindsight()
        if any(t.call.name == "set_account" and dict(t.call.args)["t"] == 2 and t.code == 200 for t in m.transitions):
            break
    assert asked and dict(asked[0].args)["t"] == 2
    assert dict(asked[0].args)["a"] in (2, 3)  # neither where it is, nor hidden


def test_a_kind_refused_with_no_other_reason_is_left_alone():
    """An opening balance refused where an expense just went is refused for
    being one: trying it again and again would only use up the calls."""
    m = mind_with([call("set_account", t=3, a=3)], [call("set_account", t=1, a=3)], [call("set_account", t=1, a=3)],
                  [call("set_account", t=2, a=1)], [call("set_account", t=2, a=4)])
    doubted = {tests[0].right for name, tests in never_worked(LEDGER.schema, m.evidence()) if tests}
    assert doubted == {"income"}
