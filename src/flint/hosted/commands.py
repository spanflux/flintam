"""`flint login`, `logout`, `mind` and `token`."""

from __future__ import annotations

import getpass
import hashlib
import json
import secrets
from pathlib import Path

from flint.hosted import mind, session
from flint.hosted.client import Hosted, HostedError


def _config(arg: str | None) -> Path:
    p = Path(arg) if arg else Path.cwd()
    return p / "flint.toml" if p.is_dir() else p


def signed_in() -> Hosted:
    h = session.load(Hosted())
    if h is None:
        raise HostedError("not signed in: run flint login")
    return h


def cmd_login(args) -> int:
    h = Hosted()
    email = args.email or input("Email: ").strip()
    session.send_code(h, email)
    code = getpass.getpass("The code from the email, or its sign-in link (copy it, don't click it): ").strip()
    s = session.verify(h, email, code)
    session.save(s)
    print("Signed in to FlintAM Cloud. It keeps this system's memory from now on.")
    return 0


def cmd_logout(args) -> int:
    session.forget()
    print("Signed out. Memory stays on this machine only.")
    return 0


def cmd_mind(args) -> int:
    cfg = _config(args.config)
    cache = cfg.parent / ".flint" / "mind"
    current = mind.pinned(cfg)
    if args.use:
        h = mind.reachable() or signed_in()  # the mind is public: reading needs no sign-in
        version = mind.resolve(h, None if args.use == "latest" else args.use)
        if version is None:
            raise HostedError("the hosted mind has no version yet")
        snap = mind.fetch(h, version, cache)
        mind.pin(cfg, version)
        was = _named(current, cache) if current else "none"
        print(f"Pinned mind {_named(version, cache)}: {len(snap['library'])} rule shapes (was {was}).")
        return 0
    if current is None:
        print("No mind version pinned: each run starts from the latest. "
              "`flint mind --use latest` pins the newest, so every machine uses the same one.")
    else:
        snap = mind.fetch(mind.reachable(), current, cache)
        print(f"Pinned mind {_named(current, cache)}: {len(snap['library'])} rule shapes, engine {snap['engine']}.")
    try:
        newest = mind.newest(mind.reachable() or signed_in())
    except HostedError:
        return 0
    if newest and newest["id"] != current:
        print(f"Newer: {mind.label(newest)}. `flint mind --use latest` moves to it; results may change.")
    return 0


def _named(version: str, cache: Path) -> str:
    """A version as the rest of the tool names it, "v0.1", with its id after it."""
    path = cache / f"{version}.json"
    try:
        snap = json.loads(path.read_text())
    except (OSError, ValueError):
        return version
    shown = mind.label(snap) if isinstance(snap, dict) else version
    return shown if shown == version else f"{shown} ({version})"


def system_id(h: Hosted, name: str, fp: str) -> str:
    rows = h.select("systems", {"select": "id", "fingerprint": f"eq.{fp}"})
    if rows:
        return rows[0]["id"]
    made = h.request("POST", "/rest/v1/systems", {"name": name, "fingerprint": fp},
                     prefer="return=representation")
    return made[0]["id"]


def cmd_token(args) -> int:
    from flint.tool.commands import _service
    from flint.records.memory import fingerprint
    config, schema, _, _ = _service(args.config, None)
    h = signed_in()
    sid = system_id(h, config.name, fingerprint(schema))
    token = secrets.token_hex(32)
    h.request("POST", "/rest/v1/tokens", {"system": sid, "hash": hashlib.sha256(token.encode()).hexdigest()})
    print("A token for this system, shown once. Store it as the CI secret FLINT_TOKEN:")
    print(token)
    return 0


def cmd_forget(args) -> int:
    from flint.records.memory import fingerprint
    from flint.tool.commands import _service
    config, schema, _, _ = _service(args.config, None)
    h = signed_in()
    rows = h.select("systems", {"select": "id", "fingerprint": f"eq.{fingerprint(schema)}"})
    if not rows:
        print("The hosted mind holds no memory of this system.")
        return 0
    if not args.yes and input(f"Delete every hosted memory of {config.name}? Type yes: ").strip() != "yes":
        print("Nothing deleted.")
        return 1
    h.request("DELETE", "/rest/v1/systems", query={"id": f"eq.{rows[0]['id']}"})
    (config.folder / ".flint" / "hosted.json").unlink(missing_ok=True)
    print(f"Deleted the hosted memory of {config.name}. The files in this folder stay. "
          "Rule shapes you shared earlier stay in the library: sharing can't be taken back.")
    return 0


def share_payload(world) -> list:
    """The name-free shapes of a learned world, exactly as they would be sent."""
    import json as _json
    from flint.records.shapes import shapes_of
    return [_json.loads(s.key()) for s in sorted(shapes_of(world), key=lambda s: s.key())]


def cmd_share(args) -> int:
    import json as _json
    from flint.records.memory import fingerprint
    from flint.tool.commands import RULES_NAME, _need, _service
    from flint.tool.rulesfile import read_rules
    config, schema, _, _ = _service(args.config, None)
    world = read_rules(_need(config.folder / RULES_NAME, "run flint learn first"))
    payload = share_payload(world)
    if not payload:
        print("No rule shapes to share: the rules file has no cases with conditions.")
        return 0
    print(f"These {len(payload)} rule shapes would go to the shared library. They hold no names "
          "of records, fields, calls or values, and no numbers but 0 and 1:")
    for s in payload:
        print("  " + _json.dumps(s))
    print("Shapes hold no names or values. Once shared, a shape stays in the library: it can't be taken back. "
          "It joins the library only after 10 systems from 5 accounts have it.")
    if not args.yes and input("Share them? Type yes: ").strip() != "yes":
        print("Nothing shared.")
        return 1
    h = signed_in()
    added = h.rpc("contribute", {"target": system_id(h, config.name, fingerprint(schema)),
                                 "shapes": payload})
    print(f"Shared. {added} shapes were new from this system.")
    return 0
