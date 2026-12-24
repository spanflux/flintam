# Roadmap to FlintAM 1.0

FlintAM 1.0 is the whole idea working: a mind that learns the rules of several kinds of world from a few experiences, and creates by rewriting them. We aim to reach it by the end of 2027, in four steps. Each step has a plain test for when it is done, and we'll report against it in the open, the same way the [results](results.md) are reported today.

## FlintAM finds out on more systems (March 2027)

Today, [FlintAM finds out](finds-out.md) works on services and APIs. Spreadsheets follow, through the same [adapter interface](add-an-adapter.md):

- Spreadsheets (March 2027): FlintAM sets a model's input cells, reads its outputs, and learns the rules that connect them. This adds arithmetic effects to the records dialect of the rule language.

Done means: FlintAM learns the rules of one spreadsheet model, writes them to a rules file with the experiments behind each, and `what-if` shows what a change would do in it.

## FlintAM learns (March 2027)

FlintAM learns games it has never seen in a few tries, and solves a game that needs a strategy it never saw before.

Done means: on a fresh blind test, written by an author who never saw FlintAM's learning code, FlintAM learns most of the games in a few tries on most seeds, and beats the simple explorer on each game the explorer learns. A write-up of the method and the results is published.

## FlintAM invents (June 2027)

FlintAM's invented games are good enough for people to enjoy.

- Simulations (June 2027): FlintAM runs a simulation with settings it chooses and learns how the outputs depend on them.

Done means: invented games are playable on [flintam.com](https://flintam.com), each showing the rule FlintAM changed and the changes it rejected; inventions are judged by people who play them, as well as by the automatic checks; the benchmark is public with a leaderboard, so anyone can compare their own system against FlintAM. FlintAM also learns its first simulation: it runs the simulation with settings it chooses, learns how the outputs depend on them, and `what-if` shows what a change would do in it.

## Many worlds (September 2027)

FlintAM works beyond grid games.

Done means: FlintAM learns and invents in a physics sandbox and one more kind of world, with the same core loop. A language interface lets FlintAM explain what it learned and take requests in words, with a language model as its voice. Tools to watch FlintAM think, step by step, are available to try.

## FlintAM 1.0 (December 2027)

Done means: FlintAM learns rules from a few experiences and creates by rewriting them, across several worlds, with its full architecture in place: a workspace that switches to slow, careful thinking when something is new, fast and slow memory with replay, and learning while it acts. Its thinking is visible throughout.

## What comes next, from today's results

The near-term work comes straight from what FlintAM can't do yet (see [known weaknesses](results.md#known-weaknesses)):

- things that move on their own, such as guards that patrol (sentry);
- effects at a distance, such as portals that move the player across the board, and an action that changes which barriers are solid (phase);
- side-view worlds with gravity and ladders (ladder) and larger, busier levels (cavern);
- making the concept library actually help from one game to the next;
- inventing with levels built around the changed rule, so inventions get deeper.
