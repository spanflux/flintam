"""An adapter that experiments on a service over HTTP."""

from __future__ import annotations

import http.client
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.request
from urllib.parse import quote

from flint.adapters.base import AdapterError, NoAnswer, Refused, Unreadable
from flint.adapters.config import CallConfig, ConfigError, ServiceConfig, split_request
from flint.adapters.sandbox import SandboxError, allowed_call, check_host
from flint.records.schema import Call, Outcome, Ref, Schema, Value

TIMEOUT = 10  # seconds
NO_ANSWER = (OSError, ValueError, http.client.HTTPException)  # unreachable, timed out, broken off
PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the answer's status code is the outcome."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def check_match(config: ServiceConfig, schema: Schema) -> None:
    """Raise ConfigError, naming the call or record, when the config and the schema
    disagree. Runs before any request is sent."""
    sig_names = {c.name for c in schema.calls}
    for sig in schema.calls:
        if sig.name not in config.calls:
            raise ConfigError(f"call {sig.name} is in the schema but has no entry in flint.toml")
    for name, cc in config.calls.items():
        if name not in sig_names:
            raise ConfigError(f"call {name} is in flint.toml but not in the schema")
        sig = schema.call(name)
        params = {p.name for p in sig.params}
        bound = set(PLACEHOLDER.findall(cc.path)) | {v.strip("[]") for v in cc.body.values()}
        for arg in sorted(bound - params):
            raise ConfigError(f"call {name}: flint.toml uses argument {arg}, which the schema doesn't have")
        for p in sig.params:
            if p.name not in bound:
                raise ConfigError(f"call {name}: argument {p.name} is in neither the path nor the body")
        if cc.creates is not None and cc.creates not in {r.name for r in schema.records}:
            raise ConfigError(f"call {name}: creates {cc.creates}, which the schema doesn't have")
    record_names = {r.name for r in schema.records}
    for rtype in record_names:
        if rtype not in config.records and not _users_from_tokens(config, schema, rtype):
            raise ConfigError(f"record {rtype} is in the schema but has no read and list in flint.toml")
    for rtype in config.records:
        if rtype not in record_names:
            raise ConfigError(f"record {rtype} is in flint.toml but not in the schema")


def _users_from_tokens(config: ServiceConfig, schema: Schema, rtype: str) -> bool:
    """True when the users are the ones the tokens name: a `user` record with no read and
    list, holding only one-word fields. Many services can't read a user by id."""
    if rtype != "user" or rtype in config.records or not config.tokens:
        return False
    return all(f.kind == "word" and (len(f.words) == 1 or f.name == "role" and _roles_fit(config, f))
               for f in schema.record(rtype).fields)


def _roles_fit(config: ServiceConfig, field) -> bool:
    """[identity] roles gives every token's user one of the role field's words."""
    return all(config.roles.get(u) in field.words for u in config.tokens)


def check_allowed(config: ServiceConfig) -> None:
    """Raise ConfigError, before any request, when a read template doesn't hold
    exactly `{id}`, or when a configured call, read or list is outside `allow`
    (placeholders filled with 1), naming every one of them."""
    for rtype, rc in config.records.items():
        _, template = split_request(rc.read, f"record {rtype} read")
        if PLACEHOLDER.findall(template) != ["id"]:
            raise ConfigError(f"record {rtype}: read {rc.read!r} must hold {{id}} once, and no "
                              f"other placeholder")
    outside = []
    for name, cc in config.calls.items():
        if not allowed_call(cc.method, PLACEHOLDER.sub("1", cc.path), config.allow):
            outside.append(f"call {name} ({cc.method} {cc.path})")
    for rtype, rc in config.records.items():
        for what, text in (("read", rc.read), ("list", rc.list)):
            method, path = split_request(text, f"record {rtype} {what}")
            if not allowed_call(method, PLACEHOLDER.sub("1", path), config.allow):
                outside.append(f"record {rtype} {what} ({text})")
    if outside:
        raise ConfigError("not in the allow list of flint.toml, so FlintAM can't make them: "
                          + "; ".join(outside) + ". Add allow patterns for them, or leave them out.")


