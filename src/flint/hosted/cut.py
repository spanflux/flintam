"""Cutting a FlintAM mind version: the scheduled learner.

    python -m flint.hosted.cut OUT [--worlds mind/worlds.toml] [--only NAME ...]
                                   [--write | --sql FILE]

Learns each public app listed in mind/worlds.toml from nothing, holds back any
app whose rules show a crash (a 5xx case) on a call not listed as known, builds
the library from the published apps' rule shapes, scores it on the sample
services (which the mind never learns), and writes the notes from the data.
Everything goes to OUT for review: version.json, notes.md and systems/*.flint.
A held app's rules and crash calls go only to OUT/held, which the scheduled
workflow never uploads: the log, the notes and the rest of OUT name the app, not
the call, so a crash reaches its project privately first.

Nothing is cut when nothing changed since the latest version. An app that has
stopped working keeps its earlier rules, and its name goes to OUT/failed.txt, on
which the scheduled workflow fails once the rest is saved. A changed version is compared with the
latest one on the sample services: if it is clearly worse, nothing is saved and
the run fails (exit 3), since every new run starts from the newest version.
--write saves the version with the project's secret key
(FLINT_SERVICE_KEY); --sql writes the same as SQL to apply by hand. Without
either, nothing leaves this machine. --from saves a cut a person has reviewed,
worse or not.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

from flint.hosted import mind
from flint.hosted.mindmap import build_map, load_sentences
from flint.hosted.client import Hosted, HostedError
from flint.records.rules import World
from flint.records.shapes import library, shapes_of

SAMPLES = ("shop", "booking", "workspace")  # held out: scored on, never learned into the mind
BUDGET = 2500  # calls per public app, as in the bug hunt
SCORE_BUDGET = 1000
CHECK_SEEDS = 16  # runs on each sample service from each version, when the two are compared
WORSE_SHARE = 0.01  # clearly worse: at least this share of the answers lost,
WORSE_CHANCE = 0.05  # and a loss that size less likely than this between equally good versions
HELD = "held"  # OUT/held: held apps in full; the workflow leaves it out of the upload
FAILED = "failed.txt"  # OUT/failed.txt: the apps that couldn't be learned; the workflow fails on them, last


@dataclass
class System:
    name: str
    source: str
    rules: str
    cases: int
    schema_text: str
    spec_hash: str | None
    crashes: list[str]  # calls with a 5xx case
    held: list[str] = field(default_factory=list)  # crash calls not known: not published


def crash_calls(world: World) -> list[str]:
    return sorted({r.sig.name for r in world.calls for c in r.cases if c.code >= 500})


def case_count(world: World) -> int:
    return sum(len(r.cases) for r in world.calls)


def stopped_working(was: str, now: str) -> bool:
    """Whether fewer than half the calls that worked in an app's earlier rules work in its new
    ones: a token or a seed that failed, not a new version of the app."""
    from flint.records.lang import parse
    before, after = (sum(any(c.code < 400 for c in r.cases) for r in parse(t).calls) for t in (was, now))
    return after < before / 2


def read_worlds(path: Path) -> list[dict]:
    worlds = tomllib.loads(path.read_text()).get("world", [])
    for w in worlds:
        for key in ("name", "source", "folder", "address"):
            if not isinstance(w.get(key), str):
                raise ValueError(f"{path}: every [[world]] needs {key}")
        w["folder"] = str((path.parent / w["folder"]).resolve())
        w.setdefault("known", [])
    return worlds


def _setup(folder: Path) -> None:
    """Start and seed the app. setup.sh prints NAME=value lines (the tokens) on
    its last lines; they go into this process's environment, never to the log."""
    out = subprocess.run(["sh", "setup.sh"], cwd=folder, check=True, capture_output=True,
                         text=True, timeout=1800).stdout
    for line in out.splitlines():
        name, eq, value = line.partition("=")
        if eq and name.isidentifier() and name.isupper():
            os.environ[name] = value


