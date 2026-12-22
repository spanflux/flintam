"""A first draft of `flint.toml` and `schema.flint` from an OpenAPI document.
The draft is a starting point: the user edits it."""

from __future__ import annotations

import json
import re

WRITE_METHODS = ("post", "put", "patch", "delete")


def _snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", name).lower()


def _world_name(name: str) -> str:
    """A schema world name from whatever the person typed: letters, digits, underscores."""
    word = re.sub(r"\W+", "_", _snake(name.strip())).strip("_")
    if not word:
        return "app"
    return word if re.match(r"[A-Za-z_]", word) else f"app_{word}"


def _ref_name(node: dict) -> str | None:
    ref = node.get("$ref") if isinstance(node, dict) else None
    return ref.rsplit("/", 1)[-1] if isinstance(ref, str) else None


def _is_int(node: dict) -> bool:
    return isinstance(node, dict) and node.get("type") == "integer"


def _plurals(name: str) -> set[str]:
    out = {name + "s", name + "es"}
    if name.endswith("y"):
        out.add(name[:-1] + "ies")
    return out


def _words(values: list) -> str:
    return "{" + ", ".join(re.sub(r"\W", "_", str(v)) for v in values) + "}"


def _kind_of(node: dict, records: set[str], key: str, linked: dict[str, str] | None = None) -> str | None:
    """The schema text for one property, or None when the language can't hold it.
    `linked` maps an `_id` field to the record a response link reads with it."""
    if key.endswith("_id") and key[:-3] in records and _is_int(node):
        return f"-> {key[:-3]}"
    if key.endswith("_id") and _is_int(node) and (linked or {}).get(key) in records:
        return f"-> {linked[key]}"
    target = _ref_name(node)
    if target and _snake(target) in records:
        return f"-> {_snake(target)}"
    if node.get("enum") and node.get("type", "string") == "string":
        return _words(node["enum"])
    if node.get("type") == "boolean":
        return "bool"
    if _is_int(node):
        return "int"
    return None


def _short(name: str, used: set[str]) -> str:
    base = name[:1]
    candidate, n = base, 1
    while candidate in used:
        n += 1
        candidate = f"{base}{n}"
    used.add(candidate)
    return candidate


def _resolve(node: dict, doc: dict) -> dict:
    name = _ref_name(node)
    if name:
        return doc.get("components", {}).get("schemas", {}).get(name, {})
    return node


def _param_type(op: dict, item: dict, pname: str) -> str | None:
    """The declared schema type of path parameter `pname`, if any."""
    for param in (op.get("parameters") or []) + (item.get("parameters") or []):
        if isinstance(param, dict) and param.get("name") == pname and param.get("in") == "path":
            return (param.get("schema") or {}).get("type")
    return None


def _links(openapi: dict, plural_of: dict[str, str]) -> dict[str, dict[str, str]]:
    """{record: {field: record it points to}}, from response links that read a record
    by one of the response body's fields ("$response.body#/customer_id" -> get_user)."""
    reads: dict[str, str] = {}
    for path, item in openapi.get("paths", {}).items():
        segs = [s for s in path.split("/") if s]
        op = item.get("get") if isinstance(item, dict) else None
        if isinstance(op, dict) and op.get("operationId") and len(segs) == 2 \
                and segs[0] in plural_of and re.fullmatch(r"\{.+\}", segs[1]):
            reads[op["operationId"]] = plural_of[segs[0]]
    out: dict[str, dict[str, str]] = {}
    for item in openapi.get("paths", {}).values():
        for op in (item.values() if isinstance(item, dict) else []):
            if not isinstance(op, dict):
                continue
            for resp in (op.get("responses") or {}).values():
                if not isinstance(resp, dict):
                    continue
                source = _ref_name(resp.get("content", {}).get("application/json", {}).get("schema", {}))
                for link in (resp.get("links") or {}).values():
                    target = reads.get(link.get("operationId")) if isinstance(link, dict) else None
                    for value in (link.get("parameters") or {}).values() if target else []:
                        m = re.fullmatch(r"\$response\.body#/(\w+_id)", str(value))
                        if m and source:
                            out.setdefault(_snake(source), {})[m.group(1)] = target
    return out


