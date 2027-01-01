# Contributing to FlintAM

FlintAM is young, and the easiest way in is to give it something new to learn: a game. If you'd rather not write code, [Ways to help](docs/ways-to-help.md) has other paths. This page covers setting up, the few rules every change must follow, and how changes arrive.

## Setting up

FlintAM needs Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/spanflux/flintam.git
cd flintam
uv sync --extra dev
uv run pytest
```

The tests take about 15 minutes. If they all pass, you're ready. `uv run flint --help` lists the commands.

## Where things are

[How FlintAM works](docs/how-flint-works.md) explains the ideas; this is where they live in `src/flint/`.

- `mind/`: FlintAM's mind for games. It perceives a grid, proposes rules, keeps the ones that explain what it saw, plans and explores. It must stay game-blind.
- `rules/`, `model.py`, `engine.py`, `solver.py`: the game rule language, how games run, and the solver that proves a level can be won.
- `games/`: the games, one `.flint` file each. `codegame.py` holds games written in Python.
- `records/`: worlds made of records, the language of `behaviour.flint`, and the learner FlintAM uses on services.
- `tool/`: the `flint learn`, `why`, `what-if`, `goal`, `diff`, `replay`, `init`, `demo` and `mcp` commands, and the rules and evidence files they write.
- `adapters/`: how FlintAM tries a system; today, services over HTTP. [Adding an adapter](docs/add-an-adapter.md) says how to add one.
- `hosted/`: memory on the FlintAM mind and the shared library (`flint login`, `share`, `forget`). Not needed for local work.
- `bench/`: the benchmark and the sample services with planted bugs.
- `agents/`: the players FlintAM is compared with: the explorer, a random player and language models.
- `web/`: what the FlintAM web app runs in the browser.
- `cli.py`: the `flint` command.

The `supabase/` folder is the hosted mind's database; you don't need it to work on FlintAM. The `llm`, `gemini` and `fuzz` extras are only for the benchmark's other players. Where FlintAM is headed, and where help is most useful, is in the [roadmap](docs/roadmap.md).

## The rules

A few rules keep FlintAM's results honest. Tests enforce the first and the third, so a change that breaks them fails. The second relies on review.

- The mind stays game-blind. Nothing under `src/flint/mind/` may name a game, a colour, or anything else specific to one game. FlintAM has to work out every game from what it sees (`tests/test_mind_is_game_blind.py`).
- No per-game tricks anywhere else either: no setting tuned for one game, no special case that only helps one benchmark set.
- The blind-test games are never edited. They were frozen before FlintAM played them, and their fingerprints are published in [evidence/blind2/fingerprints.txt](evidence/blind2/fingerprints.txt) (`tests/test_evidence.py`).
- Results are reported as measured, failures included. If a change makes some games better and others worse, say both.

## Adding a game

See [docs/add-a-game.md](docs/add-a-game.md). New games are always welcome, especially ones FlintAM can't learn yet: they show where it needs to grow. Keep yours in your own repository and list it on [Built by others](docs/community.md); agents that play the benchmark go on the [scoreboard](docs/scoreboard.md).

## How changes arrive

Every change comes in as a pull request, and is squashed into one commit when it is merged. Keep a pull request to one idea, include tests for new behaviour, and run `uv run pytest` before you open it. If a change affects what FlintAM learns, include the benchmark numbers before and after (`uv run flint bench --games <set>`).

Before your first pull request is merged, you sign a short contributor agreement. It gives Spanflux the rights it needs to keep FlintAM's options open, while the engine stays open source under Apache 2.0. When you open your first pull request, a bot asks you to sign the [FlintAM Contributor License Agreement](https://cla-assistant.io/spanflux/flintam) with one click.

> **The mind is always free.** Everything FlintAM needs to learn, think and invent stays open under the Apache 2.0 license, and anyone can read every version of its shared mind. Spanflux may charge for convenience, scale and support. Nothing that is open will ever become paid.

## Good first issues

- Write a new game in the [rule language](docs/rule-language.md), check that every level can be won, and report whether FlintAM learns it.
- Write a game FlintAM can't learn yet, in Python if the rule language can't say it, and describe what it would need.
- In the language-model player, the prompt says "a new try has just started" at the start of a new level too; make it say which.
- Add a command that prints one level of a game as text, without playing it, for docs and bug reports.
