"""What a real billing app showed: steps are worth trying together on records
that belong together, and a call can make or change records nobody looks at."""

import pytest

from flint.adapters.memory import MemoryAdapter
from flint.records.experiment import domain
from flint.records.lang import parse
from flint.records.memory import Episode, Memory, Read, read_json, transitions
from flint.records.mind import _Mind, learn
from flint.records.observe import left_by
from flint.records.rewrite import system_sequences
from flint.records.schema import Call, Outcome

BILLING = parse("""world billing

record user
  role {boss}
record customer
  credit int
record wallet
  customer -> customer
  status {active, closed}
  balance int
record invoice
  customer -> customer
  payment {pending, paid}
  total int
record movement
  wallet -> wallet
  amount int

call close(wallet w) as user u
  case w.status = active -> 200, w.status = closed
  else -> 405

call pay(invoice i) as user u
  case i.payment = pending -> 200, i.payment = paid
  else -> 405

call rename(customer c) as user u
  else -> 200

call grant(wallet w, int amount) as user u
  case w.status = active -> 200, w.balance += amount, w.customer.credit += amount, new movement(wallet=w, amount=amount)
  else -> 422

expect wallet.balance >= 0
""")
START = {
    "user": {1: {"role": "boss"}},
    "customer": {1: {"credit": 10}, 2: {"credit": 6}},
    "wallet": {1: {"customer": 1, "status": "active", "balance": 10},
               2: {"customer": 2, "status": "active", "balance": 6}},
    "invoice": {1: {"customer": 2, "payment": "pending", "total": 4}},
    "movement": {1: {"wallet": 1, "amount": 10}, 2: {"wallet": 2, "amount": 6}},
}


class Billing(MemoryAdapter):
    """Paying an invoice fills the customer's wallet, and credit counts open
    wallets only. With `fixed`, a closed wallet can't be paid into."""

    def __init__(self, fixed=False, start=START):
        super().__init__(BILLING, start)
        self.fixed = fixed

    def call(self, c):
        args = dict(c.args)
        if c.name == "pay" and self.fixed:
            inv = self.state["invoice"].get(args["i"])
            if inv and not any(w["status"] == "active" for w in self.state["wallet"].values()
                               if w["customer"] == inv["customer"]):
                self.calls_made += 1
                return Outcome(422)
        out = super().call(c)
        if out.code != 200:
            return out
        if c.name == "close":
            w = self.state["wallet"][args["w"]]
            self.state["customer"][w["customer"]]["credit"] -= w["balance"]
        if c.name == "pay":
            inv = self.state["invoice"][args["i"]]
            rid, w = next((i, w) for i, w in self.state["wallet"].items() if w["customer"] == inv["customer"])
            w["balance"] += inv["total"]
            self.state["movement"][max(self.state["movement"]) + 1] = {"wallet": rid, "amount": inv["total"]}
            if w["status"] == "active":
                self.state["customer"][w["customer"]]["credit"] += inv["total"]
        return out


def call(name, **args):
    return Call(name, tuple(args.items()), 1)


def mind(adapter=None, calls=2000, start=START):
    m = _Mind(adapter or Billing(), BILLING.schema, (), 0, calls, lambda s: None, None, None, None)
    m.read_start()
    return m


def run(adapter, max_calls=900, **kw):
    return learn(adapter, BILLING.schema, seed=0, max_calls=max_calls, expects=BILLING.expects, **kw)


def orders(result):
    return [s.text for s in result.surprises if s.kind == "order"]


# --------------------------------------------------- steps on related records


def test_pairs_of_steps_are_made_before_the_search_for_broken_expects():
    lines = []
    run(Billing(), say=lines.append)
    kinds = [k for line in lines for k in ("(order)", "(expect)") if k in line]
    assert "(order)" in kinds and "(expect)" in kinds
    assert kinds.index("(order)") < kinds.index("(expect)")


def test_longer_sequences_use_records_that_belong_together():
    dom = domain(BILLING.schema, [], BILLING, start=START)
    seqs = system_sequences(BILLING, START, dom, max_depth=2)
    after_paying = [b for a, b in (s for s in seqs if len(s) == 2)
                    if a.name == "pay" and b.name == "close"]
    assert after_paying and all(dict(b.args)["w"] == 2 for b in after_paying)


