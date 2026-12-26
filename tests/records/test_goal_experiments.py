"""When it knows no way to a goal, it tries what it never tried before, and thinks again."""

import pytest

from flint.adapters.base import Outcome
from flint.adapters.memory import MemoryAdapter
from flint.records import goal
from flint.records.engine import step
from flint.records.goal import believes, parse_goal, parse_records, think
from flint.records.lang import parse
from flint.records.memory import read_memory, transitions
from flint.tool.rulesfile import write_evidence

from test_goal_doing import SHOP, START, Counting, call, go, names, remember  # noqa: F401 (a fixture)

# it paid and shipped an order once, and never tried to refund one after that
YOUNG = [[call("pay", o=1), call("ship", 2, o=1)], [call("refund", o=1)], [call("refund", o=2)], [call("pay", o=2)],
         [call("ship", 1, o=1)], [call("ship", 2, o=1)], [call("unwrap", o=1)], [call("unwrap", o=2)]]


def experiments(p, memory):
    """The calls of each experiment it made."""
    return [names(t.calls) for t in p.result.tries[len(memory.episodes):]][:p.experiments]


def test_when_it_knows_no_way_it_tries_what_it_never_tried(remember):
    memory = remember(MemoryAdapter(SHOP, START), YOUNG)
    goal = parse_goal(["order 1: status = refunded"], SHOP.schema)
    assert think(believes(SHOP.schema, memory), goal).answer == "none"
    app = MemoryAdapter(SHOP, START)
    p = go(app, memory, "order 1: status = refunded")
    assert (p.answer, names(p.way)) == ("done", ["pay", "ship", "refund"])
    assert app.state["order"][1]["status"] == "refunded"
    assert "refund" in p.learned


class Numbering(Counting):
    """A pinned note leaves a number on the board that no rule can explain."""

    def call(self, c):
        out = super().call(c)
        if c.name == "pin" and out.code == 200:
            self.state = {**self.state, "board": {1: {"full": True, "mark": 71}}}
        return out


BOARD = parse("""
world board
record user
  role {member}
record board
  full bool
  mark int
record note
  open bool
call write() as user u
  else -> 201, new note(open=true)
call pin(note n, board b) as user u
  case n.open = true -> 200, n.open = false, b.full = true
  else -> 409
""")
WALL = {"user": {1: {"role": "member"}}, "board": {1: {"full": False, "mark": 0}}, "note": {3: {"open": False}}}


def test_an_experiment_that_gets_there_is_the_way_even_when_nothing_explains_it(remember):
    memory = remember(Numbering(BOARD, WALL), [[call("write")], [call("pin", n=3, b=1)]])
    app = Numbering(BOARD, WALL)
    p = go(app, memory, "board 1: mark = 71")
    assert (p.answer, names(p.way), p.tries) == ("done", ["write", "pin"], p.experiments + 1)
    assert app.state["board"][1]["mark"] == 71


class Marking(MemoryAdapter):
    """Opening a sheet leaves a number on it, and on the first one another than on the rest."""

    def call(self, c):
        out = super().call(c)
        if c.name == "open" and out.code == 200:
            sheet = dict(c.args)["s"]
            self.state["sheet"][sheet]["mark"] = 71 if sheet == 1 else 72
        return out


SHEET = parse("""
world sheets
record user
  role {member}
record sheet
  open bool
  mark int
  signed bool
call open(sheet s) as user u
  else -> 200, s.open = true
call sign(sheet s) as user u
  case s.open = true -> 200, s.signed = true
  else -> 409
""")
CLOSED = {"user": {1: {"role": "member"}}, "sheet": {n: {"open": False, "mark": 0, "signed": False} for n in (1, 2, 3)}}


def test_it_experiments_beyond_a_step_that_only_its_memory_explains(remember):
    memory = remember(Marking(SHEET, CLOSED), [[call("open", s=n)] for n in (1, 2, 3)] + [[call("sign", s=1)]])
    assert step(believes(SHEET.schema, memory).world, CLOSED, call("open", s=1))[1]["sheet"][1]["mark"] != 71
    p = go(Marking(SHEET, CLOSED), memory, "sheet 1: signed = true")
    assert (p.answer, names(p.way), p.experiments) == ("done", ["open", "sign"], 1)


def test_without_experiments_it_only_goes_by_what_it_knows(remember):
    memory, told = remember(MemoryAdapter(SHOP, START), YOUNG), []
    p = go(MemoryAdapter(SHOP, START), memory, "order 1: status = refunded", experiments=0,
           tell=lambda kind, what: told.append(kind))
    assert (p.answer, p.tries, p.experiments, p.untried, told) == ("none", 0, 0, 0, ["start", "thoughts", "over"])


DOOR = parse("""
world doors
record user
  role {member}
record door
  locked bool
  open bool
  lit bool
call unlock(door d) as user u
  case d.lit = false -> 409
  else -> 200, d.locked = false
call enter(door d) as user u
  case d.locked = true -> 409
  else -> 200, d.open = true
call light(door d) as user u
  else -> 200, d.lit = true
""")
DARK = {"user": {1: {"role": "member"}}, "door": {1: {"locked": True, "open": False, "lit": False},
                                                 2: {"locked": True, "open": False, "lit": False}}}


