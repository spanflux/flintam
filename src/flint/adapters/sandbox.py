"""Where Flint may experiment: which hosts and which calls are allowed."""

from __future__ import annotations

from fnmatch import fnmatchcase
from urllib.parse import unquote, urlsplit

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
STAGING_LABELS = {"staging", "dev", "test", "qa", "sandbox", "preview"}


class SandboxError(ValueError):
    """The host or the call is outside the sandbox."""


def host_of(url: str) -> str:
    host = urlsplit(url if "//" in url else f"//{url}").hostname
    if not host:
        raise SandboxError(f"no host in {url!r}")
    return host.lower()


def is_sandbox_host(host: str) -> bool:
    if host in LOCAL_HOSTS or host.endswith(".localhost") or host.endswith(".test"):
        return True
    # a test label counts only below the registered name: not one of the last two labels
    return any(label in STAGING_LABELS for label in host.split(".")[:-2])


def check_host(url: str, allowed: set[str] = frozenset()) -> None:
    """Refuse a host that is neither local nor a staging name, unless named in `allowed`."""
    if urlsplit(url).scheme not in ("http", "https"):
        raise SandboxError(f"{url!r} is not an http or https address")
    host = host_of(url)
    if is_sandbox_host(host) or host in {h.lower() for h in allowed}:
        return
    raise SandboxError(
        f"{host} is not a local or staging host, so FlintAM will not experiment on it. "
        f"To do it anyway, name it on the command line with --allow-host {host}.")


def _segments_match(pattern: list[str], path: list[str]) -> bool:
    """`*` (or any glob) matches within one segment, `**` any number of
    segments, and a final `*` the rest of the path (one segment or more)."""
    if not pattern:
        return not path
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        return any(_segments_match(rest, path[i:]) for i in range(len(path) + 1))
    if head == "*" and not rest:
        return bool(path)
    return bool(path) and fnmatchcase(path[0], head) and _segments_match(rest, path[1:])


def _dot_segment(segment: str) -> bool:
    return unquote(segment) in (".", "..")


def allowed_call(method: str, path: str, patterns: list[str]) -> bool:
    """True when `METHOD /path` matches an allow pattern, segment by segment.
    A path with a `.` or `..` segment never matches. DELETE needs a pattern
    that names DELETE."""
    segments = path.split("?", 1)[0].split("/")[1:]
    if not path.startswith("/") or any(_dot_segment(s) for s in segments):
        return False
    for pattern in patterns:
        pmethod, _, ppath = pattern.strip().partition(" ")
        if method.upper() == "DELETE" and not pmethod.upper().startswith("DELETE"):
            continue
        if not fnmatchcase(method.upper(), pmethod.upper()) or not ppath.strip().startswith("/"):
            continue
        if _segments_match(ppath.strip().split("/")[1:], segments):
            return True
    return False
