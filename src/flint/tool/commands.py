"""The tool's commands: learn a service, replay, why, what-if, diff, init.

Each command finds `flint.toml` in the current folder unless `--config`
names it (or the folder holding it), and keeps `behaviour.flint` and
`behaviour.evidence.jsonl` beside it. Only the command line can widen the
sandbox: `--allow-host NAME` asks for a typed `yes` first.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from flint.adapters.base import AdapterError, Counted, NoAnswer, NothingThere, Refused
from flint.adapters.config import ConfigError, ServiceConfig, load_config
from flint.adapters.draft import draft_config
from flint.adapters.http import HttpAdapter
from flint.records.experiment import Domain
from flint.records.lang import format_case, parse_expects, parse_schema
from flint.records.mind import BY_HAND, LearnResult, _word, learn
from flint.records.rules import Expect
from flint.records.schema import Call, Schema
from flint.tool.diff import compare_domain, diff
from flint.tool.replay import ANY, RecordChange, Replays, Step, matches, same_outcome
from flint.records.memory import Memory, fingerprint, read_memory
from flint.tool.rulesfile import (
    EVIDENCE_NAME,
    learned_from,
    missed_in,
    read_evidence,
    read_rules,
    read_start,
    seen_of,
    surprise_line,
    unchecked_line,
    unexplained_line,
    write_evidence,
    write_rules,
)
from flint.tool import whatif
from flint.tool.whatif import parse_change, what_if
from flint.tool.why import why

RULES_NAME = "behaviour.flint"
MAX_CALLS = 1_000  # the default call budget (calls plus reads)


class Stopped(Exception):
    """The person running the command said no."""


def is_service(arg: str) -> bool:
    """True when `arg` is a `flint.toml` or a folder holding one."""
    p = Path(arg)
    return (p.is_file() and p.name == "flint.toml") or (p.is_dir() and (p / "flint.toml").is_file())


def _folder(config: str | None) -> Path:
    p = Path(config) if config else Path.cwd()
    return p if p.is_dir() else p.parent


def confirm_hosts(hosts: list[str] | None) -> set[str]:
    """Each host named with --allow-host, after a warning and a typed `yes`."""
    allowed = set()
    if hosts and not sys.stdin.isatty():
        raise Stopped(f"--allow-host needs a person at the terminal; {', '.join(hosts)} "
                      f"can't be confirmed through a pipe or in CI")
    for host in hosts or []:
        print(f"Warning: --allow-host {host} lets FlintAM make real calls to {host}, which is not "
              f"a local or staging host. Its calls can change the data there.")
        try:
            answer = input(f"Type yes to let FlintAM experiment on {host}: ")
        except EOFError:
            answer = ""
        if answer.strip() != "yes":
            raise Stopped(f"not experimenting on {host}")
        allowed.add(host.lower())
    return allowed


def _service(config_arg: str | None, hosts: list[str] | None
             ) -> tuple[ServiceConfig, Schema, tuple[Expect, ...], HttpAdapter]:
    if not config_arg and not is_service("."):
        raise ConfigError("there is no flint.toml in this folder. Go to the folder that has it, "
                          "or name that with --config")
    config = load_config(Path(config_arg) if config_arg else Path.cwd())
    if not config.schema_file.is_file():
        raise ConfigError(f"no schema file at {config.schema_file} (set `schema` in flint.toml)")
    text = config.schema_file.read_text()
    schema = parse_schema(text)
    adapter = HttpAdapter(config, schema, confirm_hosts(hosts))
    return config, schema, parse_expects(text), adapter


def call_text(c: Call) -> str:
    args = ", ".join(f"{k}={_word(v)}" for k, v in c.args)
    return f"{c.name}({args})" + (f" as user#{c.caller}" if c.caller is not None else "")


def _calls_text(calls: list[Call]) -> str:
    return ", ".join(call_text(c) for c in calls) if calls else "(no calls: the start)"


def _seed_of(rules: Path) -> int:
    m = re.search(r"^-- seed (\d+),", rules.read_text(), re.M)
    return int(m[1]) if m else 0


def _from_here(folder: Path, option: str = "--config ") -> str:
    """What a command typed from here has to be told to be about the service in `folder`."""
    return "" if folder.resolve() == Path.cwd().resolve() else f" {option}{shlex.quote(str(folder))}"


def learn_command(folder: Path) -> str:
    """`flint learn` as it has to be typed from here to learn the service in `folder`."""
    return f"flint learn{_from_here(folder, '')}"


def _need(path: Path) -> Path:
    if not path.is_file():
        raise ConfigError(f"no {path.name} in {path.parent}; run {learn_command(path.parent)} first")
    return path


def _memory_of(config: ServiceConfig, schema: Schema) -> Memory | None:
    """What Flint remembers of this system: the evidence file, when it holds
    read-backs and was written for the same schema."""
    path = config.folder / EVIDENCE_NAME
    if not path.is_file():
        return None
    memory = read_memory(path)
    if memory.fingerprint is None:
        print(f"{EVIDENCE_NAME} was written before FlintAM kept memory; starting fresh.")
        return None
    if memory.fingerprint != fingerprint(schema):
        print(f"The schema changed since {EVIDENCE_NAME} was written; starting fresh.")
        return None
    return memory


def hint(e: AdapterError | None) -> str:
    """What to look at when the app couldn't be reached, or when it may not be the one that answered."""
    if isinstance(e, NoAnswer):
        return " Is it running?"
    if isinstance(e, Refused) and e.only:
        return f" Other records could be read, so check [records.{e.only}] in flint.toml."
    if isinstance(e, Refused) and (e.code < 400 or e.code in (404, 405)):
        return " Another app may be answering at the address in flint.toml."
    return ""


