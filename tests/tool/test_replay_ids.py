"""Which record is which: a try made again meets the records it recorded, also
when their ids are other ones, when no answer names them, and when a list
doesn't show them."""

import copy
import itertools
import random

import pytest

from flint.adapters.base import Unreadable
from flint.records.lang import parse_schema
from flint.records.schema import Outcome
from flint.tool.replay import Replays

from toolworlds import call, made


class Service:
    """A service in memory. A subclass has a method for each of its calls,
    which returns the code, and the created record where there is one."""

    schema_text = ""
    start: dict = {}

    def __init__(self, ids=None):
        self.schema = parse_schema(self.schema_text)
        self.ids = ids  # gives each new record its id; without it 1, 2, 3, starting over at a reset
        self.calls_made = self.resets = 0
        self.reset()

    def reset(self):
        self.rows = copy.deepcopy(self.start)
        self.last = {typ: max(rows, default=0) for typ, rows in self.rows.items()}
        self.resets += 1

    def add(self, typ, **fields):
        self.last[typ] = rid = next(self.ids) if self.ids else self.last[typ] + 1
        self.rows[typ][rid] = fields
        return typ, rid

    def call(self, c):
        self.calls_made += 1
        if any(p.kind == "record" and dict(c.args)[p.name] not in self.rows[p.type]
               for p in self.schema.call(c.name).params):
            return Outcome(404)
        if c.caller not in self.rows["user"]:
            return Outcome(401)
        out = getattr(self, c.name)(c.caller, **dict(c.args))
        return Outcome(out) if isinstance(out, int) else Outcome(out[0], created=out[1])

    def read(self, ref):
        self.calls_made += 1
        rec = self.rows[ref[0]].get(ref[1])
        return None if rec is None else dict(rec)

    def list(self, typ):
        self.calls_made += 1
        return sorted(self.rows[typ])


def changes(service, tries):
    """What differs now: (call, record, field, was, now), or the codes when the answer does."""
    again, out = Replays(service), set()
    for _, steps in again.all(tries):
        for s in steps:
            if s.want.code != s.got.code:
                out.add((s.call.name, s.want.code, s.got.code))
            out |= {(s.call.name, ch.type, ch.field, ch.was, ch.now) for ch in s.records}
    assert again.slow == []
    return out


# ids that start over, go on, come from a clock or count down, and ids drawn at random
def drawn():
    rnd = random.Random(3)
    while True:
        yield rnd.randrange(10**6, 10**9)


IDS = {"again": lambda: None, "later": lambda: itertools.count(5000), "down": lambda: itertools.count(9000, -1),
       "drawn": drawn}
any_ids = pytest.mark.parametrize("ids", IDS)


class Chat(Service):
    """Sending a message to an open conversation also makes the bot's answer,
    and the conversation points to that one. Learning meets only the answer."""

    schema_text = """world chat
record user
  role {customer, staff}
record message
  kind {asked, answered}
record conversation
  status       {open, closed}
  last_message -> message
call send(conversation c) as user u
call close(conversation c) as user u
"""
    start = {"user": {1: {"role": "customer"}, 2: {"role": "staff"}}, "message": {},
             "conversation": {1: {"status": "open", "last_message": None},
                              2: {"status": "closed", "last_message": None}}}
    points_to = "answered"

    def send(self, user, c):
        if self.rows["conversation"][c]["status"] != "open":
            return 409
        made = {kind: self.add("message", kind=kind)[1] for kind in ("asked", "answered")}
        self.rows["conversation"][c]["last_message"] = made[self.points_to]
        return 200

    def close(self, user, c):
        if self.rows["conversation"][c]["status"] != "open":
            return 409
        self.rows["conversation"][c]["status"] = "closed"
        return 200


class ChatPointsToTheQuestion(Chat):
    points_to = "asked"