def test_what_one_experiment_opens_the_next_one_uses(remember):
    memory = remember(MemoryAdapter(DOOR, DARK), [[call("unlock", d=1)], [call("enter", d=1)], [call("light", d=1)]])
    p = go(MemoryAdapter(DOOR, DARK), memory, "door 1: open = true")
    assert (p.answer, names(p.way)) == ("done", ["light", "unlock", "enter"])
    assert set(p.learned) == {"unlock", "enter"}


def test_it_says_how_many_things_it_could_still_try(remember, tmp_path):
    memory = remember(MemoryAdapter(DOOR, DARK), [[call("unlock", d=1)], [call("enter", d=1)], [call("light", d=1)]])
    told = []

    def tell(kind, what):
        told.append((kind, len(what)) if kind == "untried" else kind)
    p = go(MemoryAdapter(DOOR, DARK), memory, "door 1: open = true", experiments=1, tell=tell)
    # the last thing it tried was new to it, so there is more to try now, but not this time
    assert (p.answer, p.experiments) == ("none", 1)
    assert told == ["start", "thoughts", ("untried", told[2][1]), "experiment", "thoughts", "over"]
    write_evidence(p.result, tmp_path / "now.jsonl", DOOR.schema)
    told.clear()
    go(MemoryAdapter(DOOR, DARK), read_memory(tmp_path / "now.jsonl"), "door 1: open = true", tell=tell)
    assert ("untried", p.untried) == told[2]


def test_it_stops_when_there_is_nothing_new_to_try(remember):
    memory = remember(MemoryAdapter(DOOR, DARK), [[call("unlock", d=1)], [call("enter", d=1)], [call("light", d=1)]])
    p = go(MemoryAdapter(DOOR, DARK), memory, "door 1: open = true", steps=2)
    # with two steps it can unlock the door, and never enter it
    assert (p.answer, p.thoughts.steps) == ("none", 2)
    assert sorted(experiments(p, memory)) == [["light", "enter"], ["light", "light"], ["light", "unlock"]]


TICKETS = parse("""
world tickets
record user
  role {member}
record seat
  taken bool
record hold
  seat -> seat
  state {new, placed}
call ask(seat s) as user u
  else -> 201, new hold(seat=s, state=new)
call place(hold h) as user u
  case h.state = new -> 200, h.state = placed, h.seat.taken = true
  else -> 409
""")
HALL = {"user": {1: {"role": "member"}}, "seat": {1: {"taken": True}, 2: {"taken": False}},
        "hold": {1: {"seat": 1, "state": "placed"}}}


def test_it_tries_calls_on_a_record_that_points_at_the_goals_own(remember):
    memory = remember(MemoryAdapter(TICKETS, HALL), [[call("ask", s=1)], [call("place", h=1)]])
    p = go(MemoryAdapter(TICKETS, HALL), memory, "seat 2: taken = true")
    assert (p.answer, names(p.way)) == ("done", ["ask", "place"])


QUEUE = parse("""
world queue
record user
  role {member}
record seat
  taken bool
record hold
  seat -> seat
  owner -> user
  state {waiting, placed, left}
call leave(hold h) as user u
  case h.state = placed -> 200, h.state = left, h.seat.taken = false
  else -> 409
call claim(hold h) as user u
  case h.owner != u -> 403
  case h.state = waiting and h.seat.taken = false -> 200, h.state = placed, h.seat.taken = true
  else -> 409
""")
FULL_UP = {"user": {1: {"role": "member"}, 2: {"role": "member"}}, "seat": {1: {"taken": True}},
           "hold": {1: {"seat": 1, "owner": 1, "state": "placed"}, 2: {"seat": 1, "owner": 2, "state": "waiting"}}}
QUEUED = [[call("claim", 1, h=2)], [call("claim", 2, h=2)], [call("leave", h=1)]]


def test_an_experiment_that_gets_there_teaches_it_the_way(remember, tmp_path):
    memory = remember(MemoryAdapter(QUEUE, FULL_UP), QUEUED)
    p = go(MemoryAdapter(QUEUE, FULL_UP), memory, "hold 2: state = placed")
    assert (p.answer, names(p.way)) == ("done", ["leave", "claim"])
    # was it leaving or claiming that changed hold 2? it finds out before it goes on
    free = {**FULL_UP, "seat": {1: {"taken": False}}}
    assert step(p.result.world, free, call("claim", 2, h=2))[1]["hold"][2]["state"] == "placed"
    write_evidence(p.result, tmp_path / "now.jsonl", QUEUE.schema)
    again = go(MemoryAdapter(QUEUE, FULL_UP), read_memory(tmp_path / "now.jsonl"), "hold 2: state = placed")
    assert (again.answer, again.tries, again.experiments) == ("done", 1, 0)


