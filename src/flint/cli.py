"""The `flint` command: list, check, play, random, learn, bench and invent for the
games; learn, replay, why, what-if, diff and init for a service."""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path
from collections.abc import Iterable, Iterator
from typing import TextIO

import numpy as np

from flint.agents.connections import THINKING
from flint.agents.random_agent import run_random
from flint.env import Env, GameOver
from flint.games import list_games, load_game
from flint.palette import PALETTE
from flint.rules import ParseError
from flint.solver import solve

RESET_COLORS = "\x1b[0m"
CLEAR = "\x1b[H\x1b[2J"
KEYS = {
    "w": "up", "a": "left", "s": "down", "d": "right",
    "up": "up", "down": "down", "left": "left", "right": "right",
    " ": "act", "r": "reset",
}
HELP = "arrows/WASD move, space acts, r restarts the level, q quits"


def draw(frame: np.ndarray) -> str:
    lines = []
    for row in frame:
        cells = "".join("\x1b[48;2;{};{};{}m  ".format(*PALETTE[int(v)]) for v in row)
        lines.append(cells + RESET_COLORS)
    return "\n".join(lines)


def play_loop(env: Env, keys: Iterable[str], out: TextIO) -> int:
    """Play with keys from `keys` until 'q', the end of the keys, or the game ends."""
    code = 0
    status = "playing"
    try:
        out.write(CLEAR + _screen(env, status))
        for key in keys:
            if key == "q":
                break
            action = KEYS.get(key)
            if action is None:
                continue
            _, status = env.step(action)
            out.write(CLEAR + _screen(env, status))
            if status in ("game_won", "out_of_actions"):
                break
    except KeyboardInterrupt:
        code = 130
    except GameOver:
        pass
    finally:
        out.write(RESET_COLORS + "\n")
    return code


def _screen(env: Env, status: str) -> str:
    head = f"{env.model.name}  level {env.level + 1}/{env.levels}  actions {env.action_count}  {status}"
    return f"{head}\n{draw(env.frame)}\n{HELP}\n"


def _terminal_keys() -> Iterator[str]:
    import termios
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)  # keeps Ctrl-C working
        arrows = {"A": "up", "B": "down", "C": "right", "D": "left"}
        while True:
            ch = sys.stdin.read(1)
            if ch == "\x1b":
                if sys.stdin.read(1) == "[":
                    yield arrows.get(sys.stdin.read(1), "")
                continue
            yield ch.lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def _cmd_list(args) -> int:
    for name in list_games():
        print(name)
    return 0


def _cmd_check(args) -> int:
    names = [args.game] if args.game else list_games()
    ok = True
    for name in names:
        model = load_game(name)
        for level in range(model.n_levels):
            r = solve(model, level)
            ok &= r.status == "solved"
            count = "" if r.min_actions is None else r.min_actions
            print(f"{name:12} level {level + 1:<3} {r.status:11} {count}")
    return 0 if ok else 1


def _cmd_play(args) -> int:
    env = Env(load_game(args.game), level=args.level - 1)
    keys = _terminal_keys()
    try:
        return play_loop(env, keys, sys.stdout)
    finally:
        keys.close()  # restores the terminal


def _cmd_random(args) -> int:
    env = Env(load_game(args.game))
    print(run_random(env, args.actions, args.seed))
    return 0


def _stamp() -> str:
    import time
    return time.strftime("%Y%m%d-%H%M%S")


def _cmd_learn(args) -> int:
    from flint.tool.commands import is_service, learn_service

    if args.game is None:
        if not is_service("."):
            raise ValueError("there is no flint.toml in this folder. Give flint learn a folder that has one, "
                             "an address such as http://localhost:3000, or a game such as balloons")
        args.game = "."
    if is_service(args.game):
        return learn_service(args)
    from flint.tool.start import is_url, learn_url
    if is_url(args.game):
        return learn_url(args)
    from flint.bench.runner import run_game
    from flint.mind.agent import FlintAgent
    from flint.mind.library import Library
    from flint.rules.printer import format_condition, format_rule

    load_game(args.game)  # an unknown game is an error before anything runs
    library = Library.load(args.library) if args.library else None
    agent = FlintAgent(library, args.seed)
    result = run_game(agent, args.game, args.seed)
    for i, lv in enumerate(result.levels, 1):
        state = "won" if lv.won else "not won"
        tries = "1 try" if lv.tries == 1 else f"{lv.tries} tries"
        print(f"level {i}: {state} in {tries}, {lv.actions} actions (fewest {lv.h})")
    verdict = "learned" if result.learned else "not learned"
    print(f"{args.game}: {verdict} in {result.tries} tries, score {result.score:.2f}, "
          f"{result.seconds:.1f}s")
    print("rules:")
    for rule in agent.rules:
        print("  " + format_rule(rule))
    win = " and ".join(format_condition(c) for c in agent.win) if agent.win else "(not found)"
    print(f"win: {win}")
    if agent.lose:
        print("lose: " + " or ".join(format_condition(c) for c in agent.lose))
    name = Path(args.game).stem  # a game given as a file is named after the file
    out = Path(args.out) / f"learn-{name}-{args.seed}-{_stamp()}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(agent.trace.to_json())
    print(f"trace: {out}")
    return 0


