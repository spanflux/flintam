"""`flint goal`: say what should be true, and Flint thinks of a way and does it.

It needs a folder where `flint learn` has run. It thinks with both files
there: with the rules, and with what the same calls did before.
With `--think` that is all, and nothing is sent anywhere. Otherwise the way is
made for real, as `flint learn` makes its tries: within `--max-calls`, on hosts
it may experiment on, each try from a reset. When it knows no way, it tries
what it never tried on the goal's records and those next to them, at most
`--experiments` times, and thinks again. What it tried joins the evidence,
and in `behaviour.flint` only the rules it learned something about change.
But when the app does something else than it did before, nothing is kept but
a mark on the try that went another way: finding out what changed is for
`flint learn`, which looks there first. Signed in, the hosted memory
is taken and saved as `flint learn` does it.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path

from flint.adapters.base import AdapterError
from flint.records.goal import (
    Beliefs,
    Goal,
    Pursuit,
    Thoughts,
    Untried,
    believes,
    not_seen_to_work,
    parse_goal,
    parse_records,
    pursue,
    think_again,
)
from flint.records.lang import RecordsParseError, format_case, parse_schema
from flint.records.memory import FORMAT, Memory, fingerprint, read_memory
from flint.records.mind import LearnResult, Surprise, _word
from flint.records.observe import Transition, left_by
from flint.records.rules import World
from flint.records.schema import Call, Schema, State
from flint.tool.commands import (
    EVIDENCE_NAME,
    RULES_NAME,
    _folder,
    _hosted,
    _need,
    _send,
    _service,
    _take,
    call_text,
    hint,
    learn_command,
)
from flint.tool.rulesfile import (
    _call_json,
    append_evidence,
    doubt_evidence,
    flint_version,
    read_evidence,
    read_rules,
    unchecked_line,
    write_rules,
)

STOPPED = "you stopped it"


def cmd_goal(args) -> int:
    for name in ("steps", "thoughts"):
        if getattr(args, name) < 1:
            raise ValueError(f"--{name} needs at least 1")
    if args.experiments < 0:
        raise ValueError("--experiments can't be below 0")
    remote = None
    if args.think:
        folder = _folder(args.config)
        schema = parse_schema(_need(folder / RULES_NAME).read_text())
    else:
        config, schema, expects, adapter = _service(args.config, args.allow_host)
        folder = config.folder
    goal = parse_goal(args.goal, schema)
    only = parse_records(args.only, schema) if args.only else None
    for name in (EVIDENCE_NAME, RULES_NAME, "schema.flint", "flint.toml"):
        if args.out and Path(args.out).resolve() == (folder / name).resolve():
            raise ValueError(f"--out would write over {name}")
    with _Out(args.out) as out:
        if not args.think and (remote := _hosted(config, schema, args, note=False)):
            _take(remote, config)
        memory, written = _remembered(folder, schema), _written(folder, schema)
        out.line(goal=list(goal.texts), only=None if only is None else [f"{typ} {rid}" for typ, rid in sorted(only)],
                 steps=args.steps, thoughts=args.thoughts, experiments=args.experiments, flint=flint_version())
        print(f"Goal: {'; '.join(goal.texts)}")
        if args.think:
            return _only_think(goal, only, memory, written, schema, args, out)
        for name in (RULES_NAME, EVIDENCE_NAME):
            if not os.access(folder / name, os.W_OK):
                raise ValueError(f"{name} can't be written, so nothing of this could be kept")
        with _ctrl_c_once() as over:
            code, kept = _go(goal, only, memory, written, schema, args, out, config, expects, adapter, over)
        if remote and kept:
            _send(remote, config)
        return code


def _remembered(folder: Path, schema: Schema) -> Memory:
    _need(folder / RULES_NAME)
    memory = read_memory(_need(folder / EVIDENCE_NAME))
    learn_first = f"run {learn_command(folder)} first"
    if memory.fingerprint is None:
        raise ValueError(f"{EVIDENCE_NAME} was written before FlintAM kept memory; {learn_first}")
    if memory.fingerprint != fingerprint(schema):
        raise ValueError(f"The schema changed since {EVIDENCE_NAME} was written; {learn_first}")
    if memory.format < FORMAT:
        raise ValueError(f"{EVIDENCE_NAME} was written by an older FlintAM; {learn_first}")
    return memory


def _written(folder: Path, schema: Schema) -> World | None:
    """The rules in the file. None when they can't be read back, as one that makes two records."""
    try:
        world = read_rules(folder / RULES_NAME)
    except RecordsParseError:
        return None
    return world if fingerprint(world.schema) == fingerprint(schema) else None