def test_what_got_there_it_does_again_and_not_another_way_as_long(remember):
    memory = remember(MemoryAdapter(QUEUE, FULL_UP), QUEUED)
    p = go(MemoryAdapter(QUEUE, FULL_UP), memory, "hold 2: state = placed")
    assert ([c.caller for c in p.way], p.tries, p.thoughts.known) == ([1, 2], p.experiments + 1, True)
    # by what it knows, user 1 could have claimed that hold too
    free = {**FULL_UP, "seat": {1: {"taken": False}}}
    assert step(p.result.world, free, call("claim", 1, h=2))[0].code == 200


def test_what_got_there_it_does_even_after_all_its_tries(remember, monkeypatch):
    monkeypatch.setattr(goal, "TRIES", 0)
    memory = remember(MemoryAdapter(QUEUE, FULL_UP), QUEUED)
    assert go(MemoryAdapter(QUEUE, FULL_UP), memory, "hold 2: state = placed").answer == "done"


LAMP = parse("""
world lamp
record user
  role {member}
record door
  lit bool
  broken bool
  open bool
call light(door d) as user u
  else -> 200, d.lit = true
call push(door d) as user u
  case d.open = true -> 409
  case d.broken = true -> 409
  else -> 200, d.open = true
""")
DIM = {"user": {1: {"role": "member"}}, "door": {
    1: {"lit": False, "broken": False, "open": False}, 2: {"lit": False, "broken": False, "open": True},
    3: {"lit": False, "broken": True, "open": False}}}


def test_a_short_way_comes_before_a_longer_one_that_shows_something_new(remember):
    memory = remember(MemoryAdapter(LAMP, DIM), [[call("push", d=2)], [call("push", d=3)], [call("light", d=1)]])
    p = go(MemoryAdapter(LAMP, DIM), memory, "door 1: open = true")
    # it never pushed a door with the light on, but there is no need for that
    assert (p.answer, names(p.way), p.experiments) == ("done", ["push"], 1)


class Once(MemoryAdapter):
    """A door that opens a single time: starting over doesn't bring that back."""

    opened = False

    def call(self, c):
        if c == call("push", d=1) and self.opened:
            return Outcome(409)
        self.opened |= c == call("push", d=1)
        return super().call(c)


def test_what_got_there_once_and_then_not_again_is_given_up(remember):
    memory = remember(MemoryAdapter(LAMP, DIM), [[call("push", d=2)], [call("push", d=3)], [call("light", d=1)]])
    p = go(Once(LAMP, DIM), memory, "door 1: open = true")
    made = [tuple(t.calls) for t in p.result.tries[len(memory.episodes):]]
    assert made[:2] == [(call("push", d=1),)] * 2  # it got there, and then didn't
    assert p.answer != "done" and len(set(made)) == len(made) - 1


class Voiding(MemoryAdapter):
    """Cancelling an order voids its payments too."""

    def call(self, c):
        out = super().call(c)
        if c.name == "cancel" and out.code == 200:
            self.state = {**self.state, "payment": {
                rid: {**rec, "status": "void"} if rec["order"] == dict(c.args)["o"] else rec
                for rid, rec in self.state["payment"].items()}}
        return out


BILLS = parse("""
world bills
record user
  role {member}
record order
  status {paid, canceled}
record payment
  order -> order
  status {completed, void}
call cancel(order o) as user u
  case o.status = paid -> 200, o.status = canceled
  else -> 409
""")
BILLED = {"user": {1: {"role": "member"}}, "order": {1: {"status": "paid"}, 2: {"status": "canceled"}},
          "payment": {1: {"order": 1, "status": "completed"}, 2: {"order": 2, "status": "void"}}}


def test_it_tries_calls_on_the_record_that_the_goals_own_points_at(remember):
    memory = remember(Voiding(BILLS, BILLED), [[call("cancel", o=2)]])
    p = go(Voiding(BILLS, BILLED), memory, "payment 1: status = void")
    assert (p.answer, names(p.way), p.experiments) == ("done", ["cancel"], 1)


def again(p, app, tmp_path, *texts, **kw):
    """The same or another goal, with what it remembers after `p`."""
    write_evidence(p.result, tmp_path / "now.jsonl", app.schema)
    return go(app, read_memory(tmp_path / "now.jsonl"), *texts, **kw)


def test_a_record_it_doesnt_name_that_stays_as_it_was_shows_a_change(remember, tmp_path):
    memory = remember(Voiding(BILLS, BILLED), [[call("cancel", o=2)]])
    p = go(Voiding(BILLS, BILLED), memory, "payment 1: status = void")
    p = again(p, MemoryAdapter(BILLS, BILLED), tmp_path, "payment 1: status = void")  # it voids nothing any more
    assert (p.answer, p.changed) == ("none", ("cancel",))


def test_what_a_call_did_to_the_goals_record_without_naming_it_is_remembered(remember, tmp_path):
    memory = remember(Voiding(BILLS, BILLED), [[call("cancel", o=2)]])
    p = go(Voiding(BILLS, BILLED), memory, "payment 1: status = void")
    p = again(p, Voiding(BILLS, BILLED), tmp_path, "payment 1: status = void")
    assert (p.answer, names(p.way), p.thoughts.known) == ("done", ["cancel"], True)
    assert (p.tries, p.experiments) == (1, 0)


