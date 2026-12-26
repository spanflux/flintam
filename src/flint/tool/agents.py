"""Setup for coding agents: the guidance Flint adds to AGENTS.md for Codex, and its MCP server
in the project's `.codex/config.toml`."""
from __future__ import annotations

from pathlib import Path

BEGIN = "<!-- flint -->"
END = "<!-- /flint -->"

GUIDANCE = """\
## FlintAM

FlintAM tries a service in a sandbox, learns its rules, and writes them to `behaviour.flint`.
Every rule comes with the experiments behind it.

- Before you write code that calls a service, check for a `behaviour.flint` next to its
  `flint.toml`. If it exists, read it first.
- When a call behaves in a way you did not expect, run `flint why` on it, with the try number
  from `behaviour.evidence.jsonl`, or `--calls FILE`.
- To learn a service, run `flint learn FOLDER`, where FOLDER holds its `flint.toml`, or
  `flint learn http://localhost:3000 --reset "..."` the first time. Ask the user for the reset.
- The same commands are tools of the `flint` MCP server: learn, rules, why, what_if and diff.
- Before you change a rule of the service, run `flint what-if` with the change. It makes no calls.
  Write the change in the rule language, not in words, for example `flint what-if "cancel: case o.status = shipped -> 200, o.status = cancelled"`.
  To change an existing case, give the same tests it has; a case with new tests is added
  before the others, and FlintAM says so.
- In CI, or after the service changed, run `flint diff`.
- Show the user the surprises FlintAM reports.
- Never run `flint learn` against a host the user has not named.
- Never pass `--allow-host` on your own. Only the user decides that.
- FlintAM remembers what it learned in `behaviour.flint` and `behaviour.evidence.jsonl` and
  checks it first on the next `flint learn`. Use `--fresh` only when the user asks to start over.
- If the user signed in with `flint login`, `flint learn` also loads and saves that memory on
  the FlintAM mind; `--local` keeps a run off it.
- `flint login`, `flint share` and `flint forget` ask the user to type a code or `yes`. Let the
  user run them. Run `flint share` only when the user asks; it can't be taken back.
"""


MCP_TABLE = "[mcp_servers.flint]"
# Codex stops a tool call after 60 s by default; learning a real service takes minutes
MCP_TIMEOUTS = {"startup_timeout_sec": "30", "tool_timeout_sec": "900"}
MCP_BLOCK = (f'{MCP_TABLE}\ncommand = "flint"\nargs = ["mcp"]\n'
             + "".join(f"{k} = {v}\n" for k, v in MCP_TIMEOUTS.items()))


def init_codex_mcp(folder: Path) -> Path:
    """Add Flint's MCP server to `.codex/config.toml` in `folder`, once. Returns the file.
    An existing `[mcp_servers.flint]` table is left as the person wrote it, except that
    a timeout it lacks is added."""
    path = Path(folder) / ".codex" / "config.toml"
    text = path.read_text() if path.exists() else ""
    if MCP_TABLE not in text:
        new = text + ("\n" if text and not text.endswith("\n\n") else "") + MCP_BLOCK
    else:
        new = _add_timeouts(text)
    if new != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new)
    return path


def _add_timeouts(text: str) -> str:
    lines = text.splitlines(keepends=True)
    start = next(i for i, l in enumerate(lines) if l.strip() == MCP_TABLE)
    stop = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    while stop - 1 > start and not lines[stop - 1].strip():  # after the table's last key
        stop -= 1
    have = {l.split("=", 1)[0].strip() for l in lines[start + 1:stop] if "=" in l}
    missing = [f"{k} = {v}\n" for k, v in MCP_TIMEOUTS.items() if k not in have]
    if not missing:
        return text
    if stop > 0 and not lines[stop - 1].endswith("\n"):
        lines[stop - 1] += "\n"
    return "".join(lines[:stop] + missing + lines[stop:])


def init_codex(folder: Path) -> Path:
    """Add the Flint guidance to AGENTS.md in `folder`, once. Returns the file."""
    path = Path(folder) / "AGENTS.md"
    text = path.read_text() if path.exists() else ""
    block = f"{BEGIN}\n{GUIDANCE}{END}\n"
    if BEGIN in text or END in text:
        start = text.find(BEGIN)
        stop = text.find(END, start + 1) if start >= 0 else -1
        if start < 0 or stop < 0:
            raise ValueError(f"{path} has a FlintAM marker without its pair; fix or remove "
                             f"the {BEGIN} and {END} lines, then run this again")
        stop += len(END)
        new = text[:start] + block.rstrip("\n") + text[stop:]
    else:
        new = text + ("\n" if text and not text.endswith("\n\n") else "") + block
    if new != text:
        path.write_text(new)
    return path
