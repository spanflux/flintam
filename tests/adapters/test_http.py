import dataclasses
import itertools
import json
from pathlib import Path

import pytest

from flint.adapters.base import Unreadable
from flint.adapters.config import CallConfig, ConfigError, load_config
from flint.adapters.draft import draft_config
from flint.adapters.http import AdapterError, HttpAdapter, check_match
from flint.adapters.sandbox import SandboxError
from flint.records.engine import step
from flint.records.lang import parse, parse_schema, strip_cases
from flint.records.mind import learn
from flint.records.schema import Call, Outcome
from flint.tool.rulesfile import write_evidence, write_rules

TINY = Path(__file__).parent / "fixtures" / "tinyshop"
SERVICES = Path(__file__).parents[2] / "src" / "flint" / "bench" / "services"


def tiny(url, **changes):
    config = dataclasses.replace(load_config(TINY, base=url), **changes)
    return config, parse((TINY / "true.flint").read_text()).schema


def test_no_reset_refused(served):
    config, schema = tiny(served().url, reset="")
    with pytest.raises(ConfigError, match="reset"):
        HttpAdapter(config, schema)


def test_production_base_refused_at_construction():
    config, schema = tiny("https://api.example.com")
    with pytest.raises(SandboxError, match="--allow-host"):
        HttpAdapter(config, schema)
    HttpAdapter(config, schema, allow_hosts={"api.example.com"})


def test_configured_call_outside_allow_errors_before_any_request(served):
    running = served()
    config, schema = tiny(running.url, allow=["GET /*", "POST /orders"])
    with pytest.raises(ConfigError) as e:
        HttpAdapter(config, schema)
    for name in ("cancel", "pay", "ship", "refund", "restock"):
        assert name in str(e.value)
    assert "create_order" not in str(e.value)  # POST /orders is allowed
    assert running.shop.requests == []


def test_path_values_are_percent_encoded(served):
    config, schema = tiny(served().url)
    adapter = HttpAdapter(config, schema)
    assert adapter._path("/orders/{o}/pay", {"o": "a/b c?d"}) == "/orders/a%2Fb%20c%3Fd/pay"
    assert adapter._path("/orders/{o}/pay", {"o": 7}) == "/orders/7/pay"


def test_a_value_cannot_climb_out_of_its_pattern(served):
    running = served()
    config, schema = tiny(running.url, allow=["GET /*", "POST /orders", "POST /orders/*", "POST /products/*"])
    adapter = HttpAdapter(config, schema)
    with pytest.raises(SandboxError):
        adapter.call(Call("pay", (("o", ".."),), caller=1))  # /orders/../pay
    assert running.shop.requests == []
    adapter.call(Call("pay", (("o", "../admin/wipe"),), caller=1))  # one encoded segment
    assert running.shop.requests == [("POST", "/orders/..%2Fadmin%2Fwipe/pay")]


def test_disallowed_call_never_sent(served):
    running = served()
    config, schema = tiny(running.url)
    adapter = HttpAdapter(config, schema)
    adapter.config.allow = ["GET /*"]  # narrowed after the start check
    with pytest.raises(SandboxError):
        adapter.call(Call("pay", (("o", 1),), caller=1))
    assert running.shop.requests == []


def test_a_link_has_two_names_and_a_field_with_one_word_needs_none(served):
    running = served()
    # the products have a color the app doesn't send, and a kind of which there is only one
    text = (TINY / "schema.flint").read_text().replace("  price int\n", "  price int\n  color {red, blue}\n  kind {thing}\n")
    adapter = HttpAdapter(tiny(running.url)[0], parse_schema(text))
    adapter.call(Call("create_order", (("p", 1), ("qty", 1), ("coupon", False)), caller=1))
    assert adapter.missing_fields() == []  # nothing was read, so nothing is known
    for ref in (("order", 1), ("product", 1), ("user", 1)):
        adapter.read(ref)
    assert adapter.missing_fields() == [("product", "color")]  # an order's product is in product_id


