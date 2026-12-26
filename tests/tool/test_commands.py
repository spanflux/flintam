import io
import itertools
import json
import re
import shutil
import time
from types import SimpleNamespace

import pytest

from flint.cli import main
from flint.records.lang import parse, strip_cases
from flint.tool.commands import diff_markdown
from flint.tool.diff import DiffResult
from flint.tool.replay import ANY, RecordChange
from flint.tool.rulesfile import read_evidence, read_rules

from toolworlds import TINY

WAY_OUT = ("If time, chance or a background job changes a field listed here, take it out of schema.flint "
           "and run flint learn again.")
WORDS = re.compile(r"verify|audit|trust|confidence|provenance", re.I)
WIDENED_CANCEL = ("case o.status in {paid, unpaid} ->", "case o.status in {paid, unpaid, shipped} ->")


def service_folder(tmp_path, url):
    folder = tmp_path / "svc"
    folder.mkdir()
    toml = (TINY / "flint.toml").read_text().replace("http://127.0.0.1:0", url)
    (folder / "flint.toml").write_text(toml)
    shutil.copy(TINY / "schema.flint", folder / "schema.flint")
    return folder


@pytest.fixture
def learned_service(served, tmp_path, capsys):
    running = served()
    folder = service_folder(tmp_path, running.url)
    assert main(["learn", str(folder / "flint.toml"), "--max-calls", "300"]) == 0
    return running, folder, capsys.readouterr().out


def requests_of_a_replay(running, capsys) -> int:
    """How many requests replaying every try makes: resets, calls and reads."""
    before = len(running.shop.requests)
    main(["replay", "--all"])
    capsys.readouterr()
    return len(running.shop.requests) - before


def test_cli_learn_stopped_by_the_service_still_writes_files(served, tmp_path, capsys):
    running = served()
    running.shop.fail_after = 50
    folder = service_folder(tmp_path, running.url)
    assert main(["learn", str(folder), "--max-calls", "300"]) == 1
    out = capsys.readouterr().out
    assert "Stopped early" in out and "500" in out
    text = (folder / "behaviour.flint").read_text()
    assert "-- stopped early: " in text
    assert (folder / "behaviour.evidence.jsonl").is_file()


@pytest.fixture
def moody(served, tmp_path, monkeypatch, capsys):
    """A service that refuses every third restock by staff, and shows no reason."""
    running, turns = served(), itertools.count(1)
    answers = running.shop.dispatch

    def dispatch(method, path, headers, raw):
        if path.endswith("/restock") and headers.get("X-User") == "2" and next(turns) % 3 == 0:
            return 409, {"error": "not now"}
        return answers(method, path, headers, raw)
    monkeypatch.setattr(running.shop, "dispatch", dispatch)
    folder = service_folder(tmp_path, running.url)
    assert main(["learn", str(folder), "--max-calls", "300"]) == 0
    return folder, capsys.readouterr().out


def test_cli_learn_says_what_its_rules_dont_explain(moody):
    folder, out = moody
    [n] = re.findall(r"^Not explained: (\d+) of \d+ restock calls\. behaviour\.flint lists the tries\.$", out, re.M)
    assert re.search(rf"^  -- not explained by these rules: 409 in (try|tries) [\d, ]+ \({n} calls?\)\. "
                     r"Rerun: flint replay \d+$", (folder / "behaviour.flint").read_text(), re.M)
    assert not WORDS.search(out)


def test_cli_what_if_says_which_of_its_rules_are_wrong(moody, monkeypatch, capsys):
    folder, learned = moody
    monkeypatch.chdir(folder)
    wrong = re.search(r"^Not explained: (\d+ of \d+ restock calls)\. ", learned, re.M)[1]
    caution = f"The rules don't explain {wrong}, so what follows may be wrong about them."
    assert main(["what-if", "restock: case n >= 3 -> 409"]) == 0
    first, rest = capsys.readouterr().out.split("\n", 1)
    assert "added as a new first case of restock" in first and rest.startswith(f"{caution}\nWith this change, ")
    assert main(["what-if", "restock: else -> 200, p.stock += n"]) == 0
    assert "don't explain" not in capsys.readouterr().out  # those are the rules it has
    assert main(["what-if", "ship: case o.status = paid -> 409"]) == 0
    assert "don't explain" not in capsys.readouterr().out  # this is about other calls


def test_cli_learn_with_nothing_listening_writes_nothing(tmp_path, capsys):
    folder = service_folder(tmp_path, "http://127.0.0.1:9")
    (folder / "behaviour.flint").write_text("kept")
    assert main(["learn", str(folder), "--max-calls", "50", "--local"]) == 2
    out = capsys.readouterr().out
    assert "Nothing answered at http://127.0.0.1:9. Start the service first, then run this again." in out
    assert "behaviour.flint was not changed." in out
    assert "Learned" not in out
    assert (folder / "behaviour.flint").read_text() == "kept"
    assert not (folder / "behaviour.evidence.jsonl").exists()


def _files(folder):
    return (folder / "behaviour.flint").read_text(), (folder / "behaviour.evidence.jsonl").read_text()


def _goes_down(running, _):
    running.close()


def _wont_reset(running, monkeypatch):
    running.shop.fail_after = 0


def _resets_and_wont_be_read(running, monkeypatch):
    monkeypatch.setattr(running.shop, "forbidden", {"/products"})


def _shows_all_but_one(running, monkeypatch):
    dispatch = running.shop.dispatch
    monkeypatch.setattr(running.shop, "dispatch", lambda method, path, *rest: (500, {"error": "oops"})
                        if path == "/products/2" else dispatch(method, path, *rest))


def _shows_a_page_of_its_own(running, monkeypatch):
    monkeypatch.setattr(running.shop, "dispatch", lambda *_: (200, "<!doctype html><title>Welcome</title>"))


def _starts_empty(running, monkeypatch):
    reset = running.shop.reset

    def nothing_seeded_yet():
        reset()
        running.shop.state = {"user": {}, "product": {}, "order": {}}
    monkeypatch.setattr(running.shop, "reset", nothing_seeded_yet)


def _takes_no_call(running, monkeypatch):
    from flint.adapters.base import NoAnswer
    from flint.adapters.http import HttpAdapter

    def gone(self, c):
        raise NoAnswer("no answer")
    monkeypatch.setattr(HttpAdapter, "call", gone)


NOT_LEARNED = [
    (_goes_down, "Nothing answered at {url}. Start the service first, then run this again."),
    (_wont_reset, "The start of the app at {url} couldn't be read (reset answered 500)."),
    (_resets_and_wont_be_read, "The start of the app at {url} couldn't be read (listing product answered 403)."),
    (_shows_all_but_one, "The start of the app at {url} couldn't be read (reading product 2 answered 500)."),
    (_shows_a_page_of_its_own, "The start of the app at {url} couldn't be read (listing user answered 200, but not in JSON). "
                               "Another app may be answering at the address in flint.toml."),
    (_starts_empty, "The start of the app at {url} couldn't be read (it shows none of the records that FlintAM "
                    "remembers). If that is right, flint learn --fresh starts over."),
    (_takes_no_call, "The app at {url} stopped answering before FlintAM could try anything (no answer)."),
]


