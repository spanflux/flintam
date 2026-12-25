"""`flint mcp`: the MCP server over stdio."""

import io
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from flint.tool.commands import _slow_note
from flint.tool.mcp import TOOLS, call_tool, handle, serve

ROOT = Path(__file__).resolve().parents[2]
SHOP = ROOT / "src" / "flint" / "bench" / "services" / "shop"


def _rpc(method, params=None, mid=1):
    return {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}


def test_initialize_answers_the_version_asked_and_names_flint():
    r = handle(_rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "t", "version": "0"}}))
    assert r["result"]["protocolVersion"] == "2025-06-18"
    assert r["result"]["serverInfo"]["name"] == "flint"
    assert "tools" in r["result"]["capabilities"]
    unknown = handle(_rpc("initialize", {"protocolVersion": "1999-01-01"}))
    assert unknown["result"]["protocolVersion"] == "2025-11-25"


def test_notifications_get_no_answer_and_unknown_methods_an_error():
    assert handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert handle(_rpc("nope"))["error"]["code"] == -32601
    assert handle(_rpc("ping"))["result"] == {}


def test_tools_list_has_the_five_tools_with_schemas():
    tools = handle(_rpc("tools/list"))["result"]["tools"]
    assert [t["name"] for t in tools] == ["learn", "rules", "why", "what_if", "diff"]
    for t in tools:
        assert t["description"] and t["inputSchema"]["type"] == "object"
        assert t["annotations"]["openWorldHint"] is (t["name"] == "learn")
    read_only = {t["name"] for t in tools if t["annotations"]["readOnlyHint"]}
    assert read_only == {"rules", "what_if"}


def test_serve_reads_lines_and_writes_one_answer_each():
    lines = [json.dumps(_rpc("initialize", {"protocolVersion": "2025-06-18"}, 1)),
             json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
             "not json",
             json.dumps(_rpc("tools/list", mid=2))]
    out = io.StringIO()
    serve(io.StringIO("\n".join(lines) + "\n"), out)
    answers = [json.loads(l) for l in out.getvalue().splitlines()]
    assert [a.get("id") for a in answers] == [1, None, 2]
    assert answers[1]["error"]["code"] == -32700


def test_a_value_never_becomes_a_flag():
    is_error, text = call_tool("learn", {"target": "--allow-host=api.example.com"})
    assert is_error and "dash" in text


def test_learn_refuses_a_production_host():
    is_error, text = call_tool("learn", {"target": "https://api.example.com",
                                         "reset": "POST /__reset"})
    assert is_error and "--allow-host" in text  # the CLI's sandbox message; the tool can't pass it
    assert "Only the user can allow it" in text and "To do it anyway" not in text


def test_learn_rules_why_and_what_if_on_the_sample_shop(tmp_path, monkeypatch):
    from flint.bench.services.shop.app import make_server
    server = make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.chdir(tmp_path)
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        is_error, text = call_tool("learn", {"target": url, "spec": str(SHOP / "openapi.json"),
                                             "reset": "POST /__reset", "max_calls": 400})
        assert not is_error, text
        assert "Learned" in text and "Try 1" not in text
        is_error, rules = call_tool("rules", {"folder": "flint-shop"})
        assert not is_error and "call pay" in rules
        is_error, text = call_tool("what_if", {
            "folder": "flint-shop",
            "change": "cancel: case o.status = shipped -> 200, o.status = cancelled"})
        assert not is_error, text
    finally:
        server.shutdown()


def test_rules_without_a_learned_service_says_what_to_do(tmp_path):
    is_error, text = call_tool("rules", {"folder": str(tmp_path)})
    assert is_error and "learn" in text


def test_flint_mcp_speaks_over_stdio():
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    messages = [_rpc("initialize", {"protocolVersion": "2025-06-18"}, 1),
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                _rpc("tools/list", mid=2)]
    proc = subprocess.run([sys.executable, "-m", "flint.cli", "mcp"],
                          input="".join(json.dumps(m) + "\n" for m in messages),
                          capture_output=True, text=True, timeout=60, env=env)
    answers = [json.loads(l) for l in proc.stdout.splitlines()]
    assert [a["id"] for a in answers] == [1, 2]
    assert len(answers[1]["result"]["tools"]) == len(TOOLS)


def test_a_reset_command_that_prints_never_reaches_the_protocol_stream(tmp_path):
    """A cmd: reset inherits no stdout: what it prints (docker compose's progress, an
    echo) would otherwise land between the JSON-RPC answers and break the client."""
    from flint.bench.services.shop.app import make_server
    server = make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "FLINT_HOSTED": "off"}
        messages = [_rpc("initialize", {"protocolVersion": "2025-06-18"}, 1),
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    _rpc("tools/call", {"name": "learn", "arguments": {
                        "target": url, "spec": str(SHOP / "openapi.json"),
                        "reset": "echo RESET-NOISE", "max_calls": 30}}, 2)]
        proc = subprocess.run([sys.executable, "-m", "flint.cli", "mcp"], cwd=tmp_path,
                              input="".join(json.dumps(m) + "\n" for m in messages),
                              capture_output=True, text=True, timeout=300, env=env)
    finally:
        server.shutdown()
    assert "RESET-NOISE" not in proc.stdout
    answers = [json.loads(l) for l in proc.stdout.splitlines()]
    assert [a["id"] for a in answers] == [1, 2]
    assert answers[1]["result"]["isError"] is False and "Learned" in answers[1]["result"]["content"][0]["text"]


def test_learn_is_marked_destructive_and_open_world_and_its_reset_says_it_runs_here():
    learn = next(t for t in TOOLS if t["name"] == "learn")
    assert learn["annotations"]["destructiveHint"] is True and learn["annotations"]["openWorldHint"] is True
    assert "shell command, which runs on this machine" in learn["inputSchema"]["properties"]["reset"]["description"]


def test_learn_passes_private_and_local_on(monkeypatch):
    import flint.tool.mcp as mcp
    seen = []
    monkeypatch.setattr(mcp, "_run", lambda argv: (seen.append(argv), (0, "Learned"))[1])
    props = next(t for t in TOOLS if t["name"] == "learn")["inputSchema"]["properties"]
    assert props["private"]["type"] == props["local"]["type"] == "boolean"
    call_tool("learn", {"target": "http://localhost:1", "private": True, "local": True})
    call_tool("learn", {"target": "http://localhost:1", "private": False, "local": False, "fresh": False})
    assert seen[0][-2:] == ["--private", "--local"] and "--fresh" not in seen[0]
    assert not {"--private", "--local", "--fresh"} & set(seen[1])


def test_diff_tells_an_agent_which_try_matches_only_slowly(monkeypatch):
    """Lines that start with a try's number are progress, and dropped. This one is a finding."""
    for slow in ([130], [130, 141]):
        out = f"All 302 recorded tries match: the rules stand.\n{_slow_note(slow)}\n"
        monkeypatch.setattr("flint.tool.mcp._run", lambda argv: (0, out))
        assert call_tool("diff", {}) == (False, out.strip())


def test_an_unknown_tool_is_a_protocol_error():
    r = handle(_rpc("tools/call", {"name": "status", "arguments": {}}))
    assert r["error"]["code"] == -32602
    assert "status" in r["error"]["message"]