def _spec(w: dict, folder: Path) -> dict | None:
    """The app's OpenAPI document as a user would find it: at a usual path, at the
    path `spec` names ("/api/doc.json"), or in the file `spec` names. None if missing:
    the system is then published without a hash, so no OpenAPI file matches it."""
    from flint.tool.start import _fetch_json, _is_spec, find_spec, load_spec
    spec = w.get("spec")
    try:
        if spec and spec.startswith("/"):
            doc = _fetch_json(w["address"].rstrip("/") + spec)
            return doc if _is_spec(doc) else None
        return load_spec(folder / spec) if spec else find_spec(w["address"])[1]
    except (OSError, ValueError):
        return None


def learn_world(w: dict, budget: int, say=print) -> System:
    from flint.records.mind import learn
    from flint.tool.rulesfile import read_rules, write_rules
    from flint.tool.commands import _service
    folder = Path(w["folder"])
    if (folder / "setup.sh").is_file():
        _setup(folder)
    source = os.environ.pop("FLINT_SOURCE", w["source"])  # setup.sh may name the version it ran
    config, schema, expects, adapter = _service(str(folder), None)
    result = learn(adapter, schema, expects, seed=0, max_calls=budget)
    if result.saw_nothing:
        raise RuntimeError(f"{w['name']} didn't answer: {result.stopped}")
    rules_path = folder / "behaviour.flint"
    write_rules(result, rules_path, source, 0)
    world = read_rules(rules_path)
    doc = _spec(w, folder)
    crashes = crash_calls(world)
    held = [c for c in crashes if c not in w["known"]]
    say(f"{w['name']}: {case_count(world)} cases, {result.calls} calls"
        + ("; held for review" if held else ""))  # never the call: the log may be public
    return System(w["name"], source, rules_path.read_text(), case_count(world),
                  config.schema_file.read_text(), mind.spec_hash(doc) if doc else None, crashes, held)


def _exam(name: str):
    """A sample service's question test: the questions, the true answers and its start."""
    from flint.bench.software.questions import _read_all, ask, make_questions
    from flint.bench.software.services import adapter_for, start_service, true_world
    world = true_world(name)
    with start_service(name) as svc:
        adapter = adapter_for(name, svc.url)
        adapter.reset()
        start = _read_all(adapter, world.schema)
        questions = make_questions(world, start)
        return questions, ask(adapter, world.schema, questions), start


def score(lib: Counter, budget: int = SCORE_BUDGET, say=print) -> dict:
    """On each held-out sample service, seed 0: the best question-test score and
    the calls to reach 95% of the best score without the library, with and without it."""
    from flint.bench.software.run_questions import _calls_to, _curve
    out = {}
    for name in SAMPLES:
        questions, truth, start = _exam(name)
        blank = _curve(name, 0, budget, None, questions, truth, start)
        withlib = _curve(name, 0, budget, lib or None, questions, truth, start)
        best = max((r for _, r in blank), default=0)
        out[name] = {"questions": len(questions), "best_blank": best,
                     "best_with_mind": max((r for _, r in withlib), default=0),
                     "calls_blank": _calls_to(blank, 0.95 * best),
                     "calls_with_mind": _calls_to(withlib, 0.95 * best)}
        say(f"score {name}: {out[name]}")
    return out


def right_answers(service: str, seed: int, budget: int, lib: Counter) -> tuple[int, int]:
    """(whole answers right, questions) from the finished rules of a run that starts from lib:
    what a user ends up with, where score() looks at the rules while they are being learned."""
    from flint.bench.software.questions import answer
    from flint.bench.software.questions import score as count_right
    from flint.bench.software.run_questions import _learn
    questions, truth, start = _exam(service)
    result, _ = _learn(service, seed, budget, library=lib or None)
    return count_right([answer(result.world, start, q) for q in questions], truth)[1], len(questions)