def test_a_payment_that_reaches_nobody_is_found():
    found = orders(run(Billing()))
    assert len(found) == 1
    assert "close then pay: customer.credit stays 0; pay alone: customer.credit += 4" in found[0]


def test_nothing_is_said_when_the_payment_is_refused():
    assert not orders(run(Billing(fixed=True)))


def test_nothing_is_said_when_the_second_step_did_nothing_itself():
    """Doing the same thing twice adds nothing the second time, as it should."""
    class Twice(Billing):
        def call(self, c):
            inv = self.state["invoice"].get(dict(c.args).get("i"))
            if c.name == "pay" and inv and inv["payment"] == "paid":
                self.calls_made += 1
                return Outcome(200)
            return super().call(c)
    assert not [t for t in orders(run(Twice())) if t.startswith("pay then pay")]


# ------------------------------------------------------ records made unseen

HIDDEN = [call("pay", i=1), call("grant", w=1, amount=5)]


def test_a_record_made_earlier_is_not_blamed_on_the_next_call():
    m = mind()
    m.look_share = 0  # nobody looks around on purpose
    while len([t for t in m.transitions if t.try_n == len(m.tries)]) < 2:
        m.run_try(HIDDEN)
    m.run_try(HIDDEN, whole=True)
    m.hindsight()
    for t in m.transitions:
        if t.call.name == "grant":
            new = [r for r in t.touched if r[0] == "movement" and r[1] not in t.before["movement"]]
            assert len(new) == 1  # its own, and not the one paying made
    assert m.makes == {"pay": {"movement"}}
    assert all(sum(e.kind == "new" for e in c.effects) <= 1 for c in m.world.rules("grant").cases)


def test_a_call_known_to_make_records_is_listed_from_then_on():
    m = mind()
    m.look_share = 0
    for _ in range(4):
        m.run_try(HIDDEN, whole=True)
    made = m.io.resets
    m.run_try(HIDDEN, whole=True)
    assert m.io.resets == made + 1  # no need to look again
    paid, granted = m.transitions[-2:]
    assert len(paid.aside["movement"]) == 1
    assert set(paid.aside["movement"]) <= set(granted.before["movement"])


def test_two_records_a_call_makes_itself_stay_its_own():
    """The first call of a try can only have made them itself."""
    m = mind()
    m.look_share = 0
    m.run_try([call("grant", w=1, amount=5)])
    assert not m.makes


def test_records_made_unseen_are_remembered():
    m = mind()
    m.look_share = 0
    for _ in range(4):
        m.run_try(HIDDEN, whole=True)
    last = m.transitions[-2:]
    reads = tuple(Read.of(read_json(t, False)) for t in last)
    memory = Memory(None, START, (Episode("x", 1, tuple(t.call for t in last),
                                          tuple(Outcome(t.code) for t in last), reads),))
    assert [t.before for t in transitions(memory)] == [t.before for t in last]
    again = mind()
    again.recall(memory)
    assert again.makes == {"pay": {"movement"}}


# --------------------------------------------------- changes nobody looks at


def test_a_change_nobody_would_have_read_is_noticed():
    m = mind()
    for _ in range(2):
        m.run_try([call("pay", i=1)])
    t = m.transitions[-1]
    assert t.aside["wallet"][2]["balance"] == 10
    assert set(m.further["pay"]) == {"wallet"}
    assert left_by(t)["wallet"][2]["balance"] == 10


def test_looking_around_after_an_earlier_step_blames_the_right_one():
    m = mind()
    for _ in range(3):
        m.run_try([call("pay", i=1), call("rename", c=2)], whole=True)
    assert "rename" not in m.further and "rename" not in m.makes


def test_looking_around_keeps_to_its_share_of_the_budget():
    m = mind(calls=100)
    m.look_share = 0
    m.run_try([call("pay", i=1)])
    assert not m.further and not m.makes


def test_the_rules_file_says_what_a_call_changes_out_of_sight():
    from flint.tool.rulesfile import _notes
    r = run(Billing())
    text = " ".join(line for lines in _notes(r).values() for line in lines)
    assert "also changes wallet records it doesn't name" in text
    assert "also makes movement records" in text


@pytest.mark.parametrize("calls", [40, 300, 900])
def test_never_past_the_budget_and_the_same_twice(calls):
    a, b = run(Billing(), calls), run(Billing(), calls)
    assert a.calls <= calls
    assert [t.calls for t in a.tries] == [t.calls for t in b.tries]
