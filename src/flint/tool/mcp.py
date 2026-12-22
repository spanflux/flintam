"""`flint mcp`: Flint as an MCP server, so any coding agent can call it.

The Model Context Protocol over stdio is JSON-RPC 2.0, one message per line.
This server needs nothing beyond the standard library. Each tool runs the
same code as the matching `flint` command, in the folder the agent started
the server in, with the same sandbox: an agent can never name a host that is
not local or staging (there is no --allow-host here), and no tool asks a
question, since stdin belongs to the protocol.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
from pathlib import Path

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_TEXT = 12_000  # characters of command output a tool returns

_FOLDER = {"type": "string", "description": "The service's folder (holding flint.toml) or its "
                                            "flint.toml. Default: the current folder."}

TOOLS = [
    {
        "name": "learn",
        "description": (
            "Learn how a service behaves by trying it in a sandbox, and write its rules to "
            "behaviour.flint, each with the experiments behind it. Give a local or staging address "
            "(http://localhost:3000) with a reset, or a folder that already holds a flint.toml. "
            "Only use an address the user named. Reports the rules learned and the surprises: calls "
            "that did not behave as expected, often bugs."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "A local or staging address such as "
                           "http://localhost:3000, or a folder holding flint.toml."},
                "reset": {"type": "string", "description": "With an address, the first time: how to "
                          "put the service back to its start between tries: \"POST /path\", or a "
                          "shell command, which runs on this machine. Ask the user; never invent one "
                          "that deletes data."},
                "spec": {"type": "string", "description": "The OpenAPI document (JSON file), if "
                         "FlintAM can't find it at the address."},
                "name": {"type": "string", "description": "The service's name."},
                "token_env": {"type": "string", "description": "The environment variable that holds "
                              "an API token."},
                "auth_scheme": {"type": "string", "description": "How the token is sent: Bearer "
                                "(default) or token."},
                "max_calls": {"type": "integer", "description": "The call budget (default 1000)."},
                "fresh": {"type": "boolean", "description": "Start from nothing, ignoring memory. "
                          "Only when the user asks."},
                "private": {"type": "boolean", "description": "Don't share this run's rule shapes "
                            "with the FlintAM mind."},
                "local": {"type": "boolean", "description": "Keep memory on this machine for this "
                          "run, even when signed in."},
            },
            "required": ["target"],
        },
    },
    {
        "name": "rules",
        "description": ("Read the rules FlintAM learned for a service (behaviour.flint): what each "
                        "call answers and what it changes, and the surprises. Read this before "
                        "writing code that calls the service."),
        "inputSchema": {"type": "object", "properties": {"folder": _FOLDER}},
    },
    {
        "name": "why",
        "description": ("Explain why a call answered as it did: reproduce a recorded try, shorten "
                        "it to the fewest calls, and name the rule behind it. Use the try number a "
                        "surprise gives."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "try_number": {"type": "integer", "description": "A try number from the evidence, "
                               "as a surprise gives it."},
                "expect": {"type": "integer", "description": "The answer code that is the failure "
                           "(default: the recorded one)."},
                "folder": _FOLDER,
            },
            "required": ["try_number"],
        },
    },
    {
        "name": "what_if",
        "description": (
            "Show what else would change if one rule of the service changed, using the learned "
            "model only; no calls are made. Write the change in the rule language, for example "
            "\"cancel: case o.status = shipped -> 200, o.status = cancelled\"."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "change": {"type": "string", "description": "The changed case, in the rule language."},
                "depth": {"type": "integer", "description": "Calls from the start to search "
                          "(default 4)."},
                "folder": _FOLDER,
            },
            "required": ["change"],
        },
    },
    {
        "name": "diff",
        "description": ("Replay the recorded experiments against the service and show which rules "
                        "changed since behaviour.flint was written. Use after changing the "
                        "service's code."),
        "inputSchema": {"type": "object", "properties": {"folder": _FOLDER}},
    },
]


# Hints for the agent's approval prompts. learn and diff make calls to the user's own local
# or staging service and write files beside it; rules, why and what_if don't change anything
# (why replays calls, which a reset undoes, so it is not marked read-only). learn is marked
# destructive and open-world: its reset may be any command, run on this machine, and a run
# reads the hosted FlintAM mind and may share rule shapes with it.
_HINTS = {
    "learn": {"title": "Learn a service", "readOnlyHint": False, "destructiveHint": True,
              "openWorldHint": True},
    "rules": {"title": "Read learned rules", "readOnlyHint": True, "openWorldHint": False},
    "why": {"title": "Explain a call", "readOnlyHint": False, "destructiveHint": False,
            "openWorldHint": False},
    "what_if": {"title": "Imagine a rule change", "readOnlyHint": True, "openWorldHint": False},
    "diff": {"title": "Show changed rules", "readOnlyHint": False, "destructiveHint": False,
             "openWorldHint": False},
}
for _tool in TOOLS:
    _tool["annotations"] = _HINTS[_tool["name"]]


def _short(text: str) -> str:
    """The command's output without the try-by-try narration, cut to MAX_TEXT."""
    lines = [l for l in text.splitlines()
             if not re.match(r"(Try \d+|Guess:|  try \d+)", l)]
    text = "\n".join(lines).strip()
    if len(text) > MAX_TEXT:
        text = "…\n" + text[-MAX_TEXT:]
    return text


