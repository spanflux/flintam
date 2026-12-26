"""Parse and print the records rule language."""

from __future__ import annotations

import re
from dataclasses import replace

from flint.records.rules import CallRules, Case, Effect, Expect, Test, World
from flint.records.schema import (
    CallSig,
    FieldType,
    Param,
    Path,
    RecordType,
    Schema,
    Value,
)


class RecordsParseError(ValueError):
    def __init__(self, message: str, line: int):
        super().__init__(f"line {line}: {message}")
        self.line = line


ParseError = RecordsParseError

_NAME = r"[A-Za-z_]\w*"
_PATH = rf"{_NAME}(?:\.{_NAME})*"
_OPS = r"!=|<=|>=|=|<|>"


# --------------------------------------------------------------------- parsing


def _strip_comment(line: str) -> str:
    return line.split("--", 1)[0].strip()


def _split_top(text: str, sep: str = ",") -> list[str]:
    """Split on `sep`, ignoring separators inside braces and parentheses."""
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail or parts:
        parts.append(tail)
    return parts


def _words(text: str, line: int) -> tuple[str, ...]:
    words = tuple(w.strip() for w in text.split(","))
    if not words or not all(re.fullmatch(_NAME, w) for w in words):
        raise RecordsParseError(f"bad word list {{{text}}}", line)
    return words


class _Raw:
    """Lines of the file, grouped by block, before any checking."""

    def __init__(self):
        self.world: tuple[str, int] | None = None
        self.records: list[tuple[str, int, list[tuple[int, str]]]] = []
        self.calls: list[tuple[str, int, list[tuple[int, str]]]] = []
        self.expects: list[tuple[int, str]] = []


def _group(text: str) -> _Raw:
    raw = _Raw()
    state = None
    for no, original in enumerate(text.splitlines(), 1):
        line = _strip_comment(original)
        if not line:
            continue
        head = line.split(None, 1)[0]
        if head == "world":
            name = line[5:].strip()
            if raw.world or not re.fullmatch(_NAME, name):
                raise RecordsParseError("bad or repeated world line", no)
            raw.world = (name, no)
            state = None
        elif head == "record":
            name = line[6:].strip()
            if not re.fullmatch(_NAME, name):
                raise RecordsParseError(f"bad record name {name!r}", no)
            raw.records.append((name, no, []))
            state = "record"
        elif head == "call":
            raw.calls.append((line, no, []))
            state = "call"
        elif head == "expect":
            raw.expects.append((no, line[6:].strip()))
            state = None
        elif head == "case" or line.startswith("else"):
            if state != "call":
                raise RecordsParseError("case outside a call", no)
            raw.calls[-1][2].append((no, line))
        elif state == "record":
            raw.records[-1][2].append((no, line))
        else:
            raise RecordsParseError(f"unexpected line {line!r}", no)
    if raw.world is None:
        raise RecordsParseError("missing `world NAME` line", 1)
    return raw


def _build_schema(raw: _Raw) -> Schema:
    names = [n for n, _, _ in raw.records]
    for (n, no, _), i in zip(raw.records, range(len(names))):
        if n in names[:i]:
            raise RecordsParseError(f"record {n} declared twice", no)
    records = []
    for name, no, field_lines in raw.records:
        fields = []
        for fno, t in field_lines:
            if m := re.fullmatch(rf"({_NAME})\s*->\s*({_NAME})", t):
                if m[2] not in names:
                    raise RecordsParseError(f"unknown record type {m[2]}", fno)
                f = FieldType(m[1], "ref", target=m[2])
            elif m := re.fullmatch(rf"({_NAME})\s+(int|bool)", t):
                f = FieldType(m[1], m[2])
            elif m := re.fullmatch(rf"({_NAME})\s*\{{(.*)\}}", t):
                f = FieldType(m[1], "word", words=_words(m[2], fno))
            else:
                raise RecordsParseError(f"bad field {t!r}", fno)
            if any(f.name == g.name for g in fields):
                raise RecordsParseError(f"field {f.name} declared twice", fno)
            fields.append(f)
        records.append(RecordType(name, tuple(fields)))
    if "user" not in names:
        raise RecordsParseError("the world needs a `user` record", raw.world[1])
    user = records[names.index("user")]
    role = next((f for f in user.fields if f.name == "role"), None)
    if role is None or role.kind != "word":
        line = raw.records[names.index("user")][1]
        raise RecordsParseError("`user` needs a `role` field with words", line)

    calls = []
    for header, no, _ in raw.calls:
        m = re.fullmatch(
            rf"call\s+({_NAME})\s*\((.*)\)\s*(?:as\s+user\s+({_NAME}))?", header
        )
        if not m:
            raise RecordsParseError(f"bad call line {header!r}", no)
        params = []
        for p in _split_top(m[2]) if m[2].strip() else []:
            if pm := re.fullmatch(rf"\{{(.*)\}}\s+({_NAME})", p):
                params.append(Param(pm[2], "word", words=_words(pm[1], no)))
            elif pm := re.fullmatch(rf"({_NAME})\s+({_NAME})", p):
                if pm[1] in ("int", "bool"):
                    params.append(Param(pm[2], pm[1]))
                elif pm[1] in names:
                    params.append(Param(pm[2], "record", type=pm[1]))
                else:
                    raise RecordsParseError(f"unknown type {pm[1]}", no)
            else:
                raise RecordsParseError(f"bad argument {p!r}", no)
        used = [p.name for p in params] + ([m[3]] if m[3] else [])
        if len(set(used)) != len(used):
            raise RecordsParseError("an argument name is used twice", no)
        if any(c.name == m[1] for c in calls):
            raise RecordsParseError(f"call {m[1]} declared twice", no)
        calls.append(CallSig(m[1], tuple(params), m[3]))
    return Schema(raw.world[0], tuple(records), tuple(calls))


