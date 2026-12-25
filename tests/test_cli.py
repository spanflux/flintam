import io
import subprocess
import sys
from pathlib import Path

import pytest

from flint import make
from flint.agents.random_agent import run_random
from flint.cli import main, play_loop
from flint.games import load_game
from flint.palette import PALETTE

FIXTURES = Path(__file__).parent / "fixtures"


def test_palette_has_16_colors():
    assert len(PALETTE) == 16 and all(len(c) == 3 for c in PALETTE)


def test_list(capsys):
    assert main(["list"]) == 0
    out = capsys.readouterr().out.split()
    assert "push" in out and "switchdoor" in out


def test_check_all_pass(capsys):
    assert main(["check"]) == 0
    out = capsys.readouterr().out
    assert "solved" in out and "unsolvable" not in out and "broken" not in out


def test_check_one_game(capsys):
    assert main(["check", "walk"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 3 and all(line.startswith("walk") for line in lines)


def test_check_fails_on_broken_game(tmp_path, monkeypatch, capsys):
    text = (FIXTURES / "push.flint").read_text()
    text = text.replace("#P.C.T#\n#######\n", "#P...X#\n#######\n", 1)
    text = text.replace("  T = target\n", "  T = target\n  X = target crate\n")
    (tmp_path / "brokenpush.flint").write_text(text)
    monkeypatch.setenv("FLINT_GAMES_PATH", str(tmp_path))
    assert main(["check", "brokenpush"]) == 1
    assert "broken" in capsys.readouterr().out


def test_unknown_game_is_an_error(capsys):
    assert main(["check", "nope"]) == 2


def test_an_unexpected_error_is_not_taken_for_a_change(monkeypatch, capsys):
    """Exit code 1 of `flint diff` and `flint replay` means that something changed."""
    def broken(*args):
        raise RuntimeError("out of the blue")
    monkeypatch.setattr("flint.tool.commands._service", broken)
    for command in ("diff", "replay"):
        assert main([command]) == 2
        err = capsys.readouterr().err
        assert "Traceback" in err and "out of the blue" in err
    with pytest.raises(RuntimeError):  # the web app stops a command of its own with an error
        main(["why", "1"])


def test_play_loop_quits_cleanly():
    env = make("walk")
    out = io.StringIO()
    assert play_loop(env, iter(["d", "q"]), out) == 0
    assert out.getvalue().endswith("\x1b[0m\n")
    assert env.action_count == 1


def test_play_loop_maps_keys():
    env = make("walk")
    play_loop(env, iter(["right", "s", " ", "r", "q"]), io.StringIO())
    assert env.action_count == 4


def test_play_loop_survives_interrupt():
    def keys():
        yield "d"
        raise KeyboardInterrupt

    out = io.StringIO()
    assert play_loop(make("walk"), keys(), out) == 130
    assert out.getvalue().endswith("\x1b[0m\n")


def test_play_loop_advances_level_and_stops_when_keys_run_out():
    env = make("walk")
    # walk level 0: right, right, down, down reaches the goal
    out = io.StringIO()
    assert play_loop(env, iter(["d", "d", "s", "s"]), out) == 0
    assert env.level == 1 and "level" in out.getvalue()


def test_play_loop_stops_on_game_won():
    env = make("portals", level=2)
    from flint.solver import solve
    from flint.games import load_game
    path = solve(load_game("portals"), 2).path
    keys = [{"up": "w", "down": "s", "left": "a", "right": "d", "act": " "}[a] for a in path]
    out = io.StringIO()
    assert play_loop(env, iter(keys + ["d", "d"]), out) == 0
    assert "won" in out.getvalue()


def test_random_agent_is_deterministic():
    a = run_random(make("walk"), 200, seed=1)
    b = run_random(make("walk"), 200, seed=1)
    assert a == b and a["actions"] <= 200
    assert set(a) == {"actions", "levels_won", "status"}


def test_random_agent_recovers_from_loss():
    r = run_random(make("rocks"), 300, seed=3)
    assert r["actions"] <= 300


def test_malformed_game_file_is_reported_not_crashed(tmp_path, monkeypatch, capsys):
    text = (FIXTURES / "push.flint").read_text().replace("#P.C.T#", "#P.C.Z#")
    (tmp_path / "badpush.flint").write_text(text)
    monkeypatch.setenv("FLINT_GAMES_PATH", str(tmp_path))
    assert main(["check", "badpush"]) == 2
    err = capsys.readouterr().err
    assert "badpush" in err and "line" in err and "Z" in err


def test_cli_learn_prints_rules(capsys, tmp_path):
    assert main(["learn", "walk", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "on move >:" in out and "win:" in out
    assert list(tmp_path.glob("learn-walk-*.json"))


def test_cli_learn_on_a_file_names_the_trace_after_the_file(capsys, tmp_path):
    game = Path(__file__).resolve().parent.parent / "docs" / "examples" / "stepping-stones.flint"
    assert main(["learn", str(game), "--out", str(tmp_path)]) == 0
    traces = list(tmp_path.glob("*.json"))
    assert [t.name.startswith("learn-stepping-stones-") for t in traces] == [True]


def test_cli_bench_writes_results(capsys, tmp_path):
    out_file = tmp_path / "r.json"
    assert main(["bench", "--agents", "random", "--seeds", "1", "--out", str(out_file)]) == 0
    assert out_file.exists() and "random" in capsys.readouterr().out


def test_cli_bench_saves_each_result_as_it_finishes(tmp_path, monkeypatch):
    import json
    import flint.bench.suite as suite
    from flint.bench.runner import GameResult, LevelResult

    def fake_suite(*args, progress=None, **kw):
        progress(GameResult("bridge", "random", 0, [LevelResult(False, 1, 1, 1, 0.0)], 1.0, False))
        raise KeyboardInterrupt

    monkeypatch.setattr(suite, "run_suite", fake_suite)
    out_file = tmp_path / "r.json"
    try:
        main(["bench", "--agents", "random", "--seeds", "1", "--out", str(out_file)])
    except KeyboardInterrupt:
        pass
    assert [r["game"] for r in json.loads(out_file.read_text())["results"]] == ["bridge"]


def test_cli_bench_resume_keeps_finished_runs_and_redoes_incomplete_ones(tmp_path, capsys):
    import json
    from flint.bench.report import write_results
    from flint.bench.runner import GameResult, LevelResult
    out_file = tmp_path / "r.json"
    done = GameResult("bridge", "random", 0, [LevelResult(False, 7, 1, 1, 0.0)], 123.0, False)
    broken = GameResult("balloons", "random", 0, [LevelResult(False, 1, 1, 1, 0.0)], 9.0, True)
    write_results([done, broken], out_file)
    assert main(["bench", "--agents", "random", "--seeds", "1", "--resume",
                 "--out", str(out_file)]) == 0
    rows = json.loads(out_file.read_text())["results"]
    bridge = [r for r in rows if r["game"] == "bridge"]
    balloons = [r for r in rows if r["game"] == "balloons"]
    assert len(bridge) == 1 and bridge[0]["seconds"] == 123.0
    assert len(balloons) == 1 and not balloons[0]["incomplete"]
    assert len(rows) == 5


def test_load_game_accepts_a_file_path(tmp_path):
    from flint.games import _game_files
    path = tmp_path / "copy.flint"
    path.write_text(_game_files()["push"].read_text())
    assert load_game(str(path)).n_levels == load_game("push").n_levels


def _fake_invention(best=True):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent))
    from collections import Counter
    from test_invent import _entry
    from flint.mind.invent import Invention
    return Invention(_entry() if best else None, [], Counter({"can't be won": 3}), [], 4, 10, 1.0)


def test_cli_invent_writes_a_playable_game(tmp_path, monkeypatch, capsys):
    import flint.mind.invent as inv_mod
    monkeypatch.setattr(inv_mod, "invent", lambda *a, **k: _fake_invention())
    assert main(["invent", "walk", "--budget", "5", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "->" in out and "can't be won" in out and "legend:" in out
    [game_file] = tmp_path.glob("walk-s0-*.flint")
    assert load_game(str(game_file)).n_levels == 2
    [report_file] = tmp_path.glob("walk-s0-*.json")
    report = __import__("json").loads(report_file.read_text())
    assert {"work_seconds", "seconds", "cut_short"} <= set(report)
    assert "of work" in out


def test_cli_invent_never_saves_a_game_that_does_not_reload_as_checked(tmp_path, monkeypatch, capsys):
    import flint.mind.invent as inv_mod
    inv = _fake_invention()
    holey = inv.best.levels[0].copy()
    holey[:, 2, 2] = -1  # a cell with nothing on any layer cannot be written in the rule language
    inv.best.levels[0] = holey
    monkeypatch.setattr(inv_mod, "invent", lambda *a, **k: inv)
    assert main(["invent", "walk", "--budget", "5", "--out", str(tmp_path)]) == 1
    assert "did not reload" in capsys.readouterr().out
    assert not list(tmp_path.glob("*.flint")) and len(list(tmp_path.glob("*.json"))) == 1


def test_cli_invent_stops_when_flint_did_not_learn(tmp_path, monkeypatch, capsys):
    import flint.bench.runner as runner
    from flint.bench.runner import GameResult, LevelResult
    monkeypatch.setattr(runner, "run_game", lambda agent, game, seed: GameResult(
        game, "flint", seed, [LevelResult(True, 1, 5, 5, 1.0), LevelResult(False, 10, 50, 5, 0.0)],
        1.0, False))
    assert main(["invent", "walk", "--out", str(tmp_path)]) == 1
    assert "level 2" in capsys.readouterr().out
    assert not list(tmp_path.glob("*"))


def test_cli_invent_with_no_survivor_saves_only_the_report(tmp_path, monkeypatch):
    import flint.mind.invent as inv_mod
    monkeypatch.setattr(inv_mod, "invent", lambda *a, **k: _fake_invention(best=False))
    assert main(["invent", "walk", "--budget", "5", "--out", str(tmp_path)]) == 1
    assert len(list(tmp_path.glob("*.json"))) == 1 and not list(tmp_path.glob("*.flint"))


def test_cli_invent_refuses_hidden_code_games(capsys, tmp_path):
    assert main(["invent", "portals", "--out", str(tmp_path)]) == 1
    assert "hidden-code" in capsys.readouterr().out


def test_cli_invent_from_a_file_path_never_overwrites_it(tmp_path, monkeypatch):
    import flint.mind.invent as inv_mod
    from flint.games import _game_files
    monkeypatch.setattr(inv_mod, "invent", lambda *a, **k: _fake_invention())
    src = tmp_path / "mygame.flint"
    original = _game_files()["walk"].read_text()
    src.write_text(original)
    out = tmp_path / "out"
    assert main(["invent", str(src), "--budget", "5", "--out", str(out)]) == 0
    assert src.read_text() == original
    assert len(list(out.glob("mygame-s0-*.flint"))) == 1 and len(list(out.glob("mygame-s0-*.json"))) == 1


def test_cli_bench_games_takes_set_and_game_names(tmp_path):
    import json
    out = tmp_path / "r.json"
    assert main(["bench", "--agents", "explorer", "--seeds", "1", "--games", "walk,walk",
                 "--out", str(out)]) == 0
    rows = json.loads(out.read_text())["results"]
    assert [r["game"] for r in rows] == ["walk"]


def test_cli_bench_rejects_unknown_game_or_set(tmp_path, capsys):
    assert main(["bench", "--agents", "explorer", "--seeds", "1", "--games", "nosuch",
                 "--out", str(tmp_path / "r.json")]) == 2
    assert "unknown game or set 'nosuch'" in capsys.readouterr().err


def test_bench_sets_name_the_game_groups():
    from flint.bench.sets import HONESTY, OUTSIDE, OUTSIDE2, SETS, TEST, TRANSFER, TRANSFER2
    assert SETS == {"test": TEST + HONESTY, "outside": OUTSIDE, "transfer": TRANSFER,
                    "outside2": OUTSIDE2, "transfer2": TRANSFER2}


def _rows(path):
    import json
    return sorted((r["game"], r["agent"], r["setting"], r["seed"], r["learned"], r["tries"])
                  for r in json.loads(path.read_text())["results"])


def test_cli_bench_workers_gives_the_same_rows(tmp_path):
    one, two = tmp_path / "one.json", tmp_path / "two.json"
    args = ["bench", "--agents", "explorer", "--seeds", "2", "--games", "walk"]
    assert main(args + ["--out", str(one)]) == 0
    # In a process of its own: --workers forks, which isn't safe beside pytest-xdist's threads.
    subprocess.run([sys.executable, "-c", "import sys; from flint.cli import main; sys.exit(main())",
                    *args, "--workers", "2", "--out", str(two)], check=True, timeout=300)
    assert _rows(one) == _rows(two) and len(_rows(two)) == 2