@pytest.mark.parametrize("breaks, says", NOT_LEARNED)
def test_a_lesson_that_cant_begin_leaves_the_memory_as_it_was(learned_service, monkeypatch, capsys, breaks, says):
    running, folder, _ = learned_service
    before = _files(folder)
    monkeypatch.setattr("flint.hosted.sync.connect", lambda name, fp: SimpleNamespace(latest=lambda: None))
    monkeypatch.setattr("flint.hosted.sync.push", lambda *a: pytest.fail("sent"))
    monkeypatch.chdir(folder)
    breaks(running, monkeypatch)
    assert main(["learn", str(folder), "--max-calls", "300"]) == 2
    out = capsys.readouterr().out
    assert out.endswith(f"\n{says.format(url=running.url)} behaviour.flint was not changed.\n")
    assert "Learned" not in out and not WORDS.search(out)
    assert _files(folder) == before


@pytest.mark.parametrize("breaks", [_goes_down, _resets_and_wont_be_read, _shows_a_page_of_its_own, _takes_no_call])
def test_a_first_lesson_that_cant_begin_writes_nothing(served, tmp_path, monkeypatch, capsys, breaks):
    running = served()
    folder = service_folder(tmp_path, running.url)
    breaks(running, monkeypatch)
    assert main(["learn", str(folder), "--max-calls", "300"]) == 2
    assert capsys.readouterr().out.endswith(" Nothing was written.\n")
    assert sorted(p.name for p in folder.iterdir()) == ["flint.toml", "schema.flint"]


def test_a_budget_too_small_to_read_the_start_leaves_the_memory_as_it_was(learned_service, capsys):
    running, folder, _ = learned_service
    before = _files(folder)
    assert main(["learn", str(folder), "--max-calls", "5"]) == 2
    assert capsys.readouterr().err == ("flint: 5 calls are too few to read the app's start; "
                                       "allow more with --max-calls\n")
    assert _files(folder) == before