def _only_think(goal: Goal, only, memory: Memory, written: World | None, schema: Schema, args, out: _Out) -> int:
    goal.check(memory.start, only)
    looked_from: list = []
    try:
        beliefs = believes(schema, memory, written)
        out.line(start=memory.start)
        t = think_again(beliefs, goal, only, args.steps, args.thoughts, note=out.thought, looked_from=looked_from)
    except KeyboardInterrupt:
        return _end("unsure", STOPPED, Thoughts("unsure"), args, [])
    out.came_to(t)
    if t.answer == "way":
        print("It remembers a way that got there:" if t.known else
              f"It imagined {_count(t.imagined, 'call')}. It would do this:")
        print("\n".join(_plan(beliefs, t.way)))
        print("Nothing was done: that was a thought. Without --think it does it.")
        return 0
    code = _end(t.answer, t.why, t, args, not_seen_to_work(schema, beliefs.seen, goal, only))
    if t.answer == "none" and args.experiments and (first := Untried(beliefs, goal, looked_from, only).next()):
        print(f"Without --think it would try what it never tried, first {_after(first)}.")
    return code


@contextmanager
def _or_say_so() -> Iterator[None]:
    """A file that can't be written, as on a disk that is full, ends the command with one line."""
    try:
        yield
    except OSError as e:
        raise ValueError(f"this couldn't be kept in {Path(e.filename).name}: {e.strerror}") from None


@contextmanager
def _ctrl_c_once() -> Iterator[Callable[[], None]]:
    """The first Ctrl-C ends the tries. From then on, or from when the function it gives was
    called, Ctrl-C waits until what it learned is written."""
    over = False

    def pressed(*_) -> None:
        nonlocal over
        if not over:
            over = True
            raise KeyboardInterrupt

    def no_more() -> None:
        nonlocal over
        over = True

    here = threading.current_thread() is threading.main_thread()
    if not here or signal.getsignal(signal.SIGINT) is not signal.default_int_handler:
        yield no_more  # whoever runs this has other plans for Ctrl-C
        return
    signal.signal(signal.SIGINT, pressed)
    try:
        yield no_more
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler)