@contextmanager
def _with_hint() -> Iterator[None]:
    """An app that can't be reached ends the command with one line, and what to look at."""
    try:
        yield
    except AdapterError as e:
        raise AdapterError(f"{e}.{asks}" if (asks := hint(e)) else str(e)) from None


def _why_nothing(config: ServiceConfig, result: LearnResult) -> str:
    """Why a lesson ended before it saw anything."""
    if result.stopped == BY_HAND:
        return "You stopped it before FlintAM tried anything new."
    e = result.unread
    if isinstance(e, NoAnswer):
        return f"Nothing answered at {config.base}. Start the service first, then run this again."
    if e is not None:
        over = f" If that is right, {learn_command(config.folder)} --fresh starts over."
        return (f"The start of the app at {config.base} couldn't be read ({e})."
                + (over if isinstance(e, NothingThere) else hint(e)))
    return f"The app at {config.base} stopped answering before FlintAM could try anything ({result.stopped})."


def _learn_and_write(config: ServiceConfig, schema: Schema, expects, adapter, seed: int,
                     max_calls: int, dated: bool, write_if_stopped: bool = True,
                     memory: Memory | None = None, library=None) -> int:
    """The exit code: 2 when nothing was written."""
    result = learn(adapter, schema, expects, seed=seed, max_calls=max_calls,
                   say=lambda s: print(s, flush=True), memory=memory, library=library,
                   keep_stopped=write_if_stopped)
    rules = config.folder / RULES_NAME
    if result.saw_nothing:
        print(f"\n{_why_nothing(config, result)} "
              + (f"{RULES_NAME} was not changed." if rules.is_file() else "Nothing was written."))
        return 2
    if result.stopped and not write_if_stopped:
        print(f"\nThe service stopped answering during relearning: {result.stopped}. "
              f"{RULES_NAME} was not rewritten.")
        return 2
    write_rules(result, rules, source=config.name, seed=seed,
                date=date.today().isoformat() if dated else None)
    write_evidence(result, config.folder / EVIDENCE_NAME, schema=schema)
    n_cases = sum(len(r.cases) for r in result.world.calls)
    print(f"\nLearned {n_cases} cases for {len(result.world.calls)} calls from {result.calls} calls "
          f"in {len(result.tries)} tries" + (" (the budget ran out)." if result.budget_spent else "."))
    if memory is not None:
        changed = ", ".join(sorted(result.changed)) or "nothing"
        print(f"Memory: recalled {result.recalled} calls, checked {result.checked} remembered tries "
              f"in {result.check_calls} calls; changed: {changed}.")
    if result.surprises:
        print("Surprises:")
        for s in result.surprises:
            print(f"  {surprise_line(s, _from_here(config.folder))}")
    else:
        print("No surprises.")
    if wrong := unexplained_line(result.world, learned_from(result)):
        print(f"Not explained: {wrong}. {RULES_NAME} lists the tries.")
    if result.unchecked:
        print("Not checked:")
        for ex in result.unchecked:
            print(f"  {unchecked_line(ex)}")
    print(f"Rules: {rules}\nEvidence: {config.folder / EVIDENCE_NAME}")
    if result.stopped:
        print(f"Stopped early: {result.stopped}. The rules file holds what was learned before it.")
        return 1
    return 0


