"""`flint goal`: say what should be true, and Flint thinks of a way and does it.

It needs a folder where `flint learn` has run. Thinking happens in the rules
learned from the evidence there; with `--think` that is all, and nothing is
sent anywhere. Otherwise the way is made for real, as `flint learn` makes its
tries: within `--max-calls`, on hosts it may experiment on, each try from a
reset. What it tried joins the evidence, and when that changed what it
believes, `behaviour.flint` is written again. Nothing goes to the hosted memory.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path

from flint.adapters.base import AdapterError
from flint.records.engine import step
from flint.records.experiment import domain
from flint.records.goal import (
    Goal,
    Pursuit,
    Thoughts,
    believes,
    not_seen_to_work,
    parse_goal,
    parse_records,
    pursue,
    think,
)
from flint.records.lang import format_case
from flint.records.memory import Memory, fingerprint, read_memory
from flint.records.mind import LearnResult, Surprise, _word
from flint.records.rules import World
from flint.records.schema import Call, Schema, State
from flint.tool.commands import EVIDENCE_NAME, RULES_NAME, _folder, _need, _service, call_text
from flint.tool.rulesfile import (
    _call_json,
    append_evidence,
    flint_version,
    read_evidence,
    read_rules,
    unchecked_line,
    write_rules,
)

LEARN_FIRST = "run flint learn first"


def cmd_goal(args) -> int:
    for name in ("steps", "thoughts"):
        if getattr(args, name) < 1:
            raise ValueError(f"--{name} needs at least 1")
    if args.think:
        folder, expects = _folder(args.config), ()
        schema = read_rules(_need(folder / RULES_NAME, LEARN_FIRST)).schema
    else:
        config, schema, expects, adapter = _service(args.config, args.allow_host)
        folder = config.folder
        _need(folder / RULES_NAME, LEARN_FIRST)
    goal = parse_goal(args.goal, schema)
    only = parse_records(args.only, schema) if args.only else None
    memory = _remembered(folder, schema)
    with _Out(args.out) as out:
        out.line(goal=list(goal.texts), only=None if only is None else [f"{typ} {rid}" for typ, rid in sorted(only)],
                 steps=args.steps, thoughts=args.thoughts, flint=flint_version())
        print(f"Goal: {'; '.join(goal.texts)}")
        if args.think:
            return _only_think(goal, only, memory, schema, args, out)
        return _go(goal, only, memory, schema, args, out, config, expects, adapter)


def _remembered(folder: Path, schema: Schema) -> Memory:
    memory = read_memory(_need(folder / EVIDENCE_NAME, LEARN_FIRST))
    if memory.fingerprint is None:
        raise ValueError(f"{EVIDENCE_NAME} was written before FlintAM kept memory; {LEARN_FIRST}")
    if memory.fingerprint != fingerprint(schema):
        raise ValueError(f"The schema changed since {EVIDENCE_NAME} was written; {LEARN_FIRST}")
    return memory


def _only_think(goal: Goal, only, memory: Memory, schema: Schema, args, out: _Out) -> int:
    goal.check(memory.start, only)
    world, seen = believes(schema, memory)
    out.line(start=memory.start)
    t = think(world, memory.start, goal, domain(schema, seen, world, start=memory.start), only,
              args.steps, args.thoughts, note=out.thought)
    out.came_to(t)
    if t.answer == "way":
        print(f"It imagined {_count(t.imagined, 'call')}. It would do this:")
        print("\n".join(_plan(world, memory.start, t.way)))
        print("Nothing was done: that was a thought. Without --think it does it.")
        return 0
    return _end(t.answer, t.why, t, args, not_seen_to_work(schema, seen, goal, only))


def _go(goal: Goal, only, memory: Memory, schema: Schema, args, out: _Out, config, expects, adapter) -> int:
    now: dict = {}  # the start, and the rules it last thought with

    def tell(kind: str, what) -> None:
        if kind == "start":
            now["start"] = what
            out.line(start=what)
        elif kind == "thoughts":
            thoughts, now["world"] = what
            out.came_to(thoughts)
            if thoughts.answer == "way":
                print(f"It imagined {_count(thoughts.imagined, 'call')} and found a way:", flush=True)
                print("\n".join(_plan(now["world"], now["start"], thoughts.way)), flush=True)
        else:
            _, seen, reached = what
            surprised = out.tried(now["world"], seen)
            if not reached:
                print("That didn't get there. It learned from it and thinks again." if surprised else
                      "It went as expected, yet the app itself says the goal isn't reached. It looks for another way.",
                      flush=True)

    try:
        p = pursue(adapter, schema, goal, memory, expects, only, args.steps, args.thoughts, max_calls=args.max_calls,
                   say=lambda s: print(s, flush=True), note=out.thought, tell=tell)
    except AdapterError as e:
        raise AdapterError(f"the start of the app at {config.base} couldn't be read ({e}). Is it running?") from None
    out.line(answer=p.answer, **({"why": p.why} if p.why else {}), tries=p.tries, way=[_call_json(c) for c in p.way],
             learned=list(p.learned))
    if p.answer == "done":
        print(f"Done after {_count(p.tries, 'try')}. The app itself says so: {'; '.join(goal.texts)}.")
        code = 0
    else:
        code = _end(p.answer, p.why, p.thoughts, args, not_seen_to_work(schema, p.result.transitions, goal, only))
    old = believes(schema, memory)[0] if p.learned else None
    for name in p.learned:
        print(f"What it learned about {name}:")
        for case in p.result.world.rules(name).cases:
            if case not in old.rules(name).cases:
                print(f"  {format_case(case)}")
    if p.tries and not p.same_start:
        print("The app no longer starts the way FlintAM remembers it, so nothing of this was kept. "
              "flint learn --fresh starts over.")
    elif p.tries:
        new = save(p, memory, folder=config.folder, source=config.name)
        if new:
            which = (f"Try {new[0]} is" if len(new) == 1 else
                     f"Tries {new[0]} {'and' if len(new) == 2 else 'to'} {new[-1]} are")
            print(f"{which} in {EVIDENCE_NAME} now; "
                  + (f"{RULES_NAME} says what it learned." if p.learned else "the rules stay as they were."))
    return code


def _end(answer: str, why: str, t: Thoughts, args, unseen: list[str]) -> int:
    """Say that it is so already, that there is no way, or why it isn't sure."""
    if answer == "already":
        print("It is like that already, so there is nothing to do.")
        return 0
    if answer == "none":
        print(f"It knows no way within {_count(t.steps, 'step')}: it looked at everything that far, "
              f"{_count(t.imagined, 'call')}.")
        if t.steps < args.steps:
            print(f"It ran out of thoughts before {_count(t.steps + 1, 'step')}; raise them with --thoughts.")
        if unseen:
            print(f"Never seen to work on such records: {', '.join(unseen)}. A way that needs "
                  f"{'it' if len(unseen) == 1 else 'one of them'} is out of its sight.")
        return 1
    hint = " Raise them with --thoughts, or name the records it may use with --only." if t.answer == "unsure" else \
        " Raise them with --max-calls." if "used up" in why else ""
    print(f"It isn't sure: {why}.{hint}")
    return 1