def _go(goal: Goal, only, memory: Memory, written: World | None, schema: Schema, args, out: _Out, config, expects,
        adapter, over: Callable[[], None]) -> tuple[int, bool]:
    """The exit code, and whether its memory has something new."""
    now: dict = {"experiments": 0, "quiet": False, "there": False}  # and what it last thought, with which beliefs

    def say(line: str) -> None:
        if not now["quiet"]:
            print(line, flush=True)

    def tell(kind: str, what) -> None:
        if kind == "start":
            out.line(start=what)
        elif kind == "thoughts":
            now["thoughts"], now["beliefs"] = thoughts, _ = what
            now["quiet"] = False
            out.came_to(thoughts)
            if thoughts.answer == "way":
                say("That gets there, so it does just that:" if now["there"] else
                    "It remembers a way that got there:" if thoughts.known else
                    f"It imagined {_count(thoughts.imagined, 'call')} and found a way:")
                say("\n".join(_plan(now["beliefs"], thoughts.way)))
        elif kind == "untried":
            t = now["thoughts"]
            say("It still knows no way, and goes on:" if now["experiments"] else
                f"It imagined {_count(t.imagined, 'call')} and knows no way within {_count(t.steps, 'step')}.\n"
                f"There {'is' if len(what) == 1 else 'are'} {_count(len(what), 'thing')} it never tried that might "
                f"open one. It tries {'that' if len(what) == 1 else 'them, the best first'}:")
            now["quiet"] = True  # each experiment is told in one line
        elif kind == "over":
            over()
        elif kind == "stopped":
            made, seen, clear = what
            if seen:
                out.tried(now["beliefs"], seen, made == "experiment", clear)
            if seen and made == "experiment":
                now["experiments"] += 1
                _experiment(now["experiments"], seen, clear[-1])
        else:
            way, seen, reached = what
            surprised = out.tried(now["beliefs"], seen, experiment=kind == "experiment")
            now["there"] = reached
            if kind == "experiment":
                now["experiments"] += 1
                last = seen[-1]
                _experiment(now["experiments"], seen)
                new = [t for k, t in enumerate(seen, 1) if now["beliefs"].opens(way[:k], t, goal)]
                if last in new and not reached:
                    print("That is new to it, so it thinks again.", flush=True)
                elif new and not reached:
                    t = new[0]
                    print(f"{call_text(t.call)} " + (
                        "did nothing this time. That is new to it, so it thinks again." if t.before == left_by(t) else
                        f"did something new to it: {_changes_text(t.before, left_by(t))}. It thinks again."), flush=True)
            elif reached and len(seen) < len(way):
                print(f"The goal was reached after {len(seen)} of the {len(way)} steps, so it stopped there.", flush=True)
            elif not reached:
                print("That didn't get there. It learned from it and thinks again." if surprised else
                      "It went as expected, yet the app itself says the goal isn't reached. It looks for another way.",
                      flush=True)

    try:
        p = pursue(adapter, schema, goal, memory, expects, only, args.steps, args.thoughts, max_calls=args.max_calls,
                   say=say, note=out.thought, tell=tell, experiments=args.experiments, written=written)
    except AdapterError as e:
        raise AdapterError(f"the start of the app at {config.base} couldn't be read ({e}).{hint(e)}") from None
    except KeyboardInterrupt:  # before its first thought
        return _end("unsure", STOPPED, Thoughts("unsure"), args, []), False
    out.line(answer=p.answer, **({"why": p.why} if p.why else {}), tries=p.tries, experiments=p.experiments,
             way=[_call_json(c) for c in p.way], learned=list(p.learned), **({"broke": [s.text for s in p.broke]} if p.broke else {}),
             **({"changed": list(p.changed)} if p.changed else {}))
    if p.answer == "done":
        print(f"Done after {_count(p.tries, 'try')}. The app itself says so: {'; '.join(goal.texts)}.")
        code = 0
    else:
        code = _end(p.answer, p.why, p.thoughts, args, not_seen_to_work(schema, p.result.transitions, goal, only), p)
        if p.tries and "stopped answering" not in p.why:
            print("The app stays as the last try left it, not as it started.")
    for s in p.broke:
        print(f"Broken: {s.text}.")
    if not p.tries:
        return code, False
    if not p.same_start:
        print("The app no longer starts the way FlintAM remembers it, so nothing of this was kept. "
              f"{learn_command(config.folder)} --fresh starts over.")
        return code, False
    if p.changed:
        print(f"{' and '.join(p.changed)} no longer {'does' if len(p.changed) == 1 else 'do'} what FlintAM remembered, "
              f"so nothing of this was kept. {learn_command(config.folder)} finds out what changed.")
        recalled = [ep.try_n for ep in memory.episodes if ep.learnable]
        with _or_say_so():
            doubt_evidence(config.folder / EVIDENCE_NAME, {recalled[n - 1] for n in p.doubted})
        return code, True
    if p.unlearned:
        print(f"{' and '.join(map(call_text, p.unlearned))} did something else than expected. "
              "FlintAM didn't learn that, because an earlier call may have caused it.")
    old = believes(schema, memory, written).world if p.learned else None
    for name in p.learned:
        print(f"What it learned about {name}:")
        cases = p.result.world.rules(name).cases
        for case in [case for case in cases if case not in old.rules(name).cases] or cases:
            print(f"  {format_case(case)}")
    with _or_say_so():
        new = save(p, memory, folder=config.folder, source=config.name)
    if new:
        which = (f"Try {new[0]} is" if len(new) == 1 else
                 f"Tries {new[0]} {'and' if len(new) == 2 else 'to'} {new[-1]} are")
        print(f"{which} in {EVIDENCE_NAME} now; "
              + (f"{RULES_NAME} says what it learned." if p.learned or p.broke else "the rules stay as they were."))
    else:
        print("It did nothing new, so its memory stays as it was.")
    return code, bool(new)


