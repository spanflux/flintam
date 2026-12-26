"""Planning with open-ended numbers: the same plans as trying every choice of
arguments for every target, for a fraction of the work."""

import copy
import itertools
import random
from pathlib import Path

from flint.adapters.memory import MemoryAdapter
from flint.records import experiment, mind
from flint.records.engine import holds, step
from flint.records.experiment import Domain, Met, Planning, Target, plan_search, targets
from flint.records.lang import parse
from flint.records.learn import learn_world
from flint.records.mind import learn
from flint.records.rules import Test

BANK = (Path(__file__).parent / "fixtures" / "bank.flint").read_text()
START = {
    "user": {1: {"role": "boss"}},
    "account": {1: {"opening": 0, "balance": 9, "enabled": True},
                2: {"opening": 10, "balance": 3, "enabled": True},
                3: {"opening": 0, "balance": 0, "enabled": False}},
    "transaction": {1: {"kind": "income", "amount": 5, "account": 1},
                    2: {"kind": "expense", "amount": 3, "account": 2}},
    "transfer": {1: {"amount": 4, "source": 2, "target": 1}},
}
DOM = Domain({"amount": list(range(30))}, [1])
TESTS = {
    "set_account": [Test(("t", "kind"), "=", "income"), Test(("a", "enabled"), "=", False),
                    Test(("t", "amount"), ">=", ("t", "account", "opening")), Test(("a",), "!=", ("t", "account")),
                    Test(("a", "balance"), "<", 2)],
    "send": [Test(("amount",), ">=", ("a", "balance")), Test(("a",), "!=", ("b",)), Test(("amount",), "=", 7),
             Test(("b", "enabled"), "=", True), Test(("u", "role"), "=", "boss"), Test(("b", "opening"), "none")],
}


def by_hand(tests, sig, state, schema):
    """The fewest tests missed over every choice of every argument."""
    names = [p.name for p in sig.params] + [sig.caller]
    kinds = {p.name: p for p in sig.params}
    pick = [sorted(state["user"]) if n == sig.caller else sorted(state[kinds[n].type]) if kinds[n].kind == "record"
            else DOM.ints[n] for n in names]
    return min((sum(not holds(t, dict(zip(names, c)), state, sig, schema) for t in tests)
                for c in itertools.product(*pick)), default=len(tests))


def test_the_distance_to_a_target_is_that_of_the_best_choice():
    world, rng = parse(BANK), random.Random(0)
    schema, state, plans = world.schema, copy.deepcopy(START), Planning(world, DOM)
    for _ in range(40):
        moves = [m for m in experiment._moves(world, state, DOM)]
        _, state, _ = step(world, state, rng.choice(moves))
        for name, tests in TESTS.items():
            sig = schema.call(name)
            some = tuple(rng.sample(tests, rng.randint(1, len(tests))))
            assert plans.missing(some, sig, state) == by_hand(some, sig, state, schema)


def test_no_choice_at_all_misses_every_test():
    world = parse(BANK)
    sig, state = world.schema.call("set_account"), {**START, "account": {}}
    tests = (TESTS["set_account"][0], TESTS["set_account"][1])  # the first alone could be met
    assert Planning(world, DOM).missing(tests, sig, state) == 2


def goals():
    return [Target(name, tests, "value") for name, all_ in TESTS.items()
            for n in (1, 2, 3) for tests in itertools.combinations(all_, n)]


def test_shared_planning_gives_the_plans_of_planning_alone():
    world = parse(BANK)
    shared, one, two = Planning(world, DOM), random.Random(3), random.Random(3)
    for tg in goals():
        alone = plan_search(world, START, tg, world.schema, DOM, one, 6, 60)
        assert plan_search(world, START, tg, world.schema, DOM, two, 6, 60, shared) == alone