# ------------------------------------------------------------------ commands


def _hosted(config: ServiceConfig, schema: Schema, args, note: bool = True):
    """This system's hosted memory, or None (not signed in, --local, or unreachable). Without
    `note` it says nothing when nobody is signed in."""
    if getattr(args, "local", False):
        return None
    from flint.hosted.client import HostedError
    from flint.hosted.session import SignInExpired
    from flint.hosted.sync import connect
    try:
        remote = connect(config.name, fingerprint(schema))
    except SignInExpired:
        print("Your sign-in has expired: memory stays on this machine. Run flint login to sign in again.")
        return None
    except HostedError as e:
        print(f"Hosted memory: {e}; memory stays on this machine.")
        return None
    if remote is None and note:
        print("Not signed in: memory stays on this machine.")
    return remote


def _take(remote, config: ServiceConfig) -> None:
    """Take the hosted memory if it is newer than this folder's."""
    from flint.hosted.client import HostedError
    from flint.hosted.sync import pull
    try:
        print(pull(remote, config.folder, EVIDENCE_NAME, RULES_NAME))
    except HostedError as e:
        print(f"Hosted memory: {e}; using the memory on this machine.")


def _send(remote, config: ServiceConfig) -> None:
    """Save this folder's memory in the hosted mind."""
    from flint.hosted.client import HostedError
    from flint.hosted.sync import push
    try:
        print(push(remote, config.folder, EVIDENCE_NAME, RULES_NAME))
    except HostedError as e:
        print(f"Hosted memory: {e}; the new memory is saved on this machine only.")


PUBLIC_RULES = "behaviour.public.flint"  # a public system's rules, when the OpenAPI file matched one
PUBLIC_WEIGHT = 1000  # its shapes come before the library's


def _starting_mind(config: ServiceConfig, args):
    """The rule shapes this run starts from, and the line that says so: the FlintAM
    mind's version (--mind, else the one pinned in flint.toml, else the latest),
    plus a matched public system's rules. Never stops the run."""
    from collections import Counter

    from flint.hosted import mind
    from flint.hosted.client import HostedError
    from flint.records.shapes import shapes_of
    lib: Counter = Counter()
    lines = []
    toml = config.folder / "flint.toml"
    wanted = getattr(args, "mind", None) or (mind.pinned(toml) if toml.is_file() else None)
    cache = config.folder / ".flint" / "mind"
    try:
        h = None if getattr(args, "local", False) else mind.reachable()
        if h is None and wanted is None:
            if getattr(args, "local", False):
                lines.append("FlintAM mind: not used (--local).")
        else:
            version = mind.resolve(h, wanted) if h is not None else mind.cached(cache, wanted)
            if version is None:
                lines.append("FlintAM mind: no version yet; starting from what this run finds.")
            else:
                snap = mind.fetch(h, version, cache)
                lib.update(mind.library(snap))
                lines.append(f"Starting from FlintAM mind {mind.label(snap)}: {len(lib)} rule shapes.")
    except HostedError as e:
        lines.append(f"FlintAM mind: {e}; starting without it.")
    public = config.folder / PUBLIC_RULES
    if public.is_file():
        try:
            for shape in shapes_of(read_rules(public)):
                lib[shape] += PUBLIC_WEIGHT
            lines.append(f"Its rules for this API ({PUBLIC_RULES}) come first.")
        except Exception:  # a hand-edited file Flint can't read is left out, never fatal
            lines.append(f"{PUBLIC_RULES} can't be read; left out.")
    return (lib or None), " ".join(lines)