def _scope(schema: Schema, sig: CallSig) -> dict[str, str | tuple[str, ...]]:
    """Names usable in a path: record arguments map to their type, others to the words they can be."""
    scope: dict[str, str | tuple[str, ...]] = {
        p.name: (p.type if p.kind == "record" else p.words) for p in sig.params
    }
    if sig.caller:
        scope[sig.caller] = "user"
    return scope


def _check_path(schema: Schema, scope: dict, path: Path, line: int) -> None:
    root = path[0]
    if root not in scope:
        raise RecordsParseError(f"unknown name {root!r}", line)
    typ = scope[root]
    if len(path) > 1 and not isinstance(typ, str):
        raise RecordsParseError(f"{root} has no fields", line)
    if len(path) > 3:
        raise RecordsParseError(
            f"path {'.'.join(path)} goes more than one step through a reference", line
        )
    for i, step in enumerate(path[1:], 1):
        try:
            f = schema.record(typ).field(step)
        except KeyError:
            raise RecordsParseError(f"{typ} has no field {step!r}", line) from None
        if i < len(path) - 1:
            if f.kind != "ref":
                raise RecordsParseError(f"{step} is not a reference", line)
            typ = f.target


def _words_at(schema: Schema, scope: dict, path: Path) -> tuple[str, ...]:
    """The words a (checked) path can hold; none for a number, a bool or a record."""
    at = scope[path[0]]
    for step in path[1:]:
        f = schema.record(at).field(step)
        at = f.target if f.kind == "ref" else f.words
    return () if isinstance(at, str) else at


def _value(text: str, scope: dict | None, line: int, words: tuple[str, ...] = ()) -> Value | Path:
    """`words` are those of the field or argument the value belongs to: an app can have a word of
    its own called `none`, `true` or `false`, and there it means that word."""
    t = text.strip()
    if t in ("none", "true", "false") and t in words:
        return t
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if t == "true":
        return True
    if t == "false":
        return False
    if t == "none":
        return None
    if re.fullmatch(_PATH, t):
        if "." in t or (scope is not None and t in scope):
            return tuple(t.split("."))
        return t
    raise RecordsParseError(f"bad value {t!r}", line)


def _checked_value(schema, scope, text, line, words=()):
    v = _value(text, scope, line, words)
    if isinstance(v, tuple):
        _check_path(schema, scope, v, line)
    return v


def _parse_test(schema: Schema, scope: dict, text: str, line: int) -> Test:
    m = re.fullmatch(rf"({_PATH})\s+(is not none|is none)", text)
    if m:
        left = tuple(m[1].split("."))
        _check_path(schema, scope, left, line)
        return Test(left, "notnone" if m[2] == "is not none" else "none")
    m = re.fullmatch(rf"({_PATH})\s+in\s*\{{(.*)\}}", text)
    if m:
        left = tuple(m[1].split("."))
        _check_path(schema, scope, left, line)
        words = _words_at(schema, scope, left)
        items = frozenset(_value(w, None, line, words) for w in m[2].split(","))
        return Test(left, "in", items)
    m = re.fullmatch(rf"({_PATH})\s*({_OPS})\s*(.+)", text)
    if not m:
        raise RecordsParseError(f"bad test {text!r}", line)
    left = tuple(m[1].split("."))
    _check_path(schema, scope, left, line)
    return Test(left, m[2], _checked_value(schema, scope, m[3], line, _words_at(schema, scope, left)))


def _own_word(schema: Schema, typ: str, test: Test) -> Test:
    """In a line about one type of record, its name can be a word of the field on the left: a role
    called user, not the user."""
    own = test.right == (typ,) and typ in _words_at(schema, {typ: typ}, test.left)
    return replace(test, right=typ) if own else test