def _bench_games(spec: str) -> tuple[str, ...]:
    """Set names and game names, in order, each game once."""
    from flint.bench.sets import SETS
    from flint.games import list_games
    known = set(list_games())
    games: list[str] = []
    for name in (n.strip() for n in spec.split(",") if n.strip()):
        if name in SETS:
            games += SETS[name]
        elif name in known:
            games.append(name)
        else:
            raise ValueError(f"unknown game or set '{name}'")
    return tuple(dict.fromkeys(games))


def _bench_seed(agents, seed, settings, games, skip, part):
    """One worker's share of `flint bench --workers`: every run of one seed,
    saved to its own file as each game finishes."""
    from flint.bench import suite
    from flint.bench.report import write_results
    done = []

    def save(r):
        done.append(r)
        write_results(done, part)

    suite.run_suite(agents, (seed,), settings, games=games, progress=save, skip=skip)
    return done


def llm_spend_so_far(out: str) -> float:
    """What the language model has spent on this results file across every run of it."""
    path = Path(f"{out}.spent")
    return float(path.read_text()) if path.exists() else 0.0


def record_llm_spend(out: str, total: float) -> None:
    """Record the running total next to the results file; it never goes down."""
    Path(f"{out}.spent").write_text(f"{max(total, llm_spend_so_far(out)):.6f}\n")


SOFTWARE_AGENTS = ("flint", "fuzzer", "agent")
SOFTWARE_BUDGET = 30.0  # US dollars for the coding agent, the whole run


