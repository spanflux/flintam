"""A goal is about the records there are. One that is deleted on the way is gone, and a new one that
gets its number is another record."""

from flint.adapters.memory import MemoryAdapter
from flint.records.goal import Beliefs, believes, parse_goal, think
from flint.records.lang import format_world, parse

from test_goal_doing import call, go, names, remember  # noqa: F401 (a fixture)

# a new order is paid already, and this app gives it the number of the one that was dropped
ORDERS = parse("""
world orders
record user
  role {boss}
record order
  paid bool
  sent bool
call make() as user u
  else -> 201, new order(paid=true, sent=false)
call drop(order o) as user u
  else -> 204, delete o
call pay(order o) as user u
  case o.sent = false -> 409
  else -> 200, o.paid = true
call send(order o) as user u
  else -> 200, o.sent = true
""")
START = {"user": {1: {"role": "boss"}}, "order": {1: {"paid": False, "sent": False}}}
PAID = parse_goal(["order 1: paid = true"], ORDERS.schema)


def test_a_new_record_with_the_number_of_a_deleted_one_is_another():
    assert names(think(Beliefs(ORDERS, START), PAID).way) == ["send", "pay"]


def test_what_it_did_to_get_a_new_one_is_no_way_either(remember):
    memory = remember(MemoryAdapter(ORDERS, START), [[call("drop", o=1), call("make")], [call("pay", o=1)],
                                                    [call("send", o=1), call("pay", o=1)]])
    assert names(think(believes(ORDERS.schema, memory), PAID).way) == ["send", "pay"]


def test_a_try_that_loses_the_record_does_not_get_there(remember):
    # it never paid an order that was sent: that is what it has to find out
    memory = remember(MemoryAdapter(ORDERS, START), [[call("drop", o=1)], [call("make")], [call("send", o=1)], [call("pay", o=1)]])
    app = MemoryAdapter(ORDERS, START)
    p = go(app, memory, "order 1: paid = true")
    assert (p.answer, names(p.way)) == ("done", ["send", "pay"])
    assert app.state["order"] == {1: {"paid": True, "sent": True}}


DESK = parse("""
world desk
record user
  role {member}
record project
  status {active, archived}
record task
  open bool
  project -> project
call delete(project p) as user u
  else -> 204, delete p
call archive(project p) as user u
  else -> 200, p.status = archived
call add() as user u
  else -> 201, new project(status=archived)
call unlink(task t) as user u
  else -> 200, t.project = none
call unlock(task t) as user u
  else -> 200, t.open = true
call move(task t, project p) as user u
  case t.open = false -> 409
  else -> 200, t.project = p
""")
WORK = {"user": {1: {"role": "member"}}, "project": {1: {"status": "active"}},
        "task": {1: {"open": True, "project": 1}, 2: {"open": False, "project": 9}, 3: {"open": True, "project": None}}}


def way(text, start=WORK):
    return names(think(Beliefs(DESK, start), parse_goal([text], DESK.schema)).way)


def test_nothing_is_true_of_a_record_that_a_condition_leads_to_and_that_isnt_there():
    for text in ("task 2: project.status != active", "task 3: project.status != active", "task 3: project.status is none"):
        assert not parse_goal([text], DESK.schema).holds(WORK)
    assert parse_goal(["task 3: project is none"], DESK.schema).holds(WORK)
    # deleting the project, or taking the task out of it, is no way to one that isn't active
    assert way("task 1: project.status != active") == ["archive"]


def test_a_new_record_isnt_the_one_that_a_condition_led_to():
    no_archive = parse(format_world(DESK).replace("p.status = archived", "p.status = active"))
    assert think(Beliefs(no_archive, WORK), parse_goal(["task 1: project.status = archived"], DESK.schema)).way == (
        call("add"), call("move", t=1, p=2))


def test_a_link_that_led_nowhere_from_the_start_can_be_mended():
    done = {**WORK, "project": {1: {"status": "archived"}}}
    assert way("task 2: project.status = archived", done) == ["unlock", "move"]