def _unprefix(openapi: dict) -> dict:
    """The document with namespaced schema names (`models.Project`, from Go and Java tools)
    shortened to their last part, and every `$ref` to them rewritten. A short name two
    schemas would share keeps its full name."""
    schemas = openapi.get("components", {}).get("schemas", {})
    short = {n: n.rsplit(".", 1)[-1] for n in schemas if "." in n}
    taken = [s for s in short.values()] + [n for n in schemas if "." not in n]
    rename = {n: s for n, s in short.items() if taken.count(s) == 1}
    if not rename:
        return openapi
    prefix = "#/components/schemas/"

    def walk(node):
        if isinstance(node, dict):
            out = {k: walk(v) for k, v in node.items()}
            ref = out.get("$ref")
            if isinstance(ref, str) and ref.startswith(prefix) and ref[len(prefix):] in rename:
                out["$ref"] = prefix + rename[ref[len(prefix):]]
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    doc = walk(openapi)
    doc["components"]["schemas"] = {rename.get(n, n): v for n, v in doc["components"]["schemas"].items()}
    return doc


# String fields the rule language can't hold, but a service often refuses a create without.
# The draft sends a fixed value for them, so the call can succeed at all.
FILL_NAMES = ("title", "name")
FILL_VALUE = "flint"


def _fills(rb: dict) -> dict[str, str]:
    props = rb.get("properties", {})
    required = set(rb.get("required") or [])
    out = {}
    for key, node in props.items():
        if not isinstance(node, dict) or node.get("type") != "string" or node.get("enum"):
            continue
        if node.get("format") in ("email", "password", "date-time", "date", "binary", "uri"):
            continue
        if key in required or key in FILL_NAMES:
            out[key] = FILL_VALUE
    return out