def test_targets_share_the_states_they_look_at(monkeypatch):
    world, made = parse(BANK), []
    monkeypatch.setattr(experiment, "step", lambda *a: made.append(1) or step(*a))
    shared, never = Planning(world, DOM), Test(("a", "balance"), "=", 9999)
    for n in range(10):
        tests = (never, Test(("a", "opening"), "<", 50 + n))
        assert plan_search(world, START, Target("enable", tests, "value"), world.schema, DOM,
                           random.Random(0), 6, 60, shared) == (None, "cap")
    assert len(made) < 200  # one search's worth, not ten


def test_a_full_store_of_states_starts_over(monkeypatch):
    monkeypatch.setattr(experiment, "KEPT_STATES", 50)
    world = parse(BANK)
    shared, one, two = Planning(world, DOM), random.Random(3), random.Random(3)
    for tg in goals()[:25]:
        alone = plan_search(world, START, tg, world.schema, DOM, one, 6, 60)
        assert plan_search(world, START, tg, world.schema, DOM, two, 6, 60, shared) == alone
        assert len(shared.ids) <= 50 + 61


def learned_bank(calls=250):
    world = parse(BANK)
    return world, learn(MemoryAdapter(world, START), world.schema, max_calls=calls)


def test_a_call_with_nothing_new_is_not_learned_again(monkeypatch):
    real, asked, drafts = mind.learn_call, [], []

    def counted(sig, evidence, schema, draft):
        asked.append((sig.name, sum(t.call.name == sig.name for t in evidence)))
        drafts.append(draft)
        return real(sig, evidence, schema, draft)

    monkeypatch.setattr(mind, "learn_call", counted)
    world, result = learned_bank()
    assert len(asked) == len(set(asked))  # never twice from the same evidence
    assert all(drafts)  # these left nothing over
    whole = result.transitions[:min(result.cut, default=None)]  # the budget can cut the last one short
    assert result.learned == learn_world(world.schema, whole)[1]


def test_targets_counted_as_the_evidence_grows_are_those_counted_afresh():
    world, result = learned_bank()
    met = Met()
    for n in (0, 5, 6, 40, len(result.transitions)):
        some = result.transitions[:n]
        blank, learned = learn_world(world.schema, some)
        for need in (1, 2):
            assert targets(blank, learned, some, world.schema, need, met) \
                == targets(blank, learned, some, world.schema, need)
    # evidence set aside, as when a remembered system changed: counted again
    some = result.transitions[3:]
    blank, learned = learn_world(world.schema, some)
    assert targets(blank, learned, some, world.schema, 1, met) == targets(blank, learned, some, world.schema)


FEE = """world fee
record user
  role {boss}
record account
  balance int
  enabled bool
call pay(account a, int amount) as user u
  case amount < 0 -> 422
  else            -> 200, a.balance -= amount
call enable(account a) as user u
  else -> 200, a.enabled = true
"""


class SquareFee(MemoryAdapter):
    """Paying also costs the amount times itself, and 7: no rule can say that."""

    def call(self, c):
        out = super().call(c)
        if c.name == "pay" and out.code == 200:
            args, accounts = dict(c.args), dict(self.state["account"])
            old = accounts[args["a"]]
            accounts[args["a"]] = {**old, "balance": old["balance"] - args["amount"] ** 2 - 7}
            self.state = {**self.state, "account": accounts}
        return out


def test_an_amount_no_rule_can_say_is_not_chased_from_number_to_number(monkeypatch):
    world, asked, passed = parse(FEE), [], []
    start = {"user": {1: {"role": "boss"}},
             "account": {1: {"balance": 50, "enabled": True}, 2: {"balance": 80, "enabled": False}}}
    choose = mind._Mind.next_plan

    def noted(self):
        found = choose(self)
        if found is not None:
            asked.append((self.need, experiment.alike(found[0])))
        passed[:] = self.passed_over()
        return found

    monkeypatch.setattr(mind._Mind, "next_plan", noted)
    mind.learn(SquareFee(world, start), world.schema, max_calls=240, say=lambda s: None)
    assert max(asked.count(a) for a in asked) == mind.MAX_ALIKE  # it was reached, and it held
    assert any(why == mind.ASKED_ENOUGH for _, why in passed)