def test_redirect_is_not_followed(served, monkeypatch):
    monkeypatch.setenv("TINY_TOKEN_1", "s3cr3t-value")
    other, first = served(), served(tokens={"s3cr3t-value": 1})
    first.shop.redirect_to = other.url
    config, _ = tiny(first.url, tokens={1: "TINY_TOKEN_1"})
    schema = parse_schema((TINY / "schema.flint").read_text() + "\ncall hop() as user u\n")
    calls = {**config.calls, "hop": CallConfig("GET", "/redirect")}
    adapter = HttpAdapter(dataclasses.replace(config, calls=calls), schema)
    assert adapter.call(Call("hop", (), caller=1)).code == 302
    assert other.shop.requests == [] and other.shop.auth_seen == set()


def test_read_and_list_outside_allow_error_before_any_request(served):
    running = served()
    config, schema = tiny(running.url, allow=["POST /*", "GET /users", "GET /users/*"])
    with pytest.raises(ConfigError) as e:
        HttpAdapter(config, schema)
    for what in ("order read", "order list", "product read", "product list"):
        assert what in str(e.value)
    assert "user read" not in str(e.value)
    assert running.shop.requests == []


def test_read_template_needs_exactly_id(served):
    running = served()
    config, schema = tiny(running.url)
    for bad in ("GET /orders/{oid}", "GET /orders/{id}/{id}", "GET /orders/1"):
        records = {**config.records, "order": dataclasses.replace(config.records["order"], read=bad)}
        with pytest.raises(ConfigError, match="order"):
            HttpAdapter(dataclasses.replace(config, records=records), schema)
    assert running.shop.requests == []


def test_bad_config_shapes_are_config_errors(tmp_path):
    base = (TINY / "flint.toml").read_text()
    for old, new in [('allow = ["GET /*", "POST /*"]', 'allow = "GET /*"'),
                     ('body = { n = "n" }', 'body = "n"'),
                     ('header = "X-User"', 'header = "X-User"\nreader = "x"')]:
        (tmp_path / "flint.toml").write_text(base.replace(old, new))
        with pytest.raises(ConfigError):
            load_config(tmp_path)


def test_empty_cmd_reset_counts_as_missing(served):
    config, schema = tiny(served().url, reset="cmd: ")
    with pytest.raises(ConfigError, match="reset"):
        HttpAdapter(config, schema)


def test_config_schema_mismatch_names_call(served):
    running = served()
    config, schema = tiny(running.url)
    missing = dataclasses.replace(config, calls={k: v for k, v in config.calls.items() if k != "pay"})
    with pytest.raises(ConfigError, match="pay"):
        HttpAdapter(missing, schema)
    extra = dataclasses.replace(config, calls={**config.calls, "audit_log": CallConfig("POST", "/x")})
    with pytest.raises(ConfigError, match="audit_log"):
        HttpAdapter(extra, schema)
    assert running.shop.requests == []  # refused before any request


def test_config_that_binds_an_unknown_argument_is_named(served):
    config, schema = tiny(served().url)
    bad = dict(config.calls)
    bad["cancel"] = CallConfig("POST", "/orders/{x}/cancel")
    with pytest.raises(ConfigError, match="cancel"):
        HttpAdapter(dataclasses.replace(config, calls=bad), schema)


def test_reset_list_read_call_against_tinyshop(served):
    running = served()
    config, schema = tiny(running.url)
    adapter = HttpAdapter(config, schema)
    adapter.reset()
    assert adapter.list("product") == [1, 2]
    assert adapter.read(("product", 1)) == {"stock": 3, "price": 10}
    out = adapter.call(Call("create_order", (("p", 1), ("qty", 2), ("coupon", True)), caller=1))
    assert (out.code, out.created) == (201, ("order", 1))
    assert adapter.read(("order", 1)) == {"status": "unpaid", "coupon": True, "items": 2, "product": 1}
    assert adapter.read(("order", 99)) is None
    assert adapter.call(Call("cancel", (("o", 99),), caller=1)).code == 404
    assert (adapter.calls_made, adapter.resets) == (6, 1)


