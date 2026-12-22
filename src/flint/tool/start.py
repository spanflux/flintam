"""The one-line start: `flint learn http://localhost:3000`.

Flint finds the service's OpenAPI document at the usual places, drafts
`flint.toml` and `schema.flint` in a folder named after the service, and
learns it. The reset between tries can be any command, such as restarting a
Docker container. A second run with the same address uses the folder from
last time, with any edits the person made to it.
"""

from __future__ import annotations

import json
import re
import shlex
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from flint.adapters.config import ConfigError, load_config, split_request
from flint.adapters.draft import draft_config
from flint.hosted.client import tls
from flint.adapters.http import wait_ready  # noqa: F401  (part of this module's interface)
from flint.adapters.sandbox import check_host, host_of

# Where services usually publish their OpenAPI document, most common first.
SPEC_PATHS = (
    "/openapi.json", "/openapi3.json", "/v3/api-docs", "/swagger.json", "/swagger/v1/swagger.json",
    "/api/openapi.json", "/api/v1/openapi.json", "/api-docs", "/api/docs.json", "/docs/openapi.json",
    "/openapi3.v1.json", "/swagger.v1.json", "/api/v1/docs.json", "/api/v1/swagger.json",
    "/server/specs/oas", "/api/swagger.json",
)

RESET_HELP = (
    "FlintAM needs a way to put the service back to its start between tries. Pass one with "
    "--reset, either a command, such as --reset \"docker compose down -v && docker compose up -d\" "
    "(this deletes the containers' data, so use it only on a test copy), or a call the service "
    "offers, such as --reset \"POST /__reset\".")


def is_url(arg: str) -> bool:
    return bool(re.match(r"https?://", arg))


def _fetch_json(url: str):
    """The JSON at `url`, or None when it isn't there or isn't JSON."""
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10, context=tls()) as response:
            return json.loads(response.read())
    except (urllib.error.URLError, OSError, ValueError):
        return None


def load_spec(path: Path):
    """An OpenAPI document from a JSON file, or a YAML one when PyYAML is installed."""
    text = path.read_text()
    try:
        return json.loads(text)
    except ValueError:
        pass
    try:
        import yaml  # optional: Flint itself needs only numpy
    except ImportError:
        raise ValueError(f"{path} is not JSON. For a YAML file, run `pip install pyyaml` "
                         f"and try again, or save it as JSON") from None
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        raise ValueError(f"{path} is neither JSON nor YAML") from None


def _is_spec(doc) -> bool:
    return isinstance(doc, dict) and isinstance(doc.get("paths"), dict) and (
        str(doc.get("openapi", "")).startswith("3") or str(doc.get("swagger", "")).startswith("2"))


def find_spec(base: str) -> tuple[str, dict]:
    """(address, document) of the first OpenAPI or Swagger document at a usual place."""
    root = base.rstrip("/")
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(root))
    tried = []
    for prefix in dict.fromkeys((root, origin)):
        for path in SPEC_PATHS:
            url = prefix + path
            tried.append(url)
            doc = _fetch_json(url)
            if _is_spec(doc):
                return url, doc
    raise ValueError(
        f"no OpenAPI document at {root}: tried {', '.join(p for p in SPEC_PATHS[:4])} and "
        f"{len(tried) - 4} more. Save the service's OpenAPI document as JSON and pass it with "
        f"--spec FILE.")


