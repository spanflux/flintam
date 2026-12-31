"""One plain sentence for a rule, made from a small set of patterns, or None when no pattern fits.

`things` says what each object of the game is to a person:
me, held (you with a key), key, door, goal, wall, floor, crate, placed (a crate on its target), pad (a target), water, balloon.
"""

from __future__ import annotations

from dataclasses import dataclass

from flint.model import GameSpec, Rule

LONGEST = 44  # letters: a longer sentence doesn't fit one line of the page
YOU = ("me", "held")
ONE = {"key": "a key", "door": "a door", "goal": "the green square", "wall": "a wall", "crate": "a crate", "water": "the water",
       "placed": "a crate on its target", "pad": "a target", "balloon": "a balloon", "me": "a second you", "held": "a second you"}
MANY = {"balloon": "Balloons", "crate": "Crates", "key": "Keys", "door": "Doors", "wall": "Walls"}
MOVE = {"up": "rise", "down": "fall", "left": "fly left", "right": "fly right"}
BACK = {"up": "down", "down": "up", "left": "right", "right": "left"}
SIDE = {"up": "above them", "down": "below them", "left": "on their left", "right": "on their right"}


@dataclass(frozen=True)
class Square:
    thing: str | None  # what stands there
    under: str | None  # what lies under it
    free: bool  # nothing may stand there
    any: bool  # whatever is there


def changed_rule(old: GameSpec, new: GameSpec) -> Rule | None:
    """The rule of `new` that `old` doesn't have; None unless there is exactly one."""
    plain = lambda r: (r.trigger, r.direction, r.lhs, r.rhs, r.repeat, r.also, r.when, r.then)  # noqa: E731
    known = {plain(r) for r in old.rules}
    changed = [r for r in new.rules if plain(r) not in known]
    return changed[0] if len(changed) == 1 else None


def say(rule: Rule, spec: GameSpec, things: dict[str, str]) -> str | None:
    if rule.when or rule.then or rule.repeat or rule.also or len(rule.lhs) != len(rule.rhs):
        return None
    before = [_square([(t.name, t.negated) for t in cell], spec, things) for cell in rule.lhs]
    after = [_square([(n, False) for n in cell], spec, things) for cell in rule.rhs]
    if None in before or None in after:
        return None
    ways: list[str] = []
    if rule.trigger == "move" and rule.direction == ">" and before[0].thing in YOU and len(before) in (2, 3):
        ways = (_into if len(before) == 2 else _push)(before, after)
    elif rule.trigger == "every" and rule.direction in MOVE and len(before) == 2:
        ways = _by_itself(rule.direction, before, after)
    return next((w for w in ways if len(w) <= LONGEST), None)


def _square(terms, spec: GameSpec, things: dict[str, str]) -> Square | None:
    lowest, thing, under, free = spec.layers[0], None, None, False
    for name, negated in terms:
        if negated:
            if name not in spec.layers[1:]:
                return None  # "no crate here": no pattern needs it yet
            free = True
            continue
        names = {things.get(n) for n in spec.kinds.get(name, (name,))}
        layer = spec.object(spec.kinds.get(name, (name,))[0]).layer
        what = names.pop() if len(names) == 1 else "me" if names <= set(YOU) else None
        if what is None:
            return None
        if layer == lowest:
            under = what
        else:
            thing = what
    if thing is None and under == "water":  # water is a thing to people, wherever the game keeps it
        thing, under = "water", None
    return Square(thing, under, free, not terms)


def _into(before, after) -> list[str]:
    """You and the square in front of you."""
    you, front, left, now = before[0].thing, before[1], after[0], after[1].thing
    if now not in YOU or front.thing in YOU:
        return []
    if front.thing:
        if left.thing:
            return []
        if front.thing == "key" and (you, now) == ("me", "held"):
            return ["Walk onto a key and you pick it up"]
        if front.thing == "balloon" and you == now:
            return ["Walk into a balloon and you catch it"]
        if (you, now) == ("me", "held"):
            return [f"Walk into {ONE[front.thing]} and you get a key"]
        if you == "held":
            does = {"wall": "breaks", "door": "opens" if now == "me" else "breaks"}.get(front.thing, "removes")
            return [f"With a key, walking into {ONE[front.thing]} {does} it"]
        return [f"Walk into {ONE[front.thing]} and it {'breaks' if front.thing in ('wall', 'door') else 'is gone'}"]
    if not front.free:
        return []
    if left.thing:
        where = "Each step on floor" if before[0].under == front.under == "floor" else "Every step"
        return [f"{where} leaves {ONE[left.thing]} behind"]
    if (you, now) == ("me", "held"):
        return ["Every step gives you a key"]
    return ["A key lasts for one step only"] if (you, now) == ("held", "me") else []


def _push(before, after) -> list[str]:
    """You, what you push, and what is behind it."""
    thing, behind, now = before[1].thing, before[2], after[2]
    empty = not now.thing and now.under in (None, "floor")
    pushed, push = ("Pushed water", "Push water") if thing == "water" else (f"A pushed {thing}", f"Push {ONE.get(thing)}")
    if after[0].thing or after[1].thing not in YOU or thing in YOU:
        return []
    if thing is None:
        gone = behind.thing and behind.thing not in YOU and empty and before[1].under == "floor"
        return [f"Step up to {ONE[behind.thing]} and it is gone"] if gone else []
    if behind.any:
        return [f"{pushed} crushes whatever it meets"] if now.thing == thing != "placed" else []
    if behind.free:
        if empty:
            return [f"{push} and it is gone"]
        becomes = now.thing or now.under
        if becomes == thing:
            return [f"You can push {ONE[thing]}"]
        return [f"A crate pushed off a target becomes {ONE[becomes]}" if thing == "placed" else f"{pushed} turns into {ONE[becomes]}"]
    if behind.thing is None or behind.thing in YOU:
        return []
    if empty:
        return [f"{push} into {ONE[behind.thing]} and both are gone"]
    return [f"{pushed} breaks {ONE[behind.thing]}"] if now.thing == thing != "placed" else []


def _by_itself(way: str, before, after) -> list[str]:
    """A thing that moves without you."""
    if before[0].thing is None and before[1].thing:  # the same rule, read from the other square
        way, before, after = BACK[way], before[::-1], after[::-1]
    thing, front = before[0].thing, before[1]
    if thing not in MANY or after[0].thing or after[1].thing != thing:
        return []
    moves = f"{MANY[thing]} {MOVE[way]}"
    if front.any:
        return [f"{moves} and break everything they hit", f"{moves} and break all they hit"]
    if front.free:
        return [f"{moves} until something stops them", f"{moves} until they hit something"]
    if front.thing and front.thing not in YOU:
        return [f"{MANY[thing]} break {ONE[front.thing].replace('a ', 'the ', 1)} {SIDE[way]}"]
    return []
