"""One night: which games to start from, and which of all the ideas to keep."""

from __future__ import annotations

import random
import zlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace

from flint.engine import RuleGame
from flint.mind.invent import Entry, invent
from flint.mind.save import to_spec
from flint.mind.worlds import ArrayGame
from flint.model import MOVES, GameSpec, Rule
from flint.nightly.say import changed_rule, say
from flint.solver import solve

UNCLEAR, UNTRUE, KNOWN = "can't be said in one sentence", "the sentence isn't always true", "not new"


@dataclass(frozen=True)
class Game:
    id: str
    family: str
    parent: str | None
    spec: GameSpec
    things: dict[str, str]  # what each object is to a person: see say.py
    sentence: str
    born: str  # the day, as 2026-12-26


def meaning(spec: GameSpec, things: dict[str, str]) -> tuple:
    """A game's rules in names instead of colours, so two games compare whatever their colours are."""
    def name(n: str) -> str:
        return "+".join(sorted(things.get(m, m) for m in spec.kinds[n])) if n in spec.kinds else things.get(n, n)

    rules = frozenset((r.trigger, r.direction, r.repeat, r.also,
                       tuple(tuple((name(t.name), t.negated) for t in cell) for cell in r.lhs),
                       tuple(tuple(name(n) for n in cell) for cell in r.rhs),
                       tuple((c.kind, name(c.a), c.b and name(c.b)) for c in r.when),
                       tuple((e.kind, name(e.a), e.b and name(e.b)) for e in r.then)) for r in spec.rules)
    ends = [frozenset((c.kind, name(c.a), c.b and name(c.b)) for c in side) for side in (spec.win, spec.lose)]
    return (rules, *ends)


def always_happens(spec: GameSpec, rule: Rule, moves: int = 2000, seed: int = 0) -> bool:
    """Whether the rule takes its turn every time its case comes up, on the winning ways and in random play,
    and whether it comes up at all. Another rule can get ahead of it; then its sentence would be wrong."""
    index = spec.rules.index(rule)
    if rule.trigger == "every":
        moving = {t.name for cell in rule.lhs for t in cell if not t.negated}
        others = [r for r in spec.rules if r.trigger == "every" and r != rule]
        if any(moving & {t.name for cell in r.lhs for t in cell} for r in others):
            return False
    game, alone, chance, came_up = RuleGame(spec), RuleGame(replace(spec, rules=(rule,))), random.Random(seed), 0

    def fine(state, action) -> bool:
        nonlocal came_up
        if rule.trigger == "every":
            came_up += index in game.step_trace(state, action)[1]
            return True
        if not alone.step_trace(state, action)[1]:
            return True
        came_up += 1
        return index in game.step_trace(state, action)[1]

    for level in range(game.n_levels):
        ways = [list(solve(game, level).path)] + [[chance.choice(MOVES[:4]) for _ in range(40)] for _ in range(max(1, moves // 40 // game.n_levels))]
        for way in ways:
            state = game.initial_state(level)
            for action in way:
                if game.status(state) != "playing":
                    break
                if not all(fine(state, a) for a in MOVES[:4]):
                    return False
                state = game.next_state(state, action)
    return came_up > 0


def start_from(games: Iterable[Game], used: Counter, n: int = 4) -> list[Game]:
    """The games it has started from least often, the newest first."""
    newest = sorted(games, key=lambda g: (g.born, g.id), reverse=True)
    return sorted(newest, key=lambda g: used[g.id])[:n]


def choose(ideas: Iterable[tuple[Game, GameSpec]], games: Iterable[Game], day: str = "") -> tuple[Game | None, Counter]:
    """The first idea that can be said, is true and is new; and why the ones before it were passed over."""
    games, skipped = list(games), Counter()
    for parent, spec in ideas:
        family = [g for g in games if g.family == parent.family]
        rule = changed_rule(parent.spec, spec)
        sentence = rule and say(rule, spec, parent.things)
        if not sentence:
            skipped[UNCLEAR] += 1
        elif any(sentence == g.sentence or meaning(spec, parent.things) == meaning(g.spec, g.things) for g in family):
            skipped[KNOWN] += 1
        elif not always_happens(spec, rule):
            skipped[UNTRUE] += 1
        else:
            number = 1 + sum(g.parent == parent.id for g in games)
            return Game(f"{parent.id}-{number}", parent.family, parent.id, spec, parent.things, sentence, day), skipped
    return None, skipped


def ideas_from(game: Game, day: str, budget: float = 600.0, scout: int = 15, layouts: int = 300) -> tuple[int, list[tuple[Entry, GameSpec]]]:
    """How many ideas one game gives, and those that passed the checks, best first.
    It starts from the game's exact rules, so exactly one rule changes and the colours stay."""
    spec, rules = game.spec, RuleGame(game.spec)
    world = ArrayGame(spec, [rules.initial_state(level) for level in range(rules.n_levels)])
    colors = frozenset(o.color for o in spec.objects)
    ground = frozenset(o.color for o in spec.objects if o.layer == spec.layers[0])
    seed = zlib.crc32(f"{day} {game.id}".encode())  # another night tries other levels
    found = invent(world, colors, ground, seed=seed, budget=budget, scout=scout, layouts_per_candidate=layouts)
    name = "Night" + "".join(ch for ch in game.id.title() if ch.isalnum())
    return found.candidates, [(e, to_spec(e.spec, e.levels, f"{name}N{i}")) for i, e in enumerate(found.survivors)]


def invent_one(games: Iterable[Game], used: Counter, day: str, n: int = 4, look=ideas_from) -> dict:
    """One night: the ideas out of `n` games, and the best of them that can be said, is true and is new."""
    games, pool, total = list(games), [], 0
    parents = start_from(games, used, n)
    for parent in parents:
        count, ideas = look(parent, day)
        total += count
        pool += [(entry, parent, spec) for entry, spec in ideas]
    pool.sort(key=lambda x: (-x[0].depth, x[0].luck, -x[0].variety))
    kept, skipped = choose([(parent, spec) for _, parent, spec in pool], games, day)
    fewest = next((entry.fewest for entry, _, spec in pool if kept and spec is kept.spec), None)
    return {"day": day, "from": [g.id for g in parents], "ideas": total, "passed": len(pool), "game": kept, "fewest": fewest, "skipped": dict(skipped)}