def _share(remote, config: ServiceConfig, schema: Schema, args) -> str | None:
    """Shapes are shared by default after a signed-in run: no names or values,
    and a shape joins the library only once 10 systems from 5 accounts have it."""
    from flint.hosted import mind
    from flint.hosted.client import HostedError
    from flint.hosted.commands import share_payload
    toml = config.folder / "flint.toml"
    if getattr(args, "private", False) or (toml.is_file() and mind.private(toml)):
        return "Rule shapes kept private: nothing shared."
    if getattr(remote, "token", None) or not getattr(remote, "system", None):
        return None  # CI tokens keep memory only
    rules = config.folder / RULES_NAME
    if not rules.is_file():
        return None
    payload = share_payload(read_rules(rules))
    if not payload:
        return None
    try:
        added = remote.hosted.rpc("contribute", {"target": remote.system, "shapes": payload})
    except HostedError as e:
        return f"Rule shapes not shared: {e}."
    return (f"Shared {len(payload)} rule shapes with the FlintAM mind ({added} new from this system); "
            f"they hold no names or values. --private keeps them here.")


def learn_service(args) -> int:
    config, schema, expects, adapter = _service(args.game, args.allow_host)
    remote = _hosted(config, schema, args)
    if remote is not None and not getattr(args, "fresh", False):
        _take(remote, config)
    memory = None if getattr(args, "fresh", False) else _memory_of(config, schema)
    library, line = _starting_mind(config, args)
    if line:
        print(line)
    code = _learn_and_write(config, schema, expects, adapter, args.seed, args.max_calls, args.date,
                            memory=memory, library=library)
    if remote is not None and code in (0, 1):
        _send(remote, config)
        if code == 0:
            shared = _share(remote, config, schema, args)
            if shared:
                print(shared)
    return code


def _value(v) -> str:
    return "nothing" if v is None else str(v).lower() if isinstance(v, bool) else str(v)


def _was_now(ch: RecordChange) -> str:
    where = ch.type if ch.field is None else f"{ch.type}.{ch.field}"
    return f"{where} was {_value(ch.was)}, now {_value(ch.now)}"


def _recorded(s: Step) -> str:
    """How a step that differs was recorded."""
    if not same_outcome(s.want, s.got):
        return f", recorded {s.want.code if s.want else 'nothing'}"
    return ", but " + "; ".join(
        f"{ch.type}#{ch.id}{'.' + ch.field if ch.field else ''} is {_value(ch.now)}, recorded {_value(ch.was)}"
        for ch in s.records)


def cmd_replay(args) -> int:
    config, _, _, adapter = _service(args.config, args.allow_host)
    tries = read_evidence(_need(config.folder / EVIDENCE_NAME))
    if args.n is not None:
        chosen = [t for t in tries if t.n == args.n]
        if not chosen:
            raise ValueError(f"no try {args.n} in {EVIDENCE_NAME}")
    else:
        chosen = [t for t in tries if not t.past]
    bad = 0
    again = Replays(adapter, tries)
    for t, steps in again.all(chosen):
        ok = matches(t, steps)
        bad += not ok
        slowly = ", with a pause before each call" if t.n in again.slow else ""
        if len(chosen) == 1:
            print(f"try {t.n}:")
            as_recorded = ", as recorded"
            for i, s in enumerate(steps, 1):
                note = ", no recorded outcome" if s.want is None else as_recorded if s.same else _recorded(s)
                print(f"  {i}. {call_text(s.call)} -> {s.got.code}{note}")
                if not s.same:
                    as_recorded = ", the same answer"  # the records after it were not compared
            if len(t.outcomes) > len(t.calls):
                print(f"  {len(t.outcomes) - len(t.calls)} recorded outcomes have no call")
        elif ok:
            print(f"try {t.n}: matches{slowly}")
        else:
            first = next((i for i, s in enumerate(steps) if not s.same), None)
            if first is None:
                print(f"try {t.n}: has {len(t.outcomes) - len(t.calls)} recorded outcomes with no call")
                continue
            s = steps[first]
            print(f"try {t.n}: differs at call {first + 1}, {call_text(s.call)} -> {s.got.code}"
                  f"{_recorded(s)}")
    if again.known.moving:
        print(_moving_note(again.known.moving))
    if args.n is None and len(chosen) < len(tries):
        print(_past_note(len(tries) - len(chosen)))
    if again.stopped:
        with _with_hint():
            raise again.error
    if bad:
        print(f"{bad} of {len(chosen)} tries differ from what was recorded.")
        return 1
    print("all tries match" if len(chosen) > 1 else f"the try matches{slowly}")
    return 0