class Wearing(MemoryAdapter):
    """Lighting the lamp wears the door's hinge down, which nothing says."""

    def call(self, c):
        out = super().call(c)
        if c.name == "light" and out.code == 200:
            doors = self.state["door"]
            self.state = {**self.state, "door": {**doors, 1: {**doors[1], "hinge": doors[1]["hinge"] - 1}}}
        return out


HINGES = parse("""
world hinges
record user
  role {member}
record lamp
  lit bool
record door
  lamp -> lamp
  hinge int
  open bool
call light(lamp l) as user u
  else -> 200, l.lit = true
call knock(door d) as user u
  else -> 409
call push(door d) as user u
  case d.hinge > 2 -> 409
  else -> 200, d.open = true
""")
HUNG = {"user": {1: {"role": "member"}}, "lamp": {1: {"lit": False}, 2: {"lit": False}},
        "door": {1: {"lamp": 1, "hinge": 3, "open": False}, 2: {"lamp": 2, "hinge": 2, "open": False}}}


def test_what_a_step_did_to_the_goals_record_opens_new_ways(remember):
    memory = remember(Wearing(HINGES, HUNG), [[call("light", l=1)], [call("knock", d=1)], [call("push", d=1)], [call("push", d=2)]])
    # it knows that it can light the lamp, and never looked at the door when it did
    assert step(believes(HINGES.schema, memory).world, HUNG, call("light", l=1))[1]["door"] == HUNG["door"]
    p = go(Wearing(HINGES, HUNG), memory, "door 1: open = true")
    assert experiments(p, memory) == [["light", "knock"]]
    # knocking did nothing, but on the way there it saw what the light does, and it knows the rest
    assert (p.answer, names(p.way), p.tries) == ("done", ["light", "push"], 2)


def test_an_experiment_ends_where_the_goal_is_reached(remember):
    nagging = parse("""
world nagging
record user
  role {member}
record order
  status {paid, canceled}
record payment
  order -> order
  status {completed, void}
call cancel(order o) as user u
  case o.status = paid -> 200, o.status = canceled
  else -> 409
call nag(order o) as user u
  else -> 409
""")
    memory, told = remember(Voiding(nagging, BILLED), [[call("cancel", o=1)], [call("nag", o=1)]]), []
    p = go(Voiding(nagging, BILLED), memory, "payment 1: status = void",
           tell=lambda kind, what: told.append((names(what[0]), [t.code for t in what[1]], what[2])) if kind == "experiment" else None)
    # it knew that it can cancel the order, and not what that does to the payment
    assert told == [(["cancel", "nag"], [200], True)]
    assert (p.answer, names(p.way), p.tries) == ("done", ["cancel"], 2)


def test_experiments_too_name_only_the_records_they_may(remember):
    memory = remember(Voiding(BILLS, BILLED), [[call("cancel", o=2)]])
    p = go(Voiding(BILLS, BILLED), memory, "payment 1: status = void", only=parse_records("payment 1", BILLS.schema))
    assert (p.answer, p.experiments) == ("none", 0)


SHELF = parse("""
world shelf
record user
  role {member}
record product
  kind {book, ticket}
  stock int
  shown bool
call buy(product p) as user u
  case p.shown = true and p.kind = book -> 200, p.stock -= 1
  else -> 409
call show(product p) as user u
  else -> 200, p.shown = true
""")
FULL = {"user": {1: {"role": "member"}}, "product": {
    1: {"kind": "book", "stock": 2, "shown": True}, 2: {"kind": "ticket", "stock": 1, "shown": True},
    3: {"kind": "book", "stock": 9, "shown": False}}}


def test_it_tries_what_worked_when_things_looked_like_this_though_its_rules_say_no(remember):
    memory = remember(MemoryAdapter(SHELF, FULL), [[call("buy", p=p)] for p in (1, 2, 3)] + [[call("show", p=3)]])
    # two products were refused for two reasons, and it thinks the first could be bought because 2 were left
    shown = {**FULL, "product": {**FULL["product"], 3: {"kind": "book", "stock": 9, "shown": True}}}
    assert step(believes(SHELF.schema, memory).world, shown, call("buy", p=3))[0].code == 409
    p = go(MemoryAdapter(SHELF, FULL), memory, "product 3: stock < 9")
    assert (p.answer, names(p.way), p.experiments) == ("done", ["show", "buy"], 1)


KEEP = parse("""
world keep
record user
  role {member}
record order
  status {paid, canceled}
  kept int
call cancel(order o) as user u
  case o.status = paid and o.kept < 10 -> 200, o.status = canceled
  else -> 409
""")
KEPT = {"user": {1: {"role": "member"}}, "order": {1: {"status": "paid", "kept": 5}, 2: {"status": "paid", "kept": 20}}}


