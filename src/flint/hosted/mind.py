"""The FlintAM mind: the shared library frozen as numbered versions, and the
public systems it has learned. Every run starts from the latest version (or
the one a project pins in flint.toml, [mind] version = "...", or names with
--mind), and anyone may read it, signed in or not. A snapshot is cached in
.flint/mind/ and works offline."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from collections import Counter
from pathlib import Path

from flint.hosted.client import Hosted, HostedError
from flint.records.shapes import Shape

VERSION = re.compile(r"^m\d{8}-\d{6}$")
NUMBER = re.compile(r"^v?\d+(\.\d+){1,2}$")  # the public number: 0.1, or v0.1
ROLES = {"caller", "arg"}
KINDS = {"int", "bool", "word", "ref"}
OPS = {"=", "!=", "<", "<=", ">", ">=", "in", "none", "notnone"}
EFFECTS = {"set", "add", "sub", "new", "delete"}


def _role(r) -> bool:
    return (isinstance(r, list) and len(r) == 3 and r[0] in ROLES and r[1] in (1, 2, 3, 4)
            and type(r[1]) is int and r[2] in KINDS)


def _right(r) -> bool:
    if not isinstance(r, list) or not r:
        return False
    if r[0] == "path":
        return len(r) == 4 and _role(r[1:])
    if r[0] in ("none", "word", "words"):
        return len(r) == 1
    if r[0] == "bool":
        return len(r) == 2 and type(r[1]) is bool
    if r[0] == "int":
        return len(r) == 1 or (len(r) == 2 and type(r[1]) is int and r[1] in (0, 1))
    return False


def shape_from_json(s) -> Shape:
    """A shape from the hosted library, checked against the shape grammar."""
    try:
        ok = _shape_ok(s)
    except TypeError:  # an unhashable value where a word belongs
        ok = False
    if not ok:
        raise HostedError("the library holds something that is not a rule shape")
    tests = tuple(sorted(((tuple(t[0]), t[1], tuple(t[2])) for t in s[0]), key=repr))
    return Shape(tests, s[1], tuple(sorted(s[2])))


def _shape_ok(s) -> bool:
    return (isinstance(s, list) and len(s) == 3 and isinstance(s[0], list) and 1 <= len(s[0]) <= 6
          and type(s[1]) is int and 100 <= s[1] <= 599
          and isinstance(s[2], list) and len(s[2]) <= 10 and all(e in EFFECTS for e in s[2])
          and all(isinstance(t, list) and len(t) == 3 and _role(t[0]) and t[1] in OPS and _right(t[2])
                  for t in s[0]))


def library(snapshot: dict) -> Counter:
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("library", []), list):
        raise HostedError("the mind version is not in FlintAM's format")
    lib: Counter = Counter()
    for item in snapshot.get("library", []):
        # one bad item is skipped, so it can't spoil the whole mind version
        if not isinstance(item, dict) or type(item.get("systems")) is not int:
            continue
        try:
            lib[shape_from_json(item.get("shape"))] = item["systems"]
        except HostedError:
            continue
    return lib


def pinned(config: Path) -> str | None:
    v = tomllib.loads(config.read_text()).get("mind", {}).get("version")
    return v if isinstance(v, str) else None


def pin(config: Path, version: str) -> None:
    if not VERSION.match(version):
        raise HostedError(f"not a mind version: {version!r}")
    text = config.read_text()
    if pinned(config) is not None:
        text = re.sub(r'(?ms)(^\[mind\]\s*$.*?^version\s*=\s*)"[^"]+"', rf'\1"{version}"', text, count=1)
    else:
        text = text.rstrip("\n") + f'\n\n[mind]\nversion = "{version}"\n'
    config.write_text(text)


def latest(hosted: Hosted) -> str | None:
    v = newest(hosted)
    return v["id"] if v else None


def newest(hosted: Hosted) -> dict | None:
    """The latest version's id and public number."""
    rows = hosted.read("mind_versions", {"select": "id,number", "order": "created.desc", "limit": "1"})
    return rows[0] if rows else None


def cached(cache: Path, wanted: str) -> str:
    """Offline: the id of the cached version `wanted` names (an id, or a number such as 0.1)."""
    if VERSION.match(wanted) or not NUMBER.match(wanted):
        return wanted
    for path in sorted(cache.glob("m*.json")):
        try:
            snap = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(snap, dict) and snap.get("number") == wanted.lstrip("v") and VERSION.match(str(snap.get("id"))):
            return snap["id"]
    return wanted


def resolve(hosted: Hosted, wanted: str | None) -> str | None:
    """The id of the version `wanted` names (an id or a number such as 0.1), or of the latest."""
    if wanted is None:
        return latest(hosted)
    if VERSION.match(wanted):
        return wanted
    if not NUMBER.match(wanted):
        raise HostedError(f"not a mind version: {wanted!r} (a number such as 0.1)")
    rows = hosted.read("mind_versions", {"select": "id", "number": f"eq.{wanted.lstrip('v')}"})
    if not rows:
        raise HostedError(f"no mind version {wanted}")
    return rows[0]["id"]


def label(snap: dict) -> str:
    n = snap.get("number")
    return f"v{n}" if isinstance(n, str) and NUMBER.match(n) else str(snap.get("id"))


def private(config: Path) -> bool:
    """A project that keeps its rule shapes to itself: [mind] private = true."""
    return tomllib.loads(config.read_text()).get("mind", {}).get("private") is True


def spec_hash(doc: dict) -> str:
    """The same API's OpenAPI document gives the same hash wherever it is served:
    its servers (addresses) are left out."""
    body = {k: v for k, v in doc.items() if k not in ("servers", "host", "basePath", "schemes")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def public_system(hosted: Hosted, digest: str) -> dict | None:
    """The newest public system the mind learned from this OpenAPI document, if any."""
    rows = hosted.read("mind_systems", {"select": "name,source,rules,cases,version",
                                        "spec_hash": f"eq.{digest}", "order": "created.desc",
                                        "limit": "1"})
    if not rows:
        return None
    r = rows[0]
    if not isinstance(r.get("rules"), str) or not isinstance(r.get("name"), str):
        raise HostedError("the mind's public system is not in FlintAM's format")
    return r


def reachable() -> Hosted | None:
    """The hosted mind to read from, signed in or not; None when turned off."""
    if os.environ.get("FLINT_HOSTED") == "off":
        return None
    from flint.hosted import session
    from flint.hosted.client import HostedError
    try:
        return session.load(Hosted()) or Hosted()
    except HostedError:  # an expired sign-in: the mind is public, so read it signed out
        return Hosted()


def fetch(hosted: Hosted | None, version: str, cache: Path) -> dict:
    """The snapshot of `version`, from the cache or else the hosted mind."""
    if not VERSION.match(version):
        raise HostedError(f"not a mind version: {version!r}")
    path = cache / f"{version}.json"
    if path.exists():
        snap = json.loads(path.read_text())
    else:
        if hosted is None:
            raise HostedError(f"mind {version} isn't cached here: sign in once to fetch it")
        rows = hosted.read("mind_versions", {"select": "id,number,engine,library", "id": f"eq.{version}"})
        if not rows:
            raise HostedError(f"no mind version {version}")
        snap = rows[0]
        library(snap)  # check before caching
        cache.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(snap))
    library(snap)
    return snap