def _run(argv: list[str]) -> tuple[int, str]:
    from flint.cli import main
    out = io.StringIO()
    stdin = sys.stdin
    sys.stdin = io.StringIO("")  # nothing may read the protocol's stdin
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = main(argv)
            except SystemExit as e:  # argparse
                code = e.code if isinstance(e.code, int) else 2
    finally:
        sys.stdin = stdin
    return code, out.getvalue()


def _folder_args(args: dict) -> list[str]:
    return ["--config", str(args["folder"])] if args.get("folder") else []


def call_tool(name: str, args: dict) -> tuple[bool, str]:
    """(is_error, text) for one tool call."""
    for key, value in args.items():  # a value may never turn into a flag, such as --allow-host
        if isinstance(value, str) and value.lstrip().startswith("-"):
            return True, f"{key} can't start with a dash"
    if name == "learn":
        target = str(args.get("target", "")).strip()
        if not target:
            return True, "learn needs a target: a local address or a folder holding flint.toml"
        argv = ["learn", target]
        for key, flag in (("reset", "--reset"), ("spec", "--spec"), ("name", "--name"),
                          ("token_env", "--token-env"), ("auth_scheme", "--auth-scheme"),
                          ("max_calls", "--max-calls")):
            if args.get(key) not in (None, ""):
                argv += [flag, str(args[key])]
        for key, flag in (("fresh", "--fresh"), ("private", "--private"), ("local", "--local")):
            if args.get(key) is True:
                argv.append(flag)
    elif name == "rules":
        folder = Path(args.get("folder") or ".")
        folder = folder.parent if folder.name == "flint.toml" else folder
        path = folder / "behaviour.flint"
        if not path.is_file():
            return True, f"no behaviour.flint in {folder}; run the learn tool first"
        return False, _short(path.read_text())
    elif name == "why":
        argv = ["why", str(int(args["try_number"]))] + _folder_args(args)
        if args.get("expect") is not None:
            argv += ["--expect", str(int(args["expect"]))]
    elif name == "what_if":
        argv = ["what-if", str(args["change"])] + _folder_args(args)
        if args.get("depth") is not None:
            argv += ["--depth", str(int(args["depth"]))]
    elif name == "diff":
        argv = ["diff"] + _folder_args(args)
    else:
        return True, f"no tool named {name}"
    code, text = _run(argv)
    # the agent can't pass --allow-host, so the refusal says who can
    text = re.sub(r"To do it anyway, name it on the command line with --allow-host (\S+)\.",
                  r"Only the user can allow it, on the command line with --allow-host \1.", text)
    # learn answers 1 when it found crashes or stopped early: still a result worth reading
    return code not in (0, 1), _short(text) or f"flint {argv[0]} ended with code {code}"


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("flint-am")
    except PackageNotFoundError:
        return "0"


def handle(message: dict) -> dict | None:
    """The response to one JSON-RPC message, or None for a notification."""
    method, mid = message.get("method"), message.get("id")
    if mid is None:
        return None
    params = message.get("params") or {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "flint", "title": "FlintAM", "version": _version()},
            "instructions": ("FlintAM learns how a service behaves by trying it in a sandbox. Call "
                             "rules before writing code against a service that has behaviour.flint; "
                             "why on a surprise; what_if before changing a rule. Run learn only on "
                             "an address the user named."),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name", "")
        if name not in {t["name"] for t in TOOLS}:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": f"no tool named {name}"}}
        try:
            is_error, text = call_tool(name, params.get("arguments") or {})
        except (KeyError, ValueError, TypeError) as e:
            is_error, text = True, f"{name}: {e}"
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = handle(message) if isinstance(message, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0


def cmd_mcp(args) -> int:
    return serve()
