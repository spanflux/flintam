# Ways to help

You don't have to write Python to help FlintAM. Most of what moves it forward is new worlds for it to learn, honest reports of where it fails, and people trying it on their own things. Pick whatever fits your afternoon.

## Without writing code

- [Name an app](https://github.com/spanflux/flintam/issues/new?template=name-an-app.yml) you'd like FlintAM to learn next, or add a 👍 to one already named. [Apps FlintAM has learned](learned-apps.md) shows what came of the others.
- Play the games FlintAM invented, at [flintam.com/play](https://flintam.com/play/), and tell us which ones are fun, which are dull, and why. Post it in Discussions. Automatic checks say an invention is playable; only people can say it's good.
- [Stump FlintAM](https://github.com/spanflux/flintam/issues/new?template=stump-flintam.yml): design a game on paper that you think it can't learn, and describe its rules. We build some of them, and you get the credit. [Who stumped FlintAM](stumped.md) lists what has beaten it.
- Point FlintAM at an API you know, with `flint learn` on a local or staging copy, and tell us whether its rules file matches what you know about the system. Rules it got wrong are the most useful reports we get.
- Write about what you tried: a blog post, a short video, a thread. Link it in Discussions and we'll list it.
- Read a doc and fix what confused you. Wherever a step in the README or a guide was unclear or failed, open a pull request that changes the words.

## With a little code

- Write a game in the [rule language](rule-language.md): a short text file. [Add a game](add-a-game.md) walks through one, and [Built by others](community.md) lists yours.
- Submit an agent to the [scoreboard](scoreboard.md): any class with four methods can play the benchmark.
- Write an adapter for a new kind of system: [Add an adapter](add-an-adapter.md).
- Take a [good first issue](https://github.com/spanflux/flintam/labels/good%20first%20issue).

## Open work

Larger pieces anyone can pick up. Open an issue saying you're on it, so two people don't do the same one.

| Work | Why it matters | Where to start |
|---|---|---|
| Learn things that move on their own, such as guards that patrol | FlintAM never learns sentry | [known weaknesses](results.md#known-weaknesses), `src/flint/mind/` |
| Learn effects at a distance, such as portals | FlintAM never learns portals; the explorer does | [known weaknesses](results.md#known-weaknesses) |
| Make the concept library help from one game to the next | Today starting blank does as well or better | [how FlintAM works](how-flint-works.md) |
| Build invented levels around the changed rule | Deeper inventions | `flint invent`, [results](results.md) |
| A spreadsheet adapter | FlintAM learns a sheet's formulas from its inputs and outputs | [Add an adapter](add-an-adapter.md#adapters-nobody-has-written-yet) |
| A simulation adapter | FlintAM learns how a simulation's outputs depend on its settings | [Add an adapter](add-an-adapter.md#adapters-nobody-has-written-yet) |
| A what-if that changes a case by its fields, not its exact values | Easier rule changes | `parse_change` in `src/flint/tool/whatif.py` |

Changes to how FlintAM learns follow the [rules in Contributing](../CONTRIBUTING.md#the-rules): no tricks for one game, and benchmark numbers before and after.

## Where to talk

Questions and ideas go in GitHub Discussions; bugs in Issues. Security problems go to security@flintam.com, as [Security](../SECURITY.md) says.