def clearly_worse(changes: list[int], questions: int) -> bool:
    """Whether a new version loses answers, from each pair of runs' change in right answers
    (new minus live, same service and seed). Two equally good versions give changes that could
    as well have the other sign, so this counts, exactly, how often flipping signs at random
    loses as many answers."""
    lost = -sum(changes)
    if lost < WORSE_SHARE * questions:
        return False
    sums = Counter({0: 1})
    for d in changes:
        flipped: Counter = Counter()
        for total, ways in sums.items():
            flipped[total + d] += ways
            flipped[total - d] += ways
        sums = flipped
    return sum(ways for total, ways in sums.items() if total >= lost) < WORSE_CHANCE * 2 ** len(changes)


def compare(live: Counter, new: Counter, number: str, seeds: int = CHECK_SEEDS,
            budget: int = SCORE_BUDGET, workers: int | None = None, say=print) -> dict:
    """The new library against the live version's (its number: number), on this engine: the same
    runs on the sample services from each, and whether the new one is clearly worse."""
    runs = [(name, seed, budget, lib) for name in SAMPLES for seed in range(seeds) for lib in (live, new)]
    if workers == 1:
        results = [right_answers(*r) for r in runs]
    else:
        with ProcessPoolExecutor(workers) as pool:
            results = list(pool.map(right_answers, *zip(*runs)))
    services: dict = {}
    changes = []
    for (name, *_), (was, n), (now, _) in zip(runs[::2], results[::2], results[1::2]):
        row = services.setdefault(name, {"questions": 0, "live": 0, "new": 0})
        row["questions"] += n
        row["live"] += was
        row["new"] += now
        changes.append(now - was)
    total = {k: sum(row[k] for row in services.values()) for k in ("questions", "live", "new")}
    worse = clearly_worse(changes, total["questions"])
    say(f"check: {total['new']} of {total['questions']} whole answers right with the new version, "
        f"{total['live']} with the live v{number}; the new one is {'clearly' if worse else 'not'} worse")
    return {"against": number, "seeds": seeds, "services": services, "worse": worse}


def lib_json(lib: Counter) -> list[dict]:
    return [{"shape": json.loads(s.key()), "systems": n}
            for s, n in sorted(lib.items(), key=lambda kv: kv[0].key())]


def next_number(previous: str | None) -> str:
    if not previous:
        return "0.1"
    major, minor = previous.split(".")[:2]
    return f"{major}.{int(minor) + 1}"


def notes(number: str, published: list[System], held: list[System], lib: Counter,
          before: dict | None, scores: dict, failed: list[tuple[str, str]] = ()) -> str:
    """Release notes from the data, against the latest version (None: the first)."""
    old_lib = {json.dumps(i["shape"]) for i in (before or {}).get("library", [])}
    old_sys = {s["name"]: s for s in (before or {}).get("systems", [])}
    new_shapes = [s for s in lib if s.key() not in old_lib]
    lines = [f"FlintAM mind v{number}", ""]
    lines.append(f"Holds {len(lib)} rule shapes from {len(published)} public "
                 f"system{'' if len(published) == 1 else 's'}"
                 + (f" ({len(new_shapes)} new)." if before else "."))
    for s in published:
        was = old_sys.get(s.name)
        if was is None:
            lines.append(f"- Learned {s.name} ({s.source}): {s.cases} cases.")
        elif was.get("rules") != s.rules:
            lines.append(f"- Relearned {s.name} ({s.source}): {was.get('cases')} cases, now {s.cases}.")
    for s in held:  # the notes are public: name the app, never the call
        lines.append(f"- Held {s.name} for review.")
    for name, why in failed:
        lines.append(f"- Couldn't learn {name} this time ({why})"
                     + ("; its earlier rules stay." if name in old_sys else "."))
    lines += ["", "Scores on the sample services, which the mind has never learned "
                  "(seed 0, whole answers right out of the question test):"]
    for name, r in scores.items():
        calls = ("" if r["calls_blank"] is None or r["calls_with_mind"] is None else
                 f"; calls to 95% of the blank best: {r['calls_blank']} without, {r['calls_with_mind']} with")
        lines.append(f"- {name}: {r['best_with_mind']} of {r['questions']} with the mind, "
                     f"{r['best_blank']} without{calls}.")
    return "\n".join(lines) + "\n"


