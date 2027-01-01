# FlintAM

<!-- mcp-name: io.github.spanflux/flintam -->
<!-- mcp-name: io.github.spanflux/flint -->

**AI predicts the probable. FlintAM invents the new.**

Give FlintAM a goal and it thinks, leave it alone and it invents. FlintAM learns the rules of anything it can try and remembers all it finds, in the cloud, in Claude Code or Codex, or on your own machine. FlintAM is an artificial mind: it builds a model of its world by acting and watching what happens, then rewrites that model on purpose to invent something new. It is open source, runs on a laptop, and you can read every rule it believes.

[Give it a goal](https://flintam.com/goal/) · [Website](https://flintam.com) · [Play an invented game](https://flintam.com/play/) · [Docs](https://github.com/spanflux/flintam/tree/main/docs) · [Results](https://github.com/spanflux/flintam/blob/main/docs/results.md) · [Discussions](https://github.com/spanflux/flintam/discussions)

![flint demo: FlintAM learns a sample orders API, finds its crashes, imagines a rule change, and shows a game it invented](https://raw.githubusercontent.com/spanflux/flintam/main/docs/demo/flint-demo.svg)

That is one command, shown with the waits shortened. Run it yourself; it takes under a minute and everything stays on your machine:

```bash
uvx --from flint-am flint demo
```

It needs [uv](https://docs.astral.sh/uv/). You do not need to clone this repository for the demo: `uvx` downloads the `flint-am` package and runs its `flint` command. With pip, install first and then run the demo as a separate command: `pip install flint-am`, then `flint demo`. The package name is `flint-am`, while the command it installs is `flint`.

Its first world is a set of small grid games: FlintAM learns games it has never seen, then invents new ones.

![Seeds learned, of 5, on each of ten games FlintAM had never seen: FlintAM learns 9 of the 10 on some seed, the explorer 3; neither learns sentry, and the explorer does better on phase](https://raw.githubusercontent.com/spanflux/flintam/main/docs/charts/blind2.svg)

Ten games written by a separate AI coding agent and frozen before FlintAM played them, each on 5 seeds. FlintAM misses sentry entirely and does worse than the explorer on phase; [results](https://github.com/spanflux/flintam/blob/main/docs/results.md) has every number and failure.

The same mind also works on software. Give FlintAM anything it can try. It learns the rules, and shows you what a change would do before you make it. See [FlintAM finds out](#flintam-finds-out).

## Try it

The commands in this section run FlintAM from a clone of this repository, rather than the published package used for the demo above. You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/spanflux/flintam.git
cd flintam
uv sync
```

Run FlintAM with `uv run flint` from this folder. To type plain `flint` anywhere, install it with `uv tool install .`

Watch FlintAM learn a game it was never trained on. It sees only the grid, with the colours shuffled, so it names things by colour number:

```bash
uv run flint learn balloons
```

```
level 1: won in 1 try, 12 actions (fewest 7)
level 2: won in 1 try, 18 actions (fewest 18)
level 3: won in 1 try, 28 actions (fewest 26)
balloons: learned in 3 tries, score 0.73, 0.3s
rules:
  on move >: [ c14 | no solid ] -> [  | c14 ]
  on move >: [ c14 | c4 ] -> [  | c14 ]
  every up: [ c4 | no solid ] -> [  | c4 ]
win: no c4
trace: results/learn-balloons-0-20261217-104908.json
```

Those are the game's real rules: the player (`c14`) walks on empty floor and catches a balloon (`c4`) by walking into it, balloons float up until something stops them, and you win when no balloon is left. FlintAM found them while winning every level on its first try.

Then watch it invent. This takes a few minutes:

```bash
uv run flint invent keys --seed 0
```

```
FlintAM plays keys (seed 0) to learn its rules...
learned 3 rules in 3 tries; inventing (budget 600s of work)...

240 candidate changes, 240 tried in 123s of work (151s on this machine)
rejected:
    98  a new lose condition only makes the old game harder
    93  too easy: fewest moves under 8
    32  can't be won
    10  no 3 levels found
     4  won at start

invented: one rule changed
  before: on move >: [ c2 | c13 ] -> [  | c11 ]
  after:  on move >: [ c2 | c14 ] -> [  | c11 ]
...
level 2: fewest moves 11, random play won 1 of 100
    ########
    #..#.A##
    ##...#o#
    #..##.B#
    #....#.#
    #.#.*###
    ########
...
```

FlintAM learned keys in 3 tries, then tried all 240 one-rule changes to its own model and kept one. In the real game, a player carrying a key (`c2`) opens a door (`c13`) by walking into it and uses up the key, becoming a plain player again (`c11`). In the invented game, the key breaks walls (`c14`, drawn `#`) instead, and doors (`B` or `@`, both `c13`) can no longer be opened. The run prints the changes it rejected and why, the runners-up, and three new levels, each checked to be winnable, to need the changed rule, and to be rarely won by random play. It saves the game as a file you can play. The search is timed by its own count of its work, not the clock, so the same seed invents the same game on any machine.

Play one of its inventions in the terminal (arrow keys to move, `r` to restart a level, `q` to quit):

```bash
uv run flint play evidence/invented/keys-s0-20261210-002739.flint
```

## FlintAM finds out

FlintAM can try a running service the way it plays a game: in a sandbox, resetting it before every try. It learns the service's rules and writes them to `behaviour.flint`, with the experiments behind every rule. Then it imagines: it rewrites its own rules one change at a time to invent tests, and it runs a change you have in mind forward in its model, so you see what else would change before you make it. When your agent would guess, FlintAM finds out.

Start the sample shop in one terminal:

```bash
uv run python src/flint/bench/services/shop/app.py --port 8000
```

In another, let FlintAM learn it (under a minute), then ask why a call failed and what a change would do:

```bash
uv run flint learn docs/examples/shop
cd docs/examples/shop
uv run flint why 71
uv run flint what-if --depth 3 "cancel: case o.status = shipped -> 200, o.status = cancelled, o.product.stock += o.items"
```

```
Learned 24 cases for 8 calls from 1000 calls in 193 tries.
Surprises:
  crash      pay: case o.customer = u -> 500 (2 calls) (try 91). Rerun: flint replay 91 --config docs/examples/shop
  crash      refund: case u.role = staff -> 500 (3 calls) (try 71). Rerun: flint replay 71 --config docs/examples/shop
  broken     expect product.stock >= 0: create_order (try 187). Rerun: flint replay 187 --config docs/examples/shop
  broken     expect coupon.uses_left >= 0: apply_coupon (try 188). Rerun: flint replay 188 --config docs/examples/shop
Rules: docs/examples/shop/behaviour.flint
Evidence: docs/examples/shop/behaviour.evidence.jsonl
```

Each surprise names the case FlintAM learned: `refund: case u.role = staff -> 500` means a refund by staff crashes with a 500 when no earlier case of refund applies, and FlintAM saw that in 3 calls. A broken expect is a line in `schema.flint` that should always hold, here that stock never goes below zero, and a call broke it.

Then give it a goal. Say what should be true, and FlintAM thinks of a way in the rules it learned, does it, and is done only when the shop itself says so:

```bash
uv run flint goal "order 1: status = refunded"
```

```
It imagined 4,885 calls and found a way:
  1. pay(o=1) as user#1 -> 200: order 1: status unpaid -> paid
  2. refund(o=1) as user#3 -> 200: order 1: status paid -> refunded; product 1: stock 5 -> 6
Guess: pay -> 200. Trying pay on order#1 (status=unpaid) as user#1... 200, as guessed.
Guess: refund -> 200. Trying refund on order#1 (status=paid) as user#3... 200, as guessed.
Done after 1 try. The app itself says so: order 1: status = refunded.
```

When it knows no way, it tries calls it has never tried, and learns from them.

`flint diff` replays what FlintAM saw against a new build and shows the rules that changed, for CI. FlintAM only experiments on local and test hosts unless you name another on the command line. [FlintAM finds out](https://github.com/spanflux/flintam/blob/main/docs/finds-out.md) walks through all of it, and how to point FlintAM at your own service.

In Claude Code or Codex, install FlintAM first (below), then the plugin. It starts FlintAM's MCP server, so your agent can learn a service, read its rules and ask what a change would do:

```bash
claude plugin marketplace add spanflux/flintam
claude plugin install flint@flintam
```

In Codex the same plugin installs with `codex plugin marketplace add spanflux/flintam` and `codex plugin add flint@flintam`. Any other agent that speaks MCP can start the server with `flint mcp`. FlintAM's MCP server is [listed on Glama](https://glama.ai/mcp/servers/spanflux/flintam).

FlintAM remembers what it learned about a system. Run `flint learn` again and it checks its old rules first, then spends the rest of its budget on what it hasn't found out yet. Signed in with `flint login`, a project can keep that memory on the FlintAM mind and pick it up on another machine or in CI. Signing up for FlintAM Cloud is free. [Memory and the FlintAM mind](https://github.com/spanflux/flintam/blob/main/docs/hosted-mind.md) says what it stores and what it never sees.

To try your own service, install FlintAM with `pip install flint-am` (or `uv tool install flint-am`), start the service on a test machine, and give FlintAM its address and a way to reset it:

```bash
flint learn http://localhost:3000 --reset "docker compose exec api ./seed.sh"
```

FlintAM finds the service's OpenAPI description, writes a first `flint.toml` and `schema.flint` for the next run, and starts learning. The reset puts your test data back before every try; FlintAM runs it as written.

## Results

FlintAM learns the rules of games it has never seen in a few tries, then invents new games by rewriting those rules.

On a blind test of ten games, written by a separate AI coding agent and frozen before FlintAM played them, FlintAM starting from nothing learns at least 3 of the 6 games in the author's own style on 4 of 5 seeds, in 3 to 9 tries. A simple explorer that learns by trial and memory learns 3 of those 6 games on some seeds, and none of the other four.

| Game | FlintAM learned | Explorer learned |
|---|---|---|
| skate | 5 of 5 seeds | 5 of 5 |
| ladder | 1 of 5 | 1 of 5 |
| sentry | 0 of 5 | 0 of 5 |
| mirror | 4 of 5 | 0 of 5 |
| phase | 3 of 5 | 5 of 5 |
| tow | 3 of 5 | 0 of 5 |

From games it learned itself, FlintAM invented new playable games on every seed. Across 5 seeds, 13 inventions change how the game is played, on 4 of 8 games. FlintAM also fails in ways we publish: it never learns sentry or portals, the explorer beats it on phase and portals, and its concept library doesn't help yet. The [results](https://github.com/spanflux/flintam/blob/main/docs/results.md) page has every number, the failures, and the commands to reproduce them; the files behind them are in [evidence/](https://github.com/spanflux/flintam/blob/main/evidence/README.md).

For software, a benchmark of three sample services with planted bugs, written blind and frozen before FlintAM saw them, compares FlintAM with a fuzzer and a coding agent. Over 5 seeds FlintAM found 23 of 30 crash bugs, the fuzzer 11. Given FlintAM's rules file, a coding agent found 15 of 18 crashes over 3 seeds, against 3 on its own, and 35 of 54 bugs in all against 26, in 214 calls against 565. That leaves out the roughly 1,000 calls FlintAM spends learning each service. The [results](https://github.com/spanflux/flintam/blob/main/docs/results.md#software-benchmark) page has every number, including where FlintAM falls short.

## How it works

FlintAM learns while it plays. When something on screen doesn't match what its rules predicted, it proposes new rules around what changed and keeps the set that explains everything it has seen, with the fewest and simplest rules. It learns what winning looks like the same way, then plans in its own model. To invent, it changes one learned rule, builds new levels that need the change, and keeps the new game only if it can be won, the old game can't win it, and random play rarely does. Language plays no part in its thinking. [How FlintAM works](https://github.com/spanflux/flintam/blob/main/docs/how-flint-works.md) explains how it learns games, with the ideas from the brain behind it and the earlier work it builds on.

## Roadmap

- Done in December 2026: people give FlintAM goals in small games, on [flintam.com/goal](https://flintam.com/goal/), and in their own apps, with `flint goal`.
- January to March 2027: a memory that helps in new worlds, before anything else.
- March 2027: new inventions every day (the nights began on January 1), and three questions answered in public.
- June 2027: a first simple world of physics.
- September 2027: FlintAM invents simple machines there.
- December 2027, FlintAM 1.0: one mind in games, apps and simple physics.

The [roadmap](https://github.com/spanflux/flintam/blob/main/docs/roadmap.md) says what "done" means for each step.

## Take part

The easiest way in is to give FlintAM a new game to learn, especially one it can't learn yet: see [Add a game](https://github.com/spanflux/flintam/blob/main/docs/add-a-game.md). To let FlintAM try a new kind of system, see [Add an adapter](https://github.com/spanflux/flintam/blob/main/docs/add-an-adapter.md). [Contributing](https://github.com/spanflux/flintam/blob/main/CONTRIBUTING.md) covers setting up, the rules every change follows, and good first issues. [Ways to help](https://github.com/spanflux/flintam/blob/main/docs/ways-to-help.md) lists paths that need no code, and larger open work anyone can pick up. [Safety](https://github.com/spanflux/flintam/blob/main/SAFETY.md) says how FlintAM stays inside the worlds it is given.

## Why I'm building FlintAM

Most of the AI I use every day is remarkable at giving the most likely answer. I kept wondering what it would take for a machine to come up with something new: a rule nobody wrote down, a game nobody designed. A brain seems to do it by building a model of its world, learning that world's rules from a handful of experiences, and then playing with those rules. Brain research now finds that thinking and language run on separate machinery, and the brain does all of this on about 20 watts. So I wanted to try building a mind that way: small, explicit, and something you can watch think.

FlintAM is early. It learns some games it has never seen in a few tries and fails on others, and this repository publishes both. I build it in the open because a new kind of mind should be free for anyone to run, read and improve, and because today one person working with AI coding tools can build research software that once needed a lab. If you find a game FlintAM can't learn yet, that game is the most useful thing you can give it right now.

Roman Pelevin, Spanflux

## License

FlintAM is open source under the [Apache 2.0 license](https://github.com/spanflux/flintam/blob/main/LICENSE), by Spanflux LLC.

> **The mind is always free.** Everything FlintAM needs to learn, think and invent stays open under the Apache 2.0 license, and anyone can read every version of its shared mind. Spanflux may charge for convenience, scale and support. Nothing that is open will ever become paid.

