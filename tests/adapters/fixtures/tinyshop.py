"""A small HTTP service for the adapter tests: the shop rules of
fixtures/tinyshop/true.flint, served by the rule engine itself.

Besides the shop it has `/text` (a plain-text answer) and `/empty` (204, no body),
and it records every request it gets in `server.requests`."""

from __future__ import annotations

import copy
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from flint.records.engine import step
from flint.records.lang import parse
from flint.records.schema import Call

FOLDER = Path(__file__).parent / "tinyshop"
START = {
    "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
    "product": {1: {"stock": 3, "price": 10}, 2: {"stock": 0, "price": 5}},
    "order": {},
}
PLURALS = {"user": "users", "product": "products", "order": "orders"}
# path pattern -> (call name, argument names for the path groups, body key -> argument)
CALLS = [
    (r"/orders", "create_order", [], {"product_id": "p", "qty": "qty", "coupon": "coupon"}),
    (r"/orders/(\d+)/cancel", "cancel", ["o"], {}),
    (r"/orders/(\d+)/pay", "pay", ["o"], {}),
    (r"/orders/(\d+)/ship", "ship", ["o"], {}),
    (r"/orders/(\d+)/refund", "refund", ["o"], {}),
    (r"/products/(\d+)/restock", "restock", ["p"], {"n": "n"}),
]


class TinyShop:
    def __init__(self, tokens: dict[str, int] | None = None):
        self.world = parse((FOLDER / "true.flint").read_text())
        self.tokens = tokens or {}
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str]] = []
        self.auth_seen: set[str] = set()
        self.redirect_to = ""
        self.forbidden: set[str] = set()  # paths answered 403
        self.fail_after: int | None = None  # answer 500 to every request past this many
        self.breaks_off = False  # send half of every answer, then close the connection
        self.reset()

    def reset(self):
        self.state = copy.deepcopy(START)

    def row(self, kind, rid):
        rec = self.state[kind][rid]
        out = {"id": rid}
        for name, value in rec.items():
            ref = self.world.schema.record(kind).field(name).kind == "ref"
            out[f"{name}_id" if ref else name] = value
        return out

    def user_of(self, headers):
        auth = headers.get("Authorization")
        if auth:
            self.auth_seen.add(auth)
            return self.tokens.get(auth.removeprefix("Bearer "))
        try:
            return int(headers.get("X-User"))
        except (TypeError, ValueError):
            return None

    def dispatch(self, method, path, headers, raw):
        self.requests.append((method, path))
        if self.fail_after is not None and len(self.requests) > self.fail_after:
            return 500, {"error": "down"}
        if path in self.forbidden:
            return 403, {"error": "forbidden"}
        if path == "/__reset":
            self.reset()
            return 200, {"reset": True}
        if path == "/redirect":
            return 302, None
        if path == "/text":
            return 200, "all good"
        if path == "/empty":
            return 204, None
        if method == "GET":
            for kind, plural in PLURALS.items():
                if path == f"/{plural}":
                    return 200, [self.row(kind, rid) for rid in sorted(self.state[kind])]
                m = re.fullmatch(rf"/{plural}/(\d+)", path)
                if m:
                    rid = int(m.group(1))
                    if rid not in self.state[kind]:
                        return 404, {"error": "not found"}
                    return 200, self.row(kind, rid)
            return 404, {"error": "no such route"}
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            return 400, {"error": "body must be JSON"}
        for pattern, name, path_args, wire in CALLS:
            m = re.fullmatch(pattern, path)
            if method == "POST" and m:
                args = {a: int(g) for a, g in zip(path_args, m.groups())}
                args.update({arg: body.get(key) for key, arg in wire.items()})
                outcome, self.state, _ = step(
                    self.world, self.state, Call(name, tuple(args.items()), self.user_of(headers)))
                if outcome.created:
                    return outcome.code, self.row(*outcome.created)
                return outcome.code, {"code": outcome.code}
        return 404, {"error": "no such route"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def handle_any(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        shop = self.server.shop
        with shop.lock:
            code, payload = shop.dispatch(method, self.path.split("?", 1)[0], self.headers, raw)
        if payload is None:
            data, kind = b"", "application/json"
        elif isinstance(payload, str):
            data, kind = payload.encode(), "text/plain"
        else:
            data, kind = json.dumps(payload).encode(), "application/json"
        self.send_response(code)
        self.send_header("Content-Type", kind)
        if code == 302:
            self.send_header("Location", self.server.shop.redirect_to + "/orders")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data[:len(data) // 2] if shop.breaks_off else data)
        self.close_connection = self.close_connection or shop.breaks_off

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")


def make_server(tokens: dict[str, int] | None = None) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.shop = TinyShop(tokens)
    return server