def test_a_diff_with_too_few_calls_to_learn_again_still_says_what_changed(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    before, summary = _files(folder), folder / "summary.md"
    assert main(["diff", "--max-calls", "5"]) == 0  # nothing to learn again
    assert "the rules stand" in capsys.readouterr().out
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    said = "No rules compared: 5 calls are too few to read the app's start; allow more with --max-calls."
    for accept in ([], ["--accept"]):
        assert main(["diff", "--max-calls", "5", "--summary", str(summary), *accept]) == 1
        out = capsys.readouterr().out
        assert re.search(r"^\d+ of \d+ recorded tries no longer match \(tries \d+", out) and f"\n{said}\n" in out
        assert re.search(r"^(Changed records:|See how: flint replay \d+)", out, re.M)
        assert "do the same" not in out and "Run flint diff --accept" not in out
        assert out.endswith("\nbehaviour.flint was not rewritten.\n") == bool(accept)
        assert said in summary.read_text() and "no longer match" in summary.read_text()
        summary.unlink()
    assert _files(folder) == before


def test_accepting_what_changed_writes_nothing_when_the_start_cant_be_read(learned_service, monkeypatch, capsys):
    import flint.tool.commands as commands
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    before, real = _files(folder), commands.learn

    def goes_away(*a, **k):
        _resets_and_wont_be_read(running, monkeypatch)
        return real(*a, **k)
    monkeypatch.setattr(commands, "learn", goes_away)
    assert main(["diff", "--accept"]) == 2
    assert "couldn't be read (listing product answered 403). behaviour.flint was not changed.\n" in capsys.readouterr().out
    assert _files(folder) == before


def _row(monkeypatch, running, change):
    """Every row the app shows goes through `change` first."""
    row = running.shop.row
    monkeypatch.setattr(running.shop, "row", lambda kind, rid: change(kind, row(kind, rid)))


@pytest.mark.parametrize("change, says", [
    (lambda kind, row: {"cost" if k == "price" else k: v for k, v in row.items()},
     "No answer has product.price, so FlintAM reads it as empty. Check the name in schema.flint."),
    (lambda kind, row: {"id": row["id"]} if kind == "product" else row,
     "No answer has product.stock and product.price, so FlintAM reads them as empty. "
     "Check the names in schema.flint."),
    (lambda kind, row: {**row, "price": None} if kind == "product" else row, None),  # there, and empty
    (lambda kind, row: {k: v for k, v in row.items() if (k, row["id"]) != ("price", 1)}, None),  # only one has it
])
def test_a_field_that_no_answer_has_is_said_once(served, tmp_path, monkeypatch, capsys, change, says):
    running = served()
    _row(monkeypatch, running, change)
    folder = service_folder(tmp_path, running.url)
    assert main(["learn", str(folder), "--max-calls", "40"]) == 0
    out = capsys.readouterr().out
    assert out.count("No answer has") == (says is not None)
    if says:
        assert f"Read the start: 4 records.\n{says}\n" in out and not WORDS.search(out)
    assert main(["goal", "product 1: stock = 3", "--config", str(folder)]) in (0, 1, 2)
    assert capsys.readouterr().out.count("No answer has") == (says is not None)


def test_the_rerun_line_of_the_rules_file_works_as_it_stands(learned_service, monkeypatch, capsys):
    _, folder, _ = learned_service
    monkeypatch.chdir(folder)
    rerun = re.search(r"Rerun: flint (learn .*)", (folder / "behaviour.flint").read_text())[1]
    assert main([*rerun.split(), "--max-calls", "60"]) == 0
    out = capsys.readouterr().out
    assert "Recalled" in out and "Rules: behaviour.flint\n" in out


def test_the_commands_it_prints_work_from_where_you_are(served, tmp_path, monkeypatch, capsys):
    """A first lesson makes a folder beside you, and you are not in it."""
    running = served()
    true = (TINY / "true.flint").read_text()
    running.shop.world = parse(true.replace("call pay(order o) as user u\n",
                                            "call pay(order o) as user u\n  case o.status = paid -> 500\n"))
    folder = service_folder(tmp_path, running.url)
    monkeypatch.chdir(tmp_path)

    def printed(argv, code) -> list[str]:
        assert main(argv) == code
        return re.findall(r"flint ((?:replay|diff)(?: --?[a-z]+(?: svc)?| \d+)*)", capsys.readouterr().out)
    [crash] = printed(["learn", "svc", "--max-calls", "300"], 0)
    assert re.fullmatch(r"replay \d+ --config svc", crash) and main(crash.split()) == 0
    running.shop.world = parse(true)
    summary = tmp_path / "summary.md"
    shown = printed(["diff", "--config", "svc", "--summary", str(summary)], 1)
    in_summary = re.findall(r"`flint ([^`]+)`", summary.read_text())
    assert crash in shown and shown[-1] == in_summary[-1] == "diff --config svc --accept"
    for command in {*shown[:-1], *in_summary[:-1]}:
        assert re.fullmatch(r"replay \d+ --config svc", command) and main(command.split()) == 1
    assert main(shown[-1].split()) == 0
    # in the folder itself nothing has to be named
    capsys.readouterr()
    running.shop.world = parse(true.replace(*WIDENED_CANCEL))
    monkeypatch.chdir(folder)
    assert all("--config" not in command for command in printed(["diff"], 1))


@pytest.mark.parametrize("argv", [["learn"], ["learn", "--fresh"]])
def test_learning_nothing_says_what_to_give_it(tmp_path, monkeypatch, capsys, argv):
    monkeypatch.chdir(tmp_path)
    assert main(argv) == 2
    assert capsys.readouterr().err == ("flint: there is no flint.toml in this folder. Give flint learn a folder that has "
                                       "one, an address such as http://localhost:3000, or a game such as balloons\n")


def test_what_to_learn_first_is_named_from_where_you_are(served, tmp_path, monkeypatch, capsys):
    service_folder(tmp_path, served().url)
    monkeypatch.chdir(tmp_path)
    for argv in (["why", "1"], ["replay"], ["diff"], ["what-if", "x"], ["goal", "order 1: status = paid"]):
        assert main([*argv, "--config", "svc"]) == 2
        assert capsys.readouterr().err.endswith(" in svc; run flint learn svc first\n")
    monkeypatch.chdir("svc")
    assert main(["why", "1"]) == 2
    assert capsys.readouterr().err.endswith("; run flint learn first\n")


@pytest.mark.parametrize("argv", [["replay", "1"], ["why", "1"], ["diff"], ["goal", "order 1: status = paid"]])
def test_away_from_the_folder_it_says_how_to_name_it(tmp_path, monkeypatch, capsys, argv):
    monkeypatch.chdir(tmp_path)
    assert main(argv) == 2
    assert capsys.readouterr().err == ("flint: there is no flint.toml in this folder. Go to the folder that has it, "
                                       "or name that with --config\n")


def _another_app(running, monkeypatch):
    """Its reset works, as one made with a command would, and it has none of the lists."""
    dispatch = running.shop.dispatch
    monkeypatch.setattr(running.shop, "dispatch", lambda method, path, *rest: dispatch(method, path, *rest)
                        if "reset" in path else (404, {"error": "not found"}))


def _another_app_without_a_reset(running, monkeypatch):
    monkeypatch.setattr(running.shop, "dispatch", lambda *_: (404, {"error": "not found"}))


IS_IT = " Is it running?"
IS_IT_THAT_ONE = " Another app may be answering at the address in flint.toml."


@pytest.mark.parametrize("breaks, asks", [(_goes_down, IS_IT), (_another_app_without_a_reset, IS_IT_THAT_ONE),
                                          (_wont_reset, "")])
def test_when_the_app_isnt_there_every_command_asks_the_same(learned_service, monkeypatch, capsys, breaks, asks):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    breaks(running, monkeypatch)
    for argv in (["why", "1"], ["replay"], ["replay", "1"], ["diff", "--summary", str(folder / "out.md")],
                 ["goal", "product 2: stock = 5"]):
        assert main(argv) == 2, argv
        said = "".join(capsys.readouterr())
        assert said.endswith(f"{asks}\n"), argv
        assert [q for q in (IS_IT, IS_IT_THAT_ONE) if q in said] == [asks] * bool(asks), argv
    assert asks in (folder / "out.md").read_text()


def test_another_app_that_resets_too_is_noticed_at_its_first_list(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    before = _files(folder)
    _another_app(running, monkeypatch)
    for argv in (["learn"], ["goal", "product 2: stock = 5"]):
        assert main(argv) == 2
        said = "".join(capsys.readouterr())
        assert f"couldn't be read (listing user answered 404).{IS_IT_THAT_ONE}" in said and IS_IT not in said
    assert _files(folder) == before


def test_a_list_that_isnt_there_is_not_another_app(learned_service, monkeypatch, capsys):
    """The lists before it were read, so the address is right."""
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    dispatch, before = running.shop.dispatch, _files(folder)
    monkeypatch.setattr(running.shop, "dispatch", lambda method, path, *rest: (404, {"error": "not found"})
                        if (method, path) == ("GET", "/orders") else dispatch(method, path, *rest))
    for argv in (["learn"], ["goal", "product 2: stock = 5"]):
        assert main(argv) == 2
        said = "".join(capsys.readouterr())
        assert "(listing order answered 404). Other records could be read, so check [records.order] in flint.toml." in said
        assert IS_IT not in said and IS_IT_THAT_ONE not in said
    assert _files(folder) == before


def test_a_diff_that_cant_learn_again_asks_too(learned_service, monkeypatch, capsys):
    import flint.tool.diff as diffing
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    real = diffing.learn

    def replaced_by_another(*a, **k):
        _another_app(running, monkeypatch)
        return real(*a, **k)
    monkeypatch.setattr(diffing, "learn", replaced_by_another)
    assert main(["diff", "--summary", str(folder / "out.md")]) == 2
    assert f"no rules compared.{IS_IT_THAT_ONE}\n" in capsys.readouterr().out
    assert f"No rules were compared.{IS_IT_THAT_ONE}\n" in (folder / "out.md").read_text()


def test_why_counts_a_single_call_as_one(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    calls = folder / "calls.json"
    alone = {"name": "restock", "args": {"p": 1, "n": 1}, "caller": 1}
    for before, said in (([], "It takes only this call: "), ([{**alone, "caller": 2}], "Shortened from 2 to 1 call: ")):
        calls.write_text(json.dumps([*before, alone]))
        assert main(["why", "--calls", str(calls), "--expect", "403"]) == 0
        assert f"\n{said}restock(p=1, n=1) as user#1\n" in capsys.readouterr().out


def test_cli_learn_game_still_works(capsys, tmp_path):
    assert main(["learn", "walk", "--out", str(tmp_path)]) == 0
    assert "walk: learned" in capsys.readouterr().out


def test_cli_learn_service_writes_files(learned_service):
    running, folder, out = learned_service
    world = read_rules(folder / "behaviour.flint")
    assert {c.sig.name for c in world.calls} >= {"create_order", "cancel"}
    tries = read_evidence(folder / "behaviour.evidence.jsonl")
    assert tries and all(t.calls for t in tries)
    assert "Read the start" in out and "Guess:" in out
    assert "behaviour.flint" in out
    assert not WORDS.search(out)
    assert not re.search(r"20\d\d-\d\d-\d\d", (folder / "behaviour.flint").read_text())


def test_cli_learn_expects_from_schema_file(served, tmp_path, capsys):
    running = served()
    folder = service_folder(tmp_path, running.url)
    with open(folder / "schema.flint", "a") as f:
        f.write("\nexpect product.stock >= 0\n")
    assert main(["learn", str(folder), "--max-calls", "200", "--date"]) == 0
    text = (folder / "behaviour.flint").read_text()
    assert "expect product.stock >= 0" in text
    assert re.search(r"20\d\d-\d\d-\d\d", text)


def test_cli_learn_same_seed_same_file(served, tmp_path, capsys):
    texts = []
    for name in ("a", "b"):
        running = served()
        (tmp_path / name).mkdir()
        folder = service_folder(tmp_path / name, running.url)
        assert main(["learn", str(folder), "--max-calls", "150", "--seed", "2"]) == 0
        texts.append((folder / "behaviour.flint").read_text().replace(running.url, "URL"))
    assert texts[0] == texts[1]


def test_cli_allow_host_needs_typed_yes(tmp_path, monkeypatch, capsys):
    folder = service_folder(tmp_path, "https://api.example.com")
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert main(["learn", str(folder), "--allow-host", "api.example.com"]) == 2
    err = capsys.readouterr()
    assert "api.example.com" in err.out + err.err
    assert not (folder / "behaviour.flint").exists()


class _Terminal(io.StringIO):
    def isatty(self):
        return True


def test_cli_allow_host_refused_through_a_pipe(tmp_path, monkeypatch, capsys):
    folder = service_folder(tmp_path, "https://api.example.com")
    monkeypatch.setattr("sys.stdin", io.StringIO("yes\n"))
    assert main(["learn", str(folder), "--allow-host", "api.example.com"]) == 2
    assert "--allow-host needs a person at the terminal" in capsys.readouterr().err
    assert not (folder / "behaviour.flint").exists()


def test_allow_host_typed_yes_at_a_terminal(monkeypatch, capsys):
    from flint.tool.commands import Stopped, confirm_hosts
    monkeypatch.setattr("sys.stdin", _Terminal("yes\n"))
    assert confirm_hosts(["API.example.com"]) == {"api.example.com"}
    monkeypatch.setattr("sys.stdin", _Terminal("y\n"))
    with pytest.raises(Stopped):
        confirm_hosts(["api.example.com"])


def test_cli_production_host_refused_without_allow_host(tmp_path, capsys):
    folder = service_folder(tmp_path, "https://api.example.com")
    assert main(["learn", str(folder)]) == 2
    assert "--allow-host" in capsys.readouterr().err


def test_cli_learn_without_reset_refused(served, tmp_path, capsys):
    folder = service_folder(tmp_path, served().url)
    toml = folder / "flint.toml"
    toml.write_text(toml.read_text().replace('reset = "POST /__reset"\n', ""))
    assert main(["learn", str(folder)]) == 2
    assert "reset" in capsys.readouterr().err


def test_cli_replay(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    assert main(["replay", "1"]) == 0
    out = capsys.readouterr().out
    assert "try 1" in out and "as recorded" in out
    assert main(["replay", "--all"]) == 0
    assert "all" in capsys.readouterr().out
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    assert main(["replay", "--all", "--config", str(folder)]) == 1


def test_cli_diff_exit_code(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    assert main(["diff"]) == 0
    assert "rules stand" in capsys.readouterr().out
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    before = (folder / "behaviour.flint").read_text()
    assert main(["diff"]) == 1
    out = capsys.readouterr().out
    assert "cancel" in out and not WORDS.search(out)
    assert (folder / "behaviour.flint").read_text() == before
    assert main(["diff", "--accept"]) == 0
    capsys.readouterr()
    assert (folder / "behaviour.flint").read_text() != before
    assert main(["diff"]) == 0


def test_cli_diff_summary_appends_markdown(learned_service, monkeypatch, capsys, tmp_path):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    summary = tmp_path / "summary.md"
    summary.write_text("earlier step\n")
    assert main(["diff", "--summary", str(summary)]) == 0
    text = summary.read_text()
    assert text.startswith("earlier step\n")
    assert "## flint diff" in text and "rules stand" in text
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    assert main(["diff", "--summary", str(summary)]) == 1
    capsys.readouterr()
    changed = summary.read_text()[len(text):]
    assert "no longer match" in changed and "### cancel" in changed
    assert "was " in changed and "now " in changed and "```" in changed
    assert "flint diff --accept" in changed
    assert not WORDS.search(changed)


def test_cli_diff_summary_when_the_service_stops(learned_service, monkeypatch, capsys, tmp_path):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    replay_requests = requests_of_a_replay(running, capsys)
    running.shop.fail_after = len(running.shop.requests) + replay_requests + 30
    summary = tmp_path / "summary.md"
    assert main(["diff", "--summary", str(summary)]) == 2
    capsys.readouterr()
    text = summary.read_text()
    assert "stopped answering" in text and "### " not in text


def test_cli_why_and_what_if(learned_service, monkeypatch, capsys, tmp_path):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    calls = [
        {"name": "create_order", "args": {"p": 1, "qty": 1, "coupon": False}, "caller": 1},
        {"name": "ship", "args": {"o": 1}, "caller": 1},
    ]
    (tmp_path / "calls.json").write_text(json.dumps(calls))
    assert main(["why", "--calls", str(tmp_path / "calls.json")]) == 0
    out = capsys.readouterr().out
    assert "ship" in out and "403" in out and not WORDS.search(out)
    assert main(["why", "--calls", str(tmp_path / "calls.json"), "--expect", "200"]) == 1
    assert "not" in capsys.readouterr().out
    assert main(["why", "1"]) in (0, 1)
    capsys.readouterr()
    requests = len(running.shop.requests)
    assert main(["why", "--calls", str(tmp_path / "calls.json"), "--max-calls", "3"]) == 2
    assert "budget of 3 calls" in capsys.readouterr().err
    sent = [r for r in running.shop.requests[requests:] if r[1] != "/__reset"]
    assert len(sent) == 3  # calls and reads within the budget; resets are free
    requests = len(running.shop.requests)
    assert main(["what-if", "cancel: case o.status = shipped -> 200, o.status = cancelled"]) == 0
    out = capsys.readouterr().out
    assert "cancel" in out and not WORDS.search(out)
    assert "added as a new first case of cancel" in out  # a new condition doesn't replace a case
    assert len(running.shop.requests) == requests  # what-if never touches the system
    edited = tmp_path / "edited.flint"
    edited.write_text((folder / "behaviour.flint").read_text())
    assert main(["what-if", "--rules", str(edited)]) == 0
    assert "No difference" in capsys.readouterr().out
    # A whole call block as the change: here the learned block itself, so nothing differs.
    blocks = (folder / "behaviour.flint").read_text().split("\n\n")
    block = next(b for b in blocks if b.startswith("call cancel("))
    block = "\n".join(l for l in block.splitlines() if not l.strip().startswith("--"))
    assert main(["what-if", "--depth", "2", block]) == 0
    out = capsys.readouterr().out
    assert "No difference" in out and "new first case" not in out


def test_cli_why_doesnt_explain_what_the_rules_get_wrong(learned_service, monkeypatch, capsys, tmp_path):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    calls = [{"name": "create_order", "args": {"p": 1, "qty": 1, "coupon": False}, "caller": 1},
             {"name": "pay", "args": {"o": 1}, "caller": 1}, {"name": "ship", "args": {"o": 1}, "caller": 2},
             {"name": "cancel", "args": {"o": 1}, "caller": 1}]
    (tmp_path / "calls.json").write_text(json.dumps(calls))
    assert main(["why", "--calls", str(tmp_path / "calls.json"), "--expect", "200"]) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[2:] == [
        "The rules get this wrong: they say 409, by cancel: else -> 409",
        "FlintAM doesn't know yet why it answered 200. Another flint learn may find out."]


def test_cli_why_names_what_the_rules_miss_in_a_recorded_try(learned_service, monkeypatch, capsys):
    """By these rules nothing goes back on the shelf when a paid or an unpaid order is cancelled."""
    _, folder, _ = learned_service
    monkeypatch.chdir(folder)
    tries = [t for t in read_evidence(folder / "behaviour.evidence.jsonl")
             if [c.name for c, o in zip(t.calls, t.outcomes) if o.code == 200].count("cancel") == 1]
    last = next(t.n for t in tries if t.calls[-1].name == "cancel" and t.outcomes[-1].code == 200)
    amid = next(t.n for t in tries if t.calls[-1].name != "cancel")

    def note(n):
        assert main(["why", str(n)]) == 0
        return [line for line in capsys.readouterr().out.splitlines() if "don't explain" in line]
    assert note(last) == note(amid) == []
    rules = folder / "behaviour.flint"
    wrong = rules.read_text().replace(", o.product.stock += o.items\n", "\n")
    assert wrong != rules.read_text()
    rules.write_text(wrong)
    for n in (last, amid):
        k = next(k for t in tries if t.n == n for k, c in enumerate(t.calls, 1) if c.name == "cancel")
        assert note(n) == [f"The rules don't explain all of try {n}: call {k} (cancel) answered 200 with other changes."]


OPENAPI = {
    "servers": [{"url": "http://localhost:8000"}],
    "components": {"schemas": {
        "User": {"properties": {"id": {"type": "integer"}, "role": {"enum": ["customer", "staff"]}}},
        "Order": {"properties": {"id": {"type": "integer"}, "status": {"enum": ["new", "done"]}}},
    }},
    "paths": {
        "/users": {"get": {}}, "/users/{id}": {"get": {}},
        "/orders": {"get": {}, "post": {"operationId": "create_order"}},
        "/orders/{id}": {"get": {}},
        "/orders/{id}/finish": {"post": {"operationId": "finish"}},
    },
}


def test_cli_init_service(tmp_path, monkeypatch, capsys):
    (tmp_path / "openapi.json").write_text(json.dumps(OPENAPI))
    monkeypatch.chdir(tmp_path)
    assert main(["init", "service", "openapi.json", "--name", "demo"]) == 0
    assert (tmp_path / "flint.toml").exists() and (tmp_path / "schema.flint").exists()
    assert strip_cases((tmp_path / "schema.flint").read_text())
    before = (tmp_path / "flint.toml").read_text()
    assert main(["init", "service", "openapi.json", "--name", "other"]) == 2
    assert "exists" in capsys.readouterr().err
    assert (tmp_path / "flint.toml").read_text() == before


def test_cli_learn_frozen_shop_smoke(tmp_path, capsys):
    from flint.bench.services.shop.app import make_server
    from toolworlds import ROOT
    import threading
    shop = ROOT.parent / "src" / "flint" / "bench" / "services" / "shop"
    server = make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        folder = tmp_path / "shop"
        folder.mkdir()
        (folder / "flint.toml").write_text((shop / "flint.toml").read_text().replace(
            "http://127.0.0.1:0", url))
        (folder / "schema.flint").write_text(strip_cases((shop / "true.flint").read_text()))
        assert main(["learn", str(folder), "--max-calls", "200"]) == 0
        assert read_rules(folder / "behaviour.flint").schema.world
    finally:
        server.shutdown()
        server.server_close()


def test_actions_example_runs_diff_without_secrets():
    from toolworlds import ROOT
    text = (ROOT.parent / "docs" / "examples" / "flint-diff.yml").read_text()
    assert "flint diff" in text and "Start the service" in text
    assert "secrets." not in text and "token" not in text.lower()
    assert not WORDS.search(text)


def test_cli_missing_files_are_plain_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["init", "service", "nothing.json", "--name", "demo"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("flint: ") and "nothing.json" in err and "Traceback" not in err
    folder = service_folder(tmp_path, "http://127.0.0.1:9")
    (folder / "behaviour.flint").write_text((TINY / "true.flint").read_text())
    start = {"user": {"1": {"role": "customer"}}, "product": {"1": {"stock": 3, "price": 10}},
             "order": {}}
    (folder / "behaviour.evidence.jsonl").write_text(json.dumps({"start": start}) + "\n")
    assert main(["what-if", "--rules", "missing.flint", "--config", str(folder)]) == 2
    assert "missing.flint" in capsys.readouterr().err
    assert main(["why", "--calls", "missing.json", "--config", str(folder)]) == 2
    assert "missing.json" in capsys.readouterr().err


def test_cli_what_if_says_when_the_search_was_cut_off(tmp_path, monkeypatch, capsys):
    import flint.tool.whatif as whatif
    monkeypatch.setattr(whatif, "MAX_STATES", 5)
    folder = tmp_path / "svc"
    folder.mkdir()
    (folder / "behaviour.flint").write_text((TINY / "true.flint").read_text())
    start = {"user": {"1": {"role": "customer"}}, "product": {"1": {"stock": 3, "price": 10}},
             "order": {}}
    (folder / "behaviour.evidence.jsonl").write_text(json.dumps({"start": start}) + "\n")
    assert main(["what-if", "--rules", str(folder / "behaviour.flint"), "--config", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "cut off" in out and "No difference" not in out


@pytest.mark.parametrize("call, said", [
    ({"name": "pay", "args": {"o": "../admin/wipe"}, "caller": 1}, "o"),
    ({"name": "pay", "args": {"o": True}, "caller": 1}, "o"),
    ({"name": "pay", "args": {"order": 1}, "caller": 1}, "order"),
    ({"name": "pay", "args": {}, "caller": 1}, "o"),
    ({"name": "restock", "args": {"p": 1, "n": "2"}, "caller": 1}, "n"),
    ({"name": "pay", "args": {"o": 1}, "caller": "admin"}, "caller"),
])
def test_cli_why_checks_call_args_against_the_schema(tmp_path, monkeypatch, capsys, call, said):
    folder = service_folder(tmp_path, "http://127.0.0.1:9")  # nothing answers there
    (folder / "behaviour.flint").write_text((TINY / "true.flint").read_text())
    (tmp_path / "calls.json").write_text(json.dumps([call]))
    assert main(["why", "--calls", str(tmp_path / "calls.json"), "--config", str(folder)]) == 2
    err = capsys.readouterr().err
    assert "pay" in err or "restock" in err
    assert said in err and "Traceback" not in err and "no answer" not in err


def test_cli_diff_when_the_service_stops_during_relearning(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    replay_requests = requests_of_a_replay(running, capsys)
    before = (folder / "behaviour.flint").read_text()
    for accept in ([], ["--accept"]):
        running.shop.fail_after = len(running.shop.requests) + replay_requests + 30
        assert main(["diff", *accept]) == 2
        out = capsys.readouterr().out
        assert "The service stopped answering during relearning" in out
        assert "no rules compared" in out and "Changed rules" not in out
        assert (folder / "behaviour.flint").read_text() == before


def test_cli_diff_tells_what_it_found_when_the_service_stops_in_between(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = cancel_keeps_the_stock()
    replay_requests = requests_of_a_replay(running, capsys)
    running.shop.fail_after = len(running.shop.requests) + replay_requests - 5
    summary = folder / "summary.md"
    before = (folder / "behaviour.flint").read_text()
    assert main(["diff", "--accept", "--summary", str(summary)]) == 2
    out = capsys.readouterr().out
    tries = len(read_evidence(folder / "behaviour.evidence.jsonl"))
    said = re.search(rf"The service stopped answering after (\d+) of {tries} recorded tries: .*500.*No rules compared\.", out)
    assert said and 0 < int(said[1]) < tries
    assert re.search(r"\d+ tries no longer match \(tries \d+", out)
    assert re.search(r"Changed records:\n  cancel\n    product\.stock was \d+, now \d+\n", out)
    assert "Changed rules" not in out and "the rules stand" not in out
    assert "behaviour.flint was not rewritten." in out and (folder / "behaviour.flint").read_text() == before
    text = summary.read_text()
    assert said[0] in text and re.search(r"`product\.stock` was \d+, now \d+", text)


def test_cli_replay_shows_the_tries_made_before_the_service_stopped(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.fail_after = len(running.shop.requests) + requests_of_a_replay(running, capsys) + 40
    assert main(["replay", "--all"]) == 2
    said = capsys.readouterr()
    assert "try 1: matches\n" in said.out and "all tries match" not in said.out
    assert "500" in said.err


def test_cli_diff_says_which_record_can_no_longer_be_read(learned_service, monkeypatch, capsys):
    """That is a change, and the other tries are still made. The rules can't be
    learned again from records that can't be read."""
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    dispatch = running.shop.dispatch

    def crashing(method, path, headers, raw):
        code, body = dispatch(method, path, headers, raw)
        if isinstance(body, dict) and body.get("status") == "cancelled":
            return 500, {"error": "oops"}
        return code, body

    running.shop.dispatch = crashing
    summary = folder / "summary.md"
    assert main(["diff", "--summary", str(summary)]) == 1
    out = capsys.readouterr().out
    assert re.search(r"Changed records:\n  cancel\n    order was there, now unreadable \(500\)\n", out)
    said = "No rules compared: a record can't be read any more, so they can't be learned again."
    assert said in out and "do the same" not in out and "schema.flint" not in out
    assert said in summary.read_text() and "`order` was there, now unreadable (500)" in summary.read_text()

    before = (folder / "behaviour.flint").read_text()
    assert main(["diff", "--accept"]) == 1
    assert capsys.readouterr().out.endswith("\nbehaviour.flint was not rewritten.\n")
    assert (folder / "behaviour.flint").read_text() == before

    replay_requests = requests_of_a_replay(running, capsys)
    running.shop.fail_after = len(running.shop.requests) + replay_requests - 5
    assert main(["diff"]) == 2  # and then the service stops too
    out = capsys.readouterr().out
    assert "order was there, now unreadable (500)" in out and "The service stopped answering after" in out
    assert out.count("No rules compared") == 1


def test_cli_diff_says_where_to_look_when_it_has_nothing_to_show(learned_service, monkeypatch, capsys):
    """One recorded answer was another one, and the rules are the same."""
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    evidence = folder / "behaviour.evidence.jsonl"
    text = evidence.read_text()
    assert '"code":409' in text
    evidence.write_text(text.replace('"code":409', '"code":410', 1))
    summary = folder / "summary.md"
    assert main(["diff", "--summary", str(summary)]) == 1
    out = capsys.readouterr().out
    n = re.search(r"no longer match \(tries (\d+)\)", out)[1]
    assert "The relearned rules do the same as the committed ones; only what was recorded differs.\n" \
           f"See how: flint replay {n}\n" \
           "Run flint diff --accept to record what the service does now.\n" in out
    assert f"See how: `flint replay {n}`" in summary.read_text()


def test_cli_diff_accept_writes_nothing_when_its_relearn_stops(learned_service, monkeypatch, capsys):
    import flint.tool.commands as commands
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = parse((TINY / "true.flint").read_text().replace(*WIDENED_CANCEL))
    before = (folder / "behaviour.flint").read_text()
    real = commands.learn
    runs = []

    def learn_then_fail(*a, **k):
        runs.append(k.get("only"))
        if k.get("only") is None:  # the full relearn for --accept: the service goes down
            running.shop.fail_after = len(running.shop.requests) + 30
        return real(*a, **k)

    monkeypatch.setattr(commands, "learn", learn_then_fail)
    assert main(["diff", "--accept"]) == 2
    out = capsys.readouterr().out
    assert "stopped answering" in out and "not rewritten" in out
    assert (folder / "behaviour.flint").read_text() == before


def _calls_used(out):
    return int(re.search(r"from (\d+) calls", out)[1])


def test_cli_learn_again_recalls_and_checks(learned_service, capsys):
    running, folder, first = learned_service
    assert main(["learn", str(folder), "--max-calls", "300"]) == 0
    out = capsys.readouterr().out
    assert "Recalled" in out and "Checked" in out
    assert "Memory:" in out
    checked = int(re.search(r"Memory: .* in (\d+) calls; changed", out)[1])
    assert checked < _calls_used(first)
    assert not WORDS.search(out)


def test_cli_learn_fresh_ignores_memory(learned_service, capsys):
    running, folder, first = learned_service
    assert main(["learn", str(folder), "--max-calls", "300", "--fresh"]) == 0
    out = capsys.readouterr().out
    assert "Recalled" not in out


def test_cli_learn_after_a_schema_change_starts_fresh(learned_service, capsys):
    running, folder, first = learned_service
    text = (folder / "schema.flint").read_text()
    (folder / "schema.flint").write_text(text.replace("world shop\n", "world tinyshop\n", 1))
    assert main(["learn", str(folder), "--max-calls", "100"]) == 0
    out = capsys.readouterr().out
    assert "Recalled" not in out
    assert "schema changed" in out


def test_cli_version(capsys):
    from importlib.metadata import version
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert capsys.readouterr().out.strip() == f"flint {version('flint-am')}"


def test_every_option_says_what_it_does(monkeypatch):
    import argparse
    seen = {}

    def grab(self, argv=None, namespace=None):
        seen["parser"] = self
        raise SystemExit(0)
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", grab)
    with pytest.raises(SystemExit):
        main(["list"])
    missing = []

    def walk(parser, path):
        for a in parser._actions:
            if isinstance(a, argparse._SubParsersAction):
                for name, sub in a.choices.items():
                    walk(sub, path + [name])
            elif not isinstance(a, (argparse._HelpAction, argparse._VersionAction)) and not a.help:
                missing.append(" ".join(path + [a.option_strings[0] if a.option_strings else a.dest]))
    walk(seen["parser"], ["flint"])
    assert missing == [], "\n".join(missing)


def test_cli_learn_stopped_by_hand_still_writes_files(served, tmp_path, capsys, monkeypatch):
    from flint.adapters.http import HttpAdapter
    real, made = HttpAdapter.call, []

    def call(self, c):
        made.append(c)
        if len(made) > 30:
            raise KeyboardInterrupt
        return real(self, c)

    monkeypatch.setattr(HttpAdapter, "call", call)
    folder = service_folder(tmp_path, served().url)
    assert main(["learn", str(folder), "--max-calls", "300", "--local"]) == 1
    assert "Stopped early: you stopped it. The rules file holds what was learned before it." in capsys.readouterr().out
    assert "-- stopped early: you stopped it" in (folder / "behaviour.flint").read_text()
    tries = read_evidence(folder / "behaviour.evidence.jsonl")
    assert sum(len(t.calls) for t in tries) == 30
    monkeypatch.setattr(HttpAdapter, "call", real)  # the next run starts from it
    assert main(["learn", str(folder), "--max-calls", "300", "--local"]) == 0
    assert "Recalled 30 calls" in capsys.readouterr().out


@pytest.mark.parametrize("again", [False, True])
def test_a_lesson_stopped_by_hand_before_it_saw_anything_says_so(served, tmp_path, monkeypatch, capsys, again):
    from flint.adapters.http import HttpAdapter
    folder = service_folder(tmp_path, served().url)
    if again:
        assert main(["learn", str(folder), "--max-calls", "150", "--local"]) == 0
        capsys.readouterr()
    before = {p.name: p.read_bytes() for p in folder.iterdir()}

    def stops(self, *_):
        raise KeyboardInterrupt
    monkeypatch.setattr(HttpAdapter, "list", stops)
    assert main(["learn", str(folder), "--max-calls", "150", "--local"]) == 2
    out = capsys.readouterr().out
    assert out.endswith("\nYou stopped it before FlintAM tried anything new. "
                        + ("behaviour.flint was not changed.\n" if again else "Nothing was written.\n"))
    assert "stopped answering" not in out and "Keeping" not in out and "keeping" not in out
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


@pytest.mark.parametrize("argv", [["replay"], ["diff"], ["why", "1"]])
def test_a_command_stopped_by_hand_ends_with_one_line(learned_service, monkeypatch, capsys, argv):
    _, folder, _ = learned_service
    monkeypatch.chdir(folder)

    def stops(self, *_):
        raise KeyboardInterrupt
    monkeypatch.setattr("flint.adapters.http.HttpAdapter.reset", stops)
    assert main(argv) == 130
    assert capsys.readouterr().err == "flint: you stopped it\n"


def cancel_keeps_the_stock():
    """The tiny shop, with the same answers, but cancel doesn't put the stock back."""
    true = (TINY / "true.flint").read_text()
    put_back = "{paid, unpaid} -> 200, o.status = cancelled, o.product.stock += o.items"
    assert true.count(put_back) == 1
    return parse(true.replace(put_back, "{paid, unpaid} -> 200, o.status = cancelled"))


def test_cli_diff_lists_changed_records_when_relearning_stops(learned_service, monkeypatch, capsys):
    """They were seen before the relearning began."""
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = cancel_keeps_the_stock()
    replay_requests = requests_of_a_replay(running, capsys)
    running.shop.fail_after = len(running.shop.requests) + replay_requests + 30
    summary = folder / "summary.md"
    assert main(["diff", "--summary", str(summary)]) == 2
    out = capsys.readouterr().out
    assert "no rules compared" in out and "Changed rules" not in out
    assert re.search(r"Changed records:\n  cancel\n    product\.stock was \d+, now \d+\n", out)
    assert re.search(r"`product\.stock` was \d+, now \d+", summary.read_text())


def refuse_repeats(shop, within):
    """From now on the shop answers 429 to a call it already got in the last
    `within` seconds, as some services do against double clicks."""
    last, dispatch = {}, shop.dispatch

    def guarded(method, path, headers, raw):
        if path == "/__reset":
            last.clear()
        elif method == "POST":
            before, last[path, raw] = last.get((path, raw), 0), time.monotonic()
            if last[path, raw] - before < within:
                return 429, {"error": "duplicate request"}
        return dispatch(method, path, headers, raw)

    shop.dispatch = guarded


def test_cli_diff_and_replay_say_which_tries_match_only_slowly(learned_service, monkeypatch, capsys):
    """The rules stand, and a new guard against fast calls doesn't go unseen."""
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    monkeypatch.setattr("flint.tool.replay.PAUSE", 0.1)
    refuse_repeats(running.shop, within=0.05)
    summary = folder / "summary.md"
    assert main(["diff", "--summary", str(summary)]) == 0
    out = capsys.readouterr().out
    assert "the rules stand" in out and not WORDS.search(out)
    note = re.search(r"\d+ tries match only with a pause before each call \(tries (\d+), [\d, ]+\): "
                     r"the service may refuse fast calls, or finish its work a moment later\.", out)
    assert note and note[0] in summary.read_text()
    assert main(["replay", note[1]]) == 0
    assert "the try matches, with a pause before each call\n" in capsys.readouterr().out
    assert main(["replay", "--all"]) == 0
    assert f"try {note[1]}: matches, with a pause before each call\n" in capsys.readouterr().out


def test_cli_diff_and_replay_say_which_number_they_left_out(learned_service, monkeypatch, capsys):
    """One that changes by itself says nothing about the rules, but it doesn't go unseen."""
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    monkeypatch.setattr("flint.tool.replay.PAUSE", 0)
    dispatch, prices = running.shop.dispatch, itertools.count(1000)

    def ticking(method, path, headers, raw):
        code, body = dispatch(method, path, headers, raw)
        if isinstance(body, dict) and "price" in body:
            body = body | {"price": next(prices)}
        return code, body

    running.shop.dispatch = ticking
    summary = folder / "summary.md"
    assert main(["diff", "--summary", str(summary)]) == 0
    out = capsys.readouterr().out
    assert "the rules stand" in out and not WORDS.search(out)
    note = "Not compared: product.price. It is different each time, so a real change in it doesn't show.\n"
    assert note in out and note in summary.read_text()
    assert main(["replay", "--all"]) == 0
    out = capsys.readouterr().out
    assert note in out and "all tries match\n" in out


def test_cli_replay_of_one_try_leaves_out_what_diff_leaves_out(learned_service, monkeypatch, capsys):
    """The try alone recorded an empty stock: only the others show that the
    number is no sign of a call that begins to write one."""
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    dispatch, made = running.shop.dispatch, itertools.count(1000)
    last = next(made)

    def counting(method, path, headers, raw):
        nonlocal last
        code, body = dispatch(method, path, headers, raw)
        if method != "GET":
            last = next(made)
        elif isinstance(body, dict) and "stock" in body:
            body = {**body, "stock": last}
        return code, body

    running.shop.dispatch = counting
    empty = next(t.n for t in read_evidence(folder / "behaviour.evidence.jsonl")
                 if {rec["stock"] for r in t.reads for rec in r.after.get("product", {}).values()} == {0})
    assert main(["replay", str(empty)]) == 0
    assert "Not compared: product.stock. It is different each time" in capsys.readouterr().out


@pytest.mark.parametrize("change, said", [
    (RecordChange("product", 1, "price", 10, 12), True),
    (RecordChange("order", 1, "status", "paid", "shipped"), True),
    (RecordChange("order", 1, "product", 1, 2), True),
    (RecordChange("order", 1, "id", 1, 2), False),
    (RecordChange("order", 1, None, "there", "gone"), False),
])
def test_the_way_out_is_told_when_a_field_changed(change, said):
    world = parse((TINY / "true.flint").read_text())
    r = DiffResult(False, [], world, [1], SimpleNamespace(stopped=None, unread=None), [("pay", change, 1)], compared=9)
    assert (WAY_OUT in diff_markdown(r, 9)) is said
    r.learned.stopped = "no answer"
    assert WAY_OUT not in diff_markdown(r, 9)


def test_the_rules_are_not_said_to_do_the_same_in_what_was_left_out():
    world = parse((TINY / "true.flint").read_text())
    r = DiffResult(False, [], world, [1], SimpleNamespace(stopped=None, unread=None), moving=[("product", "price", ANY)], compared=9)
    assert "Apart from what was not compared, the relearned rules do the same as the committed ones; " \
           "only what was recorded differs." in diff_markdown(r, 9)


def test_the_note_on_a_state_names_only_the_words_left_out():
    """What else a call makes of it still counts."""
    from flint.tool.commands import _moving_note
    from flint.tool.replay import ANY
    sent = {("message", "status", "queued"), ("message", "status", "sent")}
    assert _moving_note(sent) == ("Not compared: whether message.status is queued or sent. "
                                  "It is different each time, so a real change in it doesn't show.")
    assert _moving_note(sent | {("hold", "stamp", ANY), ("ad", "views", ANY)}) == (
        "Not compared: ad.views, hold.stamp and whether message.status is queued or sent. "
        "They are different each time, so a real change in them doesn't show.")


def test_cli_diff_says_that_the_service_starts_differently(learned_service, monkeypatch, capsys):
    """Some of what differs may come from that. When nothing differs, it doesn't matter."""
    from toolworlds import tinyshop
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    start = {**tinyshop.START, "user": {**tinyshop.START["user"], 9: {"role": "staff"}},
             "product": {1: {"stock": 3, "price": 12}}}
    monkeypatch.setattr(tinyshop, "START", start)
    summary = folder / "summary.md"
    assert main(["diff", "--summary", str(summary)]) == 1
    note = "The service doesn't start as recorded: product#1.price was 10, now 12; product#2 is gone; user#9 is new.\n"
    assert note in capsys.readouterr().out and note in summary.read_text()
    del start["user"][9]
    start["product"] = {1: {"stock": 3, "price": 12}, 2: {"stock": 0, "price": 5}}
    assert main(["diff"]) == 0
    assert "start as recorded" not in capsys.readouterr().out


def test_cli_replay_compares_only_the_answers_after_the_first_difference(learned_service, monkeypatch, capsys):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = cancel_keeps_the_stock()
    main(["replay", "--all"])
    lengths = {t.n: len(t.calls) for t in read_evidence(folder / "behaviour.evidence.jsonl")}
    found = re.findall(r"^try (\d+): differs at call (\d+)", capsys.readouterr().out, re.M)
    n, call = next((int(n), int(call)) for n, call in found if lengths[int(n)] > int(call))
    assert main(["replay", str(n)]) == 1
    lines = [ln for ln in capsys.readouterr().out.splitlines() if re.match(r"  \d+\. ", ln)]
    assert all(ln.endswith(", as recorded") for ln in lines[:call - 1]) and ", but product#1.stock is" in lines[call - 1]
    assert lines[call:] and not any("as recorded" in ln for ln in lines[call:])
    assert any(ln.endswith(", the same answer") for ln in lines[call:])


def test_cli_diff_and_replay_show_a_changed_record(learned_service, monkeypatch, capsys):
    """The same answer with another record behind it: both commands say which."""
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    running.shop.world = cancel_keeps_the_stock()
    summary = folder / "summary.md"
    assert main(["diff", "--summary", str(summary)]) == 1
    out = capsys.readouterr().out
    assert re.search(r"Changed records:\n  cancel\n    product\.stock was \d+, now \d+\n"
                     r"    shown by try \d+\. Rerun: flint replay \d+", out)
    assert not WORDS.search(out)
    assert f"\n{WAY_OUT}\n" in out and f"\n{WAY_OUT}\n" in summary.read_text()
    assert re.search(r"`product\.stock` was \d+, now \d+", summary.read_text())
    n = re.search(r"Changed records:.*?flint replay (\d+)", out, re.S)[1]
    assert main(["replay", n]) == 1
    out = capsys.readouterr().out
    assert re.search(r"cancel.* -> 200, but product#1\.stock is \d+, recorded \d+", out)
    assert main(["replay", "--all"]) == 1
    assert re.search(r"differs at call \d+, cancel.* -> 200, but product#1\.stock is \d+, recorded \d+",
                     capsys.readouterr().out)


@pytest.mark.parametrize("what", ["data", "app"])
def test_cli_diff_and_replay_leave_out_what_was_so_before_a_change(learned_service, monkeypatch, capsys, what):
    running, folder, _ = learned_service
    monkeypatch.chdir(folder)
    if what == "data":  # it begins with more on the shelf now
        reset = running.shop.reset

        def more_on_the_shelf():
            reset()
            running.shop.state["product"][1]["stock"] += 2
        monkeypatch.setattr(running.shop, "reset", more_on_the_shelf)
    else:  # nothing can be stocked up any more
        true = running.shop.world
        cases = "  case u.role != staff -> 403\n  else                 -> 200, p.stock += n"
        text = (TINY / "true.flint").read_text()
        assert cases in text and parse(text) == true
        running.shop.world = parse(text.replace(cases, "  else -> 403"))
    assert main(["learn", str(folder), "--max-calls", "300"]) == 0
    capsys.readouterr()
    assert main(["diff"]) == 0
    out = capsys.readouterr().out
    left = re.search(r"All (\d+) recorded tries match: the rules stand\.\n(\d+) older tries were left out: "
                     r"the service has changed since\.\n", out)
    assert left, out
    tries = read_evidence(folder / "behaviour.evidence.jsonl")
    assert int(left[1]) + int(left[2]) == len(tries)
    assert main(["replay", "--all"]) == 0
    out = capsys.readouterr().out
    assert f"{left[2]} older tries were left out: the service has changed since.\nall tries match\n" in out