READY_WAIT = 120.0  # seconds a service may take to come back after a reset command


def wait_ready(base: str, timeout: float) -> bool:
    """True once anything answers HTTP at `base` (any status), False after `timeout` seconds.
    A container restarted by a reset command takes a while to listen again."""
    import time
    end = time.monotonic() + timeout
    while True:
        try:
            with _OPENER.open(urllib.request.Request(base, method="GET"), timeout=2):
                return True
        except urllib.error.HTTPError:
            return True
        except NO_ANSWER:
            if time.monotonic() >= end:
                return False
            time.sleep(0.25)


# Set by the web app to send calls another way: (method, url, headers, body) -> (code, body).
TRANSPORT = None


class HttpAdapter:
    def __init__(self, config: ServiceConfig, schema: Schema, allow_hosts: set[str] = frozenset()):
        check_host(config.base, set(allow_hosts))
        if not config.reset.strip() or config.reset.strip() == "cmd:":
            raise ConfigError(
                "flint.toml has no reset: FlintAM needs a way to put the service back to its start "
                "(reset = \"POST /__reset\" or reset = \"cmd: ...\")")
        if not config.reset.startswith("cmd:"):
            split_request(config.reset, "reset")
        check_match(config, schema)
        check_allowed(config)
        for user, env in config.tokens.items():
            if not os.environ.get(env):
                raise ConfigError(f"the token for user {user} is read from ${env}, which is not set")
        self.config = config
        self.schema = schema
        self.calls_made = 0
        self.resets = 0
        self._shown: dict[str, set[str]] = {}  # type -> the fields that some record of it had, empty or not

    # ------------------------------------------------------------- requests

    def _auth(self, user: int | None) -> dict[str, str]:
        if user is None:
            return {}
        env = self.config.tokens.get(user)
        if env is not None and self.config.token_header:
            return {self.config.token_header: os.environ[env]}  # X-Api-Key and the like
        if env is not None:
            return {"Authorization": f"{self.config.scheme} {os.environ[env]}"}
        if self.config.identity_header:
            return {self.config.identity_header: str(user)}
        return {}

    def _send(self, method: str, path: str, body: dict | None, user: int | None,
              check: bool = True) -> tuple[int, Value | dict | list]:
        code, raw = self._answer(method, path, body, user, check)
        return code, _json_or_none(raw)

    def _answer(self, method: str, path: str, body: dict | None, user: int | None,
                check: bool = True) -> tuple[int, bytes]:
        if check and not allowed_call(method, path, self.config.allow):
            raise SandboxError(f"{method} {path} is not in the allow list of flint.toml, so it is not sent")
        data = None if body is None else json.dumps(body).encode()
        if TRANSPORT is not None:  # the browser's fetch, or an in-process sample
            headers = {"Accept": "application/json", **self._auth(user)}
            if data is not None:
                headers["Content-Type"] = "application/json"
            try:
                code, raw = TRANSPORT(method, self.config.base + path, headers, data)
            except (OSError, ValueError) as e:
                raise NoAnswer(f"{method} {path}: no answer from {self.config.base} ({type(e).__name__})") from None
            return code, raw
        request = urllib.request.Request(self.config.base + path, data=data, method=method)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        for key, value in self._auth(user).items():
            request.add_header(key, value)
        try:
            try:
                with _OPENER.open(request, timeout=TIMEOUT) as response:
                    code, raw = response.status, response.read()
            except urllib.error.HTTPError as e:
                code, raw = e.code, e.read()
        except NO_ANSWER as e:
            raise NoAnswer(f"{method} {path}: no answer from {self.config.base} ({type(e).__name__})") from None
        return code, raw

    def _path(self, template: str, values: dict[str, Value]) -> str:
        return PLACEHOLDER.sub(lambda m: quote(str(values[m.group(1)]), safe=""), template)

    # -------------------------------------------------------------- adapter

    def reset(self) -> None:
        self.resets += 1
        if self.config.reset.startswith("cmd:"):
            try:  # no shell: a command that chains others says so itself, as `sh -c '...'`
                # never this process's stdin or stdout: under `flint mcp` both carry the protocol
                subprocess.run(shlex.split(self.config.reset[4:]), check=True, cwd=self.config.folder,
                               stdin=subprocess.DEVNULL, stdout=_to_stderr())
            except (OSError, subprocess.CalledProcessError) as e:
                raise AdapterError(f"the reset command failed ({e})") from None
            if TRANSPORT is None and not wait_ready(self.config.base, READY_WAIT):
                raise NoAnswer(f"the service at {self.config.base} didn't answer within "
                               f"{READY_WAIT:.0f} s of the reset command")
            return
        method, path = split_request(self.config.reset, "reset")
        code, _ = self._send(method, path, None if method == "GET" else {}, None, check=False)
        if not 200 <= code < 300:
            raise Refused(f"reset answered {code}", code)

    def call(self, c: Call) -> Outcome:
        self.calls_made += 1
        cc: CallConfig = self.config.calls[c.name]
        values = dict(c.args)
        path = self._path(cc.path, values)
        body = {key: _arg(values, arg) for key, arg in cc.body.items()} if cc.body else None
        if body is None and (cc.fixed or cc.method in ("POST", "PUT", "PATCH")):
            body = {}
        if cc.fixed:
            # "{n}" in a fixed text is a number new for every call: emails and names that
            # must be unique, such as "flint{n}@example.com"
            fixed = {k: v.replace("{n}", str(self.calls_made)) if isinstance(v, str) else v
                     for k, v in cc.fixed.items()}
            body = {**fixed, **body}
        code, payload = self._send(cc.method, path, _nest(body), c.caller)
        created = None
        payload = _the_record(payload)
        if cc.creates and 200 <= code < 300 and isinstance(payload, dict):
            rc = self.config.records.get(cc.creates)
            ident = payload.get(rc.key if rc else "id")
            if isinstance(ident, int) and not isinstance(ident, bool):
                created = (cc.creates, ident)
        return Outcome(code, payload, created)

    def read(self, ref: Ref) -> dict[str, Value] | None:
        rtype, ident = ref
        if _users_from_tokens(self.config, self.schema, rtype):
            if ident not in self.config.tokens:
                return None
            return {f.name: self.config.roles[ident] if len(f.words) > 1 else f.words[0]
                    for f in self.schema.record(rtype).fields}
        method, template = split_request(self.config.records[rtype].read, f"record {rtype} read")
        for reader in self._readers():
            self.calls_made += 1
            code, payload = self._send(method, self._path(template, {"id": ident}), None, reader)
            if code not in (401, 403, 404):  # gone, or hidden from this reader: try the next
                break
        else:
            return None
        if not 200 <= code < 300:
            raise Unreadable(f"reading {rtype} {ident} answered {code}", code)
        payload = _the_record(payload)
        if not isinstance(payload, dict):
            return None
        out: dict[str, Value] = {}
        shown = self._shown.setdefault(rtype, set())
        for f in self.schema.record(rtype).fields:
            if f.name in payload or f.kind == "ref" and f"{f.name}_id" in payload:
                shown.add(f.name)
            out[f.name] = _ref_id(payload, f.name) if f.kind == "ref" else payload.get(f.name)
            if f.kind == "int" and isinstance(out[f.name], dict) and type(out[f.name].get("id")) is int:
                out[f.name] = out[f.name]["id"]  # a status or type sent as {"id": 5, "name": ...}
            if out[f.name] is None and f.kind == "word" and len(f.words) == 1:
                out[f.name] = f.words[0]  # a field with one word the service doesn't send
            if f.kind == "bool" and type(out[f.name]) is int and out[f.name] in (0, 1):
                out[f.name] = bool(out[f.name])  # SQLite and MySQL send booleans as 0 and 1
        return out

    def missing_fields(self) -> list[tuple[str, str]]:
        """The fields, each with its type, that none of the records read so far had. One that can
        only be one word may be left out by the app."""
        return [(r.name, f.name) for r in self.schema.records if r.name in self._shown for f in r.fields
                if f.name not in self._shown[r.name] and not (f.kind == "word" and len(f.words) == 1)]

    def list(self, type: str) -> list[int]:
        if _users_from_tokens(self.config, self.schema, type):
            return sorted(self.config.tokens)
        method, path = split_request(self.config.records[type].list, f"record {type} list")
        ids: set[int] = set()
        for reader in self._readers():
            self.calls_made += 1
            code, raw = self._answer(method, path, None, reader)
            if not 200 <= code < 300:
                raise Unreadable(f"listing {type} answered {code}", code)
            payload = _json_or_none(raw)
            if payload is None and raw.strip() not in (b"", b"null"):  # a web page, say: not a list with nothing in it
                raise Unreadable(f"listing {type} answered {code}, but not in JSON", code)
            key = self.config.records[type].key
            ids.update(r[key] for r in _the_list(payload) or []
                       if isinstance(r, dict) and isinstance(r.get(key), int)
                       and not isinstance(r.get(key), bool))
        return sorted(ids)

    def _readers(self) -> list[int | None]:
        """Who reads and lists: the reader, then, when tokens name users, each of the others.
        A service that shows each user only their own records hides from one reader what
        another made; Flint's world holds every record some user can see."""
        others = [u for u in sorted(self.config.tokens) if u != self.config.reader]
        return [self.config.reader] + others


