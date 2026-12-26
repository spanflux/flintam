---
name: flint
description: Use when code calls a service that has a behaviour.flint file, when a call to such a service behaves unexpectedly, or before changing a rule of the service. FlintAM learns a service's rules by trying it in a sandbox.
---

# FlintAM

FlintAM tries a service in a sandbox, learns its rules, and writes them to `behaviour.flint`. Every rule comes with the experiments behind it.

## What to do

- Before you write code that calls a service, check for a `behaviour.flint` next to its `flint.toml`. If it exists, read it first. It says what each call answers and what it changes.
- When a call behaves in a way you did not expect, run `flint why` on it, with the try number from `behaviour.evidence.jsonl`, or `--calls FILE`. Show the user the shortest calls that reproduce it and the rule behind it.
- Before you change a rule of the service, run `flint what-if` with the change. It uses the learned model and makes no calls. Show the user what else would change. Write the change in the rule language, not in words, for example `flint what-if "cancel: case o.status = shipped -> 200, o.status = cancelled"`.
- In CI or after the service changed, run `flint diff` to see which rules moved.

## Limits you must keep

- Never run `flint learn` against a host the user has not named. Ask first.
- Never pass `--allow-host` on your own. Only the user decides that, on the command line.
- FlintAM needs a reset hook in `flint.toml` before it learns. Do not remove it.
- Keep secrets out of files you write for FlintAM.

## Memory and the FlintAM mind

- FlintAM remembers what it learned about a service in `behaviour.flint` and `behaviour.evidence.jsonl`, next to its `flint.toml`, and checks it first on the next `flint learn`. Use `--fresh` only when the user asks to start over.
- If the user has signed in with `flint login`, `flint learn` also loads the hosted copy of that memory before a run and saves the new one after. `--local` keeps a run off the hosted mind.
- `flint login`, `flint share` and `flint forget` ask the user to type a code or `yes`. Let the user run them; never type the answer for them.
- `flint share` sends rule shapes (no names and no values) to the shared library and can't be taken back. Run it only when the user asks.

## Showing results

Always show the surprises FlintAM reports: the calls that did not behave as it expected. Name the file and the rule, in plain words.