def test_a_call_it_can_make_right_away_and_never_made_is_worth_a_try(remember):
    memory = remember(MemoryAdapter(KEEP, KEPT), [[call("cancel", o=2)]])
    # order 1 looks like the one that was refused, but for a number
    p = go(MemoryAdapter(KEEP, KEPT), memory, "order 1: status = canceled")
    assert (p.answer, names(p.way), p.experiments) == ("done", ["cancel"], 1)
    # and it isn't made twice
    p = go(MemoryAdapter(KEEP, KEPT), memory, "order 2: status = canceled")
    assert (p.answer, p.experiments) == ("none", 0)
    more = {**KEPT, "order": {1: {"status": "paid", "kept": 15}, 2: {"status": "paid", "kept": 20}}}
    memory = remember(MemoryAdapter(KEEP, more), [[call("cancel", o=2)]])
    p = go(MemoryAdapter(KEEP, more), memory, "order 1: status = canceled")
    assert (p.answer, p.experiments) == ("none", 1)


NOTES = parse("""
world notes
record user
  role {member}
record board
  full bool
record note
  pins int
call write() as user u
  else -> 201, new note(pins=0)
call pin(note n, board b) as user u
  case n.pins < 5 -> 409
  else -> 200, b.full = true
""")
PINS = {"user": {1: {"role": "member"}}, "board": {1: {"full": False}}, "note": {3: {"pins": 0}}}


def test_after_other_steps_only_what_looks_new_is_worth_a_try(remember):
    memory, told = remember(MemoryAdapter(NOTES, PINS), [[call("write")], [call("pin", n=3, b=1)]]), []
    # a new note looks like the one it couldn't pin
    p = go(MemoryAdapter(NOTES, PINS), memory, "board 1: full = true", tell=lambda kind, what: told.append(kind))
    assert (p.answer, p.experiments, told) == ("none", 0, ["start", "thoughts", "over"])


def test_a_record_that_wasnt_there_says_nothing_about_one_that_is(remember):
    empty = {**PINS, "note": {}}
    memory = remember(MemoryAdapter(NOTES, empty), [[call("write")], [call("pin", n=9, b=1)]])
    assert [t.code for t in transitions(memory) if t.call.name == "pin"] == [404]
    p = go(MemoryAdapter(NOTES, empty), memory, "board 1: full = true")
    assert (p.answer, experiments(p, memory)) == ("none", [["write", "pin"]])


SAFE = parse("""
world safes
record user
  role {member}
record safe
  open bool
call dial(safe s, int n) as user u
  case n = 77 -> 200, s.open = true
  else -> 409
""")
LOCKED = {"user": {1: {"role": "member"}}, "safe": {1: {"open": False}}}


def test_one_number_of_each_sign_is_enough(remember):
    memory = remember(MemoryAdapter(SAFE, LOCKED), [[call("dial", s=1, n=n)] for n in (5, 6, 7, 8)])
    p = go(MemoryAdapter(SAFE, LOCKED), memory, "safe 1: open = true")
    tried = [dict(t.calls[0].args)["n"] for t in p.result.tries[len(memory.episodes):]]
    assert p.answer == "none" and len({(n > 0) - (n < 0) for n in tried}) == len(tried)


GATE = parse("""
world gate
record user
  role {member, admin}
record door
  locked bool
  lit bool
call light(door d) as user u
  else -> 200, d.lit = true
call unlock(door d) as user u
  case u.role = member -> 403
  case d.lit = false -> 409
  else -> 200, d.locked = false
""")
SHUT = {"user": {1: {"role": "member"}, 2: {"role": "member"}, 3: {"role": "admin"}},
        "door": {1: {"locked": True, "lit": False}}}


def test_callers_like_those_always_turned_away_come_last(remember):
    memory = remember(MemoryAdapter(GATE, SHUT), [[call("unlock", 1, d=1)], [call("unlock", 3, d=1)], [call("light", d=1)]])
    p = go(MemoryAdapter(GATE, SHUT), memory, "door 1: locked = false")
    assert (p.answer, p.experiments, [c.caller for c in p.way][-1]) == ("done", 1, 3)


HOUSE = parse("""
world house
record user
  role {member}
record house
  sold bool
  lit bool
record room
  house -> house
  clean bool
call light(house h) as user u
  else -> 200, h.lit = true
call knock(house h) as user u
  case h.lit = true -> 423
  else -> 409
call ring(house h) as user u
  case h.sold = true -> 200, h.lit = true
  else -> 409
call sweep(room r) as user u
  else -> 409
""")
STREET = {"user": {1: {"role": "member"}}, "house": {1: {"sold": False, "lit": False}, 2: {"sold": True, "lit": False}},
          "room": {1: {"house": 1, "clean": False}}}
STROLL = [[call("light", h=1)], [call("knock", h=1)], [call("ring", h=1)], [call("ring", h=2)], [call("sweep", r=1)]]


def test_a_call_that_does_something_else_waits_and_then_the_nearest_come_first(remember):
    memory = remember(MemoryAdapter(HOUSE, STREET), STROLL)
    p = go(MemoryAdapter(HOUSE, STREET), memory, "house 1: sold = true")
    assert p.answer == "none"
    made = [x[-1] for x in experiments(p, memory)]
    # nobody knows what knocking and sweeping can do, and the room is only in the house; ringing did
    # something next door, and it sold nothing
    assert made.index("knock") < made.index("sweep") < made.index("ring")