@pytest.fixture
def chatted(tmp_path):
    send = call("send", c=1)
    tries = made(Chat(), tmp_path, [send], [send, send], [send, call("close", c=1), send])
    met = [rec["kind"] for t in tries for r in t.reads for rec in r.after.get("message", {}).values()]
    assert set(met) == {"answered"}  # the other message is there, and learning never saw it
    return tries


@any_ids
def test_a_new_record_is_met_through_the_field_that_points_to_it(chatted, ids):
    assert changes(Chat(IDS[ids]()), chatted) == set()


@any_ids
def test_a_field_that_points_to_the_other_new_record_is_a_change(chatted, ids):
    assert changes(ChatPointsToTheQuestion(IDS[ids]()), chatted) \
        == {("send", "message", "kind", "answered", "asked")}


class ChatEndsWithTheQuestion(Chat):
    """Greets first, so that the question gets the id the answer had, and
    closing a conversation leaves it at the question."""

    def send(self, user, c):
        self.add("message", kind="asked")
        return super().send(user, c)

    def close(self, user, c):
        self.rows["conversation"][c]["last_message"] -= 1
        return super().close(user, c)


def test_a_field_that_points_to_another_record_with_the_recorded_id_is_a_change(tmp_path):
    tries = made(Chat(), tmp_path, [call("send", c=1), call("close", c=1)])
    assert changes(ChatEndsWithTheQuestion(), tries) == {("close", "conversation", "last_message", 2, "another")}


class Forum(Service):
    """A post makes two notices. They point to the topic, but no answer names
    them and no field points to them."""

    schema_text = """world forum
record user
  role {member, admin}
record topic
  locked bool
record notice
  kind  {mail, badge}
  topic -> topic
call post(topic t) as user u
"""
    start = {"user": {1: {"role": "member"}, 2: {"role": "admin"}}, "topic": {1: {"locked": False}}, "notice": {}}
    kinds = ("mail", "badge")

    def post(self, user, t):
        for kind in self.kinds:
            self.add("notice", kind=kind, topic=t)
        return 200


class ForumWithTwoMails(Forum):
    kinds = ("mail", "mail")


class ForumWithoutBadges(Forum):
    kinds = ("mail",)


@pytest.fixture
def notified(tmp_path):
    post = call("post", t=1)
    tries = made(Forum(), tmp_path, [post], [post], [post, post])
    assert any(len(r.aside.get("notice", {})) == 2 for t in tries for r in t.reads)
    return tries


@any_ids
def test_new_records_nothing_leads_to_are_told_by_what_they_hold(notified, ids):
    assert changes(Forum(IDS[ids]()), notified) == set()


@any_ids
def test_a_change_in_a_new_record_nothing_leads_to_shows(notified, ids):
    assert changes(ForumWithTwoMails(IDS[ids]()), notified) == {("post", "notice", "kind", "badge", "mail")}


@any_ids
def test_a_new_record_that_is_no_longer_made_is_gone(notified, ids):
    """Another record may have its id by now."""
    assert changes(ForumWithoutBadges(IDS[ids]()), notified) == {("post", "notice", None, "there", "gone")}


OLD_BADGE = Forum.start | {"notice": {7: {"kind": "badge", "topic": 1}}}


class ForumWithAnOldBadge(Forum):
    """Another installation: a notice at the start that looks like a new one."""

    start = OLD_BADGE


class ForumWithOnlyAnOldBadge(ForumWithoutBadges):
    start = OLD_BADGE


@any_ids
def test_a_record_that_was_there_at_the_start_is_not_taken_for_one_no_longer_made(tmp_path, ids):
    tries = made(Forum(), tmp_path, [call("post", t=1)])
    assert changes(ForumWithAnOldBadge(IDS[ids]()), tries) == set()
    assert changes(ForumWithOnlyAnOldBadge(IDS[ids]()), tries) == {("post", "notice", None, "there", "gone")}