def test_forbidden_read_is_an_unreadable_record(served):
    running = served()
    running.shop.forbidden = {"/products/2", "/users/2"}
    config, schema = tiny(running.url)
    adapter = HttpAdapter(config, schema)
    assert adapter.read(("product", 2)) is None  # 403, read as 404 is
    assert adapter.read(("user", 2)) is None
    assert adapter.read(("product", 1)) == {"stock": 3, "price": 10}


def test_service_failing_partway_still_writes_the_rules(served, tmp_path):
    running = served()
    running.shop.fail_after = 60
    config, schema = tiny(running.url)
    adapter = HttpAdapter(config, schema)
    truth = parse((TINY / "true.flint").read_text())
    result = learn(adapter, schema, seed=0, max_calls=300, only=frozenset({"cancel"}), keep=truth)
    assert result.stopped and "500" in result.stopped
    assert result.tries and result.calls < 300
    write_rules(result, tmp_path / "behaviour.flint", source="tinyshop", seed=0)
    text = (tmp_path / "behaviour.flint").read_text()
    assert "-- stopped early: " in text and "500" in text
    parse(text)  # still a rules file


def test_non_json_body(served):
    running = served()
    config, _ = tiny(running.url)
    text = parse_schema((TINY / "schema.flint").read_text() + "\ncall ping() as user u\ncall nap() as user u\n")
    calls = {**config.calls, "ping": CallConfig("GET", "/text"), "nap": CallConfig("POST", "/empty")}
    adapter = HttpAdapter(dataclasses.replace(config, calls=calls), text)
    assert adapter.call(Call("ping", (), caller=1)) == Outcome(200, None)
    assert adapter.call(Call("nap", (), caller=1)) == Outcome(204, None)


def test_unreachable_service_is_an_adapter_error():
    config, schema = tiny("http://127.0.0.1:1")
    with pytest.raises(AdapterError, match="127.0.0.1:1"):
        HttpAdapter(config, schema).call(Call("pay", (("o", 1),), caller=1))


@pytest.mark.parametrize("rid", [1, 99])  # an answer of 200, and one of 404
def test_an_answer_that_breaks_off_is_an_adapter_error(served, rid):
    running = served()
    config, schema = tiny(running.url)
    running.shop.breaks_off = True
    with pytest.raises(AdapterError, match=f"GET /products/{rid}: no answer from"):
        HttpAdapter(config, schema).read(("product", rid))


@pytest.mark.parametrize("ask, said", [(lambda a: a.read(("product", 1)), "reading product 1 answered 500"),
                                       (lambda a: a.list("product"), "listing product answered 500")])
def test_a_read_or_list_that_is_refused_says_with_which_code(served, ask, said):
    running = served()
    config, schema = tiny(running.url)
    running.shop.fail_after = 0
    with pytest.raises(Unreadable, match=said) as e:
        ask(HttpAdapter(config, schema))
    assert isinstance(e.value, AdapterError) and e.value.code == 500


def test_reset_cmd_runs_without_a_shell(served, tmp_path):
    config, schema = tiny(served().url, reset=f"cmd: touch {tmp_path}/a;b", folder=tmp_path)
    HttpAdapter(config, schema).reset()
    assert (tmp_path / "a;b").exists()  # the `;` was an argument, not a command separator


def test_failing_reset_cmd_raises(served):
    config, schema = tiny(served().url, reset="cmd: false")
    with pytest.raises(Exception):
        HttpAdapter(config, schema).reset()


def test_frozen_shop_reset_list_read_call():
    import threading

    from flint.bench.services.shop.app import make_server
    server = make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        config = load_config(SERVICES / "shop", base=url)
        schema = parse_schema(strip_cases((SERVICES / "shop" / "true.flint").read_text()))
        adapter = HttpAdapter(config, schema)
        assert config.base == url
        adapter.reset()
        assert adapter.list("order") == [1, 2, 3, 4]
        assert adapter.read(("order", 1)) == {
            "status": "unpaid", "items": 1, "product": 1, "customer": 1, "coupon": None}
        assert adapter.call(Call("pay", (("o", 1),), caller=1)).code == 200
        assert adapter.read(("order", 1))["status"] == "paid"
        out = adapter.call(Call("create_order", (("p", 1), ("qty", 1)), caller=2))
        assert (out.code, out.created) == (201, ("order", 5))
        adapter.reset()
        assert adapter.list("order") == [1, 2, 3, 4]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("name", ["shop", "booking", "workspace"])