def test_a_call_that_did_something_to_what_the_goal_is_about_doesnt_wait(remember):
    memory = remember(MemoryAdapter(HOUSE, STREET), STROLL)
    p = go(MemoryAdapter(HOUSE, STREET), memory, "house 1: lit = true and sold = true")
    made = [x[-1] for x in experiments(p, memory)]
    assert made.index("ring") < made.index("sweep")


KIOSK = """
world kiosk
record user
  role {member}
record stand
  left int
  sold bool
call buy(stand s, {red, blue, green} colour, int n) as user u
  else -> 409
"""
FORTY = {"user": {1: {"role": "member"}}, "stand": {1: {"left": 40, "sold": False}}}


@pytest.mark.parametrize("blue", ["", "  case colour = blue -> 200, s.left += 1\n"])  # and when one is a surprise
def test_new_looks_and_new_numbers_take_turns(remember, blue):
    kiosk = parse(KIOSK.replace("  else -> 409", blue + "  else -> 409"))
    memory = remember(MemoryAdapter(kiosk, FORTY), [[call("buy", s=1, colour="red", n=1)]])
    p = go(MemoryAdapter(kiosk, FORTY), memory, "stand 1: sold = true", experiments=4)
    made = [dict(t.calls[0].args) for t in p.result.tries[len(memory.episodes):]]
    # it never saw somebody buy none, or another colour; and never all there are, or one more
    assert [(x["colour"], x["n"]) for x in made] == [("red", 0), ("red", 40), ("blue", 1), ("red", 41)]


WALLS = parse("""
world walls
record user
  role {member}
record wall
  coats int
call paint(wall w, {red, blue, green} colour, {thin, thick} coat) as user u
  else -> 409
call wash(wall w, {soap, water} by) as user u
  else -> 409
""")
BARE = {"user": {1: {"role": "member"}}, "wall": {1: {"coats": 0}}}


def test_the_calls_take_turns(remember):
    memory = remember(MemoryAdapter(WALLS, BARE), [[call("paint", w=1, colour="red", coat="thin")], [call("wash", w=1, by="soap")]])
    p = go(MemoryAdapter(WALLS, BARE), memory, "wall 1: coats > 0")
    # five other ways to paint it don't keep it from washing it the other way
    assert [name for name, in experiments(p, memory)] == ["paint", "wash", "paint", "paint", "paint", "paint"]


def test_another_refusal_is_nothing_to_think_about(remember):
    memory = remember(MemoryAdapter(HOUSE, STREET), STROLL)
    thought = []
    p = go(MemoryAdapter(HOUSE, STREET), memory, "house 1: sold = true",
           tell=lambda kind, what: thought.append(what) if kind == "thoughts" else None)
    assert [t.code for t in p.result.transitions if t.call.name == "knock"] == [409, 423]
    assert len(thought) == 1


def test_it_makes_no_more_experiments_than_it_may(remember):
    memory = remember(MemoryAdapter(HOUSE, STREET), STROLL)
    p = go(MemoryAdapter(HOUSE, STREET), memory, "house 1: sold = true", experiments=2)
    assert (p.answer, p.experiments, p.tries) == ("none", 2, 2)


def test_calls_that_run_out_while_it_experiments_leave_it_unsure(remember):
    memory = remember(MemoryAdapter(DOOR, DARK), [[call("unlock", d=1)], [call("enter", d=1)], [call("light", d=1)]])
    enough = go(MemoryAdapter(DOOR, DARK), memory, "door 1: open = true").result.calls
    p = go(MemoryAdapter(DOOR, DARK), memory, "door 1: open = true", max_calls=enough - 1)
    assert (p.answer, p.why) == ("unsure", f"its {enough - 1} calls were used up")


def test_it_looks_for_things_to_try_only_so_far(remember, monkeypatch):
    b = believes(SHOP.schema, remember(MemoryAdapter(SHOP, START), YOUNG))
    g = parse_goal(["order 1: status = refunded"], SHOP.schema)

    def untried():
        looked_from = []
        assert think(b, g, looked_from=looked_from).answer == "none"
        return [way for way, _ in looked_from], len(goal.Untried(b, g, looked_from))
    ways, things = untried()
    assert len(ways) > 1 and things > 1
    monkeypatch.setattr(goal, "LOOKED_FROM", 1)
    assert untried()[0] == [()]  # only from the start
    monkeypatch.setattr(goal, "LOOKS", 0)
    assert untried()[1] == 0


OFFICE = parse("""
world office
record user
  role {member, boss}
record ticket
  open bool
call close(ticket t) as user u
  else -> 200, t.open = false
call note(ticket t, int n) as user u
  else -> 409
""")
OFFICE_HOURS = {"user": {1: {"role": "member"}, 2: {"role": "member"}, 3: {"role": "member"}},
           "ticket": {5: {"open": True}, 6: {"open": True}}}


