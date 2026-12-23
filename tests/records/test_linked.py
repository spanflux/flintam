"""Steps that name two records and work only when both point to the same third
one: a credit pays an invoice of its own customer."""

import copy
from dataclasses import replace
from pathlib import Path

import pytest

from flint.adapters.memory import MemoryAdapter
from flint.records.engine import step
from flint.records.experiment import targets
from flint.records.lang import parse
from flint.records.learn import learn_world, predicts
from flint.records.mind import learn
from flint.records.observe import Transition
from flint.records.rules import Test
from flint.records.schema import Call

CREDITS = (Path(__file__).parent / "fixtures" / "credits.flint").read_text()
SAME = Test(("c", "client"), "=", ("i", "client"))
# ten pairs of a credit and an invoice: two of one customer each, and only
# credit 2 with invoice 5 is let through (invoice 4 is already paid)
START = {
    "user": {1: {"role": "boss"}},
    "client": {n: {"owes": o} for n, o in enumerate(("none", "full", "half", "none", "full"), 1)},
    "invoice": {n: {"status": s, "state": "live", "client": n}
                for n, s in enumerate(("draft", "sent", "partial", "paid", "sent"), 1)},
    "credit": {1: {"status": "sent", "state": "live", "client": 4},
               2: {"status": "sent", "state": "live", "client": 5}},
}


def use(c, i, amount="half"):
    return Call("use_credit", (("c", c), ("i", i), ("amount", amount)), caller=1)


def seen(world, *calls):
    """What each call did from the start (or the state given with it), as read back."""
    out = []
    for n, call in enumerate(calls, 1):
        before, call = call if isinstance(call, tuple) else (START, call)
        got, after, _ = step(world, before, call)
        args = dict(call.args)
        refs = frozenset({("credit", args["c"]), ("invoice", args["i"])})
        out.append(Transition(call, before, got.code, {t: {r: after[t][r]} for t, r in refs}, refs, n, n))
    return out


def linked(world, transitions):
    blank, learned = learn_world(world.schema, transitions)
    return [t.tests for t in targets(blank, learned, transitions, world.schema)
            if t.call == "use_credit" and SAME in t.tests]


def test_two_records_of_the_same_third_one_are_a_target():
    world = parse(CREDITS)
    assert (SAME,) in linked(world, [])


def test_the_match_is_kept_while_other_values_vary_until_the_call_works():
    world = parse(CREDITS)
    sent = Test(("i", "status"), "=", "sent")
    # the same customer was tried, on an invoice already paid: refused
    assert any(sent in tests for tests in linked(world, seen(world, use(1, 4))))
    # it worked once: the cases take over from here
    assert not linked(world, seen(world, use(1, 4), use(2, 5)))


def test_a_call_seen_to_work_is_not_learned_as_always_refused():
    """It works only when five things hold at once, more than one case can say:
    the refusals become the cases, and working is what is left."""
    world = parse(CREDITS)
    calls = [use(2, 5), use(2, 5, "full"), use(1, 4), use(1, 1), use(1, 2), use(2, 1), use(2, 2),
             use(2, 3), use(2, 4)]
    for ref, field, value in [(("credit", 2), "state", "deleted"), (("credit", 2), "status", "applied"),
                              (("invoice", 5), "state", "deleted"), (("invoice", 5), "status", "cancelled")]:
        state = copy.deepcopy(START)
        state[ref[0]][ref[1]][field] = value
        calls.append((state, use(2, 5)))
    transitions = seen(world, *calls)
    _, learned = learn_world(world.schema, transitions)
    codes = {case.code for case in learned["use_credit"].rules.cases}
    assert codes == {200, 422}
    rules = replace(world, calls=tuple(learned[s.name].rules for s in world.schema.calls))
    assert all(predicts(rules, t) for t in transitions)


@pytest.mark.parametrize("seed", range(3))
def test_learns_that_a_credit_pays_only_its_own_customers_invoice(seed):
    world = parse(CREDITS)
    result = learn(MemoryAdapter(world, START), world.schema, seed=seed, max_calls=1000)
    wrong = [(c, i) for c in START["credit"] for i in START["invoice"]
             if step(result.world, START, use(c, i))[0].code != step(world, START, use(c, i))[0].code]
    assert not wrong