def test_every_frozen_config_matches_its_schema(name):
    config = load_config(SERVICES / name)
    schema = parse_schema(strip_cases((SERVICES / name / "true.flint").read_text()))
    HttpAdapter(config, schema)  # checks the match, sends nothing


# ---------------------------------------------------------------- learning

def same(a, b, state, call):
    oa, sa, _ = step(a, state, call)
    ob, sb, _ = step(b, state, call)
    return oa.code == ob.code and sa == sb


def test_round_trip_against_tinyshop(served):
    running = served()
    config, schema = tiny(running.url)
    adapter = HttpAdapter(config, schema)
    truth = parse((TINY / "true.flint").read_text())
    result = learn(adapter, schema, seed=0, max_calls=300, only=frozenset({"cancel"}), keep=truth)
    assert result.calls <= 300
    for status, coupon, stock, qty, caller in itertools.product(
            ("unpaid", "paid", "shipped", "cancelled", "refunded"), (False, True),
            range(3), range(3), (1, 2)):
        state = {
            "user": {1: {"role": "customer"}, 2: {"role": "staff"}},
            "product": {1: {"stock": stock, "price": 10}},
            "order": {1: {"status": status, "coupon": coupon, "items": qty, "product": 1}},
        }
        call = Call("cancel", (("o", 1),), caller=caller)
        assert same(truth, result.world, state, call), (status, caller)


def test_token_never_in_evidence(served, monkeypatch, tmp_path):
    monkeypatch.setenv("TINY_TOKEN_1", "s3cr3t-value")
    monkeypatch.setenv("TINY_TOKEN_2", "other-s3cr3t")
    running = served(tokens={"s3cr3t-value": 1, "other-s3cr3t": 2})
    config, schema = tiny(running.url, tokens={1: "TINY_TOKEN_1", 2: "TINY_TOKEN_2"})
    adapter = HttpAdapter(config, schema)
    truth = parse((TINY / "true.flint").read_text())
    result = learn(adapter, schema, seed=0, max_calls=150, only=frozenset({"cancel"}), keep=truth)
    assert "Bearer s3cr3t-value" in running.shop.auth_seen  # the token was really used
    write_rules(result, tmp_path / "behaviour.flint", source="tinyshop", seed=0)
    write_evidence(result, tmp_path / "evidence.jsonl")
    for f in tmp_path.iterdir():
        assert "s3cr3t" not in f.read_text(), f.name


def test_missing_token_variable_is_named(served, monkeypatch):
    monkeypatch.delenv("TINY_TOKEN_1", raising=False)
    config, schema = tiny(served().url, tokens={1: "TINY_TOKEN_1"})
    with pytest.raises(ConfigError, match="TINY_TOKEN_1"):
        HttpAdapter(config, schema)


# ------------------------------------------------------------------- draft

OPENAPI = {
    "servers": [{"url": "http://localhost:8000"}],
    "components": {"schemas": {
        "User": {"properties": {"id": {"type": "integer"}, "role": {"enum": ["customer", "staff"]}}},
        "Product": {"properties": {"id": {"type": "integer"}, "stock": {"type": "integer"},
                                   "active": {"type": "boolean"}, "name": {"type": "string"}}},
        "Order": {"properties": {"id": {"type": "integer"}, "status": {"enum": ["new", "done"]},
                                 "product_id": {"type": "integer"}}},
        "Error": {"properties": {"error": {"type": "string"}}},
    }},
    "paths": {
        "/users": {"get": {}}, "/users/{id}": {"get": {}},
        "/products": {"get": {}}, "/products/{id}": {"get": {}},
        "/orders": {
            "get": {},
            "post": {"operationId": "create_order", "requestBody": {"content": {"application/json": {
                "schema": {"properties": {"product_id": {"type": "integer"}, "qty": {"type": "integer"}}}}}},
                "responses": {"201": {"content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/Order"}}}}}}},
        "/orders/{id}": {"get": {}},
        "/orders/{id}/finish": {"post": {"operationId": "finish"}},
        "/products/{id}/archive": {"delete": {"operationId": "archive_product"}},
    },
}