class Owned(MemoryAdapter):
    """Only its owner can close a ticket, and nothing in the records says who that is."""

    owner = {5: 3, 6: 1}

    def call(self, c):
        return Outcome(403) if c.name == "close" and c.caller != self.owner[dict(c.args)["t"]] else super().call(c)


def test_when_one_person_is_refused_another_is_worth_a_try(remember):
    memory, told = remember(Owned(OFFICE, OFFICE_HOURS), [[call("close", 1, t=6)]]), []
    p = go(Owned(OFFICE, OFFICE_HOURS), memory, "ticket 5: open = false",
           tell=lambda kind, what: told.append((kind, what[0][-1].name, what[0][-1].caller)) if kind in ("try", "experiment") else None)
    # its rules say that anybody can close a ticket, so it lets the first one do it
    assert told[0] == ("try", "close", 1)
    assert [x for x in told if x[1] == "close"][1:] == [("experiment", "close", 2), ("experiment", "close", 3), ("try", "close", 3)]
    assert (p.answer, p.way) == ("done", (call("close", 3, t=5),))


STORE = parse("""
world store
record user
  role {member}
record product
  stock int
call adjust(product p, int by) as user u
  else -> 200, p.stock += by
call restock(product p, int n) as user u
  case n < 1 -> 409
  else -> 200, p.stock += n
""")
FIFTY = {"user": {1: {"role": "member"}}, "product": {1: {"stock": 50}}}


class Positive(MemoryAdapter):
    """No number below zero, please."""

    def call(self, c):
        return Outcome(422) if any(v < 0 for _, v in c.args) else super().call(c)


def test_a_number_below_zero_where_it_never_saw_one_is_something_to_try(remember):
    memory = remember(MemoryAdapter(STORE, FIFTY), [[call("adjust", p=1, by=n)] for n in (0, 1, 2)] + [[call("restock", p=1, n=n)] for n in (0, 1, 2)])
    text = "product 1: stock = 40"
    assert think(believes(STORE.schema, memory), parse_goal([text], STORE.schema)).answer == "none"
    p = go(MemoryAdapter(STORE, FIFTY), memory, text)
    assert (p.answer, p.way, p.experiments, p.tries) == ("done", (call("adjust", p=1, by=-10),), 1, 2)


def test_a_number_below_zero_that_is_refused_is_tried_once(remember):
    memory = remember(Positive(STORE, FIFTY), [[call("adjust", p=1, by=n)] for n in (0, 1, 2)] + [[call("restock", p=1, n=n)] for n in (0, 1, 2)])
    p = go(Positive(STORE, FIFTY), memory, "product 1: stock = 40")
    below = [t.calls[0] for t in p.result.tries[len(memory.episodes):] if any(v < 0 for _, v in t.calls[0].args)]
    assert (p.answer, below[0]) == ("none", call("adjust", p=1, by=-10))
    assert len([c for c in below if c.name == "adjust"]) == 1


POST = parse("""
world post
record user
  role {member}
record customer
  status {new, approved}
record order
  customer -> customer
  status {open, shipped}
record message
  order -> order
call remind(order o) as user u
  else -> 200
call ship(order o) as user u
  case o.status = open and o.customer.status = approved -> 200, o.status = shipped
  else -> 409
call approve(customer c) as user u
  case c.status = new -> 200, c.status = approved
  else -> 409
""")
MAIL = {"user": {1: {"role": "member"}}, "customer": {1: {"status": "new"}, 2: {"status": "approved"}},
        "order": {1: {"customer": 1, "status": "open"}, 2: {"customer": 2, "status": "shipped"}, 3: {"customer": 2, "status": "open"}},
        "message": {1: {"order": 2}}}


class Writing(MemoryAdapter):
    """Reminding somebody writes a message, and the answer doesn't say so."""

    def call(self, c):
        if c.name == "remind":
            self.state["message"] = {**self.state["message"], max(self.state["message"]) + 1: {"order": dict(c.args)["o"]}}
        return super().call(c)


class Closed(Writing):
    """And it ships nothing."""

    def call(self, c):
        return Outcome(409) if c.name == "ship" else super().call(c)


def test_each_thing_is_tried_once(remember):
    memory = remember(Writing(POST, MAIL), [[call("remind", o=2)], [call("ship", o=2)], [call("approve", c=2)]], look=1)
    p = go(Writing(POST, MAIL), memory, "order 1: status = shipped")
    assert (p.answer, names(p.way)) == ("done", ["approve", "ship"])
    p = go(Closed(POST, MAIL), memory, "order 1: status = shipped")
    # what a reminder writes is something new to it each time
    assert p.answer == "none" and experiments(p, memory).count(["remind"]) == 1


JOTTER = parse("""
world jotter
record user
  role {member}
record order
  status {unpaid, paid}
  note int
call jot(order o, int n) as user u
  else -> 200, o.note = n
call pay(order o) as user u
  case o.status = unpaid -> 200, o.status = paid
  else -> 409
""")
JOTTED = {"user": {1: {"role": "member"}}, "order": {1: {"status": "unpaid", "note": 9}, 2: {"status": "paid", "note": 9}}}


