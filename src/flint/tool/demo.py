"""`flint demo`: the whole idea in about 20 seconds, on this machine.

Flint learns a sample orders API it has never seen, shows one rule it wrote,
imagines a change to that rule in its model, then shows a game it invented by
rewriting a rule it learned. The invention is read from a saved run, since
inventing takes minutes; the same seed makes the same game on any machine.
Nothing is sent anywhere but the sample service, which runs in this process
on 127.0.0.1."""
from __future__ import annotations

import contextlib
import io
import json
import re
import time
from importlib import resources
from pathlib import Path

SHIP_ONLY_PAID = """call ship(order o) as user u
  case u.role = staff and o.status = paid -> 200, o.status = shipped
  case u.role = staff -> 409
  else -> 403"""

WIDTH = 78


def _block(text: str, name: str) -> list[str]:
    """The `call NAME(...)` block of a rules file, without its comment lines."""
    for b in text.split("\n\n"):
        if b.startswith(f"call {name}("):
            return [l.rstrip() for l in b.splitlines() if not l.strip().startswith("--")]
    return []


def _level(game: str, n: int) -> list[str]:
    """Level `n` (from 1) of a game file."""
    levels = game.split("\nlevels\n", 1)[1].strip("\n").split("\n\n")
    return levels[n - 1].splitlines()


def _short(line: str) -> str:
    """A surprise line without its counts and rerun hint: `crash  pay: ... -> 500, try 65`."""
    line = line.split(" Rerun:")[0].rstrip(".")
    line = re.sub(r" \(\d+ calls?\)", "", line)
    return re.sub(r" \(try (\d+)\)$", r", try \1", line)


def _section(n: int, title: str, lines: list[str]) -> None:
    print(f"\n{n}  {title}")
    for l in lines:
        print(f"   {l}" if l else "")


def _write_service(folder: Path, base: str) -> None:
    """flint.toml and schema.flint for the sample shop, so the folder works with
    the other commands afterwards (what-if needs no running service)."""
    from flint.bench.software.services import service_dir, _true_text
    from flint.records.lang import strip_cases
    toml = (service_dir("shop") / "flint.toml").read_text()
    toml = re.sub(r'(?m)^base = ".*"$', f'base = "{base}"', toml)
    toml = re.sub(r'(?m)^spec = ".*"\n', "", toml)
    (folder / "flint.toml").write_text(toml)
    true = _true_text("shop")
    expects = [l for l in true.splitlines() if l.startswith("expect ")]
    (folder / "schema.flint").write_text(strip_cases(true).rstrip("\n") + "\n\n" + "\n".join(expects) + "\n")


def run_demo(out: Path) -> int:
    from flint.bench.software.services import start_service
    from flint.records.mind import learn
    from flint.tool.commands import EVIDENCE_NAME, RULES_NAME, _service, cmd_what_if
    from flint.tool.rulesfile import surprise_line, write_evidence, write_rules

    folder = out / "shop"
    folder.mkdir(parents=True, exist_ok=True)
    print("FlintAM demo. Everything runs on this machine.")

    with start_service("shop") as shop:
        _write_service(folder, shop.url)
        config, schema, expects, adapter = _service(str(folder), None)
        began = time.monotonic()
        result = learn(adapter, schema, expects, seed=0, max_calls=1_000)
        took = time.monotonic() - began
    write_rules(result, folder / RULES_NAME, source="shop", seed=0)
    write_evidence(result, folder / EVIDENCE_NAME, schema=schema)
    rules = (folder / RULES_NAME).read_text()
    cases = sum(len(r.cases) for r in result.world.calls)

    crashes = [s for s in result.surprises if surprise_line(s).startswith("crash")]
    broken = [s for s in result.surprises if surprise_line(s).startswith("broken")]
    _section(1, "Learn. A sample orders API runs on localhost, with six planted bugs.", [
        "FlintAM has never seen it. It tries calls, watches what changes, and keeps",
        "the rules that explain everything it saw.",
        f"Learned {cases} cases for {len(result.world.calls)} calls from {result.calls} calls "
        f"in {len(result.tries)} tries ({took:.1f} s).",
        "",
        "The rule it wrote for shipping an order:",
        *("  " + l for l in _block(rules, "ship")),
        "Should staff ship a cancelled or refunded order? The rule puts the question to you.",
        "",
        f"On the way it found {len(crashes)} crashes and {len(broken)} broken expect lines:",
        *("  " + _short(surprise_line(s)) for s in result.surprises),
    ])

    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        cmd_what_if(_Args(config=str(folder), change=SHIP_ONLY_PAID, rules=None, depth=3))
    found = [l.strip() for l in said.getvalue().splitlines()[1:] if l.strip()
             and not l.strip().startswith("e.g.")]
    _section(2, "Imagine. What if only paid orders could ship?", [
        "FlintAM plays the changed rule forward in its model. No call reaches the shop.",
        *("  " + l for l in found),
    ])

    data = resources.files("flint.tool.demo_data")
    report = json.loads((data / "keys-s0.json").read_text())
    game = (data / "keys-s0.flint").read_text()
    best = report["best"]
    _section(3, "Invent. The same mind, on a grid game.", [
        f'FlintAM learned "keys" in 3 tries, then tried all {report["tried"]} one-rule changes to',
        "its own model and kept one that makes a new game:",
        f'  before  {best["change"]["before"]}   a key opens a door',
        f'  after   {best["change"]["after"]}   a key breaks a wall',
        f'One of its three new levels (fewest moves {best["fewest"][1]}):',
        *("    " + l for l in _level(game, 2)),
        "* player, A key, B door, o goal, # wall",
        "Saved from `flint invent keys --seed 0`, which makes this game on any machine.",
    ])

    print(f"\nThe rules and every try behind them: {folder / RULES_NAME}")
    print(f"Imagine your own change: cd {folder} && flint what-if \"<a case or call block>\"")
    print("Learn your own API: https://github.com/spanflux/flintam/blob/main/docs/finds-out.md")
    return 0


class _Args:
    def __init__(self, **kw):
        self.__dict__.update(kw)