def _swap_refs(node):
    if isinstance(node, dict):
        return {k: (v.replace("#/definitions/", "#/components/schemas/") if k == "$ref"
                    and isinstance(v, str) else _swap_refs(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [_swap_refs(v) for v in node]
    return node


def to_openapi3(doc: dict) -> dict:
    """A Swagger 2.0 document as the OpenAPI 3 shape the drafter reads; OpenAPI 3 as it is."""
    if not str(doc.get("swagger", "")).startswith("2"):
        return doc
    doc = _swap_refs(doc)
    paths = {}
    for path, item in doc.get("paths", {}).items():
        if not isinstance(item, dict):
            continue
        new_item = {}
        for method, op in item.items():
            if not isinstance(op, dict):
                continue
            op = dict(op)
            params = op.get("parameters", [])
            body = next((p for p in params if isinstance(p, dict) and p.get("in") == "body"), None)
            op["parameters"] = [
                {**p, "schema": {k: p[k] for k in ("type", "format", "enum") if k in p}}
                for p in params if isinstance(p, dict) and p.get("in") not in ("body", "formData")]
            if body is not None:
                op["requestBody"] = {"content": {"application/json": {"schema": body.get("schema", {})}}}
            op["responses"] = {
                code: {**{k: v for k, v in r.items() if k != "schema"},
                       **({"content": {"application/json": {"schema": r["schema"]}}}
                          if isinstance(r, dict) and "schema" in r else {})}
                for code, r in op.get("responses", {}).items() if isinstance(r, dict)}
            new_item[method] = op
        paths[path] = new_item
    return {"openapi": "3.0.0", "info": doc.get("info", {}),
            "servers": [{"url": doc.get("basePath", "") or ""}],
            "paths": paths, "components": {"schemas": doc.get("definitions", {})}}


def service_name(doc: dict, base: str) -> str:
    title = str(doc.get("info", {}).get("title", "")).lower()
    title = re.sub(r"\b(api|rest|openapi|swagger|documentation|docs)\b", " ", title)
    slug = re.sub(r"[^a-z0-9]+", "-", title).strip("-")
    return slug or re.sub(r"[^a-z0-9]+", "-", host_of(base).lower()).strip("-") or "service"


def _base_with_server_path(base: str, doc: dict) -> str:
    """The address given, plus the path part of the document's first server, if any."""
    servers = doc.get("servers") or [{}]
    path = urlsplit(str(servers[0].get("url", "") or "")).path.rstrip("/")
    base = base.rstrip("/")
    return base if not path or urlsplit(base).path.rstrip("/").endswith(path) else base + path


def _reset_value(reset: str) -> str:
    text = reset.strip()
    if text.startswith("cmd:"):
        text = text[4:].strip()
        return "cmd: " + text if not re.search(r"&&|\|\||[;|<>`$]", text) or text.startswith("sh -c ") \
            else "cmd: sh -c " + shlex.quote(text)
    try:
        split_request(text, "reset")
        return text
    except ConfigError:
        pass
    if re.search(r"&&|\|\||[;|<>`$]", text):  # the reset runs without a shell; this one needs one
        return "cmd: sh -c " + shlex.quote(text)
    return "cmd: " + text


def write_start(folder: Path, doc: dict, name: str, base: str, reset: str,
                token_env: str | None = None, scheme: str | None = None) -> Path:
    """Draft `flint.toml` and `schema.flint` into `folder` for the service at `base`."""
    doc = to_openapi3(doc)
    toml, schema = draft_config(doc, name)
    toml = re.sub(r'^base = .*$', f"base = {json.dumps(_base_with_server_path(base, doc))}", toml,
                  count=1, flags=re.M)
    toml = re.sub(r'^reset = .*$', f"reset = {json.dumps(_reset_value(reset))}", toml,
                  count=1, flags=re.M)
    if token_env:
        identity = f"[identity]\nscheme = {json.dumps(scheme or 'Bearer')}\ntokens = {{ 1 = {json.dumps(token_env)} }}\n"
        toml = re.sub(r'^\[identity\]\nheader = .*\n', identity, toml, count=1, flags=re.M)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "flint.toml").write_text(toml)
    (folder / "schema.flint").write_text(schema)
    return folder


def _existing(base: str) -> Path | None:
    """A folder here whose flint.toml was made for this address."""
    want = base.rstrip("/")
    for toml in sorted(Path.cwd().glob("flint-*/flint.toml")):
        try:
            if load_config(toml).base.startswith(want):
                return toml.parent
        except (ConfigError, OSError):
            continue
    return None


def prepare(args) -> Path:
    """The folder `flint learn <url>` learns: from last time, or drafted now."""
    base = args.game.rstrip("/")
    check_host(base, set(args.allow_host or []))  # before any request, as for every service
    folder = _existing(base)
    if folder is not None and not args.spec:
        print(f"Using {folder.name}/flint.toml from last time.")
        return folder
    if not args.reset:
        raise ValueError(RESET_HELP)
    if args.spec:
        source = args.spec
        doc = load_spec(Path(args.spec))
    else:
        source, doc = find_spec(base)
    if not _is_spec(doc):
        raise ValueError(f"{source} is not an OpenAPI 3 or Swagger 2 document")
    name = args.name or service_name(doc, base)
    folder = Path.cwd() / f"flint-{name}"
    if (folder / "flint.toml").exists():
        raise ValueError(f"{folder.name}/flint.toml exists for another address; pass --name")
    write_start(folder, doc, name, base, args.reset, args.token_env, args.auth_scheme)
    calls = len(load_config(folder).calls)
    print(f"Found the OpenAPI document at {source}: {len(doc.get('paths', {}))} paths, "
          f"{calls} calls FlintAM can make.")
    print(f"Wrote {folder.name}/flint.toml and schema.flint; edit them to change what FlintAM tries. "
          f"Learning {name} now.")
    _public_rules(folder, doc, args)
    print()
    return folder


def _public_rules(folder: Path, doc: dict, args) -> None:
    """When the FlintAM mind has learned this very API (the same OpenAPI document),
    keep its rules beside the drafts: the run tries them first."""
    from flint.hosted import mind
    from flint.hosted.client import HostedError
    from flint.tool.commands import PUBLIC_RULES
    if getattr(args, "local", False):
        return
    try:
        h = mind.reachable()
        found = h and mind.public_system(h, mind.spec_hash(doc))
    except HostedError:
        return  # the mind is optional; the run says so itself
    if not found:
        return
    (folder / PUBLIC_RULES).write_text(found["rules"])
    source = f" ({found['source']})" if found.get("source") else ""
    print(f"FlintAM mind knows this API: {found['name']}{source}, {found.get('cases', 0)} cases. "
          f"Its rules are in {folder.name}/{PUBLIC_RULES}.")


def learn_url(args) -> int:
    from flint.tool.commands import learn_service
    args.game = str(prepare(args))
    return learn_service(args)
