# Results

This page reports what FlintAM can do today, measured, with the failures alongside the successes. Every number comes from a file in [evidence/](../evidence/README.md), and the last section gives the commands to run the tests again. Only the goals in Spree need more: a test copy of that shop.

In short: FlintAM learns the rules of games it has never seen in a few tries, then invents new games by rewriting those rules. It does not learn every game, and the section on [known weaknesses](#known-weaknesses) says which ones it misses and why.

## How the benchmark works

Each game has several levels. A player meets the game cold: it sees only the grid of colours and presses one of five buttons (up, down, left, right, act), plus reset to restart a level. Nobody tells it the rules.

The colours are shuffled with every seed, so nothing can be learned from a colour itself, and every result is repeated over 5 seeds. Each level allows up to 10 tries, and a try ends when the player resets or uses 5 times the fewest moves the level needs. A game counts as learned when every level is won within 10 tries in total, across the whole game. So learning a three-level game means at most 7 failed tries along the way.

FlintAM is given 120 seconds of work per game. It is timed by its own count of its work rather than the clock, so a busy machine doesn't change its results; a wall-clock cap of four times that still stops a run that hangs.

FlintAM plays in two settings. In the blank setting it starts every game knowing nothing. In the library setting it first plays five training games and carries what it learned from them as first guesses. Two simple players set the baseline. The explorer has no model of the rules: it remembers every screen it has seen and what each button did there, prefers buttons it hasn't tried, and replays a way to win once it has found one. The random player presses random buttons.

## The second blind test

This is the headline test. Ten new games were written by an AI coding agent, started fresh for the job, from a short [brief](../evidence/blind2/brief.md), with no access to FlintAM's learning code, and frozen on 2026-12-09, before FlintAM played any of them. Their [fingerprints](../evidence/blind2/fingerprints.txt) let anyone check that the games in this repository are the ones tested. Six are in the author's own style (the outside games); four mix ideas from FlintAM's training games, such as crates, keys and doors, painting, and falling rocks (the transfer games).

| Game | Kind | FlintAM, blank | FlintAM, library | Explorer | Random |
|---|---|---|---|---|---|
| skate | outside | 5/5 (3) | 5/5 (3) | 5/5 | 0/5 |
| ladder | outside | 1/5 (6) | 2/5 (6) | 1/5 | 0/5 |
| sentry | outside | 0/5 | 0/5 | 0/5 | 0/5 |
| mirror | outside | 4/5 (8) | 1/5 (6) | 0/5 | 0/5 |
| phase | outside | 3/5 (5) | 3/5 (5) | 5/5 | 0/5 |
| tow | outside | 3/5 (7) | 2/5 (8) | 0/5 | 0/5 |
| storeroom | transfer | 5/5 (5) | 4/5 (5.5) | 0/5 | 0/5 |
| dustfall | transfer | 5/5 (5) | 5/5 (5) | 0/5 | 0/5 |
| cavern | transfer | 1/5 (7) | 2/5 (7.5) | 0/5 | 0/5 |
| tiler | transfer | 5/5 (5) | 5/5 (7) | 0/5 | 0/5 |

Each cell is the number of seeds, out of 5, on which the game was learned; for FlintAM, the median number of tries in those seeds follows in brackets. (The `table` command in the last section takes the median over all 5 seeds instead, and prints "not learned" when fewer than half the seeds learned, so some of its medians differ.) One FlintAM run (mirror, blank, seed 3) used up its 120 seconds of work before finishing; it counts as not learned.

The [scoreboard](scoreboard.md) ranks these runs with any agent anyone submits, on the same games.

Starting blank, FlintAM learns at least 3 of the 6 outside games on 4 of the 5 seeds (per seed: 4, 3, 4, 2 and 3 games), and every transfer game on at least one seed. The random player learns nothing. The explorer learns only the outside games it can win by trial and memory: skate, where it needs a median of 7 tries to FlintAM's 3, phase, where it does better than FlintAM (5 of 5 seeds against 3), and ladder once. On the other seven games it learns nothing, while FlintAM learns all but sentry on some seeds. FlintAM's score per level is also far higher, because once it knows the rules it plays close to the fewest moves; the full table, with scores, is in the evidence file.

The library setting doesn't beat starting blank: it is better on ladder and cavern by one seed, and worse on mirror, tow and storeroom.

## The held-out test games

Three games were written before FlintAM's learning code existed and are never used to train its library: bridge, balloons and miner. They were played often while the learner was being built, to check that changes didn't break them, so they are not unseen in the way the blind tests are. Two more were written in Python before the rule language could express effects at a distance: switchdoor, where a switch opens a door elsewhere, and portals, where a pad moves the player across the board, which the language still can't say.

| Game | FlintAM, blank | FlintAM, library | Explorer | Random |
|---|---|---|---|---|
| bridge | 5/5 (4) | 5/5 (4) | 0/5 | 0/5 |
| balloons | 5/5 (3) | 5/5 (3) | 0/5 | 0/5 |
| miner | 5/5 (3) | 5/5 (3) | 0/5 | 0/5 |
| switchdoor | 5/5 (3) | 5/5 (4) | 1/5 | 0/5 |
| portals | 0/5 | 0/5 | 5/5 | 0/5 |

FlintAM learns the three rule-language games and switchdoor on every seed, in a median of 3 or 4 tries. Portals is the exception: FlintAM never learns it, while the explorer, which remembers what each button did on each screen, learns it on all 5 seeds.

## Invention

To invent, FlintAM learns a game, then rewrites one rule of its own learned model and builds new levels that need the changed rule ([how it works](how-flint-works.md#how-it-invents)). We ran this on the 8 rule-language games, 5 seeds each, with 10 minutes per run.

From games it learned itself, FlintAM invented new playable games on every seed. Across 5 seeds, 13 inventions change how the game is played, on 4 of 8 games.

In all, 23 of the 40 runs produced a game that passed every check, and all 69 of their levels can be won (8 to 31 moves each). We then played through every one, watching each time the changed rule fired, and sorted them by hand.

| Game | Seeds with an invention | What changed |
|---|---|---|
| keys | 5 of 5 | With a key, walking into a wall breaks it, and doors no longer open, so they become decoys (seeds 0, 1 and 2, strong: three times the same new rule, each with levels of its own). Seeds 3 and 4 are weak: the key is dropped on the first step and doors never open, or every step gives a key, so the real keys go unused. |
| bridge | 5 of 5 | A pushed crate crushes whatever is in front of it, walls included (seeds 3 and 4, strong); a crate pushed into a wall takes the wall with it, and both are gone (seed 1, strong); a wall can be pushed into a pit to fill it (seed 0, strong). Seed 2 is weak: a pushed crate simply vanishes, so crates become obstacles to delete. |
| balloons | 5 of 5 | Balloons break through walls (seeds 0, 1, 3, 4, strong). Seed 2 is odd but real: levels start with no player, and a balloon that reaches the ceiling becomes one. |
| paint | 3 of 5 | Two are odd but real: stepping back onto paint is allowed but erases it (seed 1), and moving left beside a wall leaves a copy of the painter, so two paint together (seed 4). Seed 2 is weak: only the goal changed, so it plays like the original. |
| push | 4 of 5 | Two are strong: pushing a crate that already sits on its target moves the target one step and uses up the crate (seed 1), and a crate pushed against a placed crate becomes a second player, so both move together to finish (seed 3). Seed 2 is odd but real: levels start with no player, and a crate becomes one. Seed 0 is weak: every wall beside an empty space turns into a player, and the level dissolves. |
| miner | 1 of 5 | Weak: the changed rule is never used in the solutions (seed 4). |
| rocks, walk | 0 of 5 | Nothing passed. FlintAM tried every change it could make to walk; on rocks it once failed to learn a level, so it had nothing solid to rewrite. |

That makes 13 strong inventions, where the new rule changes how every level is played, 4 odd but real ones, and 6 weak ones. Some of the 13 share a rule, so they hold seven different new rules. The invented games are in [evidence/invented/](../evidence/invented/), and you can play any of them, for example:

```bash
uv run flint play evidence/invented/keys-s0-20261210-002739.flint
```

The levels are short, 8 to 31 moves, because FlintAM builds them from small pieces of the levels it saw. Building levels around the changed rule is the next step for making inventions deeper.

## The first hard test

Before the second blind test there was a first one, run on 2026-12-08 with ten games written the same way, by another fresh AI coding agent, and frozen before FlintAM played them. FlintAM learned none of the six outside games, on any seed, and 4 of its 40 transfer runs. The explorer did better than FlintAM on two games. The [record](../evidence/hardtest/2026-12-08.json) is published as it was, including 41 runs that were cut short at the time.

That failure showed what FlintAM couldn't learn: movement that repeats until blocked, several pieces moved by one key, state shown by colour, signs far from their cause, colours that behave alike, and goals with two parts. FlintAM's learner was rebuilt around those (rules that repeat, second movers, kinds, learning in hindsight, goals guessed before the first win), and the second blind test is the check on that work.

Those ten games then became FlintAM's practice set, so they are no longer unseen. For the record, here is what FlintAM does on them now, in the blank setting:

| Game | Kind | FlintAM, blank, now |
|---|---|---|
| glide | outside | 5/5 (3) |
| twins | outside | 2/5 (5) |
| patrol | outside | 0/5 |
| chameleon | outside | 1/5 (6) |
| flip | outside | 0/5 |
| herd | outside | 0/5 |
| vault | transfer | 0/5 |
| quarry | transfer | 0/5 |
| inklock | transfer | 1/5 (9) |
| rockslide | transfer | 4/5 (5.5) |

FlintAM now learns 3 of the 6 outside games on at least one seed (glide on all 5), and 2 of the 4 transfer games. It still learns patrol, flip, herd, vault and quarry on no seed. 5 of these 50 runs used up their 120 seconds of work before finishing and count as not learned. Because FlintAM was improved on exactly these games, this is a measure of progress on known games, not of learning unseen ones.

## Known weaknesses

FlintAM still misses whole kinds of rule. On the second blind test, sentry is never learned: guards step on their own every turn, and their colour shows which way they face. Ladder (a side view with gravity and ladders) and cavern (a large level mixing several ideas) are learned on only one or two seeds. Phase, where the act button changes which barriers are solid, is learned on 3 of 5 seeds, while the explorer, which simply remembers what worked, learns it on all 5.

Of the held-out games, portals is not learned: stepping on a pad moves you across the board. The explorer learns it on every seed, so this is a gap in how FlintAM models the world, not a game that is hard to win.

The concept library doesn't help yet. In the library setting FlintAM is no better than starting blank, and sometimes slower.

FlintAM's grid world is also small on purpose. Its benchmark levels are at most 13 cells across, with five buttons, and every rule is local or shows on screen. Whether the same approach scales to larger and richer worlds is the main open question on the [roadmap](roadmap.md).

## Language models

In 2026 the best language models learned to solve unfamiliar games: on ARC-AGI-3 they went from under 1% in March to nearly perfect scores in December ([ARC Prize 2026 results](https://arcprize.org/blog/arc-prize-2026-results-analysis)). We haven't run one on FlintAM's games, and we expect a strong one to do well on them. So we don't claim that FlintAM learns games better than a language model does.

## Software benchmark

[FlintAM finds out](finds-out.md) has its own benchmark: how many calls FlintAM needs to find bugs planted in a service, next to other ways of finding them.

Three small sample services, a shop, a booking system and a workspace with roles and invitations, were written by an AI coding agent, started fresh for the job, from a [brief](../evidence/software/brief.md), without seeing FlintAM's learning code. They were frozen before FlintAM ran on them; their [fingerprints](../evidence/software/FINGERPRINTS) let anyone check that the services in this repository are the ones tested. Each has 6 planted bugs, 2 of each type, and each bug can be switched off on its own:

- crashes: a call answers with a server error where it should refuse;
- exceptions: the service breaks its own pattern, such as shipped orders that can't be cancelled, except ones with a coupon;
- broken expect lines: a sequence of calls breaks a one-line statement of what should always hold, such as "stock never goes below 0".

Three players get the same 1,000 calls per run, reads included, through the same counting proxy: FlintAM (`flint learn`, with its invented tests and the `expect` lines), Schemathesis (a fuzzer for web APIs, in its stateful mode, with the `expect` lines added as checks), and a coding agent exploring the service on its own with only HTTP calls. A finding counts for a bug only if replaying it from a reset gives a different answer on the service with that one bug switched off; the harness does the replay, so nobody judges by reading. The score is the bugs found and the median calls it took, per service and bug type. For FlintAM it also reports how many of the true rules it matched, measured on a sample of states, so that number is a lower bound, and whether the same seed gives the identical rules file.

Before this release we set ourselves one rule, judged on crashes only, where a fuzzer is strongest: the tool ships in full only if, over all three services and 5 seeds, FlintAM finds the crash bugs in fewer calls than Schemathesis and finds at least as many of them. Otherwise it ships as a preview. Exceptions and broken expect lines are reported beside it, never folded into it.

### Results

FlintAM and Schemathesis, 3 services, 5 seeds each, 1,000 calls per run (`flint bench --software --seeds 5`):

| Service | Bug type | FlintAM found | FlintAM median calls | Schemathesis found | Schemathesis median calls |
|---|---|---|---|---|---|
| shop | crash | 9/10 | 244 | 2/10 | 851 |
| shop | exception | 0/10 | - | 3/10 | 454 |
| shop | broken expect | 9/10 | 590 | 5/10 | 205 |
| booking | crash | 5/10 | 368 | 4/10 | 592 |
| booking | exception | 0/10 | - | 3/10 | 310 |
| booking | broken expect | 5/10 | 865 | 2/10 | 571.5 |
| workspace | crash | 9/10 | 354 | 5/10 | 292 |
| workspace | exception | 0/10 | - | 0/10 | - |
| workspace | broken expect | 3/10 | 803 | 2/10 | 177 |

The rule is met, so the tool ships in full: over all services and seeds, FlintAM found 23 of 30 crash bugs in a median of 331 calls; Schemathesis found 11 in a median of 410.

Where FlintAM falls short:

- It flags no exception bugs. Each one is in the rules file as a narrow case (10 per service), but FlintAM doesn't mark them as surprises, so you have to read the file to see them. Schemathesis flagged 6 of 30.
- When Schemathesis finds a broken expect line, it finds it sooner.
- Booking is FlintAM's weakest service: it misses half the crashes there.

Each seed gives the same rules file when rerun.

We also ran a coding agent, Claude Code with Sonnet 5.5, exploring each service with only HTTP calls, over 3 seeds. On Dec 21, 2026, with flint-am 0.1.2, it found 26 of 54 bugs on its own and 35 with FlintAM's rules file in its folder.

| | Agent alone | Agent with FlintAM's rules file |
|---|---|---|
| Crashes | 3 of 18 | 15 of 18 |
| Wrong exceptions | 9 of 18 | 8 of 18 |
| Broken `expect` lines | 14 of 18 | 12 of 18 |
| Calls, 9 runs | 565 | 214 |
| Model cost, 9 runs | $2.21 | $1.68 |

The gain is all in crashes, which the rules file lists. On the other two types the agent did slightly better alone. The calls leave out the ones FlintAM spent making the file: about 1,000 per service, with no model cost.

An earlier run, on Dec 10, 2026, came out differently: the agent found 42 of 54 bugs both ways, with 40% fewer calls when it had the file (779 against 1,305). Claude Code and our prompt have both changed since, so the two runs can't be compared directly.

### The question test

The bug counts measure finding bugs. The question test measures what every goal needs first: knowing how a system behaves. For each service, FlintAM first learns by experiment. It then answers 30 questions without the service. Each question is a call sequence from a reset, and FlintAM predicts the last call's status and every record change. The answers are checked against the real service. Run it with `flint bench --questions --memory --seeds 8` (free).

| Service | Whole answer right | Same answer on every seed |
|---|---|---|
| shop | 240/240 | 30/30 |
| booking | 226/240 | 25/30 |
| workspace | 206/240 | 18/30 |

In all, 672 of 720 (93%) are right, measured on Dec 24, 2026 with version 0.1.11. We used to publish 264 of 270 (98%), measured on Dec 15 with only three seeds; more seeds give a fairer number.

Memory, measured on Dec 15 with three seeds: a second run on the unchanged service rechecks what FlintAM remembered in 9% to 15% of the first run's calls. It wrongly calls nothing changed. One planted bug was fixed between runs: FlintAM reported 10 of the 10 it had seen in run 1 as changed, and 3 of the 8 it hadn't seen. It never named a wrong call as changed.

Library of rule shapes (`flint bench --experience`): FlintAM learns two services, then a third with their name-free shapes. Over 3 rotations and 3 seeds, the best score with the library was higher in 8 of 9 runs (workspace 17 to 23 of 30 became 27 to 28; shop seed 1 was 1 lower). Calls to 95% of the score without the library were fewer in 4 of 9 runs and halved in 2, both on the workspace; on the shop they were higher every time. So the library makes FlintAM learn a new system more completely. It does not yet make it learn faster.

### Goals

Knowing how a system behaves is one thing, getting somewhere in it is another. In the goal test, FlintAM first learns a service by experiment. Then it gets a goal for every word, flag and number in every record: another word, such as another status, the flag the other way, a number below and above what it is now. Fields that link to another record get none. Nobody picks these goals, so many of them can't be reached at all. A goal comes out right when the service itself says that it is reached, or when FlintAM says that it knows no way and there is none. The test knows the service's true rules and looks three calls ahead for a way, as far as FlintAM does. Run it with `flint bench --goals` (free).

| FlintAM learned with | Goals | Right | Reached | No way, and there is none | Missed a way | Wrongly "done" |
|---|---|---|---|---|---|---|
| 1,000 calls (2 seeds) | 228 | 228 | 122 | 106 | 0 | 0 |
| 150 calls (2 seeds) | 228 | 225 | 119 | 106 | 3 | 0 |

After a full lesson, all 228 goals came out right. After a short one FlintAM knows little, and there its experiments count: it reached 41 of the 119 only by trying something it had never tried. It missed 3 goals, and the way to each of them takes three calls.

Then a real app: Spree 6.1.1, an open-source shop, in a test copy on our own computer. FlintAM had learned what happens there to orders, payments, gift cards and returns: 3,000 calls in 442 tries. For this test it remembered only the first 10, 40, 100 or 200 of those tries. The goals were the ones that a later try had reached within three calls. So there is a way to each of them, but FlintAM doesn't remember one. We asked for the same 102 goals twice, with 0.1.13 on December 25 and with 0.1.14 a day later.

| It remembers | Goals | Reached with 0.1.13 | Reached with 0.1.14 | Of these without trying anything new |
|---|---|---|---|---|
| 10 tries | 46 | 38 | 37 | 10 |
| 40 tries | 32 | 26 | 27 | 7 |
| 100 tries | 16 | 13 | 12 | 3 |
| 200 tries | 8 | 5 | 5 | 1 |
| **All** | **102** | **82** | **81** | **21** |

FlintAM never said that a goal was reached when Spree didn't agree. With 0.1.14 it first had to try something new for 60 of the 81, and half of the time five such calls or fewer were enough. A typical goal took 15 seconds, and the slowest a little over three minutes. These 81 are 43 different goals, since most came up with more than one memory. Afterwards we made each of its ways once more without FlintAM, 49 in all, and every one got there.

We had made 0.1.14 after seeing what 0.1.13 missed here, above all the right amount, such as paying exactly what is due. It now gets there in six of eight such cases, against one before. But it lost eight goals that 0.1.13 had reached, each by cancelling an order, which FlintAM had never tried there. 0.1.14 has many more amounts to try, so it used up its 20 experiments first, or gave up after six ways that didn't work. So in the shop it is no better, and this is what we repair next.

Before these two there was a first test, in which FlintAM reached 58 of 75 goals and showed us a fault, which we repaired. It took other beginnings of its memory, but 36 of the 46 different goals here had come up in it too. With 0.1.13 four goals were asked again, and with 0.1.14 three, because the shop had stopped answering.

The result files are in [evidence/software](../evidence/software/): `release-software.json`, `questions-8-seeds.json` (Dec 24), `release-questions.json` (Dec 15), `release-experience-3.json`, `goals.json`, `goals-short.json`, `goals-spree.json` and `goals-spree-checks.json` (Dec 25), `goals-spree-0.1.14.json` and `goals-spree-0.1.14-checks.json` (Dec 26), and the coding agent's `agent-release.json` (Dec 21), `agent-3-alone.json` and `agent-3-flint.json` (Dec 10).

To run it yourself (FlintAM and Schemathesis only; the coding agent costs money and runs only when named):

```bash
uv sync --extra fuzz
uv run flint bench --software --seeds 5
```

## Reproduce the results

Every command runs on a laptop and is free. The benchmark runs take about an hour each with 5 workers.

The evidence files were made with these commands, on the code of Dec 9, 2026:

```bash
uv run flint bench --agents flint,explorer,random --seeds 5 --games outside2,transfer2 --workers 5 --out results/blind2.json
uv run flint bench --agents flint,explorer,random --seeds 5 --games test --workers 5 --out results/heldout.json
uv run flint bench --agents flint --settings blank --seeds 5 --games outside,transfer --workers 5 --out results/hardtest-now.json
```

Each prints the full table, with scores, when it finishes. To show the table of a saved file:

```bash
uv run python -c "from flint.bench.report import read_results, table; print(table(read_results('evidence/blind2/results.json')))"
```

The tests on the sample services are free too:

```bash
uv run flint bench --software --seeds 5
uv run flint bench --questions --memory --seeds 8
uv run flint bench --experience --seeds 3
uv run flint bench --goals
uv run flint bench --goals --max-calls 150
```

Each invention came from one run like this, for each game and seed 0 to 4:

```bash
uv run flint invent keys --seed 0 --budget 600
```

The search is timed by its own count of its work, like the benchmark, so the same seed invents the same game on any machine; only a run stopped by the wall-clock safety cap (four times its budget) on a heavily loaded machine can differ. No run above hit that cap. An earlier set of these 40 runs, timed by the wall clock, kept 19 games, 12 of them strong; on the new clock 11 of those came out the same, 7 changed, 1 was lost and 5 are new.