# ------------------------------------------------------------------- keeping


def save(p: Pursuit, memory: Memory, folder: Path, source: str) -> list[int]:
    """Its tries join the evidence, and the rules file is written again when what it learned
    changed them. What else both files say stays. Returns the numbers the tries got."""
    rules, evidence = folder / RULES_NAME, folder / EVIDENCE_NAME
    filed = read_evidence(evidence)
    recalled = [ep.try_n for ep in memory.episodes if ep.learnable]  # tries it can't learn from are skipped
    top = max((t.n for t in filed), default=0)
    new = [top + 1 + k for k in range(len(p.result.tries) - len(recalled))]
    result = _numbered(p.result, dict(enumerate(recalled + new, 1)))
    schema = p.result.world.schema
    append_evidence(result, evidence, schema, after=top)
    if p.learned:
        old = rules.read_text()
        head = re.search(r"^-- seed (\d+), (\d+) calls in \d+ tries(, \d{4}-\d\d-\d\d)?", old, re.M)
        stopped = re.search(r"^-- stopped early: (.+)$", old, re.M)
        result = replace(
            result, tries=filed + result.tries[len(recalled):], tests=[t.n for t in filed if t.test],
            calls=result.calls + (int(head[2]) if head else 0),
            budget_spent="-- the call budget ran out" in old, stopped=stopped[1] if stopped else None,
            unchecked=tuple(ex for ex in result.unchecked if unchecked_line(ex) in old))
        write_rules(result, rules, source=source, seed=int(head[1]) if head else 0,
                    date=date.today().isoformat() if head and head[3] else None)
    return new


