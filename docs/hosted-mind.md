# The FlintAM mind on FlintAM Cloud

FlintAM remembers each system it learns: the next `flint learn` starts from what it found last time, checks that it still holds, and learns only what changed. That memory lives in two files next to your `flint.toml`, `behaviour.flint` and `behaviour.evidence.jsonl`, and it works with no account at all.

The FlintAM mind keeps that memory for you between machines and CI runs, and holds a shared library of rule shapes that FlintAM learned on many systems. It runs on FlintAM Cloud, free to sign up.

The engine and every experiment stay on your machine. The hosted mind never calls your system: only FlintAM on your machine does, inside the same sandbox as always (local or staging hosts, the allowed calls, the call budget, your reset). Nothing pulled from the hosted mind can change that sandbox.

## Sign in

```bash
pip install 'flint-am[hosted]'
flint login
```

`flint login` asks for your email and sends you a code; the first sign-in makes your free account. The session is kept in your operating system's keychain, never in a file. `flint logout` signs out.

## Memory

Signed in, `flint learn` does two more things:

- Before the run, it takes this system's memory from the hosted mind if it is newer than the copy this folder last synced. If this folder changed since then too, it keeps the local memory and says so.
- After the run, it saves the new memory as the next version.

`flint goal` does the same two things, and saves a version only when it did something new. With `--local`, one run of either command keeps its memory on this machine. Signed out or offline, `flint learn` says so in one line, and both work as before.

What is stored: the two files above. The evidence file holds the calls FlintAM made, the status codes, and the field values it read back, so it can include data from your staging system. It is stored for your account only. Other accounts can't read it.

`flint forget` deletes every hosted memory of a system. The files in your folder stay.

## CI

```bash
flint token
```

makes a token for one system, shown once. Store it as the CI secret `FLINT_TOKEN`; `flint learn` in CI then reads and saves that system's memory. The hosted mind keeps only a hash of the token.

## The shared library

A rule shape is one learned case with every name and value taken out: which kind of input it tests (the caller, an argument, a field one step away), how it compares (equal, below, none), the status code, and the kinds of change it makes. No record, field, call or value names, and no numbers except 0 and 1.

Signed in, `flint learn` shares the shapes of what it learned after each run and says how many. A shape holds no names or values. To keep them, run with `--private`, or set `private = true` under `[mind]` in `flint.toml`; a CI token never shares. `flint share` prints every shape it would send and asks first. The hosted mind keeps a note of which system shared a shape, so it can count systems, and a shared shape can't be taken back. A shape joins the library only once 10 systems from 5 accounts have it, counting accounts at least a week old with a confirmed email; the hosted mind counts that itself.

With a library, `flint learn` tries experiments fitted from those shapes first. They are guesses, never beliefs: a rule is kept only when your system's answers show it. In our tests a library from two services let FlintAM learn the third more completely (its best score on [the question test](results.md#the-question-test) was higher in 8 of 9 runs), though not reliably with fewer calls.

## Mind versions

The library changes as people share. A mind version is a numbered, frozen snapshot of it, and anyone can read it without signing in. Every `flint learn` starts from the latest version and says which: `Starting from FlintAM mind v0.1: 73 rule shapes.` To keep results the same on every machine, pin one:

```bash
flint mind               # the pinned version, and whether a newer one exists
flint mind --use latest  # pin the newest
flint learn . --mind 0.1 # this run only
```

The pin is written to `flint.toml` under `[mind]`; commit it so CI uses the same one. Snapshots are cached in `.flint/mind/` and work offline. Add `.flint/` to your `.gitignore`. `--local` leaves the mind out of a run.

The mind also keeps the rules of public services it has learned. When `flint learn <address>` finds an OpenAPI description the mind already knows, it saves those rules beside the drafts as `behaviour.public.flint` and tries them first. They are guesses, like the library's shapes: a rule is kept only when your service's answers show it.