def _parse_tests(schema, scope, text, line) -> tuple[Test, ...]:
    return tuple(
        _parse_test(schema, scope, part, line)
        for part in re.split(r"\s+and\s+", text.strip())
    )


def _parse_effect(schema, scope, text, line) -> Effect:
    if m := re.fullmatch(rf"delete\s+({_NAME})", text):
        if not isinstance(scope.get(m[1]), str):
            raise RecordsParseError(f"delete needs a record argument, not {m[1]}", line)
        return Effect("delete", (m[1],))
    if m := re.fullmatch(rf"new\s+({_NAME})\s*\((.*)\)", text):
        try:
            rec = schema.record(m[1])
        except KeyError:
            raise RecordsParseError(f"unknown record type {m[1]}", line) from None
        fields = []
        for part in _split_top(m[2]) if m[2].strip() else []:
            fm = re.fullmatch(rf"({_NAME})(?:\s*=\s*(.+)|\s+is none)", part)
            if not fm:
                raise RecordsParseError(f"bad field setting {part!r}", line)
            try:
                words = rec.field(fm[1]).words
            except KeyError:
                raise RecordsParseError(f"{rec.name} has no field {fm[1]!r}", line) from None
            fields.append((fm[1], _checked_value(schema, scope, fm[2], line, words) if fm[2] else None))
        return Effect("new", type=rec.name, fields=tuple(fields))
    m = re.fullmatch(rf"({_PATH})(?:\s*(\+=|-=|=)\s*(.+)|\s+is none)", text)
    if not m:
        raise RecordsParseError(f"bad effect {text!r}", line)
    target = tuple(m[1].split("."))
    if len(target) < 2:
        raise RecordsParseError(f"{m[1]} is not a field", line)
    _check_path(schema, scope, target, line)
    if not m[2]:
        return Effect("set", target, None)
    kind = {"=": "set", "+=": "add", "-=": "sub"}[m[2]]
    return Effect(kind, target, _checked_value(schema, scope, m[3], line, _words_at(schema, scope, target)))


def _parse_case(schema, scope, line_text, no) -> Case:
    if m := re.fullmatch(r"else\s*->\s*(.+)", line_text):
        tests, outcome = (), m[1]
    elif m := re.fullmatch(r"case\s+(.+?)\s*->\s*(.+)", line_text):
        tests, outcome = _parse_tests(schema, scope, m[1], no), m[2]
    else:
        raise RecordsParseError(f"bad case line {line_text!r}", no)
    parts = _split_top(outcome)
    if not re.fullmatch(r"\d+", parts[0]):
        raise RecordsParseError(f"an outcome starts with a status code, not {parts[0]!r}", no)
    effects = tuple(_parse_effect(schema, scope, p, no) for p in parts[1:])
    if sum(e.kind == "new" for e in effects) > 1:
        raise RecordsParseError("at most one `new` per outcome", no)
    return Case(tests, int(parts[0]), effects)


def _parse_expect(schema, text, line) -> Expect:
    m = re.match(_PATH, text)
    if not m:
        raise RecordsParseError(f"bad expect {text!r}", line)
    typ = m[0].split(".")[0]
    try:
        schema.record(typ)
    except KeyError:
        raise RecordsParseError(f"expect starts with a record type, not {typ!r}", line) from None
    tests = _parse_tests(schema, {typ: typ}, text, line)
    if any(t.left[0] != typ for t in tests):
        raise RecordsParseError("an expect covers one record type", line)
    return Expect(typ, tuple(_own_word(schema, typ, t) for t in tests))


def parse_schema(text: str) -> Schema:
    """The schema part only: records and call lines. Cases and expects are ignored."""
    return _build_schema(_group(text))


def parse_expects(text: str) -> tuple[Expect, ...]:
    """The expect lines of a schema file (calls may have no cases)."""
    raw = _group(text)
    schema = _build_schema(raw)
    return tuple(_parse_expect(schema, t, n) for n, t in raw.expects)


def parse(text: str) -> World:
    raw = _group(text)
    schema = _build_schema(raw)
    calls = []
    for sig, (_, no, case_lines) in zip(schema.calls, raw.calls):
        scope = _scope(schema, sig)
        cases = [_parse_case(schema, scope, t, n) for n, t in case_lines]
        if not cases or cases[-1].tests:
            raise RecordsParseError(f"call {sig.name} must end with `else`", no)
        for (n, _), case in zip(case_lines[:-1], cases[:-1]):
            if not case.tests:
                raise RecordsParseError("`else` must be the last case", n)
        calls.append(CallRules(sig, tuple(cases)))
    expects = tuple(_parse_expect(schema, t, n) for n, t in raw.expects)
    return World(schema, tuple(calls), expects)


# -------------------------------------------------------------------- printing