class ForumWithoutAList(Forum):
    def list(self, typ):
        if typ == "notice" and self.rows["notice"]:
            raise Unreadable("listing notice answered 500", 500)
        return super().list(typ)


@any_ids
def test_a_list_that_can_no_longer_be_read_is_a_change(notified, ids):
    assert changes(ForumWithoutAList(IDS[ids]()), notified) == {("post", "notice", None, "there", "unreadable (500)")}


class Depot(Service):
    """Sending an order prints two labels and packs a box with the first one.
    The answer names neither: the order leads to the box, and the box to its
    label."""

    schema_text = """world depot
record user
  role {seller, buyer}
record box
  open  bool
  label -> label
record label
  kind {express, normal}
record order
  box -> box
call send(order o) as user u
call check(box b) as user u
"""
    start = {"user": {1: {"role": "seller"}, 2: {"role": "buyer"}}, "box": {}, "label": {},
             "order": {1: {"box": None}, 2: {"box": None}}}
    kinds = ("normal", "normal")

    def send(self, user, o):
        if self.rows["order"][o]["box"] is not None:
            return 409
        labels = [self.add("label", kind=kind)[1] for kind in self.kinds]
        self.rows["order"][o]["box"] = self.add("box", open=False, label=labels[0])[1]
        return 200

    def check(self, user, b):
        self.rows["box"][b]["open"] = True
        return 200


class DepotExpress(Depot):
    kinds = ("express", "normal")


@any_ids
def test_records_are_met_through_one_another(tmp_path, ids):
    """The second label looks just like the first."""
    tries = made(Depot(), tmp_path, [call("send", o=1), call("check", b=1)])
    first = tries[0].reads[0]
    assert set(first.after | first.aside) == {"order", "box", "label"}
    assert changes(Depot(IDS[ids]()), tries) == set()
    assert changes(DepotExpress(IDS[ids]()), tries) == {("send", "label", "kind", "normal", "express")}


class Mailing(Service):
    """A post writes two letters that look alike, and a notice with the first
    one. They point to the topic, and nothing leads to the notice."""

    schema_text = """world mailing
record user
  role {member, admin}
record topic
  locked bool
record letter
  sent  bool
  topic -> topic
record notice
  topic  -> topic
  letter -> letter
call post(topic t) as user u
call send(letter l) as user u
"""
    start = {"user": {1: {"role": "member"}, 2: {"role": "admin"}}, "topic": {1: {"locked": False}},
             "letter": {}, "notice": {}}

    def post(self, user, t):
        letters = [self.add("letter", sent=False, topic=t)[1] for _ in range(2)]
        self.add("notice", topic=t, letter=letters[0])
        return 200

    def send(self, user, l):
        self.rows["letter"][l]["sent"] = True
        return 200


@any_ids
def test_records_are_met_through_one_that_was_found(tmp_path, ids):
    tries = made(Mailing(), tmp_path, [call("post", t=1)])
    aside = tries[0].reads[0].aside
    assert len(aside["letter"]) == 2 and len(aside["notice"]) == 1
    assert changes(Mailing(IDS[ids]()), tries) == set()


class MailingCleared(Mailing):
    """Clearing a topic takes its letters and notices away, and their ids are
    given again."""

    schema_text = Mailing.schema_text + """call clear(topic t) as user u
call look(notice n) as user u
"""

    def clear(self, user, t):
        for typ in ("letter", "notice"):
            self.rows[typ], self.last[typ] = {}, 0
        return 200

    def look(self, user, n):
        return 200


class MailingLookSwaps(MailingCleared):
    """Looking at a notice gives it the other letter, which looks just the same."""

    def look(self, user, n):
        self.rows["notice"][n]["letter"] = list(self.rows["letter"])[1]
        return 200