def _arg_problem(kind: str, words: tuple[str, ...], v) -> str | None:
    if kind in ("record", "int"):
        if type(v) is not int:
            return "a whole number" + (" (a record id)" if kind == "record" else "")
    elif kind == "bool":
        if type(v) is not bool:
            return "true or false"
    elif v not in words:
        return "one of " + ", ".join(words)
    return None


def _read_calls(path: Path, schema: Schema) -> list[Call]:
    """Calls as JSON: a list, or one object per line, each with name, args and
    caller. Each is checked against the schema's signature before anything is sent."""
    text = Path(path).read_text()
    try:
        items = json.loads(text)
    except ValueError:
        items = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(items, dict):
        items = [items]
    try:
        calls = [Call(d["name"], tuple(d.get("args", {}).items()), d.get("caller")) for d in items]
    except (KeyError, TypeError, AttributeError):
        raise ValueError(f"{path}: each call needs a name, args and a caller") from None
    known = {sig.name: sig for sig in schema.calls}
    for c in calls:
        sig = known.get(c.name)
        if sig is None:
            raise ValueError(f"{path}: no call named {c.name!r} in the schema")
        params = {p.name: p for p in sig.params}
        args = dict(c.args)
        for name in args:
            if name not in params:
                raise ValueError(f"{path}: call {c.name} has no argument {name!r}; "
                                 f"its arguments are {', '.join(params) or 'none'}")
        for p in sig.params:
            if p.name not in args:
                raise ValueError(f"{path}: call {c.name} needs argument {p.name!r}")
            want = _arg_problem(p.kind, p.words, args[p.name])
            if want:
                raise ValueError(f"{path}: call {c.name} argument {p.name!r} must be {want}, "
                                 f"not {json.dumps(args[p.name])}")
        if c.caller is not None and type(c.caller) is not int:
            raise ValueError(f"{path}: call {c.name} caller must be a user id, "
                             f"not {json.dumps(c.caller)}")
    return calls


def cmd_why(args) -> int:
    config, schema, _, adapter = _service(args.config, args.allow_host)
    world = read_rules(_need(config.folder / RULES_NAME))
    expect = args.expect
    if args.calls:
        calls = _read_calls(args.calls, schema)
    else:
        tries = read_evidence(_need(config.folder / EVIDENCE_NAME))
        t = next((t for t in tries if t.n == args.n), None)
        if t is None:
            raise ValueError(f"no try {args.n} in {EVIDENCE_NAME}")
        calls = t.calls
        if expect is None and len(t.outcomes) == len(t.calls) and t.outcomes:
            expect = t.outcomes[-1].code  # the outcome the try recorded
    known = {sig.name for sig in schema.calls}
    for c in calls:
        if c.name not in known:  # an error before anything is sent
            raise ValueError(f"no call named {c.name!r} in {config.schema_file.name}")
    if not calls:
        raise ValueError("why needs at least one call")
    with _with_hint():
        r = why(Counted(adapter, args.max_calls), world, calls, expect)
    last = calls[-1]
    if not r.reproduced:
        wanted = f"{expect}" if expect is not None else "an error code (400 or more)"
        print(f"Not reproduced: {call_text(last)} answered {r.code}, not {wanted}.")
        return 1
    print(f"Reproduced: {call_text(last)} answered {r.code}.")
    if len(r.calls) < r.original:
        print(f"Shortened from {r.original} to {len(r.calls)} call{'s' if len(r.calls) != 1 else ''}: "
              f"{_calls_text(r.calls)}")
    elif len(r.calls) == 1:
        print(f"It takes only this call: {_calls_text(r.calls)}")
    else:
        print(f"Every one of the {len(r.calls)} calls is needed: {_calls_text(r.calls)}")
    if r.case < 0:
        print(f"No rule decides it: {r.call} names a record that doesn't exist (404) "
              f"or a user that doesn't (401).")
        return 0
    case = world.rules(r.call).cases[r.case]
    if r.said != r.code:
        print(f"The rules get this wrong: they say {r.said}, by {r.call}: {format_case(case)}")
        print(f"FlintAM doesn't know yet why it answered {r.code}. Another flint learn may find out.")
        return 1
    print(f"Decided by {r.call}: {format_case(case)}")
    if not case.tests:
        print("  (the else case: none of the cases above it held)")
    reasons = []
    for t, value, code in r.deciding:
        path = ".".join(t.left)
        note = "the same answer" if code == r.code else "a different answer"
        print(f"  with {path} = {_word(value)}: {code}, {note}")
        if code != r.code:
            reasons.append(f"{path} = {_word(value)} gives {code}")
    if reasons:
        print(f"So {r.call} answered {r.code} because of this case's tests; " + "; ".join(reasons) + ".")
    print(f"{r.experiments} experiment{'s' if r.experiments != 1 else ''}.")
    if wrong := [] if args.calls else missed_in(config.folder / EVIDENCE_NAME, args.n, world):
        print(f"The rules don't explain all of try {args.n}: {', '.join(wrong)}.")
    return 0