def _fmt_value(v) -> str:
    if v is None:
        return "none"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, tuple):
        return ".".join(v)
    return str(v)


def _fmt_test(t: Test) -> str:
    left = ".".join(t.left)
    if t.op == "none":
        return f"{left} is none"
    if t.op == "notnone":
        return f"{left} is not none"
    if t.op == "in":
        return f"{left} in {{{', '.join(sorted(_fmt_value(v) for v in t.right))}}}"
    return f"{left} {t.op} {_fmt_value(t.right)}"


def format_tests(tests: tuple[Test, ...]) -> str:
    """Tests joined by `and`, as a case writes them."""
    return " and ".join(_fmt_test(t) for t in tests)


def _fmt_effect(e: Effect, schema: Schema | None = None, scope: dict | None = None) -> str:
    """With the schema and the call's names, emptying a field whose own words include `none` is
    written `is none`, since `= none` there sets the word."""
    if e.kind == "delete":
        return f"delete {e.target[0]}"
    if e.kind == "new":
        words = {f.name: f.words for f in schema.record(e.type).fields} if schema else {}
        inner = ", ".join(f"{k} is none" if v is None and "none" in words.get(k, ()) else f"{k}={_fmt_value(v)}"
                          for k, v in e.fields)
        return f"new {e.type}({inner})"
    target = ".".join(e.target)
    if schema and e.kind == "set" and e.value is None and "none" in _words_at(schema, scope, e.target):
        return f"{target} is none"
    op = {"set": "=", "add": "+=", "sub": "-="}[e.kind]
    return f"{target} {op} {_fmt_value(e.value)}"


def format_effect(e: Effect) -> str:
    """One effect, as an outcome writes it."""
    return _fmt_effect(e)


def _fmt_condition(case: Case) -> str:
    return "case " + " and ".join(_fmt_test(t) for t in case.tests) if case.tests else "else"


def _fmt_outcome(case: Case, schema: Schema | None = None, scope: dict | None = None) -> str:
    return ", ".join([str(case.code)] + [_fmt_effect(e, schema, scope) for e in case.effects])


def format_case(case: Case) -> str:
    return f"{_fmt_condition(case)} -> {_fmt_outcome(case)}"


def _fmt_field(f: FieldType) -> str:
    if f.kind == "ref":
        return f"-> {f.target}"
    if f.kind == "word":
        return "{" + ", ".join(f.words) + "}"
    return f.kind


def _fmt_param(p: Param) -> str:
    if p.kind == "record":
        return f"{p.type} {p.name}"
    if p.kind == "word":
        return "{" + ", ".join(p.words) + "} " + p.name
    return f"{p.kind} {p.name}"


def _fmt_header(sig: CallSig) -> str:
    out = f"call {sig.name}({', '.join(_fmt_param(p) for p in sig.params)})"
    return out + (f" as user {sig.caller}" if sig.caller else "")


def _schema_lines(schema: Schema) -> list[str]:
    lines = [f"world {schema.world}", ""]
    for r in schema.records:
        lines.append(f"record {r.name}")
        width = max((len(f.name) for f in r.fields), default=0)
        lines += [f"  {f.name.ljust(width)} {_fmt_field(f)}" for f in r.fields]
    return lines


def format_schema(schema: Schema) -> str:
    lines = _schema_lines(schema)
    for sig in schema.calls:
        lines += ["", _fmt_header(sig)]
    return "\n".join(lines) + "\n"


def strip_cases(text: str) -> str:
    """The schema part of a rules file: records and call lines, no cases, no expects."""
    return format_schema(parse_schema(text))


def format_world(
    world: World,
    notes: dict[tuple[str, int | None], list[str]] | None = None,
    surprises: list[str] = (),
    header: list[str] = (),
) -> str:
    notes = notes or {}
    lines = [f"-- {h}".rstrip() for h in header]
    lines += _schema_lines(world.schema)
    for rules in world.calls:
        lines += ["", _fmt_header(rules.sig)]
        scope = _scope(world.schema, rules.sig)
        conds = [_fmt_condition(c) for c in rules.cases]
        width = max(len(c) for c in conds)
        for i, (case, cond) in enumerate(zip(rules.cases, conds)):
            lines.append(f"  {cond.ljust(width)} -> {_fmt_outcome(case, world.schema, scope)}")
            lines += [f"      -- {n}" for n in notes.get((rules.sig.name, i), [])]
        lines += [f"  -- {n}" for n in notes.get((rules.sig.name, None), [])]  # those of the whole call
    if world.expects:
        lines.append("")
        for ex in world.expects:
            lines.append("expect " + " and ".join(_fmt_test(t) for t in ex.tests))
    if surprises:
        lines += ["", "-- surprises"]
        lines += [f"--   {s}" for s in surprises]
    return "\n".join(lines) + "\n"