def draft_config(openapi: dict, name: str) -> tuple[str, str]:
    """Return (flint.toml text, schema.flint text) drafted from `openapi`."""
    openapi = _unprefix(openapi)
    schemas = openapi.get("components", {}).get("schemas", {})
    records: dict[str, dict] = {}
    for sname, node in schemas.items():
        props = node.get("properties", {}) if isinstance(node, dict) else {}
        if _is_int(props.get("id", {})):
            records[_snake(sname)] = props
    names = set(records)
    plural_of = {p: r for r in names for p in _plurals(r)}
    links = _links(openapi, plural_of)

    # records
    schema_lines = [f"world {_world_name(name)}", ""]
    for rname, props in records.items():
        schema_lines.append(f"record {rname}")
        for key, node in props.items():
            if key == "id":
                continue
            kind = _kind_of(node, names, key, links.get(rname))
            fname = key[:-3] if kind and kind.startswith("->") and key.endswith("_id") else key
            if kind is None:
                schema_lines.append(f"  -- {key}: not expressible in the rule language, left out")
            else:
                schema_lines.append(f"  {fname} {kind}")
        if rname == "user" and not (_kind_of(props.get("role", {}), names, "role") or "").startswith("{"):
            # the rule language tells callers apart by role; a service without roles has one
            schema_lines += ["  -- the service sends no role, so every user has the one role user",
                             "  role {user}"]
    has_user = "user" in records
    if has_user:
        user_read = any(p.strip("/") in _plurals("user") | {"user"} for p in openapi.get("paths", {})
                        if p.count("/") == 1 and isinstance(openapi["paths"][p].get("get"), dict)) \
            and any(re.fullmatch(r"/users/\{[^}]+\}", p) for p in openapi.get("paths", {}))
        if not user_read and not (_kind_of(records["user"].get("role", {}), names, "role") or "").startswith("{"):
            # no way to read a user by id: the users are the ones the tokens name
            start = schema_lines.index("record user")
            stop = next((i for i in range(start + 1, len(schema_lines))
                         if schema_lines[i].startswith("record ")), len(schema_lines))
            schema_lines[start:stop] = [
                "record user",
                "  -- the service can't read a user by id: the users are the ones [identity] tokens name",
                "  role {user}"]

    toml = ["[service]", f"name = {json.dumps(name)}"]
    servers = openapi.get("servers") or [{}]
    toml.append(f"base = {json.dumps(servers[0].get('url', 'http://localhost:8000'))}")
    drafted = {m.upper() for item in openapi.get("paths", {}).values() if isinstance(item, dict)
               for m in ("put", "patch") if isinstance(item.get(m), dict)}
    allow = ["GET /*", "POST /*"] + [f"{m} /*" for m in ("PUT", "PATCH") if m in drafted]
    toml += ['reset = ""  # fill in: "POST /__reset" or "cmd: ./reset.sh"',
             f"allow = {json.dumps(allow)}", "", "[identity]", 'header = "X-User"', ""]

    read: dict[str, str] = {}
    lst: dict[str, str] = {}
    calls: list[tuple[str, str, str, dict, str | None, list[str]]] = []
    for path, item in openapi.get("paths", {}).items():
        segs = [s for s in path.split("/") if s]
        for method in ("get",) + WRITE_METHODS:
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            first = plural_of.get(segs[0]) if segs else None
            if method == "get":
                if first and len(segs) == 1:
                    lst[first] = f"GET {path}"
                elif first and len(segs) == 2 and segs[1] == "{id}":
                    read[first] = f"GET {path}"
                continue
            cname = op.get("operationId") or _snake(f"{method}_{'_'.join(s.strip('{}') for s in segs)}")
            calls.append((cname, method.upper(), path, op, first, segs))

    for rname in records:
        if rname in read and rname in lst:
            toml += [f"[records.{rname}]", f"read = {json.dumps(read[rname])}",
                     f"list = {json.dumps(lst[rname])}", ""]

    left_out = [(cname, path) for cname, method, path, *_ in calls if method == "DELETE"]
    calls = [c for c in calls if c[1] != "DELETE"]
    for cname, path in left_out:
        pattern = "/".join("*" if re.fullmatch(r"\{.+\}", s) else s for s in path.split("/"))
        toml += [f"# {cname} (DELETE {path}) is left out: FlintAM never deletes unless allowed. To try it,",
                 f"# add the call here and to schema.flint, and \"DELETE {pattern}\" to allow.", ""]
    items = openapi.get("paths", {})
    for cname, method, path, op, first, segs in calls:
        used: set[str] = set()
        params: list[str] = []
        new_path = path
        for i, seg in enumerate(segs):
            m = re.fullmatch(r"\{(.+)\}", seg)
            if not m:
                continue
            pname = m.group(1)
            declared = _param_type(op, items.get(path, {}), pname)
            rtype = plural_of.get(segs[i - 1]) if i and declared in (None, "integer") else None
            if rtype is None and pname.endswith("_id") and pname[:-3] in names:
                rtype = pname[:-3]
            arg = _short(rtype or pname, used)
            new_path = new_path.replace("{" + pname + "}", "{" + arg + "}")
            params.append(f"{rtype} {arg}" if rtype else f"int {arg}")
        body: dict[str, str] = {}
        content = (op.get("requestBody", {}).get("content", {}).get("application/json", {}))
        rb = _resolve(content.get("schema", {}), openapi)
        for key, node in rb.get("properties", {}).items():
            if key == "id":
                continue
            kind = _kind_of(node, names, key)
            if kind is None:
                continue
            if kind.startswith("->"):
                rtype = kind[3:]
                arg = _short(rtype, used)
                params.append(f"{rtype} {arg}")
            else:
                arg = _short(key, used) if key in used else key
                used.add(arg)
                params.append(f"{kind} {arg}")
            body[key] = arg
        fills = {k: v for k, v in _fills(rb).items() if k not in body}
        creates = None
        # A POST or PUT to a collection (`/orders`, `/projects/{p}/tasks`) that answers with
        # one of that collection's records creates it.
        if method in ("POST", "PUT") and segs and not re.fullmatch(r"\{.+\}", segs[-1]):
            for code, resp in op.get("responses", {}).items():
                target = _ref_name(resp.get("content", {}).get("application/json", {}).get("schema", {}))
                if (str(code).startswith("2") and target and _snake(target) in names
                        and plural_of.get(segs[-1]) == _snake(target)):
                    creates = _snake(target)
        schema_lines += ["", f"call {cname}({', '.join(params)})" + (" as user u" if has_user else "")]
        toml += [f"[calls.{cname}]", f"request = {json.dumps(f'{method} {new_path}')}"]
        if body:
            toml.append("body = { " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in body.items()) + " }")
        if fills:
            toml.append("fixed = { " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in fills.items()) + " }")
        if creates:
            toml.append(f"creates = {json.dumps(creates)}")
        toml.append("")
    if not has_user:
        schema_lines += ["", "-- add a `user` record with a `role` field: every call is made as a user"]
    return "\n".join(toml).rstrip() + "\n", "\n".join(schema_lines) + "\n"