def latest_version(h: Hosted) -> dict | None:
    rows = h.read("mind_versions", {"select": "id,number,library", "order": "created.desc",
                                    "limit": "1"})
    if not rows:
        return None
    v = rows[0]
    v["systems"] = h.read("mind_systems", {"select": "name,rules,cases,source,spec_hash,schema_text",
                                           "version": f"eq.{v['id']}"})
    return v


def unchanged(before: dict | None, lib: Counter, systems: list[System]) -> bool:
    if before is None:
        return False
    old_lib = {json.dumps(i["shape"]): i["systems"] for i in before.get("library", [])}
    new_lib = {s.key(): n for s, n in lib.items()}
    old_sys = {s["name"]: s["rules"] for s in before.get("systems", [])}
    return old_lib == new_lib and old_sys == {s.name: s.rules for s in systems}


def _q(text: str) -> str:
    tag = "$flint$"
    if tag in text:
        raise ValueError("text holds the SQL quote tag")
    return tag + text + tag


def map_of(cut: dict) -> dict:
    """The cut's map for the /mind page. A reviewed cut from an older version.json
    may lack one: it is then built from the cut's own systems."""
    v = cut["version"]
    return v.get("map") or build_map(v["number"], _now(), cut["systems"], load_sentences())


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def as_sql(cut: dict) -> str:
    """The cut as SQL: cut_mind snapshots the joined shapes, then ours are merged in."""
    v = cut["version"]
    out = ["begin;",
           f"select public.cut_mind({_q(v['engine'])}, {_q(v['number'])}, {_q(v['notes'])}, "
           f"{_q(json.dumps(v['scores']))}::jsonb);",
           "update public.mind_versions m set library = coalesce((select jsonb_agg(jsonb_build_object("
           "'shape', shape, 'systems', systems) order by shape::text) from (select e->'shape' as shape, "
           "max((e->>'systems')::int) as systems from jsonb_array_elements(m.library || "
           f"{_q(json.dumps(v['library']))}::jsonb) e group by e->'shape') x), '[]'::jsonb), "
           f"map = {_q(json.dumps(map_of(cut)))}::jsonb "
           f"where m.number = {_q(v['number'])};"]
    for s in cut["systems"]:
        spec = _q(s["spec_hash"]) if s["spec_hash"] else "null"
        out.append("insert into public.mind_systems (version, name, source, spec_hash, schema_text, "
                   f"rules, cases) select id, {_q(s['name'])}, {_q(s['source'])}, {spec}, "
                   f"{_q(s['schema_text'])}, {_q(s['rules'])}, {int(s['cases'])} "
                   f"from public.mind_versions where number = {_q(v['number'])};")
    out.append("commit;")
    return "\n".join(out) + "\n"


def _no_map_column(e: HostedError) -> bool:
    """PostgREST's answer when mind_versions has no map column (PGRST204, or a 400 naming it)."""
    return e.code == "PGRST204" or (e.status == 400 and re.search(r"\bmap\b", str(e)) is not None)


def write(h: Hosted, cut: dict, say=print) -> str:
    """Save the cut with the secret key (apikey only: it acts as the service role).
    cut_mind makes the newest version at once, so if anything after it fails, the
    version and any systems already saved are deleted again: every reader takes
    the newest version, and a half-saved one would be read without its systems."""
    v = cut["version"]
    vid = h.rpc("cut_mind", {"engine": v["engine"], "number": v["number"], "notes": v["notes"],
                             "scores": v["scores"]}, signed=False)
    try:
        _fill(h, cut, vid, say)
    except BaseException:
        _take_back(h, vid, say)
        raise
    return vid


