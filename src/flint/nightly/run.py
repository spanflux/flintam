"""One night of inventing: python -m flint.nightly.run OUT

FlintAM reads all of its games, starts from four of them, tries every way to change
one rule, and keeps at most one new game. The night goes into OUT/night.json and the
game into OUT/<id>.flint; --write saves both where the page reads them (needs
FLINT_SERVICE_KEY). --games reads the games from a file instead of the hosted mind."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from collections import Counter
from functools import partial
from pathlib import Path

from flint.hosted.client import Hosted, HostedError
from flint.nightly.night import Game, ideas_from, invent_one
from flint.rules import parse_game
from flint.rules.printer import format_game


def to_row(game: Game, number: int, ideas: int | None, fewest: list[int] | None) -> dict:
    return {"id": game.id, "family": game.family, "parent": game.parent, "number": number, "name": f"Invention {number}" if number else game.id.title(),
            "sentence": game.sentence, "born": game.born or None, "ideas": ideas, "fewest": fewest, "things": game.things, "rules": format_game(game.spec)}


def read_games(rows: list[dict]) -> list[Game]:
    return [Game(r["id"], r["family"], r["parent"], parse_game(r["rules"]), r["things"], r["sentence"], r["born"] or "") for r in rows]


def used_before(nights: list[dict]) -> Counter:
    return Counter(g for n in nights for g in n["from_games"])


def night_row(night: dict) -> dict:
    return {"day": night["day"], "from_games": night["from"], "ideas": night["ideas"], "passed": night["passed"],
            "made": 1 if night["game"] else 0, "skipped": night["skipped"]}


def save(h, night: dict, number: int) -> None:
    """The night first, then the game that was born in it; if the game can't be saved, the night goes again."""
    h.request("POST", "/rest/v1/invention_nights", night_row(night), signed=False, prefer="return=minimal")
    if not night["game"]:
        return
    try:
        h.request("POST", "/rest/v1/invented_games", to_row(night["game"], number, night["ideas"], night["fewest"]), signed=False, prefer="return=minimal")
    except Exception:
        h.request("DELETE", "/rest/v1/invention_nights", query={"day": f"eq.{night['day']}"}, signed=False)
        raise


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m flint.nightly.run", description=__doc__.split("\n\n")[0])
    p.add_argument("out", help="folder for the night, for review")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--games", help="read the games from this JSON file (a trial: nothing is saved)")
    g.add_argument("--write", action="store_true", help="save the night (needs FLINT_SERVICE_KEY)")
    p.add_argument("--day", default=datetime.datetime.now(datetime.UTC).date().isoformat())
    p.add_argument("--budget", type=float, default=600.0, help="seconds of work for each of the four games")
    a = p.parse_args(argv)
    key = os.environ.get("FLINT_SERVICE_KEY")
    if a.write and not key:
        print("--write needs FLINT_SERVICE_KEY", file=sys.stderr)
        return 2
    h = None if a.games else Hosted(key=key)
    try:
        rows = json.loads(Path(a.games).read_text()) if a.games else h.read("invented_games", {"select": "*", "order": "number,id"})
        nights = [] if a.games else h.read("invention_nights", {"select": "*", "order": "day"})
        if any(n["day"] == a.day for n in nights):
            print(f"{a.day} already has its night.")
            return 0
        night = invent_one(read_games(rows), used_before(nights), a.day, look=partial(ideas_from, budget=a.budget))
        number = 1 + max(r["number"] or 0 for r in rows)
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        game = night["game"]
        (out / "night.json").write_text(json.dumps({**night_row(night), "game": game and to_row(game, number, night["ideas"], night["fewest"])}, indent=1))
        if game:
            (out / f"{game.id}.flint").write_text(format_game(game.spec))
        print(f"{a.day}: {night['ideas']} ideas from {', '.join(night['from'])}, {night['passed']} passed the checks. "
              + (f"New: Invention {number}, {game.sentence}." if game else "Nothing new was good enough."))
        if a.write:
            save(h, night, number)
            print("Saved.")
    except HostedError as e:
        print(f"The hosted mind: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