@any_ids
def test_records_made_after_the_first_ones_went_away_are_known_like_those(tmp_path, ids):
    post = call("post", t=1)
    tries = made(MailingCleared(), tmp_path, [post, call("clear", t=1), post, call("look", n=1)])
    assert changes(MailingCleared(IDS[ids]()), tries) == set()
    (name, typ, field, was, _), = changes(MailingLookSwaps(IDS[ids]()), tries)
    assert (name, typ, field, was) == ("look", "notice", "letter", 1)


class Copies(Mailing):
    """The second letter is a copy that can't be sent. Nothing that is read
    tells the two apart."""

    def post(self, user, t):
        self.letters = [self.add("letter", sent=False, topic=t)[1] for _ in range(2)]
        return 200

    def send(self, user, l):
        return super().send(user, l) if l == self.letters[0] else 409


class CopiesAndOneMore(Copies):
    def post(self, user, t):
        super().post(user, t)
        self.add("letter", sent=False, topic=t)
        return 200


@pytest.fixture
def copied(tmp_path):
    tries = made(Copies(), tmp_path, *[[call("post", t=1), call("send", l=l)] for l in (1, 2)])
    assert [t.outcomes[1].code for t in tries] == [200, 409]
    return tries


@pytest.mark.parametrize("ids", ["again", "later"])
def test_records_that_look_alike_are_told_by_the_order_of_their_ids(copied, ids):
    assert changes(Copies(IDS[ids]()), copied) == set()


def test_records_that_look_alike_keep_their_ids_when_there_is_one_more(copied):
    """The one more is not seen: what was not there can't have been read."""
    assert changes(CopiesAndOneMore(), copied) == set()


class Tasks(Service):
    """The list shows open tasks only, as many trackers do. A done one can
    still be read, and opened again."""

    schema_text = """world tasks
record user
  role {member, guest}
record task
  state {open, done}
call create() as user u
call finish(task t) as user u
call reopen(task t) as user u
"""
    start = {"user": {1: {"role": "member"}, 2: {"role": "guest"}}, "task": {1: {"state": "open"}}}
    shown = ("open",)

    def create(self, user):
        return 201, self.add("task", state="open")

    def finish(self, user, t):
        if self.rows["task"][t]["state"] == "done":
            return 409
        self.rows["task"][t]["state"] = "done"
        return 200

    def reopen(self, user, t):
        if self.rows["task"][t]["state"] == "open":
            return 409
        self.rows["task"][t]["state"] = "open"
        return 200

    def list(self, typ):
        return [rid for rid in super().list(typ) if typ != "task" or self.rows[typ][rid]["state"] in self.shown]


class TasksAllShown(Tasks):
    shown = ("open", "done")


@pytest.fixture
def finished(tmp_path):
    create, finish = call("create"), call("finish", t=1)
    tries = made(Tasks(), tmp_path, [finish, create], [create, finish, create], [finish, create, call("reopen", t=1)])
    left_out = [ref for t in tries for r in t.reads for ref in r.touched if ref[1] not in r.after.get(ref[0], {})]
    assert left_out  # taken for gone, because the list doesn't show them
    return tries


@any_ids
def test_a_record_the_list_leaves_out_is_not_there_again(finished, ids):
    assert changes(Tasks(IDS[ids]()), finished) == set()


@any_ids
def test_a_record_the_list_no_longer_leaves_out_is_a_change(finished, ids):
    assert changes(TasksAllShown(IDS[ids]()), finished) == {("create", "task", None, "gone", "there")}


class Deleting(Tasks):
    schema_text = Tasks.schema_text + "call delete(task t) as user u\n"

    def delete(self, user, t):
        del self.rows["task"][t]
        return 200


class Hiding(Deleting):
    """A deleted task only leaves the list. Its id still shows it."""

    def reset(self):
        super().reset()
        self.hidden = set()

    def delete(self, user, t):
        self.hidden.add(t)
        return 200

    def list(self, typ):
        return [rid for rid in super().list(typ) if typ != "task" or rid not in self.hidden]