class OneAtATime(MemoryAdapter):
    """Paying one order quietly makes the other unpaid again."""

    def call(self, c):
        out = super().call(c)
        if c.name == "pay" and out.code == 200:
            other = 3 - dict(c.args)["o"]
            self.state["order"] = {**self.state["order"], other: {**self.state["order"][other], "status": "unpaid"}}
        return out


def test_after_six_tries_it_isnt_sure_also_when_it_knew_no_way_at_first(remember):
    memory = remember(OneAtATime(JOTTER, JOTTED), [[call("jot", o=1, n=2)], [call("jot", o=2, n=7)], [call("pay", o=2)]])
    p = go(OneAtATime(JOTTER, JOTTED), memory, "order 1: status = paid", "order 2: status = paid")
    assert p.experiments and p.tries - p.experiments == goal.TRIES
    assert (p.answer, p.why) == ("unsure", "6 tries didn't get there")


HATCH = parse("""
world hatch
record user
  role {member}
record door
  open bool
call push(door d, int n) as user u
  case d.open = true -> 409
  else -> 200, d.open = true
""")
ONE_CLOSED = {"user": {1: {"role": "member"}}, "door": {1: {"open": False}, 2: {"open": True}}}


class Jammed(MemoryAdapter):
    """It opens a single time, and after that however you push it never again."""

    opened = False

    def call(self, c):
        if self.opened:
            return Outcome(409)
        self.opened = dict(c.args)["d"] == 1
        return super().call(c)


def test_a_try_after_an_experiment_counts_too(remember, monkeypatch):
    memory = remember(MemoryAdapter(HATCH, ONE_CLOSED), [[call("push", d=2, n=n)] for n in (0, 1, 2, 3)])
    real, thoughts = goal.think_again, []

    def always_another(*args, **kw):
        thoughts.append(real(*args, **kw))
        return thoughts[0] if len(thoughts) == 1 else goal.Thoughts("way", (call("push", d=1, n=len(thoughts)),))
    monkeypatch.setattr(goal, "think_again", always_another)
    monkeypatch.setattr(goal, "TRIES", 0)
    p = go(Jammed(HATCH, ONE_CLOSED), memory, "door 1: open = true")
    assert (p.answer, p.why) == ("unsure", "0 tries didn't get there")
    assert p.tries - p.experiments == 1  # what got there once, again


CREW = parse("""
world crew
record user
  role {member}
record ticket
  open bool
  late bool
call fire(user p) as user u
  else -> 204, delete p
call mark(ticket t) as user u
  else -> 200, t.late = true
call shut(ticket t) as user u
  else -> 409
""")
ON_DUTY = {"user": {1: {"role": "member"}, 2: {"role": "member"}}, "ticket": {1: {"open": True, "late": False}}}


def test_nobody_who_was_removed_makes_an_experiment(remember):
    memory = remember(MemoryAdapter(CREW, ON_DUTY), [[call("fire", 1, p=2)], [call("fire", 2, p=1)], [call("mark", t=1)],
                                                     [call("shut", t=1)], [call("shut", 2, t=1)]])
    p = go(MemoryAdapter(CREW, ON_DUTY), memory, "ticket 1: open = false")
    assert p.answer == "none" and p.experiments > 0
    assert not [t for t in p.result.transitions if t.code == 401]


LEDGER = parse("""
world ledger
record user
  role {member}
record account
  open bool
record entry
  kind {opening, expense, income}
  account -> account
  late bool
call set_kind(entry e, {opening, expense, income} kind) as user u
  case kind = opening -> 400
  else -> 200, e.kind = kind
call move(entry e, account a) as user u
  case a = e.account -> 400
  else -> 200, e.account = a
call mark(entry e, bool late) as user u
  case late = e.late -> 409
  else -> 200, e.late = late
""")
BOOKED = {"user": {1: {"role": "member"}}, "account": {n: {"open": True} for n in (1, 2, 3, 4)},
          "entry": {1: {"kind": "expense", "account": 1, "late": False}, 2: {"kind": "expense", "account": 2, "late": False}}}


@pytest.mark.parametrize("wish, way", [
    ("kind = income", call("set_kind", e=1, kind="income")), ("account = 4", call("move", e=1, a=4)),
    ("late = true", call("mark", e=1, late=True)), ("kind in {opening, income}", call("set_kind", e=1, kind="income")),
])
def test_the_word_the_goal_names_is_the_first_it_tries(remember, wish, way):
    memory = remember(MemoryAdapter(LEDGER, BOOKED), [[call("set_kind", e=2, kind="opening")], [call("move", e=2, a=2)],
                                                      [call("mark", e=2, late=False)]])
    p = go(MemoryAdapter(LEDGER, BOOKED), memory, f"entry 1: {wish}")
    of_its_kind = [t.calls[-1] for t in p.result.tries[len(memory.episodes):][:p.experiments] if t.calls[-1].name == way.name]
    assert (p.answer, p.way, of_its_kind) == ("done", (way,), [way])