def _the_record(payload):
    """One record, unwrapped from `{"data": {...}}` or a like envelope with one key."""
    if isinstance(payload, dict) and "id" not in payload and len(payload) == 1:
        (key, inner), = payload.items()
        if isinstance(inner, dict) and (key in LIST_KEYS + ("item", "record", "result")
                                        or "id" in inner):
            return inner  # {"data": {...}}, or a root key as Redmine and Rails send
    return payload


def _nest(body):
    """A body with dotted keys nested: {"issue.subject": x} sends {"issue": {"subject": x}}."""
    if not isinstance(body, dict) or not any("." in k for k in body):
        return body
    out: dict = {}
    for key, v in body.items():
        *outer, last = key.split(".")
        at = out
        for part in outer:
            at = at.setdefault(part, {})
        at[last] = v
    return out


def _arg(values: dict, arg: str):
    """A body value: the argument, or, written `[name]`, a list holding just it."""
    if arg.startswith("[") and arg.endswith("]"):
        return [values[arg[1:-1]]]
    return values[arg]


def _ref_id(payload: dict, name: str):
    """A reference as `name_id`, or as `name` holding the id or an object with an id."""
    if payload.get(f"{name}_id") is not None:
        return payload[f"{name}_id"]
    value = payload.get(name)
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


LIST_KEYS = ("data", "results", "items", "records", "content", "entries")


def _the_list(payload, depth: int = 2):
    """The list of records in a list answer: a bare array, or one wrapped in an object
    (`{"data": [...]}`, listmonk's `{"data": {"results": [...]}}`, or an object's one list)."""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict) or depth == 0:
        return None
    for key in LIST_KEYS:
        if key in payload:
            found = _the_list(payload[key], depth - 1)
            if found is not None:
                return found
    lists = [v for v in payload.values() if isinstance(v, list)]
    return lists[0] if len(lists) == 1 else None


def _json_or_none(raw: bytes):
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _to_stderr():
    """Where a reset command's output goes: this process's real stderr, else nowhere."""
    try:
        return sys.__stderr__.fileno()
    except (AttributeError, OSError, ValueError):
        return subprocess.DEVNULL
