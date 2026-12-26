# FlintAM finds out

Give FlintAM anything it can try. It learns the rules, and shows you what a change would do before you make it.

This is the same mind that learns grid games, pointed at a running system instead of a game. FlintAM tries the system in a sandbox, learns its rules, and writes them to a file you can read, `behaviour.flint`, with the experiments behind every rule. Then it imagines: it rewrites its own rules one change at a time to invent tests, and it runs a change you have in mind forward in its model, so you see what else would change before you touch the code. Finding out how the system behaves is the foundation; imagining what a change would do is what you build on it.

FlintAM tries services and APIs over HTTP. Say what should be true in one it has learned, and it finds a way and does it. What comes next is on the [roadmap](roadmap.md). For developers, the short version is: when your agent would guess, FlintAM finds out.

## The first five minutes

The repository carries three small sample services. We use the shop as the worked example: products with stock, coupons, and orders that are paid, shipped, cancelled or refunded. It is one of the frozen services of the [software benchmark](results.md#software-benchmark), so it has bugs planted in it on purpose.

Start the shop in one terminal:

```bash
uv run python src/flint/bench/services/shop/app.py --port 8000
```

```
shop listening on http://127.0.0.1:8000
```

In another terminal, let FlintAM learn it. The folder [docs/examples/shop/](examples/shop/) holds the two files FlintAM needs: `flint.toml`, which says where the shop is and how to call it, and `schema.flint`, which lists its records and calls, with no rules. This takes under a minute:

```bash
uv run flint learn docs/examples/shop
```

FlintAM thinks out loud. Each line is a guess, a call, and whether the answer surprised it:

```
Not signed in: memory stays on this machine.
Starting from FlintAM mind v0.1: 73 rule shapes.
73 rule shapes from earlier systems give 398 first experiments.
Read the start: 12 records.
Try 1 (shape): create_order when u.role = customer.
Guess: create_order -> 200. Trying create_order on product#1 (active=true), qty=0 as user#2... surprise, 400.
...
Try 9 (shape): cancel when u.role = customer.
Guess: cancel -> 200. Trying cancel on order#2 (status=paid) as user#2... surprise, 409.
Try 10 (shape): cancel when u.role = staff.
Guess: cancel -> 409. Trying cancel on order#4 (status=unpaid) as user#3... surprise, 200.
...
Try 165 (rewrite): restock case 1: drop n >= 1; restock when u.role = staff and n < 1 and p.active = true.
Guess: restock -> 400. Trying restock on product#2 (active=true), n=0 as user#3... 400, as guessed.
...
Try 187 (expect): the model breaks expect product.stock >= 0 with create_order.
Broken: expect product.stock >= 0: create_order.
...

Learned 24 cases for 8 calls from 1000 calls in 193 tries.
Surprises:
  crash      pay: case o.customer = u -> 500 (2 calls) (try 91). Rerun: flint replay 91 --config docs/examples/shop
  crash      refund: case u.role = staff -> 500 (3 calls) (try 71). Rerun: flint replay 71 --config docs/examples/shop
  broken     expect product.stock >= 0: create_order (try 187). Rerun: flint replay 187 --config docs/examples/shop
  broken     expect coupon.uses_left >= 0: apply_coupon (try 188). Rerun: flint replay 188 --config docs/examples/shop
Rules: docs/examples/shop/behaviour.flint
Evidence: docs/examples/shop/behaviour.evidence.jsonl
```

Read the surprises first. Two calls crash the shop with a server error, and two sequences break a line the schema says should always hold. Then open `behaviour.flint`. Here is part of it:

```
call refund(order o) as user u
  case o.status = paid and u.role = staff       -> 200, o.status = refunded, o.product.stock += o.items
      -- seen in tries 53, 72, 73, 74, 75, 76, 104, 105, 113, 116, 118, 119, 121, 124, 141, 150, 156, 157, 164, 168, 169, 176, 177, 178 (24 calls). Rerun: flint replay 53
  case u.role = staff and o.status != cancelled -> 409
      -- seen in tries 12, 35, 69, 103, 121, 125, 158, 161, 164, 171 (10 calls). Rerun: flint replay 12
  case u.role = staff                           -> 500
      -- seen in tries 71, 162, 163 (3 calls). Rerun: flint replay 71
      -- surprise: crash. Rerun: flint replay 71
  else                                          -> 403
      -- seen in tries 11, 25, 26, 49, 51, 70, 76, 97, 100, 107, 110, 159, 160 (13 calls). Rerun: flint replay 11
```

Read it from the top: staff can refund a paid order, which puts its items back in stock; staff get 409 on any other order, except a cancelled one, where the shop crashes; everyone else gets 403. Ask FlintAM why the crash happens:

```bash
cd docs/examples/shop
uv run flint why 71
```

```
Reproduced: refund(o=1) as user#3 answered 500.
Every one of the 2 calls is needed: cancel(o=1) as user#1, refund(o=1) as user#3
Decided by refund: case u.role = staff -> 500
  with u.role = customer: 403, a different answer
So refund answered 500 because of this case's tests; u.role = customer gives 403.
1 experiment.
```

Cancel an order, then ask staff to refund it, and the shop fails. Now imagine a change before you make it. Say you want customers to be able to cancel orders that have already shipped:

```bash
uv run flint what-if --depth 3 "cancel: case o.status = shipped -> 200, o.status = cancelled, o.product.stock += o.items"
```

```
The change was added as a new first case of cancel; its other cases still apply where it doesn't. To change one of them, give the same tests it has.
With this change, in the model (nothing was sent to the system):
  outcome     cancel on order#3 (status=shipped) as user#1: 409 before, 200 now (after try 1)
                e.g. cancel(o=3) as user#1
  reachable   order.status can now go from shipped to cancelled
                e.g. cancel(o=3) as user#1
```

That ran in FlintAM's learned model, not against the shop. Now give FlintAM a goal there. Say what should be true, and it thinks of a way and does it for real:

```bash
uv run flint goal "order 1: status = refunded"
```

```
Goal: order 1: status = refunded
Recalled 335 calls in 193 tries from memory.
Read the start: 12 records.
It imagined 4,885 calls and found a way:
  1. pay(o=1) as user#1 -> 200: order 1: status unpaid -> paid
  2. refund(o=1) as user#3 -> 200: order 1: status paid -> refunded; product 1: stock 5 -> 6
Guess: pay -> 200. Trying pay on order#1 (status=unpaid) as user#1... 200, as guessed.
Guess: refund -> 200. Trying refund on order#1 (status=paid) as user#3... 200, as guessed.
Done after 1 try. The app itself says so: order 1: status = refunded.
Try 194 is in behaviour.evidence.jsonl now; the rules stay as they were.
```

Nobody told FlintAM that the customer pays and staff refund. It worked that out while learning. (The 335 calls are the ones it made in its 193 tries. The 1,000 of the lesson count the reads as well.) When you're done, stop the shop with Ctrl-C.

## How FlintAM learns a system

A system, to FlintAM, is a world of records. The shop has users, products, coupons and orders, each with a few fields. A call, such as `cancel(order#3) as user#1`, is FlintAM's action, the way a key press is in a game. Every try starts from a reset, so every try starts from the same records.

Before each call FlintAM predicts the answer with the rules it has. When the answer differs, it is surprised, and it proposes rules around what changed: the status code, the fields that moved, the records created. It keeps the set of rules that explains the most of what it has seen, preferring fewer and simpler conditions, and relearns over the whole try at the end of each one. This is the method it uses on games, written for records.

Then it chooses its next experiment on purpose. It aims at calls it hasn't tried, at records that belong together (a credit and an invoice of the same customer), at the edges of its conditions (`qty = p.stock`, then one more), and at states where two equally good sets of rules disagree, and it plans the calls that get there in its own model.

When its rules settle, FlintAM imagines. It rewrites each learned case one change at a time (widen a set, drop a test, move a boundary by one, change the code or an effect), finds a state where the rewrite would answer differently, and makes that call for real. If the system agrees with the learned rule, the sequence is kept as an invented test that pins the rule down. If it agrees with the rewrite, that's a surprise, and FlintAM learns again. With `expect` lines, it also searches its model for calls that would break each one, and runs the shortest it finds.

Everything is seeded and budgeted by calls, so the same seed against the same system gives the same rules file.

## The rules file

`flint learn` writes two files next to `flint.toml`:

- `behaviour.flint`: the rules, for people and agents to read and to keep in the repository. Under every case, a comment says which tries it was seen in, how many calls, and the command that reruns one. If a call also changes or makes records it doesn't name, the comment says which kind, since no rule can say it. Under a call whose rules get some of its tries wrong, a comment names those tries. At the end come the surprises and the number of invented tests.
- `behaviour.evidence.jsonl`: one line per try, invented tests included, with the calls, the answers and the records read back. This is what makes every rule rerunnable.

The rules are written in the records dialect of FlintAM's [rule language](rule-language.md#the-records-dialect), so `what-if`, `goal` and `diff` can read them back, and you can edit a copy by hand. The header names the seed; the date is left out unless you pass `--date`, so a rerun gives the same file byte for byte.

Surprises come in four kinds:

- `crash`: the system answered with a server error (5xx).
- `exception`: a case that breaks the system's own pattern, kept narrow because a handful of calls need it, such as a call that returns 409 for every shipped order except one with a coupon.
- `broken`: a sequence of calls that breaks one of your `expect` lines. That includes lines about records no call names, such as the shelf a shop's stock lies on.
- `order`: two steps that both work but end differently depending on which comes first, such as a document that completes when a person is removed before the last signature, but stays pending when they are removed after it. Also here: a second step that works but gives nothing, such as a payment into a wallet that was closed first. FlintAM sets aside calls for these even when learning is cut short, but a small `--max-calls` may reach only some of them.

An `expect` line can also be listed under `Not checked`: FlintAM read none of its records after a call, so it can't say whether the line holds. It reads up to ten records of a type that nothing links to.

Exceptions are often the most interesting thing in the file, because no error code marks them. Read each one as a question: is this what the system should do?

## The commands

`flint learn <folder>` experiments on the system and writes the rules file and the evidence. The folder holds `flint.toml` (or name the file itself); without one, it is the folder you are in. Options: `--seed`, `--max-calls` (the call budget, reads included, default 1,000), `--date`, and `--allow-host` (see [the sandbox](#the-sandbox)). `--fresh` starts from nothing (below); `--local`, `--private` and `--mind` are in [Memory and the FlintAM mind](hosted-mind.md). A name instead of a folder still means a game: `flint learn balloons` works as before.

FlintAM remembers. The evidence file is its memory of the system: every try, with what it read back after each call. Run `flint learn` again on the same folder and FlintAM recalls what it learned, replays the fewest remembered tries that cover every rule to see whether the system still behaves the same, relearns only the calls that changed, and spends the rest of the budget on what it hasn't found out yet. It prints a `Memory:` line saying how many calls it recalled, what it checked and what changed. Its summary line then counts the tries it remembers, but only the calls it made this time, so a second run can show fewer calls than tries. When it can't read how the system starts, it writes nothing, and its memory stays as it was. `--fresh` starts from nothing. A changed schema (other records, fields or calls) also starts fresh.

`flint replay <try>` resets the system, makes the try's calls again, and shows call by call whether each answer matches:

```
try 71:
  1. cancel(o=1) as user#1 -> 200, as recorded
  2. refund(o=1) as user#3 -> 500, as recorded
the try matches
```

With no try number it reruns every try and every invented test.

`flint why <try>` explains one answer. It reproduces the try from a reset, drops calls while the answer stays the same, names the case in the rules that decided it, and changes the deciding record's fields one at a time, by real calls, to show which test is responsible. When the rules say another answer than the system gave, it tells you that instead. Use `--calls FILE` for calls of your own (JSON: a list of objects with `name`, `args` and `caller`) and `--expect CODE` to say which answer is the failure. Its calls and reads are limited by `--max-calls` (default 1,000).

`flint what-if "<change>"` imagines a change. Give it one case, as in `"cancel: case o.status = shipped -> 200, o.status = cancelled"`, a whole call block, or `--rules FILE` for an edited copy of `behaviour.flint`. It runs the old and the new rules side by side over every recorded try and over every sequence of calls from the start, up to `--depth` calls (4 by default; 3 is much faster; it says so when the search was cut short), and lists what changes: answers that differ, field values that become reachable or unreachable, and `expect` lines that now break or hold, each with the shortest example. It makes no calls to the system.

`flint goal "<what should be true>"` goes after a goal. Write a record with its number, then one or more conditions, as in `"order 1: status = paid and items = 1"`. A field that links to another record takes that record's number, as in `coupon = 1`. Several goals, each in its own quotes, must all be true at once. FlintAM looks up to three calls ahead (`--steps`), as far as 250,000 imagined calls take it (`--thoughts`), prints the shortest way it knows and does it, starting from a reset. When it finds none, it looks again at the calls close to the goal, with the amounts that stand out there. It is done only when the system itself says that the goal is reached, and then it leaves the system that way. A goal it doesn't reach leaves the system as the last try left it. When a call does something else than expected, FlintAM learns from it and thinks again. If the goal is reached all the same, and an earlier call may have caused the difference, FlintAM says that it didn't learn it. When a call does something else than the same call did before, the app itself has changed: FlintAM says so and keeps nothing of that run, and the next `flint learn` looks there first to find out what changed. When a call answers that the app is too busy or can't be reached (429, 502, 503 or 504) and never did so before, FlintAM starts that try over. When it knows no way, it tries calls it has never tried when things looked like that, on the goal's records and those next to them, each from a reset and at most 20 of them (`--experiments`). The words and numbers that the goal names come first. A way that got there is remembered, so asking again takes one try. Its tries join the evidence, and `behaviour.flint` says what they taught it. `--think` only thinks: it says what it would do and sends nothing. `--only "order 5, card 1"` keeps it to those records and the goal's own; it doesn't limit which user makes the calls. `--out FILE` saves everything it imagined and did, as JSON lines. It exits with 0 when the goal is reached, with 1 when it isn't, and with 2 when it can't read the goal.

`flint diff` is for continuous integration. It replays the evidence against the system as it is now, and reads back the same records. Tries from before a change that `flint learn` has taken in since are left out. A try that differs is made once more, slowly, because some systems refuse the same step twice within a second. If every answer and every record matches, the rules stand. Where something differs, it relearns only the calls involved, prints each changed rule, before and after, and each changed record, with the try that shows it, and exits with an error. It sees only what FlintAM read while learning. So it doesn't see a call that starts to change a record it doesn't name, an order made twice, or a refused call that changes something anyway. What is different each time is left out, such as a time, or a status that a background job sets, and the report names it. A field that changes with the day, or that a background job sets much sooner or later than before, can show up as a change: take it out of `schema.flint` and run `flint learn` again. `flint diff --accept` rewrites `behaviour.flint` with the new rules.

To see it, restart the shop with its refund crash fixed. The sample services take `--fix` with the ids of their planted bugs, and `b2` is the refund crash:

```bash
uv run python src/flint/bench/services/shop/app.py --port 8000 --fix b2
```

Then, in `docs/examples/shop`:

```bash
uv run flint diff
```

```
3 of 194 recorded tries no longer match (tries 71, 162, 163).
Changed rules:
  refund
    was  case u.role = staff -> 500
    now  case u.role = staff -> 409
    shown by try 71. Rerun: flint replay 71
Run flint diff --accept to take the new rules.
```

In GitHub Actions, the FlintAM diff action does this on every pull request. It starts your service, waits until it answers, runs `flint diff` and shows each changed rule, before and after, on the job's summary page. Its `result` output is `match`, `changed` or `stopped`. [docs/examples/flint-diff.yml](examples/flint-diff.yml) is a whole workflow:

```yaml
- uses: actions/checkout@v7
- uses: spanflux/flintam@v0.1.14
  with:
    start: python app.py --port 8000
    ready-url: http://127.0.0.1:8000/users
```

Elsewhere, `flint diff --summary FILE` appends the same report as Markdown to a file.

Keep your rules file in the repository? Add the badge:

[![rules learned by FlintAM](https://img.shields.io/badge/rules-learned_by_FlintAM-102d26?labelColor=7cf2a4)](https://github.com/spanflux/flintam)

```markdown
[![rules learned by FlintAM](https://img.shields.io/badge/rules-learned_by_FlintAM-102d26?labelColor=7cf2a4)](https://github.com/spanflux/flintam)
```

All of these look for `flint.toml` in the current folder. To name another, give `flint learn` the folder, and the others `--config`.

## Your own service

To use FlintAM in your own project, install it with pip or as a uv tool:

```bash
pip install flint-am
uv tool install flint-am
```

Either one puts the `flint` command on your path, so the commands below run as `flint ...` from your project's folder.

Start your service on a test machine and give FlintAM its address and a reset:

```bash
flint learn http://localhost:8000 --spec src/flint/bench/services/shop/openapi.json --reset "POST /__reset"
```

```
Found the OpenAPI document at src/flint/bench/services/shop/openapi.json: 15 paths, 8 calls FlintAM can make.
Wrote flint-shop/flint.toml and schema.flint; edit them to change what FlintAM tries. Learning shop now.
...
Learned 24 cases for 8 calls from 1000 calls in 198 tries.
```

Without `--spec`, FlintAM looks for the description at the usual paths (`/openapi.json`, `/swagger.json`, `/v3/api-docs` and others). If your service doesn't serve one, save it as JSON and pass it with `--spec`, as here; YAML works too when PyYAML is installed. The reset is a call, a method and a path (`"POST /__reset"`), or else a command FlintAM runs as written. A service that needs a login takes `--token-env SHOP_TOKEN`, the name of an environment variable holding a token. The next time, `flint learn flint-shop` starts from the files FlintAM wrote.

To draft the files without learning, use `flint init service openapi.json --name shop`.

```bash
flint init service openapi.json --name shop
```

```
Wrote flint.toml and schema.flint for shop.
Next: fill in the reset in flint.toml, check the calls and records, then run flint learn .
```

Both files are a first draft. On the shop's description, the draft matched the hand-written example except for the reset, which only you know. An id in a path after a record's name, as in `/orders/{o}/pay`, becomes that record (`call pay(order o)`), and a field such as `customer_id` becomes a link to another record (`customer -> user`) when the description's response links say which record it reads. Check the calls and records anyway, since other descriptions say less. Then add `expect` lines for what should always hold, such as `expect product.stock >= 0`, start your service, and run:

```bash
flint learn .
```

`flint.toml` says:

- `[service]`: the `name`, the `base` address, the `reset` (a call such as `"POST /__reset"`, or a local command such as `"cmd: docker compose exec api python seed.py"`; it is yours, and FlintAM runs it as written), and `allow`, the calls FlintAM may make, as method and path patterns (`"GET /*"`, `"POST /orders/*/pay"`). A `*` inside a path matches one segment, `**` any number of segments, and a `*` at the end the rest of the path. Every call, read and list in the file must match `allow`, or FlintAM stops before sending anything and names the ones that don't.
- `[identity]`: how a call names its caller. Either a `header` that carries the user's id, or `tokens`, which map a user id to the name of an environment variable holding that user's token, such as `tokens = { 1 = "SHOP_TOKEN_ALICE" }`. FlintAM reads the token from the environment and sends it as a bearer token (`scheme` changes the word), or in the header `token_header` names (`token_header = "X-Redmine-API-Key"`).
- `[records.<type>]`: how to `read` one record and `list` them all, for each record type. The people who make the calls are always the type `user`, whatever your app calls them. FlintAM finds each field in the answer by its name in `schema.flint`, and a link such as `customer -> user` in `customer_id` too. A field that no answer has counts as empty, and FlintAM says which one after it has read the start.
- `[calls.<name>]`: the `request` for each call, the `body` fields and which argument fills each, and `creates` when the call makes a new record.

[docs/examples/shop/flint.toml](examples/shop/flint.toml) is a complete one.

## The sandbox

FlintAM makes real calls, and calls change data. These limits are built into the tool, not left to advice:

- FlintAM only experiments on local or test hosts: `localhost`, `127.0.0.1`, `::1`, names ending in `.localhost` or `.test`, and names with a test label (`staging`, `dev`, `test`, `qa`, `sandbox` or `preview`) before the last two labels, as in `api.staging.example.com`. Only `http` and `https` addresses are used, and redirects are never followed.
- Any other host is refused. To use one anyway, name it on the command line with `--allow-host NAME`; FlintAM prints a warning and waits for you to type `yes`. It can't be set in `flint.toml`, so it never happens by accident in CI.
- FlintAM needs a reset. Without one in `flint.toml`, `learn` refuses to start. The reset is yours: FlintAM runs it as written before every try, so a `cmd:` reset runs that command on your machine.
- Only calls that match `allow` are sent. `DELETE` is never sent unless a pattern names it. Values in a path are percent-encoded, so a value can't add segments, and a path with a `.` or `..` segment is never sent.
- Each run has a call budget, 1,000 calls and reads by default (`--max-calls`). When it runs out, the try is kept as far as it went, the rules file is still written, and FlintAM says the budget ran out. If you stop a run with Ctrl-C, FlintAM keeps what it has learned and writes the files too.
- Tokens come from environment variables and are never written to `behaviour.flint`, the evidence, or the output.

## For coding agents

FlintAM works inside Claude Code and Codex, as a plugin and as an MCP server. Install the `flint` command first (see [your own service](#your-own-service)), then, in Claude Code:

```bash
claude plugin marketplace add spanflux/flintam
claude plugin install flint@flintam
```

In Codex:

```bash
codex plugin marketplace add spanflux/flintam
codex plugin add flint@flintam
```

The plugin starts `flint mcp`, which gives the agent five tools: learn, rules, why, what_if and diff. Goals aren't among them yet; you give those yourself, with `flint goal`. It also adds `/flint:learn`, `/flint:why`, `/flint:what-if` and `/flint:diff` for you to run, and a skill that tells the agent to read `behaviour.flint` before writing code against a service, to run why when a call behaves unexpectedly, and to run what_if before changing a rule. It only tries local and test hosts, is told to use only an address you named, and never passes `--allow-host` itself.

Any other agent that speaks MCP can start the server with `flint mcp`. For a Codex project without the plugin, `flint init codex` writes the guidance into `AGENTS.md` and adds the server to `.codex/config.toml`.

They run FlintAM on your machine, with no key and no cost.

## Limits

- A rule can be wrong until a surprise shows it. FlintAM keeps the rules that best explain the calls it made, and a state it never reached can still behave differently. The tries listed under each case say how much stands behind it.
- FlintAM learns rules of state, not of time. Timeouts, schedules, concurrency and anything that needs a clock are outside it. If your app keeps a time as a number, leave that field out of `schema.flint`: it is another number in every try, and FlintAM would look for a rule behind it.
- When only your test data changes between two lessons, `flint learn` can say that a call has changed though it hasn't, and learn it again from few tries. `flint learn --fresh` starts over.
- The rule language adds and subtracts, and nothing more. FlintAM can learn that a balance moves by the new amount less the old one, but a price times a discount can't be written yet.
- Conditions reach one step through a reference (`o.product.stock`), not further, and rules don't search for a record by value. A service that needs that can link the record with a reference field.
- `flint goal` can only go after records that are there at the start, not after "an order that is shipped". When a call takes an amount, FlintAM doesn't go through all of them. It tries those that stand out, such as the number you ask for, what a record holds now and what is missing between the two, and it looks between an amount that worked and one that was refused. It can still miss an amount that nothing points to. A change in the app that shows only with an amount it never tried looks like something new to it, until the next `flint learn`.
- Reading records back costs calls. Every call is followed by reads of the records it touched, and those count against the budget.
- The sample services are small: 4 record types and 7 or 8 calls each. FlintAM has since run on 14 real apps, and we reported bugs in seven of them. [Apps FlintAM has learned](learned-apps.md) lists what came of each. How completely it learns services that large is still to be measured.

The [software benchmark](results.md#software-benchmark) measures how many calls FlintAM needs to find planted bugs, next to a fuzzer and a coding agent.
