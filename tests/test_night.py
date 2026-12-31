"""A night of inventing: where it starts, and which idea it keeps."""
import re
from collections import Counter

import numpy as np

from flint.mind.invent import Entry
from flint.nightly.night import Game, always_happens, choose, ideas_from, invent_one, meaning, start_from
from flint.nightly.say import changed_rule
from flint.rules import parse_game

RIVER = {"c2": "me", "c9": "crate", "c5": "wall", "c3": "goal", "c0": "floor"}
STEP = "on move >: [ c2 | no solid ] -> [  | c2 ]"
PUSH = "on move >: [ c2 | c9 | no solid ] -> [  | c2 | c9 ]"
CRUSH = "on move >: [ c2 | c9 | c5 ] -> [  | c2 |  ]"
EAT = "on move >: [ c2 | c9 ] -> [  | c2 ]"
TURN = "on move >: [ c2 | c9 | no solid ] -> [  | c2 | c5 ]"
LEVELS = "PC.#G\n.....\n\nP.C.G\n.C.#."


def spec(*rules, colors=None):
    text = ("game T\nlayers background solid\nobjects\n  c0 background 0\n  c3 background 3\n  c2 solid 2\n  c5 solid 5\n  c9 solid 9\n"
            "legend\n  . = c0\n  P = c0 c2\n  C = c0 c9\n  # = c0 c5\n  G = c3\nrules\n" + "".join(f"  {r}\n" for r in rules)
            + "win\n  some c2 on c3\nlevels\n" + LEVELS + "\n")
    if colors:
        text = re.sub(r"\bc\d+\b", lambda m: colors[m[0]], text)
        text = re.sub(r"^(  c(\d+) \w+) \d+$", r"\1 \2", text, flags=re.M)
    return parse_game(text)


def a_game(name, *rules, parent=None, sentence="", born="2026-12-10", family="river"):
    return Game(name, family, parent, spec(*rules), RIVER, sentence, born)


def test_a_game_means_the_same_in_other_colours():
    other = {"c0": "c0", "c2": "c7", "c3": "c8", "c5": "c1", "c9": "c4"}
    things = {other[n]: t for n, t in RIVER.items()}
    assert meaning(spec(CRUSH, PUSH, STEP), RIVER) == meaning(spec(CRUSH, PUSH, STEP, colors=other), things)
    assert meaning(spec(CRUSH, PUSH, STEP), RIVER) != meaning(spec(PUSH, STEP), RIVER)


def test_a_rule_that_always_happens_when_its_case_comes_up():
    s = spec(CRUSH, PUSH, STEP)
    assert always_happens(s, s.rules[0])


def test_a_rule_that_another_rule_gets_ahead_of():
    s = spec(PUSH, EAT, STEP)  # "Walk into a crate and it is gone": not when it can be pushed
    assert not always_happens(s, s.rules[1])


def test_a_rule_that_never_comes_up_is_not_worth_saying():
    s = spec(PUSH, STEP, "on move >: [ c2 | c3 c5 ] -> [  | c3 c2 ]")
    assert not always_happens(s, s.rules[2])


def test_starts_from_the_games_it_used_least_and_the_newest_of_those():
    games = [a_game("root", STEP), a_game("old", STEP, parent="root"), a_game("new", STEP, parent="old", born="2026-12-26"), a_game("used", STEP, parent="root", born="2026-12-27")]
    assert [g.id for g in start_from(games, Counter(used=2, root=1), 3)] == ["new", "old", "root"]


def test_keeps_the_first_idea_that_can_be_said_is_true_and_is_new():
    parent = a_game("river", PUSH, STEP)
    twin = a_game("river-1", TURN, STEP, parent="river", sentence="Push a crate and it turns into a wall")
    odd = spec("on right >: [ c9 | no solid ] -> [  |  ]", STEP)  # can't be said
    seen = spec(TURN, STEP)  # the same as river-1
    good = spec(PUSH, "on move >: [ c2 | c5 ] -> [  | c2 ]", STEP)
    kept, skipped = choose([(parent, odd), (parent, seen), (parent, good)], [parent, twin])
    assert kept.sentence == "Walk into a wall and it breaks" and kept.parent == "river" and kept.family == "river"
    assert skipped == Counter({"can't be said in one sentence": 1, "not new": 1})
    assert changed_rule(parent.spec, kept.spec) is not None


def test_a_night_can_give_nothing():
    parent = a_game("river", PUSH, STEP)
    assert choose([(parent, spec("on right >: [ c9 | no solid ] -> [  |  ]", STEP))], [parent]) == (None, Counter({"can't be said in one sentence": 1}))


CRATES = """game Crates
layers background solid
objects
  c0 background 0
  c3 background 3
  c2 solid 2
  c5 solid 5
  c9 solid 9
legend
  . = c0
  P = c0 c2
  C = c0 c9
  # = c0 c5
  o = c3
rules
  on move >: [ c2 | c9 | no solid ] -> [  | c2 | c9 ]
  on move >: [ c2 | no solid ] -> [  | c2 ]
win
  all c9 on c3
levels
#######
#P....#
#.C...#
#.#.C.#
#...#o#
#o....#
#######

#######
#P.#..#
#..C..#
#.#.#o#
#..C..#
#o....#
#######
"""


def crates():
    return Game("crates", "crates", None, parse_game(CRATES), dict(RIVER, c3="pad"), "Every crate belongs on a target", "2026-12-10")


def idea(fewest):
    return Entry(change=None, spec=None, levels=[np.zeros((2, 1, 1), dtype=np.int16)] * 3, fewest=fewest, random_wins=[0, 0, 0])


def test_a_night_keeps_the_deepest_idea_that_passes_and_counts_them_all():
    root = a_game("river", PUSH, STEP)
    dull = (idea([2, 3, 4]), spec(PUSH, "on move >: [ c2 | c5 ] -> [  | c2 ]", STEP))
    deep = (idea([9, 12, 15]), spec(TURN, STEP))
    night = invent_one([root], Counter(), "2026-12-27", look=lambda game, day: (41, [dull, deep]))
    assert (night["day"], night["from"], night["ideas"], night["passed"], night["fewest"]) == ("2026-12-27", ["river"], 41, 2, [9, 12, 15])
    assert (night["game"].id, night["game"].sentence, night["game"].born) == ("river-1", "A pushed crate turns into a wall", "2026-12-27")


def test_ideas_start_from_the_exact_rules_so_one_rule_changes_and_the_colours_stay():
    root = crates()
    count, ideas = ideas_from(root, "2026-12-27", budget=3, scout=2, layouts=4)
    assert count > 20
    for entry, new in ideas:
        assert changed_rule(root.spec, new) is not None and len(new.levels) == 3
