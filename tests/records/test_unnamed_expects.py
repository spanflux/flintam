"""Expects about records no call names, as a real shop has them: the shelf the
stock lies on is neither an argument nor linked to an order."""

from flint.adapters.memory import MemoryAdapter
from flint.records.lang import parse
from flint.records.mind import _Mind, learn
from flint.records.schema import Call

SHOP = parse("""world shop

record user
  role {boss}
record order
  status {draft, placed, shipped}
  units int
record shelf
  held int
  held_right bool

call place(order o) as user u
  case o.status = draft -> 200, o.status = placed
  else -> 422

call ship(order o) as user u
  case o.status = placed -> 200, o.status = shipped
  else -> 422

call resize(order o, int units) as user u
  case units >= 1 -> 200, o.units = units
  else -> 422

expect shelf.held_right = true
""")
START = {"user": {1: {"role": "boss"}},
         "order": {1: {"status": "draft", "units": 1}, 2: {"status": "placed", "units": 1}},
         "shelf": {1: {"held": 1, "held_right": True}}}


class Shop(MemoryAdapter):
    """The shop, holding units on the shelf for placed orders. The bug: an
    order that was shipped holds them again when its size changes."""

    bug = True

    def call(self, c):
        out = super().call(c)
        if out.code == 200:
            o = self.state["order"][dict(c.args)["o"]]
            shelf = next(iter(self.state["shelf"].values()))
            shelf["held"] = sum(x["units"] for x in self.state["order"].values() if x["status"] == "placed")
            if self.bug and c.name == "resize" and o["status"] == "shipped":
                shelf["held"] += o["units"]
                shelf["held_right"] = False
        return out


class Fine(Shop):
    bug = False


def run(adapter=Shop, start=START, calls=600, **kw):
    return learn(adapter(SHOP, start), SHOP.schema, SHOP.expects, max_calls=calls, **kw)


def broken(r):
    return [s for s in r.surprises if s.kind == "broken"]


def test_an_expect_about_a_record_no_call_names_is_found_broken():
    for seed in range(5):
        r = run(seed=seed)
        assert [s.call for s in broken(r)] == ["resize"], seed
        assert not r.unchecked
        t = next(t for t in r.tries if t.n == broken(r)[0].try_n)
        assert [c.name for c in t.calls][-2:] == ["ship", "resize"]


def test_the_same_shop_without_the_bug_breaks_nothing():
    for seed in range(5):
        r = run(Fine, seed=seed)
        assert not broken(r) and not r.unchecked


def test_a_break_seen_while_learning_is_made_again_and_reported():
    m = _Mind(Shop(SHOP, START), SHOP.schema, SHOP.expects, 0, 500, lambda s: None, None, None, None)
    m.read_start()
    steps = [Call("resize", (("o", 1), ("units", 2)), 1), Call("ship", (("o", 2),), 1),
             Call("resize", (("o", 2), ("units", 3)), 1), Call("place", (("o", 1),), 1)]
    m.run_try(steps, whole=True)
    m.hindsight()
    assert not m.found  # nothing is reported while learning
    m._break_again()
    assert [(s.kind, s.call) for s in m.found] == [("broken", "resize")]
    assert m.tries[-1].calls == steps[:3]


def test_an_expect_that_was_never_looked_at_is_said_to_be_unchecked():
    # too many records to read around a call
    many = {**START, "shelf": {n: {"held": 1, "held_right": True} for n in range(1, 41)}}
    r = run(Fine, many)
    assert not broken(r)
    assert r.unchecked == SHOP.expects


def test_expects_are_not_called_unchecked_when_none_were_to_be_searched_for():
    first = run(Fine)
    again = learn(Fine(SHOP, START), SHOP.schema, SHOP.expects, max_calls=300,
                  only=frozenset({"ship"}), keep=first.world)
    assert not again.unchecked


def test_the_rules_file_and_the_screen_name_what_was_not_checked(tmp_path):
    from flint.tool.rulesfile import read_rules, unchecked_line, write_rules
    many = {**START, "shelf": {n: {"held": 1, "held_right": True} for n in range(1, 41)}}
    r = run(Fine, many, calls=200)
    line = unchecked_line(r.unchecked[0])
    assert line == "expect shelf.held_right = true: no shelf record was read after a call"
    path = tmp_path / "behaviour.flint"
    write_rules(r, path, source="shop", seed=0)
    assert f"-- not checked\n--   {line}\n" in path.read_text()
    assert read_rules(path).calls == r.world.calls


def test_the_sample_services_have_nothing_unlinked():
    """So reading such records takes nothing from their runs."""
    from pathlib import Path

    files = [*Path("src/flint/bench/services").rglob("true.flint")]
    assert len(files) == 3
    for file in files:
        w = parse(file.read_text())
        m = _Mind(MemoryAdapter(w, {}), w.schema, w.expects, 0, 10, lambda s: None, None, None, None)
        assert w.expects and m.unlinked == (), file
