"""One plain sentence for a rule that FlintAM changed, or None when it can't be said simply."""
import pytest

from flint.nightly.say import LONGEST, changed_rule, say
from flint.rules import parse_game

KEYS = {"c2": "me", "c6": "held", "c4": "key", "c9": "door", "c3": "goal", "c5": "wall", "c0": "floor"}
RIVER = {"c2": "me", "c9": "crate", "c1": "water", "c3": "goal", "c5": "wall", "c0": "floor"}
SKY = {"c2": "me", "c13": "balloon", "c5": "wall", "c0": "floor"}
PADS = {"c2": "me", "c9": "crate", "c4": "placed", "c3": "pad", "c5": "wall", "c0": "floor"}


def game(rules, things, under=("c0",), kinds=""):
    objects = "\n".join(f"  {n} {'background' if n in under else 'solid'} {n[1:]}" for n in things)
    you = next(n for n, t in things.items() if t == "me")
    body = "\n".join(f"  {r}" for r in rules)
    return parse_game(f"game T\nlayers background solid\nobjects\n{objects}\n{kinds}legend\n  . = c0\n  P = c0 {you}\n"
                      f"rules\n{body}\nwin\n  no {you}\nlevels\nP.\n")


def said(rule, things, under=("c0",), kinds=""):
    spec = game([rule], things, under, kinds)
    return say(spec.rules[0], spec, things)


@pytest.mark.parametrize("rule, things, under, sentence", [
    # keys: what stands in front of you
    ("on move >: [ c6 | c5 ] -> [  | c2 ]", KEYS, ("c0",), "With a key, walking into a wall breaks it"),
    ("on move >: [ c2 | c5 ] -> [  | c6 ]", KEYS, ("c0",), "Walk into a wall and you get a key"),
    ("on move >: [ c2 | c9 ] -> [  | c6 ]", KEYS, ("c0",), "Walk into a door and you get a key"),
    ("on move >: [ c2 | c9 ] -> [  | c2 ]", KEYS, ("c0",), "Walk into a door and it breaks"),
    ("on move >: [ c6 | c9 ] -> [  | c2 ]", KEYS, ("c0",), "With a key, walking into a door opens it"),
    ("on move >: [ c2 | c4 ] -> [  | c6 ]", KEYS, ("c0",), "Walk onto a key and you pick it up"),
    ("on move >: [ c2 | no solid ] -> [  | c6 ]", KEYS, ("c0",), "Every step gives you a key"),
    # the river: what a pushed thing does
    ("on move >: [ c2 | c9 | c5 ] -> [  | c2 |  ]", RIVER, ("c0",), "Push a crate into a wall and both are gone"),
    ("on move >: [ c2 | c5 | c1 ] -> [  | c2 |  ]", RIVER, ("c0",), "Push a wall into the water and both are gone"),
    ("on move >: [ c2 | c9 |  ] -> [  | c2 | c9 ]", RIVER, ("c0",), "A pushed crate crushes whatever it meets"),
    ("on move >: [ c2 | c5 | no solid ] -> [  | c2 | c9 ]", RIVER, ("c0",), "A pushed wall turns into a crate"),
    ("on move >: [ c2 | c9 | no solid ] -> [  | c2 | c3 ]", RIVER, ("c0", "c3"), "A pushed crate turns into the green square"),
    ("on move >: [ c2 | c9 | no solid ] -> [  | c2 | c2 ]", RIVER, ("c0",), "A pushed crate turns into a second you"),
    ("on move >: [ c2 | c0 | c1 ] -> [  | c2 |  ]", RIVER, ("c0",), "Step up to the water and it is gone"),
    ("on move >: [ c2 c0 | no solid c0 ] -> [ c9 | c0 c2 ]", RIVER, ("c0",), "Each step on floor leaves a crate behind"),
    # what moves by itself
    ("every up: [ c13 |  ] -> [  | c13 ]", SKY, ("c0",), "Balloons rise and break everything they hit"),
    ("every left: [ c13 | no solid ] -> [  | c13 ]", SKY, ("c0",), "Balloons fly left until something stops them"),
    ("every up: [ c13 | c5 ] -> [  | c13 ]", SKY, ("c0",), "Balloons break the wall above them"),
    ("every up: [  | c13 ] -> [ c13 |  ]", SKY, ("c0",), "Balloons fall and break everything they hit"),  # the same, seen from the other square
    ("every down: [ no solid | c13 ] -> [ c13 |  ]", SKY, ("c0",), "Balloons rise until something stops them"),
    ("every left: [ c13 |  ] -> [  | c13 ]", SKY, ("c0",), "Balloons fly left and break all they hit"),
    ("every right: [ c13 | no solid ] -> [  | c13 ]", SKY, ("c0",), "Balloons fly right until they hit something"),
    ("on move >: [ c2 | no solid ] -> [ c13 | c2 ]", SKY, ("c0",), "Every step leaves a balloon behind"),
    ("on move >: [ c2 | c9 | c5 ] -> [  | c2 | c9 ]", RIVER, ("c0",), "A pushed crate breaks a wall"),
    ("on move >: [ c2 | c1 | no solid ] -> [  | c2 | c9 ]", RIVER, ("c0",), "Pushed water turns into a crate"),
    ("on move >: [ c2 | c1 | c5 ] -> [  | c2 |  ]", RIVER, ("c0",), "Push water into a wall and both are gone"),
    # targets
    ("on move >: [ c2 | c4 | no solid ] -> [  | c2 | c3 ]", PADS, ("c0", "c3"), "A crate pushed off a target becomes a target"),
])
def test_says_a_changed_rule(rule, things, under, sentence):
    assert said(rule, things, under) == sentence


def test_you_with_and_without_a_key_can_be_one_kind():
    things = dict(KEYS)
    assert said("on move >: [ k1 | c5 ] -> [  | k1 ]", things, kinds="kinds\n  k1 = c2 c6\n") == "Walk into a wall and it breaks"


@pytest.mark.parametrize("rule", [
    "on move >: [ c9 | c2 | no solid ] -> [  | c2 | c9 ]",
    "on right >: [ c9 | no solid ] -> [  |  ]",
    "on move >: [ c2 | c9 | no solid ] -> [  | c2 | c9 ] when some c3",
])
def test_says_nothing_rather_than_something_unclear(rule):
    assert said(rule, RIVER) is None


def test_a_sentence_that_does_not_fit_one_line_is_not_said():
    assert LONGEST == 44
    things = dict(PADS, c9="placed", c4="placed", c5="placed")
    assert said("on move >: [ c2 | c4 | c5 ] -> [  | c2 |  ]", things, ("c0", "c3")) is None  # "Push a crate on its target into a crate on its target ..."


def test_finds_the_one_rule_that_changed():
    old = game(["on move >: [ c2 | c4 ] -> [  | c6 ]", "on move >: [ c6 | c9 ] -> [  | c2 ]"], KEYS)
    new = game(["on move >: [ c2 | c4 ] -> [  | c6 ]", "on move >: [ c6 | c5 ] -> [  | c2 ]"], KEYS)
    assert say(changed_rule(old, new), new, KEYS) == "With a key, walking into a wall breaks it"
    assert changed_rule(old, old) is None
