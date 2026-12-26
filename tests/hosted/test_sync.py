import json

import pytest

from flint.hosted.client import HostedError
from flint.hosted.sync import Copy, Remote, pull, push

EV, RU = "behaviour.evidence.jsonl", "behaviour.flint"


class Store(Remote):
    """The hosted memory of one system, in memory."""

    def __init__(self, copies=()):
        self.copies = list(copies)

    def latest(self):
        return self.copies[-1] if self.copies else None

    def remember(self, rules, episodes):
        v = len(self.copies) + 1
        self.copies.append(Copy(v, rules, episodes))
        return v


def write(folder, ev_lines, rules):
    (folder / EV).write_text("".join(json.dumps(x) + "\n" for x in ev_lines))
    (folder / RU).write_text(rules)


def W(name):
    """A minimal rules file Flint can read."""
    return f"world {name}\n\nrecord user\n  role {{member, admin}}\n"


TRY1 = {"try": 1, "calls": [{"name": "ping", "args": {}, "caller": 1}], "outcomes": [{"code": 200, "created": None}]}


def test_a_new_machine_takes_the_hosted_memory(tmp_path):
    store = Store([Copy(1, W("v1"), [{"start": {}}, TRY1])])
    assert "took version 1" in pull(store, tmp_path, EV, RU)
    assert (tmp_path / RU).read_text() == W("v1")
    assert [json.loads(x) for x in (tmp_path / EV).read_text().splitlines()] == [{"start": {}}, TRY1]
    assert "up to date" in pull(store, tmp_path, EV, RU)


def test_push_then_another_machine_pulls_it(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    store = Store()
    write(a, [{"start": {}}, TRY1], W("a"))
    assert "version 1" in push(store, a, EV, RU)
    assert "took version 1" in pull(store, b, EV, RU)
    write(b, [{"start": {}}, TRY1, {**TRY1, "try": 2}], W("b"))
    push(store, b, EV, RU)
    assert "took version 2" in pull(store, a, EV, RU)
    assert (a / RU).read_text() == W("b")


def test_local_changes_are_never_overwritten(tmp_path):
    store = Store()
    write(tmp_path, [TRY1], "mine")
    push(store, tmp_path, EV, RU)
    store.remember("theirs", [{"try": 9}])
    write(tmp_path, [TRY1, {"try": 2}], "mine, newer")
    assert "keeping the local memory" in pull(store, tmp_path, EV, RU)
    assert (tmp_path / RU).read_text() == "mine, newer"


def test_the_way_out_of_step_that_it_names_works(tmp_path):
    store = Store([Copy(1, W("theirs"), [{"start": {}}, TRY1])])
    write(tmp_path, [{"start": {}}, TRY1], W("mine"))
    said = push(store, tmp_path, EV, RU)
    assert "not saved" in said
    for name in (EV, RU):
        if name in said:
            (tmp_path / name).rename(tmp_path / f"{name}.old")
    assert "took version 1" in pull(store, tmp_path, EV, RU)


def test_a_folder_with_memory_but_no_marker_keeps_it(tmp_path):
    write(tmp_path, [TRY1], "local")
    assert "keeping the local memory" in pull(Store([Copy(1, "hosted", [])]), tmp_path, EV, RU)
    assert (tmp_path / RU).read_text() == "local"


@pytest.mark.parametrize("row", [
    {"version": "1", "rules": "r", "episodes": []},
    {"version": 1, "rules": 5, "episodes": []},
    {"version": 1, "rules": "r", "episodes": ["not an object"]},
])
def test_a_malformed_hosted_copy_is_refused(row):
    class H:
        def select(self, *a):
            return [row]
    with pytest.raises(HostedError):
        Remote(H(), system="s").latest()


def test_ci_uses_its_token_and_no_session():
    calls = []

    class H:
        def rpc(self, name, args, signed=True):
            calls.append((name, args, signed))
            return [] if name == "ci_memory" else 3
    r = Remote(H(), token="tok", fp="ab" * 8)
    assert r.latest() is None and r.remember("r", []) == 3
    assert calls == [("ci_memory", {"token": "tok", "fp": "ab" * 8}, False),
                     ("ci_remember", {"token": "tok", "fp": "ab" * 8, "rules": "r", "episodes": []},
                      False)]


def test_learn_pulls_before_and_pushes_after(tmp_path, monkeypatch, capsys):
    """flint learn with a hosted memory: the second machine starts from the first's memory."""
    from flint.hosted import sync
    from flint.tool import commands
    store = Store()
    monkeypatch.setattr(sync, "connect", lambda name, fp: store)
    seen = []

    def spy(config, schema, expects, adapter, *a, memory=None, **k):
        seen.append(memory is not None)
        (config.folder / EV).write_text(json.dumps({"start": {}, "fingerprint": "f"}) + "\n")
        (config.folder / RU).write_text(W("learned"))
        return 0
    monkeypatch.setattr(commands, "_learn_and_write", spy)

    class Cfg:
        name, folder = "shop", tmp_path
    monkeypatch.setattr(commands, "_service", lambda *a: (Cfg, None, (), None))
    monkeypatch.setattr(commands, "fingerprint", lambda schema: "f")
    monkeypatch.setattr(commands, "_memory_of", lambda c, s: "remembered" if (tmp_path / EV).exists() else None)

    class Args:
        game, allow_host, seed, max_calls, date, fresh, local = "x", None, 0, 10, False, False, False
    assert commands.learn_service(Args) == 0
    assert "saved as version 1" in capsys.readouterr().out
    (tmp_path / EV).unlink(); (tmp_path / RU).unlink(); (tmp_path / ".flint" / "hosted.json").unlink()
    assert commands.learn_service(Args) == 0
    out = capsys.readouterr().out
    assert "took version 1" in out and "saved as version 2" in out
    assert seen == [False, True]


def test_learn_local_never_connects(monkeypatch, tmp_path, capsys):
    from flint.hosted import sync
    from flint.tool import commands
    monkeypatch.setattr(sync, "connect", lambda *a: pytest.fail("connected"))

    class Args:
        local = True
    assert commands._hosted(None, None, Args) is None


class TextStore(Store):
    """A signed-in store that also records the system's schema and settings."""

    def __init__(self, copies=()):
        super().__init__(copies)
        self.texts = None

    def save_texts(self, schema_text, config_text):
        self.texts = (schema_text, config_text)


def test_push_sends_schema_and_config(tmp_path):
    write(tmp_path, [{"start": {}}, TRY1], W("a"))
    (tmp_path / "schema.flint").write_text("record order\n")
    (tmp_path / "flint.toml").write_text('base = "http://localhost:8000"\n')
    store = TextStore()
    push(store, tmp_path, EV, RU)
    assert store.texts == ("record order\n", 'base = "http://localhost:8000"\n')


def test_config_upload_has_no_token_values(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOP_TOKEN", "secret-value")
    write(tmp_path, [{"start": {}}, TRY1], W("a"))
    (tmp_path / "schema.flint").write_text("record order\n")
    (tmp_path / "flint.toml").write_text('[tokens]\n1 = "SHOP_TOKEN"\n')
    store = TextStore()
    push(store, tmp_path, EV, RU)
    assert "secret-value" not in store.texts[1] and "SHOP_TOKEN" in store.texts[1]


def test_push_without_texts_support_still_saves(tmp_path):
    write(tmp_path, [{"start": {}}, TRY1], W("a"))
    assert "version 1" in push(Store(), tmp_path, EV, RU)