def _what_if_domain(schema: Schema, worlds, start, tries) -> Domain:
    dom = compare_domain(schema, worlds, start)
    for t in tries:
        for c in t.calls:
            sig = schema.call(c.name)
            kinds = {p.name: p.kind for p in sig.params}
            for name, v in c.args:
                if kinds.get(name) == "int" and type(v) is int:
                    dom.ints[name] = sorted(set(dom.ints.get(name, [])) | {v})
    return dom


def cmd_what_if(args) -> int:
    folder = _folder(args.config)
    old = read_rules(_need(folder / RULES_NAME))
    evidence = folder / EVIDENCE_NAME
    tries = read_evidence(evidence) if evidence.is_file() else []
    start = read_start(evidence) if evidence.is_file() else {}
    if args.rules:
        new = read_rules(args.rules)
        what = f"the rules in {args.rules}"
    else:
        new = parse_change(args.change, old)
        what = "this change"
        block = re.match(r"\s*call\s+([A-Za-z_]\w*)", args.change)
        name = block[1] if block else args.change.split(":", 1)[0].strip()
        if not block and len(new.rules(name).cases) > len(old.rules(name).cases):
            print(f"The change was added as a new first case of {name}; its other cases still "
                  f"apply where it doesn't. To change one of them, give the same tests it has.")
    dom = _what_if_domain(old.schema, [old, new], start, tries)
    diffs = what_if(old, new, start, tries, old.schema, dom, depth=args.depth)
    about = {r.sig.name for r in new.calls if r != old.rules(r.sig.name)} | {c.name for d in diffs for c in d.example}
    if wrong := unexplained_line(old, seen_of(evidence, about) if tries else []):
        print(f"The rules don't explain {wrong}, so what follows may be wrong about them.")
    cut = (f"The search was cut off at {whatif.MAX_STATES:,} states, so sequences of "
           f"{args.depth} calls were not all tried.")
    if not diffs and diffs.cut_short:
        print(f"Nothing differs with {what} in the {len(tries)} recorded tries or in the "
              f"sequences searched before it stopped. {cut}")
        return 0
    if not diffs:
        print(f"No difference with {what}, in the {len(tries)} recorded tries or within "
              f"{args.depth} calls of the start.")
        return 0
    print(f"With {what}, in the model (nothing was sent to the system):")
    for d in diffs:
        print(f"  {d.kind:<11} {d.text}")
        print(f"  {'':<11}   e.g. {_calls_text(d.example)}")
    if diffs.cut_short:
        print(cut)
    return 0


def _slow_note(slow: list[int]) -> str:
    """The tries that matched only when made slowly: no changed rule, but a
    version that began to refuse fast calls would show only here. The line
    never starts with "Try", as progress does, which an agent doesn't get."""
    shown = ", ".join(str(n) for n in slow)
    which = (f"{len(slow)} tries match only with a pause before each call (tries {shown})" if len(slow) > 1
             else f"1 try matches only with a pause before each call (try {shown})")
    return f"{which}: the service may refuse fast calls, or finish its work a moment later."


def _listed(words: list[str], last: str) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} {last} {words[-1]}"


def _past_note(n: int) -> str:
    return f"{n} older {'try was' if n == 1 else 'tries were'} left out: the service has changed since."


