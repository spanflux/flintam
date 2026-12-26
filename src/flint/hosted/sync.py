"""Keeping a system's memory in the hosted mind.

The memory of a system is its evidence file and its rules file. The hosted
mind keeps them as numbered versions. Before a run Flint takes the hosted
copy when it is newer than the one this folder last synced; if this folder
changed too, it keeps the local copy and says so. After a run it sends the
new copy. A marker in .flint/hosted.json remembers the last synced version.
Signed in, the system is found by its fingerprint; in CI, FLINT_TOKEN names it.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from flint.hosted import session
from flint.hosted.client import Hosted, HostedError
from flint.records.lang import parse
from flint.records.memory import read_memory

MARKER = Path(".flint") / "hosted.json"


@dataclass(frozen=True)
class Copy:
    version: int
    rules: str
    episodes: list  # the evidence file's lines, as objects


class Remote:
    """One system's memory in the hosted mind, signed in or by CI token."""

    def __init__(self, hosted: Hosted, system: str | None = None, token: str | None = None,
                 fp: str | None = None):
        self.hosted, self.system, self.token, self.fp = hosted, system, token, fp

    def latest(self) -> Copy | None:
        if self.token:
            rows = self.hosted.rpc("ci_memory", {"token": self.token, "fp": self.fp}, signed=False)
        else:
            rows = self.hosted.select("memories", {"select": "version,rules,episodes",
                                                   "system": f"eq.{self.system}",
                                                   "order": "version.desc", "limit": "1"})
        if not rows:
            return None
        r = rows[0]
        if type(r.get("version")) is not int or not isinstance(r.get("rules"), str) \
                or not isinstance(r.get("episodes"), list) \
                or not all(isinstance(e, dict) for e in r["episodes"]):
            raise HostedError("the hosted memory is not in FlintAM's format")
        return Copy(r["version"], r["rules"], r["episodes"])

    def remember(self, rules: str, episodes: list) -> int:
        if self.token:
            return int(self.hosted.rpc("ci_remember", {"token": self.token, "fp": self.fp,
                                                       "rules": rules, "episodes": episodes},
                                       signed=False))
        last = self.latest()
        v = (last.version if last else 0) + 1
        self.hosted.request("POST", "/rest/v1/memories", {"system": self.system, "version": v,
                                                          "rules": rules, "episodes": episodes})
        return v

    def save_texts(self, schema_text: str, config_text: str) -> None:
        """Keep the system's schema and settings with its memory, so the web app
        can ask and learn again. Signed in only; a CI token can't change them."""
        if self.token or not self.system:
            return
        self.hosted.request("PATCH", "/rest/v1/systems",
                            {"schema_text": schema_text, "config_text": config_text},
                            query={"id": f"eq.{self.system}"})


def connect(name: str, fp: str) -> Remote | None:
    """The hosted memory of this system, or None when not signed in."""
    if os.environ.get("FLINT_HOSTED") == "off":
        return None
    token = session.ci_token()
    if token:
        return Remote(Hosted(), token=token, fp=fp)
    h = session.load(Hosted())
    if h is None:
        return None
    from flint.hosted.commands import system_id
    return Remote(h, system=system_id(h, name, fp))


def _digest(folder: Path, evidence: str, rules: str) -> str:
    h = hashlib.sha256()
    for name in (evidence, rules):
        p = folder / name
        h.update(p.read_bytes() if p.is_file() else b"")
    return h.hexdigest()


def _marker(folder: Path) -> dict:
    p = folder / MARKER
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _mark(folder: Path, version: int, digest: str) -> None:
    p = folder / MARKER
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"version": version, "digest": digest}))


def pull(remote: Remote, folder: Path, evidence: str, rules: str) -> str:
    """Bring a newer hosted copy into the folder. Returns a line to print."""
    copy = remote.latest()
    mark = _marker(folder)
    have = mark.get("version", 0) if type(mark.get("version")) is int else 0
    if copy is None or copy.version <= have:
        return "Hosted memory: up to date." if copy else "Hosted memory: none yet for this system."
    local = _digest(folder, evidence, rules)
    empty = not (folder / evidence).exists() and not (folder / rules).exists()
    if not empty and mark.get("digest") != local:
        return (f"Hosted memory: version {copy.version} is newer, but this folder changed since "
                f"it last synced; keeping the local memory.")
    staged = folder / (evidence + ".hosted")
    staged.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in copy.episodes))
    try:
        read_memory(staged)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        staged.unlink()
        raise HostedError("the hosted memory is not in FlintAM's format") from None
    try:
        parse(copy.rules)
    except Exception:  # whatever the parser raises on text it can't read
        staged.unlink()
        raise HostedError("the hosted rules file is not in FlintAM's format") from None
    os.replace(staged, folder / evidence)
    (folder / rules).write_text(copy.rules)
    _mark(folder, copy.version, _digest(folder, evidence, rules))
    return f"Hosted memory: took version {copy.version}."


def push(remote: Remote, folder: Path, evidence: str, rules: str) -> str:
    last = remote.latest()
    mark = _marker(folder)
    have = mark.get("version", 0) if type(mark.get("version")) is int else 0
    if last is not None and last.version > have:
        return (f"Hosted memory: not saved: version {last.version} came from another machine "
                f"after this folder last synced. This folder's memory stays here; to take "
                f"version {last.version} instead, move {evidence} and {rules} out of this folder and run again.")
    episodes = [json.loads(line) for line in (folder / evidence).read_text().splitlines() if line.strip()]
    v = remote.remember((folder / rules).read_text(), episodes)
    _mark(folder, v, _digest(folder, evidence, rules))
    schema, config = folder / "schema.flint", folder / "flint.toml"
    if schema.is_file() and config.is_file() and hasattr(remote, "save_texts"):
        # flint.toml names token environment variables, never their values
        remote.save_texts(schema.read_text(), config.read_text())
    return f"Hosted memory: saved as version {v}."