def _cmd_bench_software(args) -> int:
    """`flint bench --software`: Flint, Schemathesis and a coding agent on the
    sample services; every run is saved as it finishes, then scored."""
    import json

    from flint.bench.software.findings import finding_json
    from flint.bench.software.run_agent import run_agent
    from flint.bench.software.run_flint import run_flint
    from flint.bench.software.run_fuzzer import run_fuzzer
    from flint.bench.software.score import judge, score
    from flint.bench.software.services import label, service_dir

    agents = tuple(a.strip() for a in (args.agents or "flint,fuzzer").split(",") if a.strip())
    for a in agents:
        if a not in SOFTWARE_AGENTS:
            raise ValueError(f"unknown agent {a!r} for --software: use {', '.join(SOFTWARE_AGENTS)}")
    services = tuple(s.strip() for s in args.services.split(",") if s.strip())
    for s in services:
        service_dir(s)
    budget = SOFTWARE_BUDGET if args.budget is None else args.budget
    out = Path(args.out or f"results/software/{_stamp()}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    results, saved = [], []
    spent = 0.0
    # each agent run may spend an even share of the money left, so no one run takes it all
    agent_runs_left = len(services) * args.agent_seeds if "agent" in agents else 0
    repeats: dict[str, bool] = {}
    if "fuzzer" in agents:
        from flint.bench.software.run_fuzzer import check_names
        names = check_names()
        print("Schemathesis checks: " + (", ".join(names) if names else "none (not installed)"),
              flush=True)
    for service in services:
        for agent in agents:
            for seed in range(args.agent_seeds if agent == "agent" else args.seeds):
                if agent == "flint":
                    r = run_flint(service, seed, args.max_calls)
                elif agent == "fuzzer":
                    r = run_fuzzer(service, seed, args.max_calls)
                else:
                    left = budget - spent
                    r = run_agent(service, seed, args.max_calls,
                                  min(left, left / max(agent_runs_left, 1)))
                    agent_runs_left -= 1
                    spent += r.cost
                judge(r)
                note = f", {r.note}" if r.note else ""
                note += ", incomplete" if r.incomplete else ""
                note += f", ${r.cost:.2f}" if agent == "agent" else ""
                print(f"  {label(service):10} {agent:7} seed {seed}: {len(r.found)} bugs found "
                      f"({', '.join(sorted(r.found)) or 'none'}), {r.calls} calls, "
                      f"{r.resets} resets{note}", flush=True)
                results.append(r)
                saved.append({"agent": r.agent, "service": label(service), "seed": r.seed,
                              "calls": r.calls, "resets": r.resets, "cost": r.cost,
                              "incomplete": r.incomplete, "note": r.note, "found": r.found,
                              "shown": r.shown, "rules": r.rules_text,
                              "findings": [finding_json(f) for f in r.findings]})
                out.write_text(json.dumps(saved, indent=1, default=str) + "\n")
            if agent == "flint" and args.seeds > 0:
                first = next(r for r in results if r.service == service and r.agent == "flint"
                             and r.seed == 0)
                again = run_flint(service, 0, args.max_calls)
                repeats[service] = again.rules_text == first.rules_text
                print(f"  {label(service):10} flint   seed 0 run again: "
                      + ("identical rules file" if repeats[service] else "the rules file differs"),
                      flush=True)
    table = score(results, repeats)
    for row, r in zip(saved, results):
        row["matched"] = r.matched
        if r.agent == "flint" and r.seed == 0 and r.service in repeats:
            row["seed0_run_again_identical"] = repeats[r.service]
    out.write_text(json.dumps(saved, indent=1, default=str) + "\n")
    print()
    print(table)
    print(f"\nresults: {out}")
    return 0


def _cmd_bench_questions(args) -> int:
    """`flint bench --questions` (and `--memory`): the question test on the sample services."""
    import json

    from flint.bench.software.run_questions import run_questions, table

    services = tuple(s.strip() for s in args.services.split(",") if s.strip())
    seeds = 3 if args.seeds is None else args.seeds
    out = run_questions(services, seeds, args.max_calls, args.memory)
    path = Path(args.out or f"results/software/questions-{_stamp()}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1))
    print("\n" + table(out) + f"\nSaved: {path}")
    return 0


def _cmd_bench_goals(args) -> int:
    """`flint bench --goals`: a goal for every word, flag and number in the sample services' records."""
    import json

    from flint.bench.software.run_goals import run_goals, table

    services = tuple(s.strip() for s in args.services.split(",") if s.strip())
    out = run_goals(services, 2 if args.seeds is None else args.seeds, args.max_calls)
    path = Path(args.out or f"results/software/goals-{_stamp()}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1))
    print("\n" + table(out) + f"\nSaved: {path}")
    return 0


def _cmd_scoreboard(args) -> int:
    from flint.bench.scoreboard import build
    return build(Path(args.root), args.check)


def _cmd_bench(args) -> int:
    if args.experience:
        import json

        from flint.bench.software.run_questions import experience_table, run_experience
        services = tuple(s.strip() for s in args.services.split(",") if s.strip())
        out = run_experience(services, 1 if args.seeds is None else args.seeds, args.max_calls)
        path = Path(args.out or f"results/software/experience-{_stamp()}.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, indent=1))
        print("\n" + experience_table(out) + f"\nSaved: {path}")
        return 0
    if args.questions or args.memory:
        return _cmd_bench_questions(args)
    if args.goals:
        return _cmd_bench_goals(args)
    if args.seeds is None:
        args.seeds = 5
    if args.software:
        return _cmd_bench_software(args)
    from flint.bench import suite
    from flint.bench.report import read_results, table, write_results

    games = _bench_games(args.games)
    agents = tuple(a.strip() for a in (args.agents or "flint,explorer,random").split(",")
                   if a.strip())
    if args.budget is None:
        args.budget = 25.0
    settings = tuple(s.strip() for s in args.settings.split(",") if s.strip())
    out = args.out or f"results/{_stamp()}.json"
    # With --resume, finished runs in the results file are kept and skipped;
    # runs that stopped early (an error or the spending cap) are played again.
    results = []
    spent = 0.0
    if args.resume and Path(out).exists():
        results = [r for r in read_results(out) if not r.incomplete]
        print(f"resuming: {len(results)} finished runs kept from {out}")
    if args.resume:
        spent = llm_spend_so_far(out)
        if spent:
            print(f"the language model has already spent ${spent:.2f} on {out}; "
                  f"the ${args.budget:.2f} cap counts it")
    else:
        Path(f"{out}.spent").unlink(missing_ok=True)
    skip = {(r.game, r.agent, r.setting, r.seed) for r in results}

    def progress(r):
        state = "learned" if r.learned else "not learned"
        note = ", stopped once decided" if r.cut_short else ""
        note += ", incomplete" if r.incomplete else ""
        if "cost_usd" in r.extra:
            note += f", ${r.extra['cost_usd']:.2f}"
        print(f"  {r.game:10} {r.agent:8} {r.setting:7} seed {r.seed}: {state}, "
              f"{r.tries} tries, score {r.score:.2f}, {r.seconds:.1f}s{note}", flush=True)
        results.append(r)
        write_results(results, out)  # saved as each game finishes
        if "run_spent_usd" in r.extra:
            record_llm_spend(out, r.extra["run_spent_usd"])

    if args.workers > 1:
        if "llm" in agents:
            raise ValueError("--workers can't be used with the language-model agent")
        from concurrent.futures import ProcessPoolExecutor, as_completed
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            jobs = [pool.submit(_bench_seed, agents, seed, settings, games, skip,
                                f"{out}.seed{seed}.part")
                    for seed in range(args.seeds)]
            for job in as_completed(jobs):
                for r in job.result():
                    progress(r)
        for seed in range(args.seeds):
            Path(f"{out}.seed{seed}.part").unlink(missing_ok=True)
    else:
        suite.run_suite(agents, tuple(range(args.seeds)), settings, games=games,
                        progress=progress, llm_model=args.model, llm_budget=args.budget,
                        skip=skip, llm_jobs=args.jobs,
                        llm_thinking=args.thinking, llm_spent=spent)
    write_results(results, out)
    print()
    print(table(results))
    print(f"\nresults: {out}")
    return 0


def _reload_problem(text: str, fewest: list[int]) -> str | None:
    """Why the written game is not the game that was checked, or None."""
    from flint.engine import RuleGame
    from flint.rules import parse_game
    try:
        game = RuleGame(parse_game(text))
    except ParseError as e:
        return e.message
    for i, want in enumerate(fewest):
        got = solve(game, i).min_actions
        if got != want:
            return f"level {i + 1} takes {got} moves, not {want}"
    return None


def _draw_level(rows: tuple[str, ...]) -> str:
    return "\n".join("    " + row for row in rows)


def _cmd_invent(args) -> int:
    import json

    import flint.bench.runner as runner
    import flint.mind.invent as inventing
    from flint.bench.realgame import real_checker
    from flint.engine import RuleGame
    from flint.mind.agent import FlintAgent
    from flint.mind.save import to_spec
    from flint.mind.worlds import learned_world, self_check
    from flint.rules.printer import format_game

    if not isinstance(load_game(args.game), RuleGame):
        print(f"{args.game} is a hidden-code game: its rules can't be written in the rule "
              "language, so FlintAM can't rewrite them")
        return 1
    print(f"FlintAM plays {args.game} (seed {args.seed}) to learn its rules...", flush=True)
    agent = FlintAgent(None, args.seed)
    result = runner.run_game(agent, args.game, args.seed)
    lost = [i for i, lv in enumerate(result.levels, 1) if not lv.won]
    if lost:
        print(f"FlintAM didn't win level {lost[0]} of {args.game}, so it has nothing solid to rewrite")
        return 1
    world = learned_world(agent)
    if world is None:
        print(f"FlintAM found no win condition for {args.game}, so it has nothing solid to rewrite")
        return 1
    failed = self_check(world)
    if failed:
        names = ", ".join(str(i + 1) for i in failed)
        print(f"FlintAM's own model of {args.game} can't win level {names}, so it has nothing "
              "solid to rewrite")
        return 1
    print(f"learned {len(agent.rules)} rules in {result.tries} tries; inventing "
          f"(budget {args.budget:g}s of work)...", flush=True)
    inv = inventing.invent(world, frozenset(agent.colors), frozenset(agent.picture.background),
                           seed=args.seed, budget=args.budget,
                           real=real_checker(args.game, args.seed))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    base = f"{Path(args.game).stem}-s{args.seed}-{_stamp()}"
    game_file, report_file = out / f"{base}.flint", out / f"{base}.json"

    def change(c):
        return {"kind": c.kind, "before": c.before, "after": c.after}

    def entry(e):
        return {"change": change(e.change), "fewest": e.fewest, "random_wins": e.random_wins,
                "depth": e.depth}

    report = {
        "game": args.game, "seed": args.seed, "budget": args.budget,
        "learned_rules": len(agent.rules), "candidates": inv.candidates, "tried": inv.tried,
        "seconds": round(inv.seconds, 1), "work_seconds": round(inv.work_seconds, 1),
        "cut_short": inv.cut_short, "rejected": dict(inv.rejected),
        "best": entry(inv.best) if inv.best else None,
        "runners_up": [entry(e) for e in inv.runners_up],
        "rejected_list": [{**change(c), "reason": r} for c, r in inv.rejected_list],
    }
    print(f"\n{inv.candidates} candidate changes, {inv.tried} tried in {inv.work_seconds:.0f}s "
          f"of work ({inv.seconds:.0f}s on this machine)")
    if inv.cut_short:
        print(f"stopped by the safety limit: {inventing.SAFETY} times the budget on the wall clock")
    print("rejected:")
    for reason, n in inv.rejected.most_common():
        print(f"  {n:4}  {reason}")
    if inv.best is None:
        print("\nno invention passed every check")
        report_file.write_text(json.dumps(report, indent=1))
        print(f"report: {report_file}")
        return 1
    best = inv.best
    print("\ninvented: one rule changed")
    print(f"  before: {best.change.before or '(none)'}")
    print(f"  after:  {best.change.after or '(removed)'}")
    if inv.runners_up:
        print("runners-up:")
        for e in inv.runners_up:
            print(f"  depth {e.depth:4.1f}  {e.change.before or '(none)'} -> "
                  f"{e.change.after or '(removed)'}")
    name = "Invented" + "".join(ch for ch in Path(args.game).stem.title() if ch.isalnum())
    spec = to_spec(best.spec, best.levels, name)
    print("legend: " + "   ".join(f"{ch} = {' '.join(names)}" for ch, names in spec.legend.items()))
    for i, (rows, fewest, wins) in enumerate(zip(spec.levels, best.fewest, best.random_wins), 1):
        print(f"\nlevel {i}: fewest moves {fewest}, random play won {wins} of 100")
        print(_draw_level(rows))
    text = format_game(spec)
    problem = _reload_problem(text, best.fewest)
    if problem:
        report["save_problem"] = problem
        report_file.write_text(json.dumps(report, indent=1))
        print(f"\nthe saved game did not reload as checked ({problem}); not saved")
        print(f"report: {report_file}")
        return 1
    game_file.write_text(text)
    report_file.write_text(json.dumps(report, indent=1))
    print(f"\ngame:   {game_file}  (play it: flint play {game_file})")
    print(f"report: {report_file}")
    return 0


def _service_options(p, config: bool = False, budget: bool = True) -> None:
    from flint.tool.commands import MAX_CALLS
    if config:
        p.add_argument("--config", help="the flint.toml, or its folder (default: this folder)")
    if budget:
        p.add_argument("--max-calls", type=int, default=MAX_CALLS,
                       help="service: the call budget, calls plus reads")
    p.add_argument("--allow-host", action="append", metavar="HOST",
                   help="service: let FlintAM experiment on a host that is not local or staging "
                        "(asks for a typed yes)")


def _hosted_parsers(sub) -> None:
    from flint.hosted import commands as hosted

    p = sub.add_parser("login", help="sign in to FlintAM Cloud (free)")
    p.add_argument("--email", help="your email (default: asked when you run it)")
    p.set_defaults(run=hosted.cmd_login)
    sub.add_parser("logout", help="sign out; memory stays on this machine").set_defaults(
        run=hosted.cmd_logout)
    p = sub.add_parser("mind", help="the pinned mind version, and what is newer")
    p.add_argument("--use", help="a mind version, or latest")
    p.add_argument("--config", help="the flint.toml, or its folder (default: this folder)")
    p.set_defaults(run=hosted.cmd_mind)
    p = sub.add_parser("share", help="show, then share, this system's rule shapes (no names, no data)")
    p.add_argument("--config", help="the flint.toml, or its folder (default: this folder)")
    p.add_argument("--yes", action="store_true", help="don't ask")
    p.set_defaults(run=hosted.cmd_share)
    p = sub.add_parser("forget", help="delete this system's memory from the hosted mind")
    p.add_argument("--config", help="the flint.toml, or its folder (default: this folder)")
    p.add_argument("--yes", action="store_true", help="don't ask")
    p.set_defaults(run=hosted.cmd_forget)
    p = sub.add_parser("token", help="a token for CI to reach this system's hosted memory")
    p.add_argument("--config", help="the flint.toml, or its folder (default: this folder)")
    p.set_defaults(run=hosted.cmd_token)


def _tool_parsers(sub) -> None:
    from flint.tool import commands as tool

    p = sub.add_parser("replay", help="rerun recorded tries against the service")
    p.add_argument("n", nargs="?", type=int, help="a try number")
    p.add_argument("--all", action="store_true", help="every try and invented test (the default)")
    _service_options(p, config=True, budget=False)
    p.set_defaults(run=tool.cmd_replay)
    p = sub.add_parser("why", help="why a call answered as it did: reproduce, shorten, explain")
    p.add_argument("n", nargs="?", type=int, help="a try number from the evidence")
    p.add_argument("--calls", help="a JSON file of calls instead of a try")
    p.add_argument("--expect", type=int, help="the code that is the failure (default: the "
                                              "recorded one, or any code of 400 or more)")
    _service_options(p, config=True)
    p.set_defaults(run=_needs_one("why", "n", "calls", tool.cmd_why))
    p = sub.add_parser("what-if", help="what else changes if a rule changes (model only)")
    p.add_argument("change", nargs="?", help='a case, e.g. "cancel: case o.status = shipped -> '
                                             '200, o.status = cancelled", or a call block')
    p.add_argument("--rules", help="an edited copy of behaviour.flint")
    p.add_argument("--depth", type=int, default=4, help="calls from the start to search (default 4)")
    p.add_argument("--config", help="the flint.toml, or its folder (default: this folder)")
    p.set_defaults(run=_needs_one("what-if", "change", "rules", tool.cmd_what_if))
    p = sub.add_parser("diff", help="replay the evidence; show rules that changed")
    p.add_argument("--accept", action="store_true", help="relearn and rewrite behaviour.flint")
    p.add_argument("--seed", type=int, help="default: the seed in behaviour.flint")
    p.add_argument("--summary", metavar="FILE",
                   help="also append the result as Markdown, e.g. $GITHUB_STEP_SUMMARY")
    _service_options(p, config=True)
    p.set_defaults(run=tool.cmd_diff)
    from flint.records.goal import EXPERIMENTS, STEPS, THOUGHTS
    from flint.tool.goal import cmd_goal
    p = sub.add_parser("goal", help="say what should be true in a service FlintAM has learned: it thinks "
                                    "of a way, does it, and learns when it goes differently; when it knows "
                                    "no way, it tries what it never tried")
    p.add_argument("goal", nargs="+", help='what should be true, one text per record, e.g. '
                                           '"order 3: status = refunded and gift = false"')
    p.add_argument("--only", metavar="RECORDS",
                   help='use only these records and those of the goal, e.g. "order 3, product 1"; '
                        "it doesn't limit which user makes the calls")
    p.add_argument("--think", action="store_true", help="only think: say the way and do nothing")
    p.add_argument("--steps", type=int, default=STEPS, help=f"calls it looks ahead (default {STEPS})")
    p.add_argument("--thoughts", type=int, default=THOUGHTS,
                   help=f"calls it may imagine each time it thinks (default {THOUGHTS}); when it finds no "
                        "way, it may imagine a third more, close to the goal")
    p.add_argument("--experiments", type=int, default=EXPERIMENTS,
                   help=f"things it never tried that it may try when it knows no way (default {EXPERIMENTS}; "
                        "0: only go by what it knows)")
    p.add_argument("--out", metavar="FILE", help="write every thought and everything it did there, as JSON lines")
    p.add_argument("--local", action="store_true", help="keep memory on this machine for this run, even when signed in")
    _service_options(p, config=True)
    p.set_defaults(run=cmd_goal)
    p = sub.add_parser("mcp", help="serve FlintAM's tools to a coding agent over MCP (stdio)")
    from flint.tool.mcp import cmd_mcp
    p.set_defaults(run=cmd_mcp)
    p = sub.add_parser("demo", help="learn a sample API, imagine a change, show an invented game")
    p.add_argument("--out", default="flint-demo", help="where to write the learned files")
    p.set_defaults(run=tool.cmd_demo)
    p = sub.add_parser("init", help="start a configuration")
    kinds = p.add_subparsers(dest="kind", required=True)
    q = kinds.add_parser("service", help="draft flint.toml and schema.flint from an OpenAPI file")
    q.add_argument("openapi", help="the OpenAPI document (JSON)")
    q.add_argument("--name", required=True, help="the service's name, used in the rules file and memory")
    q.set_defaults(run=tool.cmd_init_service)
    q = kinds.add_parser("codex", help="add FlintAM guidance to AGENTS.md in a folder, for Codex")
    q.add_argument("folder", nargs="?", default=".", help="default: this folder")
    q.set_defaults(run=tool.cmd_init_codex)


def _needs_one(command: str, a: str, b: str, run):
    def check(args) -> int:
        if (getattr(args, a) is None) == (getattr(args, b) is None):
            raise ValueError(f"{command} takes either {a.upper()} or --{b}")
        return run(args)
    return check


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="flint", description="FlintAM: learns the rules of games and of services")
    from importlib.metadata import PackageNotFoundError, version
    try:
        _v = version("flint-am")
    except PackageNotFoundError:
        _v = "unknown"
    parser.add_argument("--version", action="version", version=f"flint {_v}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list the games").set_defaults(run=_cmd_list)
    p = sub.add_parser("check", help="prove every level can be won")
    p.add_argument("game", nargs="?", help="one game (default: every game)")
    p.set_defaults(run=_cmd_check)
    p = sub.add_parser("play", help="play a game in the terminal")
    p.add_argument("game", help="a game from flint list")
    p.add_argument("--level", type=int, default=1, help="the level to start on (default 1)")
    p.set_defaults(run=_cmd_play)
    p = sub.add_parser("random", help="let a random agent play")
    p.add_argument("game", help="a game from flint list")
    p.add_argument("--actions", type=int, default=1000, help="actions to take (default 1000)")
    p.add_argument("--seed", type=int, default=0, help="the same seed repeats a run exactly (default 0)")
    p.set_defaults(run=_cmd_random)
    p = sub.add_parser("learn", help="watch FlintAM learn a game, or a service (its address, a "
                                     "flint.toml or its folder), and print its rules")
    p.add_argument("game", nargs="?", help="a game; a service's address, such as http://localhost:3000; "
                                           "or a flint.toml or a folder holding one (default: this folder)")
    p.add_argument("--seed", type=int, default=0, help="the same seed repeats a run exactly (default 0)")
    p.add_argument("--library", help="games: a saved concept library (JSON)")
    p.add_argument("--out", default="results", help="games: folder for the trace")
    _service_options(p)
    p.add_argument("--date", action="store_true", help="service: write today's date in the rules file")
    p.add_argument("--fresh", action="store_true",
                   help="service: start from nothing, ignoring what FlintAM remembers of it")
    p.add_argument("--local", action="store_true",
                   help="service: keep memory on this machine for this run, even when signed in")
    p.add_argument("--private", action="store_true",
                   help="service: don't share this run's rule shapes with the FlintAM mind")
    p.add_argument("--mind", help="service: start from this FlintAM mind version, such as 0.1 "
                                  "(default: the one pinned in flint.toml, else the latest)")
    p.add_argument("--reset", help="address: how to put the service back to its start between "
                                   "tries, a command or \"POST /path\"")
    p.add_argument("--spec", help="address: the OpenAPI document (JSON), if FlintAM can't find it")
    p.add_argument("--name", help="address: the service's name (default: from its OpenAPI title)")
    p.add_argument("--token-env", help="address: the environment variable holding an API token")
    p.add_argument("--auth-scheme", default="Bearer",
                   help="address: how the token is sent, Authorization: SCHEME TOKEN (default Bearer)")
    p.set_defaults(run=_cmd_learn)
    _tool_parsers(sub)
    _hosted_parsers(sub)
    p = sub.add_parser("scoreboard", help="rebuild docs/scoreboard.md from scoreboard/")
    p.add_argument("--check", action="store_true", help="fail if the page is out of date")
    p.add_argument("--root", default=".", help="the repository (default: this folder)")
    p.set_defaults(run=_cmd_scoreboard)
    p = sub.add_parser("bench", help="run the benchmark")
    p.add_argument("--software", action="store_true",
                   help="the software benchmark: planted bugs in the sample services")
    p.add_argument("--agents", help="games: default flint,explorer,random; --software: flint, "
                                    "fuzzer, agent (default flint,fuzzer; agent is paid)")
    p.add_argument("--questions", action="store_true",
                   help="the question test: FlintAM learns each sample service, then predicts what "
                        "its calls do (free)")
    p.add_argument("--goals", action="store_true",
                   help="goals: FlintAM learns each sample service, then goes after a goal for every "
                        "word, flag and number in the records there (free)")
    p.add_argument("--experience", action="store_true",
                   help="leave one sample service out: does a library of rule shapes from the "
                        "others make learning it faster? (free)")
    p.add_argument("--memory", action="store_true",
                   help="with --questions: a second run with memory, unchanged and with one bug "
                        "fixed (free)")
    p.add_argument("--services", default="shop,booking,workspace",
                   help="--software: the sample services, comma-separated")
    p.add_argument("--agent-seeds", type=int, default=3,
                   help="--software: seeds for the coding agent (paid)")
    p.add_argument("--max-calls", type=int, default=1_000,
                   help="--software: calls per run, reads included")
    p.add_argument("--seeds", type=int, default=None,
                   help="games: default 5; --questions: default 3; --goals: default 2")
    p.add_argument("--settings", default="library,blank", help="FlintAM's settings")
    p.add_argument("--games", default="test",
                   help="game sets (test, outside, transfer) and game names, comma-separated")
    p.add_argument("--model", default="claude-sonnet-5-5",
                   help="the language-model agent's model: a claude-* or gemini-* name "
                        "(e.g. gemini-4-carbon)")
    p.add_argument("--thinking", default="on", choices=THINKING,
                   help="the language model's thinking: on (its default), off, or a level")
    p.add_argument("--budget", type=float,
                   help="spending cap in US dollars for the whole run (language-model agent: "
                        "default 25; --software coding agent: default 30)")
    p.add_argument("--out", help="results file (default results/<time>.json)")
    p.add_argument("--resume", action="store_true",
                   help="keep the finished runs in --out and play only the rest")
    p.add_argument("--workers", type=int, default=1,
                   help="play seeds in this many processes at once (not with the language model)")
    p.add_argument("--jobs", type=int, default=5,
                   help="language-model games played at the same time")
    p.set_defaults(run=_cmd_bench)
    p = sub.add_parser("invent", help="FlintAM learns a game, then invents a new one by "
                                      "rewriting one rule")
    p.add_argument("game", help="a game from flint list")
    p.add_argument("--seed", type=int, default=0, help="the same seed repeats a run exactly (default 0)")
    p.add_argument("--budget", type=float, default=600.0,
                   help="seconds of work to search, counted so any machine finds the same")
    p.add_argument("--out", default="results/invented", help="folder for the invented game (default results/invented)")
    p.set_defaults(run=_cmd_invent)
    args = parser.parse_args(argv)
    from flint.adapters.base import BudgetSpent
    from flint.adapters.http import AdapterError
    from flint.hosted.client import HostedError
    from flint.tool.commands import Stopped
    try:
        return args.run(args)
    except Stopped as e:
        print(f"flint: stopped: {e}", file=sys.stderr)
        return 2
    except AdapterError as e:
        print(f"flint: {e}", file=sys.stderr)
        return 2
    except HostedError as e:
        print(f"flint: {e}", file=sys.stderr)
        return 1
    except BudgetSpent as e:
        print(f"flint: stopped: the {e}; raise it with --max-calls", file=sys.stderr)
        return 2
    except FileNotFoundError as e:
        print(f"flint: no such file: {e.filename}", file=sys.stderr)
        return 2
    except KeyError as e:
        print(f"flint: {e.args[0]}", file=sys.stderr)
        return 2
    except (ParseError, ValueError) as e:
        print(f"flint: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("flint: you stopped it", file=sys.stderr)
        return 130
    except Exception:
        if args.command not in ("diff", "replay"):
            raise
        traceback.print_exc()  # Python would end with 1, which here means that something changed
        return 2


if __name__ == "__main__":
    sys.exit(main())
