"""A night from the outside: it reads all games, keeps one, and saves the game and the night."""
import json

import pytest
from test_night import CRATES, PUSH, STEP, TURN, a_game, spec

from flint.nightly.run import main, read_games, save, to_row, used_before
from flint.rules.printer import format_game

ROOT = {"id": "crates", "family": "crates", "parent": None, "number": 0, "name": "Crates", "sentence": "Every crate belongs on a target",
        "born": None, "ideas": None, "fewest": None, "things": {"c0": "floor", "c2": "me", "c3": "pad", "c5": "wall", "c9": "crate"}, "rules": CRATES}


class Table:
    """The database, as far as a night uses it."""

    def __init__(self, games, nights=()):
        self.rows = {"invented_games": list(games), "invention_nights": list(nights)}
        self.fail_on, self.order = None, []

    def read(self, table, query):
        return self.rows[table]

    def request(self, method, path, body=None, query=None, signed=True, prefer=None):
        table = path.rsplit("/", 1)[1]
        if table == self.fail_on:
            raise RuntimeError("no")
        if method == "POST":
            self.rows[table].append(body)
            self.order.append(table)
        if method == "DELETE":
            key, value = next(iter(query.items()))
            self.rows[table] = [r for r in self.rows[table] if str(r[key]) != value.removeprefix("eq.")]


def test_a_game_comes_back_from_its_row_as_it_went_in():
    game = a_game("river-1", TURN, STEP, parent="river", sentence="A pushed crate turns into a wall", born="2026-12-27")
    row = to_row(game, 17, 844, [9, 12, 15])
    assert (row["number"], row["name"], row["ideas"], row["fewest"]) == (17, "Invention 17", 844, [9, 12, 15])
    back = read_games([json.loads(json.dumps(row))])[0]
    assert (back.id, back.family, back.parent, back.things, back.sentence, back.born) == ("river-1", "river", "river", game.things, game.sentence, "2026-12-27")
    assert format_game(back.spec) == format_game(game.spec)


def test_counts_how_often_a_game_was_a_start():
    assert used_before([{"from_games": ["a", "b"]}, {"from_games": ["a"]}]) == {"a": 2, "b": 1}


def test_a_night_is_saved_once_with_its_game():
    parent = a_game("river", PUSH, STEP)
    game = a_game("river-1", TURN, STEP, parent="river", sentence="A pushed crate turns into a wall", born="2026-12-27")
    night = {"day": "2026-12-27", "from": ["river"], "ideas": 844, "passed": 5, "game": game, "fewest": [9, 12, 15], "skipped": {"not new": 2}}
    db = Table([to_row(parent, 0, None, None)])
    save(db, night, number=17)
    assert [r["id"] for r in db.rows["invented_games"]] == ["river", "river-1"]
    assert db.rows["invention_nights"] == [{"day": "2026-12-27", "from_games": ["river"], "ideas": 844, "passed": 5, "made": 1, "skipped": {"not new": 2}}]
    assert db.order == ["invention_nights", "invented_games"]  # a game belongs to its night, so the night comes first


def test_a_night_without_a_game_is_saved_too():
    db = Table([])
    save(db, {"day": "2026-12-28", "from": ["river"], "ideas": 700, "passed": 3, "game": None, "fewest": None, "skipped": {"not new": 3}}, number=17)
    assert db.rows["invented_games"] == [] and db.rows["invention_nights"][0]["made"] == 0


def test_a_game_that_could_not_be_saved_leaves_no_night_behind():
    game = a_game("river-1", TURN, STEP, parent="river", sentence="A pushed crate turns into a wall", born="2026-12-27")
    db = Table([]); db.fail_on = "invented_games"  # noqa: E702
    with pytest.raises(RuntimeError):
        save(db, {"day": "2026-12-27", "from": ["river"], "ideas": 844, "passed": 5, "game": game, "fewest": [9, 12, 15], "skipped": {}}, number=17)
    assert db.rows["invention_nights"] == []  # so the night can be run again


def test_a_night_from_a_file_writes_the_night_into_a_folder(tmp_path, capsys):
    games = tmp_path / "games.json"
    games.write_text(json.dumps([ROOT]))
    assert main([str(tmp_path / "out"), "--games", str(games), "--day", "2026-12-27", "--budget", "2"]) == 0
    night = json.loads((tmp_path / "out" / "night.json").read_text())
    assert night["day"] == "2026-12-27" and night["from_games"] == ["crates"] and night["ideas"] > 20
    assert "ideas" in capsys.readouterr().out


def test_saving_needs_the_key(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("FLINT_SERVICE_KEY", raising=False)
    assert main([str(tmp_path / "out"), "--write"]) == 2


def test_games_from_a_file_are_never_saved(monkeypatch, tmp_path, capsys):
    """A trial with a file must not reach the page, not even with the key at hand."""
    monkeypatch.setenv("FLINT_SERVICE_KEY", "x")
    games = tmp_path / "games.json"
    games.write_text(json.dumps([ROOT]))
    with pytest.raises(SystemExit):
        main([str(tmp_path / "out"), "--games", str(games), "--write"])
    assert not (tmp_path / "out").exists()


def test_a_day_that_has_its_night_gets_no_second_one(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("flint.nightly.run.Hosted", lambda key=None: Table([ROOT], [{"day": "2026-12-27", "from_games": ["crates"]}]))
    assert main([str(tmp_path / "out"), "--day", "2026-12-27"]) == 0
    assert "already has its night" in capsys.readouterr().out and not (tmp_path / "out").exists()