def _moving_note(moving) -> str:
    """What was left out of the comparison. A call that no longer sets such a
    field right, or that began to write another value each time, shows only
    here."""
    fields: dict[str, list[str]] = {}
    for typ, name, value in sorted(moving, key=str):
        fields.setdefault(f"{typ}.{name}", []).append(_value(value))
    shown = [name for name, values in fields.items() if values == [ANY]]
    shown += [f"whether {name} is {_listed(values, 'or')}" for name, values in fields.items() if values != [ANY]]
    are, them = ("They are", "them") if len(shown) > 1 else ("It is", "it")
    return f"Not compared: {_listed(shown, 'and')}. {are} different each time, so a real change in {them} doesn't show."


def _start_note(start: list[RecordChange]) -> str:
    """Some of what differs may come from this."""
    def one(ch: RecordChange) -> str:
        if ch.field is not None:
            return f"{ch.type}#{ch.id}.{ch.field} was {_value(ch.was)}, now {_value(ch.now)}"
        return f"{ch.type}#{ch.id} is {'new' if ch.now == 'there' else ch.now}"
    more = f"; and {len(start) - 3} more" if len(start) > 3 else ""
    return f"The service doesn't start as recorded: {'; '.join(one(ch) for ch in start[:3])}{more}."


def _headline(r, total: int) -> str:
    """How many of the recorded tries were compared, and how many match."""
    shown, bad = ", ".join(str(n) for n in r.mismatched), len(r.mismatched)
    if r.same:
        return f"All {total} recorded tries match: the rules stand."
    if r.stopped is None:
        return f"{bad} of {total} recorded tries no longer match (tries {shown})."
    if not r.compared:
        return f"No recorded try was compared: {r.stopped}.{hint(r.error)}"
    return (f"The service stopped answering after {r.compared} of {total} recorded tries: {r.stopped}. "
            f"No rules compared.\n" + (f"{bad} tries no longer match (tries {shown})." if bad > 1 else
                                       f"1 try no longer matches (try {shown})." if bad else
                                       "The tries compared until then match."))


def _notes(r) -> list[str]:
    notes = [_past_note(r.past)] if r.past else []
    if r.slow:
        notes.append(_slow_note(r.slow))
    if r.moving:
        notes.append(_moving_note(r.moving))
    if r.start and r.mismatched:
        notes.append(_start_note(r.start))
    if r.unlearned:
        notes.append(f"No rules compared: {r.unlearned}.")
    if r.stopped is None and any(ch.unreadable for _, ch, _ in r.records):
        notes.append("No rules compared: a record can't be read any more, so they can't be learned again.")
    return notes


def _same_rules(r) -> str:
    said = "the relearned rules do the same as the committed ones; only what was recorded differs."
    return f"Apart from what was not compared, {said}" if r.moving else said[0].upper() + said[1:]


def _way_out(r) -> list[str]:
    """What to do about a day that is one later each day, a choice made by
    chance, or a job that takes another time here. No comparison can tell
    these from a change."""
    if r.learned is None or r.learned.stopped or all(ch.field in (None, "id") for _, ch, _ in r.records):
        return []
    return ["If time, chance or a background job changes a field listed here, take it out of schema.flint "
            "and run flint learn again."]


def _unshown_note(r, where: str, mark: str = "") -> str:
    return (("More that differs: " if r.changed or r.records else "See how: ")
            + ", ".join(f"{mark}flint replay {n}{where}{mark}" for n in r.unshown))


def diff_markdown(r, total: int, where: str = "") -> str:
    """The diff as Markdown, for a CI job's summary page (GitHub's step summary). `where` is what
    its commands need to be told outside the service's folder."""
    out = ["## flint diff", "", *_headline(r, total).replace("\n", "\n\n").splitlines(), ""]
    for note in _notes(r):
        out += [note, ""]
    if r.learned is not None and r.learned.stopped:
        out += [f"The service stopped answering during relearning: {r.learned.stopped}. "
                f"No rules were compared.{hint(r.learned.unread)}", ""]
    elif r.learned is not None and not r.changed:
        out += [_same_rules(r), ""]
    for name, a, b, n in r.changed:
        out += [f"### {name}", "", "```", f"was  {a}", f"now  {b}", "```"]
        if n:
            out.append(f"Shown by try {n}. Rerun it with `flint replay {n}{where}`.")
        out.append("")
    if r.records:
        out += ["### Changed records", ""]
        out += [f"- `{name}`: `{_was_now(ch).replace(' was', '` was', 1)} (`flint replay {n}{where}`)"
                for name, ch, n in r.records]
        out.append("")
    for note in _way_out(r):
        out += [note, ""]
    if r.unshown:
        out += [_unshown_note(r, where, "`"), ""]
    if r.learned is not None and not r.learned.stopped:
        out += [f"If the change is intended, run `flint diff{where} --accept` and commit the rewritten "
                f"`{RULES_NAME}` and `{EVIDENCE_NAME}` with it.", ""]
    return "\n".join(out) + "\n"


