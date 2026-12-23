"""Two steps in both orders: the same steps should end the same way."""

from flint.adapters.memory import MemoryAdapter
from flint.records.memory import read_memory
from flint.records.lang import parse
from flint.records.mind import learn
from flint.records.orders import candidates
from flint.records.schema import Call, Outcome
from flint.tool.rulesfile import surprise_line, write_evidence

SIGNING = """world signing

record user
  role {boss}
record document
  status {draft, pending, completed}
record person
  document -> document
  signed bool

call sign(person p) as user u
  case p.document.status = pending and p.signed = false -> 200, p.signed = true
  else -> 400

call remove(person p) as user u
  case p.document.status = pending and p.signed = false -> 200, delete p
  else -> 400

call rename(document d) as user u
  else -> 200
"""
START = {
    "user": {1: {"role": "boss"}},
    "document": {1: {"status": "pending"}, 2: {"status": "draft"}},
    "person": {1: {"document": 1, "signed": False}, 2: {"document": 1, "signed": False}},
}


class Signing(MemoryAdapter):
    """A document completes when everyone on it has signed, a rule about all of
    them that the rule language can't say. With `fixed` false, only signing
    checks for it, so removing the last person who hasn't signed leaves it pending."""

    def __init__(self, fixed):
        super().__init__(parse(SIGNING), START)
        self.fixed = fixed

    def call(self, call: Call) -> Outcome:
        doc = self.state["person"].get(dict(call.args).get("p"), {}).get("document")
        out = super().call(call)
        if out.code == 200 and doc and (call.name == "sign" or self.fixed):
            people = [p for p in self.state["person"].values() if p["document"] == doc]
            if people and all(p["signed"] for p in people):
                self.state["document"][doc]["status"] = "completed"
        return out


def run(adapter, text=SIGNING, max_calls=600, **kw):
    return learn(adapter, parse(text).schema, seed=0, max_calls=max_calls, **kw)


def orders(result):
    return [s for s in result.surprises if s.kind == "order"]


def test_finds_the_step_that_only_works_in_one_order():
    found = orders(run(Signing(fixed=False)))
    assert len(found) == 1
    assert "sign then remove" in found[0].text and "remove then sign" in found[0].text
    assert "document.status = pending" in found[0].text
    assert "document.status = completed" in found[0].text
    assert "flint replay" in surprise_line(found[0])


def test_says_nothing_when_both_orders_end_the_same():
    assert not orders(run(Signing(fixed=True)))


LAST_WINS = """world labels

record user
  role {boss}
record label
  colour {red, blue}
  big bool

call paint(label l, {red, blue} colour) as user u
  else -> 200, l.colour = colour

call copy(label l) as user u
  else -> 200, new label(colour=l.colour, big=l.big)

call grow(label l) as user u
  else -> 200, l.big = true
"""


def test_the_last_write_wins_and_a_copy_are_not_surprises():
    world = parse(LAST_WINS)
    start = {"user": {1: {"role": "boss"}}, "label": {1: {"colour": "red", "big": False}}}
    assert not orders(run(MemoryAdapter(world, start), LAST_WINS))


def test_never_goes_past_the_budget_and_repeats():
    a, b = (run(Signing(fixed=False), max_calls=n) for n in (600, 600))
    assert a.calls <= 600
    assert [t.calls for t in a.tries] == [t.calls for t in b.tries]
    assert run(Signing(fixed=False), max_calls=30).calls <= 30


def test_pairs_share_a_record_and_reach_through_it_first():
    result = run(Signing(fixed=False))
    pairs = candidates(result.world, START)
    names = [(a.name, b.name) for a, b in pairs]
    assert {"sign", "remove"} == set(names[0])
    assert all(dict(a.args) != dict(b.args) or a.name != b.name for a, b in pairs)


def test_memory_keeps_the_finding_and_a_fix_clears_it(tmp_path):
    schema = parse(SIGNING).schema
    first = run(Signing(fixed=False))
    write_evidence(first, tmp_path / "e.jsonl", schema=schema)
    memory = read_memory(tmp_path / "e.jsonl")
    lines = []
    again = run(Signing(fixed=False), memory=memory, say=lines.append)
    assert [s.text.split("; the other")[0] for s in orders(again)] \
        == [s.text.split("; the other")[0] for s in orders(first)]
    assert not any("(order)" in line for line in lines)  # every pair is remembered
    assert not orders(run(Signing(fixed=True), memory=memory))


def test_a_difference_seen_once_is_made_again():
    for budget in range(40, 200, 6):  # wherever the calls run out, one sighting never counts
        result = run(Signing(fixed=False), max_calls=budget)
        made = [tuple(c.name for c in t.calls) for t in result.tries if len(t.outcomes) == 2]
        if orders(result):
            assert made.count(("sign", "remove")) >= 2 and made.count(("remove", "sign")) >= 2


NOISY = SIGNING + """
call stamp(document d, {red, blue, green} ink, int size, bool wet) as user u
  else -> 200, d.stamp = red
"""
NOISY = NOISY.replace("  status {draft, pending, completed}\n",
                      "  status {draft, pending, completed}\n  stamp {red, blue, green, none}\n")


class Noisy(Signing):
    """Signing, beside a call whose answer no rule in the language can give, so
    learning and the invented tests go on until the calls run out."""

    def __init__(self):
        super().__init__(fixed=False)
        self.world = parse(NOISY)
        self.schema = self.world.schema
        self._start = {**START, "document": {i: {**d, "stamp": "none"} for i, d in START["document"].items()}}
        self.reset()

    def call(self, call: Call) -> Outcome:
        if call.name != "stamp":
            return super().call(call)
        self.calls_made += 1
        a = dict(call.args)
        n = a["size"] * 7 + len(a["ink"]) * 5 + a["wet"] * 3
        if n % 3 == 0:
            return Outcome(400)
        self.state["document"][a["d"]]["stamp"] = ("red", "blue", "green")[n % 7 % 3]
        return Outcome(200)


def test_pairs_get_their_calls_when_learning_never_finishes():
    lines = []
    result = run(Noisy(), NOISY, max_calls=260, say=lines.append)
    assert result.budget_spent
    assert any("(order)" in line for line in lines)
    assert orders(result)
    assert result.calls <= 260
