"""Worlds and the tinyshop fixture server shared by the tool tests."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from flint.records.mind import _Mind
from flint.records.schema import Call
from flint.tool.rulesfile import read_evidence, write_evidence

ROOT = Path(__file__).parents[1]
SHOP = (ROOT / "records" / "fixtures" / "shop.flint").read_text()
TINY = ROOT / "adapters" / "fixtures" / "tinyshop"
START = {
    "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
    "product": {1: {"stock": 3, "price": 10}},
    "order": {},
}
# cancel also works on a shipped order that used a coupon: an exception to the else case
EXCEPTION = SHOP.replace(
    "  else                            -> 409\n",
    "  case o.status = shipped and o.coupon = true -> 200, o.status = cancelled\n"
    "  else                            -> 409\n", 1)
# cancel works on shipped orders too
WIDENED = SHOP.replace("case o.status in {paid, unpaid} ->", "case o.status in {paid, unpaid, shipped} ->")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tinyshop = _load("tool_tinyshop", ROOT / "adapters" / "fixtures" / "tinyshop.py")


def call(name, user=1, **args):
    return Call(name, tuple(args.items()), user)


def made(service, tmp_path, *tries):
    """Make these tries and keep what learning reads and keeps of them."""
    mind = _Mind(service, service.schema, (), 0, 10_000, lambda s: None, None, None, None)
    mind.read_start()
    for calls in tries:
        mind.run_try(calls, whole=True)
    result = SimpleNamespace(start=mind.start, tests=[], tries=mind.tries, surprises=[],
                             transitions=mind.transitions, cut=mind.cut, outdated=frozenset(), beyond={})
    write_evidence(result, tmp_path / "e.jsonl", service.schema)
    return read_evidence(tmp_path / "e.jsonl")