def test_draft_from_openapi(tmp_path):
    toml, schema_text = draft_config(OPENAPI, "demo")
    (tmp_path / "flint.toml").write_text(toml)
    (tmp_path / "schema.flint").write_text(schema_text)
    schema = parse_schema(schema_text)
    assert {r.name for r in schema.records} == {"user", "product", "order"}
    product = schema.record("product")
    assert [(f.name, f.kind) for f in product.fields] == [("stock", "int"), ("active", "bool")]
    assert schema.record("order").field("product").target == "product"
    assert schema.record("order").field("status").words == ("new", "done")
    config = load_config(tmp_path)
    assert config.records["order"].read == "GET /orders/{id}"
    assert config.records["order"].list == "GET /orders"
    assert config.calls["create_order"].creates == "order"
    assert config.calls["create_order"].body == {"product_id": "p", "qty": "qty"}
    assert config.calls["finish"].path == "/orders/{o}/finish"
    assert config.base == "http://localhost:8000"
    check_match(config, schema)  # the draft is consistent with itself
    # a DELETE is left out, with a hint, since the drafted allow list has no DELETE
    assert "archive_product" not in config.calls
    assert "archive_product" not in {c.name for c in schema.calls}
    assert "archive_product" in toml and 'DELETE /products/*/archive' in toml


def test_draft_path_ids_after_a_record_are_records(tmp_path):
    doc = json.loads(json.dumps(OPENAPI))
    doc["paths"]["/orders/{o}/ship"] = {"post": {"operationId": "ship"}}
    doc["paths"]["/orders/{code}/label"] = {"post": {"operationId": "label", "parameters": [
        {"name": "code", "in": "path", "schema": {"type": "string"}}]}}
    toml, schema_text = draft_config(doc, "demo")
    assert "call ship(order o)" in schema_text
    assert "/orders/{o}/ship" in toml
    # a path parameter declared as a string is not a record id, and the language can't hold it
    assert "call label(order" not in schema_text


def test_draft_follows_response_links_to_the_record_a_field_names(tmp_path):
    doc = json.loads(json.dumps(OPENAPI))
    doc["components"]["schemas"]["Order"]["properties"]["customer_id"] = {"type": "integer"}
    doc["paths"]["/users/{id}"] = {"get": {"operationId": "get_user"}}
    doc["paths"]["/orders/{id}/finish"]["post"]["responses"] = {"200": {
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Order"}}},
        "links": {"customer": {"operationId": "get_user",
                               "parameters": {"id": "$response.body#/customer_id"}}}}}
    _, schema_text = draft_config(doc, "demo")
    assert parse_schema(schema_text).record("order").field("customer").target == "user"


def test_draft_of_the_sample_shop_matches_the_example_but_for_reset_and_expects():
    root = Path(__file__).resolve().parents[2]
    doc = json.loads((root / "src/flint/bench/services/shop/openapi.json").read_text())
    _, drafted = draft_config(doc, "shop")
    example = (root / "docs/examples/shop/schema.flint").read_text()
    norm = lambda text: [" ".join(l.split()) for l in text.splitlines()
                         if l.strip() and not l.strip().startswith(("--", "expect"))]
    assert norm(drafted) == norm(example)


def test_draft_names_the_world_from_any_typed_name():
    from flint.adapters.draft import draft_config
    from flint.records.lang import parse_schema
    for typed, world in [("My shop API", "my_shop_api"), ("Test shop", "test_shop"),
                         ("2nd-app!", "app_2nd_app"), ("   ", "app"), ("ShopAPI", "shop_api")]:
        _, schema = draft_config(OPENAPI, typed)
        assert schema.splitlines()[0] == f"world {world}"
        parse_schema(schema)