def _take_back(h: Hosted, vid: str, say=print) -> None:
    try:
        h.request("DELETE", "/rest/v1/mind_systems", query={"version": f"eq.{vid}"}, signed=False)
        h.request("DELETE", "/rest/v1/mind_versions", query={"id": f"eq.{vid}"}, signed=False)
    except Exception as e:
        say(f"Saving failed, and version {vid} couldn't be deleted ({e}): delete it by hand.")
    else:
        say(f"Saving failed, so version {vid} was deleted again.")


def _fill(h: Hosted, cut: dict, vid: str, say=print) -> None:
    """The library, the map and the systems of a version cut_mind just made."""
    v = cut["version"]
    rows = h.request("GET", "/rest/v1/mind_versions", query={"select": "library", "id": f"eq.{vid}"},
                     signed=False)
    merged = {json.dumps(i["shape"], sort_keys=True): i for i in (rows[0]["library"] if rows else [])}
    for i in v["library"]:
        k = json.dumps(i["shape"], sort_keys=True)
        if k not in merged or merged[k]["systems"] < i["systems"]:
            merged[k] = i
    h.request("PATCH", "/rest/v1/mind_versions", {"library": list(merged.values())},
              query={"id": f"eq.{vid}"}, signed=False)
    # the map on its own: a database without the map column still gets the rest of the cut
    try:
        h.request("PATCH", "/rest/v1/mind_versions", {"map": map_of(cut)},
                  query={"id": f"eq.{vid}"}, signed=False)
    except HostedError as e:
        if not _no_map_column(e):
            raise
        say("map not saved: migration mind_map not live")
    for s in cut["systems"]:
        h.request("POST", "/rest/v1/mind_systems", dict(s, version=vid), signed=False)


def keep_held(held_dir: Path, s: System) -> None:
    """A held app, in full, where only the owner looks: OUT/held (not uploaded)."""
    held_dir.mkdir(parents=True, exist_ok=True)
    (held_dir / f"{s.name}.json").write_text(json.dumps(s.__dict__))
    (held_dir / f"{s.name}.flint").write_text(s.rules)
    (held_dir / f"{s.name}.md").write_text(
        f"{s.name} ({s.source}) was held for review: a crash on {', '.join(s.held)}.\n"
        "Report it to the project privately, then list the call under known in mind/worlds.toml.\n")