def _end(answer: str, why: str, t: Thoughts, args, unseen: list[str], p: Pursuit | None = None) -> int:
    """Say that it is so already, that there is no way, or why it isn't sure."""
    if answer == "already":
        print("It is like that already, so there is nothing to do.")
        return 0
    if answer == "none":
        looked = "every call that far, but only with some numbers" if t.some_numbers else "everything that far"
        print(f"It knows no way within {_count(t.steps, 'step')}: it looked at {looked}, {_count(t.imagined, 'call')}.")
        if t.steps < args.steps:
            print(f"It ran out of thoughts before {_count(t.steps + 1, 'step')}; raise them with --thoughts.")
        if p and p.experiments:
            print(f"It tried {_count(p.experiments, 'thing')} it had never tried, and none opened a way.")
            if p.untried:
                print(f"It could try {p.untried:,} more; allow that with --experiments.")
        if unseen:
            print(f"Never seen to work on such records: {', '.join(unseen)}. There may be a way with "
                  f"{'it' if len(unseen) == 1 else 'one of them'} that FlintAM doesn't know.")
        return 1
    hint = " Raise them with --thoughts, or name the records it may use with --only." if why == t.why else \
        " Raise them with --max-calls." if "used up" in why else ""
    print(f"It isn't sure: {why}.{hint}")
    return 1


# ------------------------------------------------------------------- keeping


def save(p: Pursuit, memory: Memory, folder: Path, source: str) -> list[int]:
    """Its tries join the evidence, but for those that are there already, and the rules file is
    written again when what it learned changed them, or an expect broke. What else both files say
    stays. Returns the numbers the new tries got."""
    rules, evidence = folder / RULES_NAME, folder / EVIDENCE_NAME
    filed = read_evidence(evidence)
    recalled = [ep.try_n for ep in memory.episodes if ep.learnable]  # tries it can't learn from are skipped
    found = append_evidence(p.result, evidence, p.result.world.schema, after=len(recalled))
    new = sorted(set(found.values()) - {t.n for t in filed})
    if new and (p.learned or p.broke):
        result = _numbered(p.result, {**dict(enumerate(recalled, 1)), **found})
        own = {t.n: t for t in result.tries[len(recalled):]}
        old = rules.read_text()
        head = re.search(r"^-- seed (\d+), (\d+) calls in \d+ tries(, \d{4}-\d\d-\d\d)?", old, re.M)
        stopped = re.search(r"^-- stopped early: (.+)$", old, re.M)
        result = replace(
            result, tries=filed + [own[n] for n in new], tests=[t.n for t in filed if t.test],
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
    for typ in sorted({*before, *after}):  # the same whatever order they were read in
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


def _plan(beliefs: Beliefs, way: tuple[Call, ...]) -> list[str]:
    """The way, step by step, with what it expects of each."""
    return [f"  {n}. {call_text(call)} -> {code}: {_changes_text(before, after)}"
            for n, (call, code, before, after) in enumerate(beliefs.follow(way), 1)]


def _after(way: tuple[Call, ...]) -> str:
    """The last call of a way, and the ones before it."""
    before = " and ".join(call_text(c) for c in way[:-1])
    return call_text(way[-1]) + (f", after {before}" if before else "")


def _experiment(n: int, seen: list[Transition], clear: bool = True) -> None:
    """Tell an experiment in one line."""
    last = seen[-1]
    print(f"  {n}. {_after(tuple(t.call for t in seen))} -> {last.code}: "
          + (_changes_text(last.before, left_by(last)) if clear else "it couldn't see what that did"), flush=True)


def _count(n: int, word: str) -> str:
    return f"{n:,} {word if n == 1 else 'tries' if word == 'try' else word + 's'}"


class _Out:
    """The file of `--out`: one JSON line for the goal, the start, each thought, what each
    thinking came to, each call made, and the answer. Nothing without a path."""

    def __init__(self, path: str | None):
        try:
            self.file = open(path, "w") if path else None
        except OSError as e:
            raise ValueError(f"can't write {path}: {e.strerror}") from None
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
        self.line(thinking=self.thinking, answer=t.answer, way=[_call_json(c) for c in t.way],
                  **({"known": True} if t.known else {}), steps=t.steps, imagined=t.imagined)
        self.thinking += 1

    def tried(self, beliefs: Beliefs, seen: list[Transition], experiment: bool = False, clear: list[bool] = ()) -> bool:
        """Write down what each call was expected to do and did. Whether any did something else.
        `clear` says for each whether what it did is known, when it isn't of all."""
        self.tries += 1
        made, surprised = (), False
        for t, known in itertools.zip_longest(seen, clear, fillvalue=True):
            made += (t.call,)
            code, after = beliefs.after(made, t.before)
            surprised |= not beliefs.foresaw(made, t)
            self.line(**{"try": self.tries}, **({"experiment": True} if experiment else {}), call=_call_json(t.call),
                      expected={"code": code, "changes": changes(t.before, after)}, code=t.code,
                      changes=changes(t.before, left_by(t)) if known else None)
        return surprised