@any_ids
def test_a_deleted_record_that_can_still_be_read_is_a_change(tmp_path, ids):
    """The call names it, so it was gone by its id too when the try was recorded."""
    tries = made(Deleting(), tmp_path, [call("delete", t=1)], [call("create"), call("delete", t=2), call("create")])
    assert changes(Deleting(IDS[ids]()), tries) == set()
    assert changes(Hiding(IDS[ids]()), tries) == {("delete", "task", None, "gone", "there")}


class Wallets(Service):
    """Topping up makes an entry, and the wallet points to its last one. The
    list of entries has pages, oldest first, and only the first is read."""

    schema_text = """world wallets
record user
  role {customer, staff}
record entry
  kind {old, topup}
record wallet
  frozen     bool
  last_entry -> entry
call topup(wallet w) as user u
call freeze(wallet w) as user u
"""
    start = {"user": {1: {"role": "customer"}, 2: {"role": "staff"}},
             "entry": {1: {"kind": "old"}, 2: {"kind": "old"}},
             "wallet": {1: {"frozen": False, "last_entry": None}, 2: {"frozen": True, "last_entry": 2}}}
    page = 2
    points = True

    def topup(self, user, w):
        if self.rows["wallet"][w]["frozen"]:
            return 409
        entry = self.add("entry", kind="topup")
        if self.points:
            self.rows["wallet"][w]["last_entry"] = entry[1]
        return 200

    def freeze(self, user, w):
        self.rows["wallet"][w]["frozen"] = not self.rows["wallet"][w]["frozen"]
        return 200

    def list(self, typ):
        return super().list(typ)[:self.page if typ == "entry" else None]


TOPUPS = [[call("topup", w=1)], [call("topup", w=1), call("topup", w=1)], [call("freeze", w=2), call("topup", w=2)]]


@any_ids
def test_a_record_on_a_later_page_is_met_through_the_field(tmp_path, ids):
    tries = made(Wallets(), tmp_path, *TOPUPS)
    assert any(rec["kind"] == "topup" for t in tries for r in t.reads for rec in r.after.get("entry", {}).values())
    assert changes(Wallets(IDS[ids]()), tries) == set()


class MoreEntries(Wallets):
    """Another installation: one more old entry at the start."""

    start = Wallets.start | {"entry": Wallets.start["entry"] | {3: {"kind": "old"}}}
    page = None


class MoreEntriesNotPointed(MoreEntries):
    points = False


@any_ids
def test_another_record_at_the_start_is_not_taken_for_a_new_one(tmp_path, ids):
    tries = made(Wallets(), tmp_path, *TOPUPS)
    assert changes(MoreEntries(IDS[ids]()), tries) == set()
    assert {ch[:3] for ch in changes(MoreEntriesNotPointed(IDS[ids]()), tries)} >= {("topup", "wallet", "last_entry")}


class Members(Service):
    """Members make other members, who can then act themselves."""

    schema_text = """world members
record user
  role {admin, guest}
record note
  hidden bool
  author -> user
call invite() as user u
call write() as user u
"""
    start = {"user": {1: {"role": "admin"}}, "note": {}}

    def invite(self, user):
        return 201, self.add("user", role="guest")

    def write(self, user):
        return 201, self.add("note", hidden=self.rows["user"][user]["role"] == "guest", author=user)


@any_ids
def test_a_call_made_as_a_new_user_is_made_as_that_user_again(tmp_path, ids):
    tries = made(Members(), tmp_path, [call("invite"), call("write", 2)])
    assert [o.code for o in tries[0].outcomes] == [201, 201]
    assert changes(Members(IDS[ids]()), tries) == set()