def _numbered(result: LearnResult, number: dict[int, int]) -> LearnResult:
    """The same with its tries numbered as in the evidence file."""
    def named(s: Surprise) -> Surprise:
        text = s.text
        if s.kind == "order":  # it names a second try at its end
            text = re.sub(r"\btry (\d+)$", lambda m: f"try {number[int(m[1])]}", text)
        return replace(s, text=text, try_n=number.get(s.try_n, s.try_n))
    return replace(result, tries=[replace(t, n=number[t.n]) for t in result.tries],
                   transitions=[replace(t, try_n=number[t.try_n]) for t in result.transitions],
                   surprises=[named(s) for s in result.surprises])


# --------------------------------------------------------------- saying so


def changes(before: State, after: State) -> dict[str, dict | None]:
    """What is different: `order 3` -> field -> [old, new], and None for a record that is gone. A
    new record has all its fields, from none."""
    out: dict[str, dict | None] = {}
    for typ in [*before, *(t for t in after if t not in before)]:
        old, new = before.get(typ, {}), after.get(typ, {})
        for rid in sorted({*old, *new}):
            if rid not in new:
                out[f"{typ} {rid}"] = None
            elif old.get(rid) != new[rid]:
                was = old.get(rid, {})
                out[f"{typ} {rid}"] = {f: [was.get(f), v] for f, v in new[rid].items()
                                       if rid not in old or was.get(f) != v}
    return out


def _changes_text(before: State, after: State) -> str:
    parts = []
    for name, fields in changes(before, after).items():
        typ, rid = name.split(" ")
        if fields is None:
            parts.append(f"{name} is gone")
        elif int(rid) not in before.get(typ, {}):
            parts.append(f"makes {name} ({', '.join(f'{f}={_word(new)}' for f, (_, new) in fields.items())})")
        else:
            parts.append(f"{name}: " + ", ".join(f"{f} {_word(old)} -> {_word(new)}"
                                                 for f, (old, new) in fields.items()))
    return "; ".join(parts) or "nothing changes"


def _plan(world: World, start: State, way: tuple[Call, ...]) -> list[str]:
    """The way, step by step, with what it expects of each."""
    lines, state = [], start
    for n, c in enumerate(way, 1):
        out, new, _ = step(world, state, c)
        lines.append(f"  {n}. {call_text(c)} -> {out.code}: {_changes_text(state, new)}")
        state = new
    return lines


def _count(n: int, word: str) -> str:
    return f"{n:,} {word if n == 1 else 'tries' if word == 'try' else word + 's'}"


class _Out:
    """The file of `--out`: one JSON line for the goal, the start, each thought, what each
    thinking came to, each call made, and the answer. Nothing without a path."""

    def __init__(self, path: str | None):
        self.file = open(path, "w") if path else None
        self.thinking, self.tries = 1, 0
        self.thought = self._thought if path else None

    def __enter__(self) -> _Out:
        return self

    def __exit__(self, *_) -> None:
        if self.file:
            self.file.close()

    def line(self, **what) -> None:
        if self.file:
            self.file.write(json.dumps(what, separators=(",", ":")) + "\n")

    def _thought(self, came_from: int, call: Call, code: int, to: int, before: State, after: State) -> None:
        self.line(thinking=self.thinking, **{"from": came_from}, call=_call_json(call), code=code, to=to,
                  changes=changes(before, after))

    def came_to(self, t: Thoughts) -> None:
        self.line(thinking=self.thinking, answer=t.answer, way=[_call_json(c) for c in t.way], steps=t.steps,
                  imagined=t.imagined)
        self.thinking += 1

    def tried(self, world: World, seen) -> bool:
        """Write down what each call was expected to do and did. Whether any did something else."""
        from flint.records.learn import predicts
        from flint.records.observe import left_by
        self.tries += 1
        for t in seen:
            out, new, _ = step(world, t.before, t.call)
            self.line(**{"try": self.tries}, call=_call_json(t.call),
                      expected={"code": out.code, "changes": changes(t.before, new)}, code=t.code,
                      changes=changes(t.before, left_by(t)))
        return not all(predicts(world, t) for t in seen)