def _print_records(records, where: str) -> None:
    if records:
        print("Changed records:")
    for name, ch, n in records:
        print(f"  {name}")
        print(f"    {_was_now(ch)}")
        print(f"    shown by try {n}. Rerun: flint replay {n}{where}")


def cmd_diff(args) -> int:
    config, schema, expects, adapter = _service(args.config, args.allow_host)
    rules = _need(config.folder / RULES_NAME)
    committed = read_rules(rules)
    tries = read_evidence(_need(config.folder / EVIDENCE_NAME))
    seed = args.seed if args.seed is not None else _seed_of(rules)
    r = diff(adapter, committed, tries, schema, seed=seed, max_calls=args.max_calls)
    summary, where = Path(args.summary) if getattr(args, "summary", None) else None, _from_here(config.folder)
    if summary is not None:
        with summary.open("a") as f:
            f.write(diff_markdown(r, len(tries) - r.past, where))
    print(_headline(r, len(tries) - r.past))
    for note in _notes(r):
        print(note)
    if r.same:
        return 0
    if r.learned is not None and r.learned.stopped:
        print(f"The service stopped answering during relearning: {r.learned.stopped}; "
              f"no rules compared.{hint(r.learned.unread)}")
    if r.stopped or r.learned is not None and r.learned.stopped:
        _print_records(r.records, where)
        if r.unshown:
            print(_unshown_note(r, where))
        if args.accept:
            print(f"{RULES_NAME} was not rewritten.")
        return 2
    if r.changed:
        print("Changed rules:")
        for name, a, b, n in r.changed:
            print(f"  {name}")
            print(f"    was  {a}")
            print(f"    now  {b}")
            if n:
                print(f"    shown by try {n}. Rerun: flint replay {n}{where}")
    elif r.learned is not None:
        print(_same_rules(r))
    _print_records(r.records, where)
    for note in _way_out(r):
        print(note)
    if r.unshown:
        print(_unshown_note(r, where))
    if args.accept and r.learned is None:  # what can't be read can't be learned again
        print(f"{RULES_NAME} was not rewritten.")
        return 1
    if args.accept:
        print("\nRelearning every call to rewrite the rules file...")
        return _learn_and_write(config, schema, expects, adapter, seed, args.max_calls, False,
                                write_if_stopped=False)
    if r.learned is not None:
        print(f"Run flint diff{where} --accept to "
              f"{'take the new rules' if r.changed else 'record what the service does now'}.")
    return 1


def cmd_demo(args) -> int:
    from flint.tool.demo import run_demo
    return run_demo(Path(args.out))


def cmd_init_codex(args) -> int:
    from flint.tool.agents import init_codex
    folder = Path(args.folder)
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder")
    print(f"Wrote FlintAM guidance to {init_codex(folder)}.")
    from flint.tool.agents import init_codex_mcp
    print(f"Added FlintAM's MCP server to {init_codex_mcp(folder)}. Codex reads it once you let Codex "
          f"use this project's settings; `flint` must be on the PATH.")
    return 0


def cmd_init_service(args) -> int:
    path = Path(args.openapi)
    try:
        openapi = json.loads(path.read_text())
    except ValueError:
        raise ValueError(f"{path} is not JSON; save the OpenAPI document as JSON") from None
    toml, schema = draft_config(openapi, args.name)
    here = Path.cwd()
    for name in ("flint.toml", "schema.flint"):
        if (here / name).exists():
            raise ValueError(f"{name} already exists here; not overwriting it")
    (here / "flint.toml").write_text(toml)
    (here / "schema.flint").write_text(schema)
    print(f"Wrote flint.toml and schema.flint for {args.name}.")
    print("Next: fill in the reset in flint.toml, check the calls and records, "
          "then run flint learn .")
    return 0