class Carts(Service):
    """Opening a cart answers with the user's open cart, or a new one."""

    schema_text = """world carts
record user
  role {customer, staff}
record cart
  status {open, paid}
  owner  -> user
call open() as user u
call pay(cart c) as user u
call remove(cart c) as user u
"""
    start = {"user": {1: {"role": "customer"}, 2: {"role": "customer"}}, "cart": {1: {"status": "open", "owner": 1}}}

    def open(self, user):
        mine = [rid for rid, cart in self.rows["cart"].items() if cart == {"status": "open", "owner": user}]
        return 200, ("cart", mine[0]) if mine else self.add("cart", status="open", owner=user)

    def pay(self, user, c):
        if self.rows["cart"][c]["status"] == "paid":
            return 409
        self.rows["cart"][c]["status"] = "paid"
        return 200

    def remove(self, user, c):
        del self.rows["cart"][c]
        self.last["cart"] = max(self.rows["cart"], default=0)  # the last id is given again
        return 204


class CartsAlwaysNew(Carts):
    def open(self, user):
        return 200, self.add("cart", status="open", owner=user)


@any_ids
def test_an_answer_with_the_record_that_was_there_already_is_the_same(tmp_path, ids):
    tries = made(Carts(), tmp_path, [call("open")], [call("open", 2), call("open", 2)],
                     [call("pay", c=1), call("open"), call("open")])
    assert [o.created for o in tries[1].outcomes] == [("cart", 2)] * 2
    assert changes(Carts(IDS[ids]()), tries) == set()


@any_ids
def test_an_id_given_again_after_its_record_is_gone_is_a_new_record(tmp_path, ids):
    """One database gives the last id again, another one never does."""
    tries = made(Carts(), tmp_path, [call("open", 2), call("remove", c=2), call("open", 2), call("pay", 2, c=2)])
    assert [o.created for o in tries[0].outcomes] == [("cart", 2), None, ("cart", 2), None]
    assert changes(Carts(IDS[ids]()), tries) == set()


def test_an_id_given_again_only_now_is_a_new_record_too(tmp_path):
    """Learned with the one database, and compared with the other."""
    tries = made(Carts(IDS["later"]()), tmp_path, [call("open", 2), call("remove", 2, c=5000), call("open", 2),
                                                       call("pay", 2, c=5000), call("pay", 2, c=5001)])
    assert [o.code for o in tries[0].outcomes] == [200, 204, 200, 404, 200]
    assert changes(Carts(), tries) == set()


@any_ids
def test_an_answer_with_a_new_record_instead_of_the_old_one_is_a_change(tmp_path, ids):
    tries = made(Carts(), tmp_path, [call("open")])
    (_, _, field, was, now), = changes(CartsAlwaysNew(IDS[ids]()), tries)
    assert (field, was) == ("id", 1) and now != 1


@any_ids
def test_an_answer_with_the_old_record_instead_of_a_new_one_is_a_change(tmp_path, ids):
    tries = made(CartsAlwaysNew(), tmp_path, [call("open")])
    assert changes(Carts(IDS[ids]()), tries) == {("open", "cart", "id", 2, 1)}


class Desk(Service):
    """Hands each new ticket to the next agent. Whose turn it is outlives a reset."""

    schema_text = """world desk
record user
  role {member, guest}
record agent
  away bool
record ticket
  agent -> agent
call ask() as user u
"""
    start = {"user": {1: {"role": "member"}}, "agent": {n: {"away": False} for n in (1, 2, 3)}, "ticket": {}}
    turn = 0

    def ask(self, user):
        self.turn += 1
        return 201, self.add("ticket", agent=self.turn % 3 + 1)


class FirstAgent(Desk):
    def ask(self, user):
        return 201, self.add("ticket", agent=1)


@any_ids
def test_a_field_that_points_to_the_next_known_record_on_every_run_is_not_a_change(tmp_path, ids):
    tries = made(Desk(), tmp_path, [call("ask")])
    later = Desk(IDS[ids]())
    later.turn = 1
    assert changes(later, tries) == set()
    assert changes(FirstAgent(IDS[ids]()), tries) == {("ask", "ticket", "agent", 2, 1)}