def run(out: Path, worlds_file: Path, only: list[str] | None, h: Hosted | None,
        say=print) -> dict | None:
    worlds = [w for w in read_worlds(worlds_file) if not only or w["name"] in only]
    before = latest_version(h) if h else None
    learned_dir = out / "learned"  # each app as soon as it is learned, so a rerun resumes
    learned_dir.mkdir(parents=True, exist_ok=True)
    held_dir = out / HELD  # a held app's rules and crash calls: never uploaded
    old = {s["name"]: s for s in (before or {}).get("systems", [])}
    systems, failed = [], []
    for w in worlds:
        cached = next((d / f"{w['name']}.json" for d in (learned_dir, held_dir)
                       if (d / f"{w['name']}.json").is_file()), None)
        if cached:
            systems.append(System(**json.loads(cached.read_text())))
            say(f"{w['name']}: learned earlier in this cut")
            continue
        try:
            s = learn_world(w, BUDGET, say)
            if not s.held and w["name"] in old and stopped_working(old[w["name"]]["rules"], s.rules):
                raise RuntimeError("most of its calls stopped working")
        except Exception as e:  # one app failing never stops the cut
            failed.append((w["name"], str(e)))
            say(f"{w['name']}: couldn't learn it this time: {e}")
            continue
        if s.held:
            keep_held(held_dir, s)
        else:
            (learned_dir / f"{w['name']}.json").write_text(json.dumps(s.__dict__))
        systems.append(s)
    (out / FAILED).write_text("".join(f"{name}\n" for name, _ in failed))
    published, held = [], []
    for s in systems:
        (held if s.held else published).append(s)
    kept = list(published)
    for name, _ in failed:  # an app that failed this time keeps its earlier rules
        if name in old:
            o = old[name]
            kept.append(System(name, o.get("source") or name, o["rules"], o["cases"],
                               o.get("schema_text") or "", o.get("spec_hash"), []))
    for s in held:  # keep the app's earlier published rules while its new crash is reviewed
        if s.name in old:
            o = old[s.name]
            kept.append(System(s.name, o.get("source") or s.source, o["rules"], o["cases"],
                               o.get("schema_text") or s.schema_text, o.get("spec_hash"), []))
    from flint.records.lang import parse
    lib = library([parse(s.rules) for s in kept])
    if unchanged(before, lib, kept):
        say("Nothing changed since the latest version: no cut.")
        return None
    number = next_number((before or {}).get("number"))
    check = compare(mind.library(before), lib, before["number"], say=say) if before else None
    scores = score(lib, say=say)
    text = notes(number, kept, held, lib, before, scores, failed)
    rows = [{"name": s.name, "source": s.source, "spec_hash": s.spec_hash,
             "schema_text": s.schema_text, "rules": s.rules, "cases": s.cases} for s in kept]
    cut = {"version": {"number": number, "engine": metadata.version("flint-am"), "notes": text,
                       "scores": scores, "library": lib_json(lib),
                       "map": build_map(number, _now(), rows, load_sentences())},
           "systems": rows,
           "held": [{"name": s.name} for s in held],
           "failed": [{"name": n, "why": why} for n, why in failed]}
    if check:
        cut["check"] = check
    (out / "systems").mkdir(parents=True, exist_ok=True)
    (out / "version.json").write_text(json.dumps(cut, indent=1))
    (out / "notes.md").write_text(text)
    for s in published:
        (out / "systems" / f"{s.name}.flint").write_text(s.rules)
    say(text)
    return cut


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m flint.hosted.cut", description=__doc__.split("\n\n")[0])
    p.add_argument("out", help="folder for the cut, for review")
    p.add_argument("--worlds", default="mind/worlds.toml")
    p.add_argument("--only", nargs="*", help="only these apps")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--write", action="store_true", help="save the version (needs FLINT_SERVICE_KEY)")
    g.add_argument("--sql", help="write the version as SQL to this file")
    p.add_argument("--offline", action="store_true", help="don't read the latest version (a first cut)")
    p.add_argument("--from", dest="reviewed", action="store_true",
                   help="don't learn: save the cut already in OUT (after review)")
    a = p.parse_args(argv)
    key = os.environ.get("FLINT_SERVICE_KEY")
    if a.write and not key:
        print("--write needs FLINT_SERVICE_KEY", file=sys.stderr)
        return 2
    h = None if a.offline else Hosted(key=key) if key else mind.reachable()
    try:
        cut = (json.loads((Path(a.out) / "version.json").read_text()) if a.reviewed
               else run(Path(a.out), Path(a.worlds), a.only, h))
    except HostedError as e:
        print(f"The hosted mind: {e}", file=sys.stderr)
        return 1
    if cut is None:
        return 0
    if cut.get("check", {}).get("worse") and not a.reviewed:
        print(f"FlintAM mind v{cut['version']['number']} is clearly worse than v{cut['check']['against']}, "
              f"the live version. Nothing was saved. To save it after a review, use --from.", file=sys.stderr)
        return 3
    if a.sql:
        Path(a.sql).write_text(as_sql(cut))
        print(f"Wrote the cut as SQL to {a.sql}.")
    elif a.write:
        print(f"Cut FlintAM mind v{cut['version']['number']} ({write(h, cut)}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
