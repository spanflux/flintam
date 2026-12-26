# The grid world and its rule language

FlintAM learns in a world of small grid games. Most of the games are written in a short rule language, and that is the same language FlintAM uses to hold what it learns. A rule FlintAM learns and a rule in a game are the same kind of thing. That makes two things possible: we can compare what FlintAM learned with the true rules, and when FlintAM rewrites a rule to invent a new game, the result runs straight away.

This page describes the world, the rule language and the interface an agent plays through.

For a quick reference to the game rules, see the [rule language cheat sheet](rule-cheat-sheet.md).

## The world

A level is a grid, usually between 5×5 and 16×16 cells, at most 64 on a side. Each kind of object belongs to a layer, for example a background layer (floor, targets) and a solid layer (player, walls, crates). A cell holds at most one object per layer, so a crate can stand on a target.

Each kind of object has one of 16 colors. After every action, an agent sees a frame: a grid of color numbers, one per cell, showing the topmost object in each cell. It never sees object names or layers. It has to work them out from colors and from how things change. When a combined state matters, such as a crate standing on a target, the game gives it its own look.

There are five actions: `up`, `down`, `left`, `right` and `act`. Games are deterministic.

## A game file

A game is a plain text file with these sections, in this order:

```
-- lines starting with two dashes are comments
game Push
layers background solid                 -- bottom to top
objects
  floor   background 0                  -- name, layer, color (0-15)
  pad     background 3
  wall    solid 5
  player  solid 2
  crate   solid 9
  placed  solid 4
legend
  . = floor
  # = floor wall
  P = floor player
  C = floor crate
  o = pad
rules
  on move >: [ player | crate | no solid ] -> [ | player | crate ]
  on move >: [ player | placed | no solid ] -> [ | player | crate ]
  on move >: [ player | no solid ] -> [ | player ]
  every any: [ crate pad ] -> [ placed pad ]
win
  no crate
lose
levels
#######
#P....#
#..C..#
#..o..#
#######
```

The `lose` section may be empty or left out. Levels are separated by blank lines, and comments are not allowed inside the `levels` section. The words rules are written with (`no`, `on`, `all`, `some`, `every`, `when`, `then`, `one`, `repeat`, `also`, `and`) can't be used as names of objects or kinds.

## Kinds

An optional `kinds` section, between `objects` and `legend`, gives one name to several objects on the same layer:

```
kinds
  shade = red blue green
```

A kind name can be used in rules, in `when` conditions, as the X of an effect, and in win and lose conditions. It can't be used in the legend, or as the Y an effect turns things into, since those must name one object. On the left side of a rule it matches any of its members. On the right side it stands for the member the left side matched, so `on move >: [ shade | no solid ] -> [ | shade ]` moves a red piece as red and a blue piece as blue. A kind on the right side must appear on the left side. A kind named more than once on the left side matches the same member each time, so `[ shade | shade ]` matches two red pieces or two blue ones, not one of each; to mean any two members, give them two kinds.

## Rules

A rule says: when this pattern of cells appears, it becomes that pattern.

```
on move >: [ player | no solid ] -> [ | player ]
```

- **When it runs.** `on move` runs on any of the four moves. `on up`, `on down`, `on left`, `on right` and `on act` run on that action only. `every` runs on every turn, after the action.
- **Which way the pattern points.** `>` means the direction of the move just made. It works only with move triggers. `up`, `down`, `left` and `right` are fixed directions. `any` tries all four, in that order. Every rule names a direction.
- **The left side** is a line of 1 to 3 cells. Each cell lists conditions: an object name, a layer name meaning "any object on that layer", or `no` before either of them.
- **The right side** has the same number of cells and lists object names only. In each matched cell, objects matched on the left and missing on the right are removed. Objects on the right are placed on their layer, replacing whatever was there. Objects the rule didn't mention stay.

Even the player's movement is a rule. Nothing about the player is built into the engine.

### Marks: repeat and also

A rule can carry marks after its direction:

```
on move > repeat: [ player ice | no solid ] -> [ ice | player ]
on left right also: [ twin | no solid ] -> [ | twin ]
```

- `repeat` makes the rule fire again in the same turn while it still changes the grid, so a player on ice slides until something stops it. It fires at most once per cell of the grid, so a turn always ends.
- `also` is for `on` rules. Such a rule doesn't compete for the action: after the first matching rule fires, every fitting `also` rule fires too, whether or not a first rule matched. One key press can then move several things, such as a twin that mirrors the player.

### Conditions and effects on the whole grid

After its right side, a rule can say when it may fire and what else it changes, anywhere on the grid:

```
on move >: [ player | key ] -> [ | player ] then one wall -> mark
on move >: [ player | door ] -> [ | player ] when some mark then one mark -> wall
on act any: [ player | switch ] -> [ player | switch ] then all door ->
```

- `when` takes one or more win-style conditions joined by `and` (`some X`, `no X`, `some X on Y`, `all X on Y`). The rule matches only while all of them hold.
- `then one X -> Y` changes the first X in reading order (row by row from the top-left) into Y; `then all X -> Y` changes every X. Leave out Y to remove the X. Several effects can follow, each with its own `then`. They run once each time the rule fires, however many places it matched, so a `repeat` rule runs them again on each repeat.

This is how a game shows keys held along its top wall, or opens a door far from its switch.

## A turn

1. **Action phase.** The `on` rules that fit the action are tried in file order. The first one that matches anywhere fires, and the action is used up. A key press never moves the player twice. Then every fitting rule marked `also` fires once, in file order.
2. **Every-turn phase.** Each `every` rule fires once, in file order.

Each rule sees the grid as the rules before it left it. When a rule fires, it applies at every match it finds. The scan starts from the end of the grid that objects are moving toward. For `every down: [ rock | no solid ] -> [ | rock ]` that is the bottom row, so a stack of rocks falls together. A match is skipped if one of its cells already received an object from the same rule this turn, so nothing moves twice. A rule marked `repeat` fires again while it changes the grid, at most once per cell of the grid, so a turn always ends.

## Winning and losing

Win and lose conditions take four forms:

| Condition | True when |
|---|---|
| `all X on Y` | every cell with X also has Y (also true when there is no X) |
| `some X on Y` | at least one cell has both X and Y |
| `no X` | no cell has X |
| `some X` | at least one cell has X |

After each turn the engine checks the lose conditions first (any one loses), then the win conditions (all must hold). Winning a level moves on to the next one.

## Hidden-code games

Some games are written as plain Python instead of in the rule language. Their rules use things the language cannot say, such as a portal that moves the player across the board. They measure how far FlintAM's way of holding rules reaches. Everything that matters in them is still visible on screen. See `src/flint/games/code/`.

## Playing through the interface

The interface follows the shape of ARC-AGI-3:

```python
import flint

env = flint.make("push")
frame = env.reset()                # grid of color numbers
frame, status = env.step("up")     # playing, level_won, game_won, lost, out_of_actions
```

- Besides the five moves there is `reset`, which restarts the current level. Every action counts, `reset` included.
- After a loss, nothing but `reset` changes anything.
- When a level is won, `step` returns the next level's first frame, and the frame that showed the win is kept in `env.won_frame`.
- An optional `max_actions`, either one number or one per level, ends the game when a level runs out of actions.

## The records dialect

The same file format has a second dialect, for worlds made of records instead of grids: services and APIs. It is the language of `behaviour.flint`, the rules file [FlintAM finds out](finds-out.md) writes, and of the `schema.flint` file you give it. FlintAM learns in it, you read it, and `flint what-if` takes changes written in it.

```
-- lines starting with two dashes are comments
world shop

record user
  role    {customer, staff}
record product
  stock   int
  active  bool
record order
  status   {unpaid, paid, shipped, cancelled, refunded}
  items    int
  product  -> product
  customer -> user

call create_order(product p, int qty) as user u
  case qty < 1             -> 400
  case p.active = false    -> 409
  case p.stock >= qty      -> 201, new order(status=unpaid, items=qty, product=p, customer=u), p.stock -= qty
  else                     -> 409

call cancel(order o) as user u
  case o.customer != u     -> 403
  case o.status = unpaid   -> 200, o.status = cancelled, o.product.stock += o.items
  else                     -> 409

expect product.stock >= 0
```

- **Records.** `world NAME`, then one `record TYPE` block per type, each with its fields. A field is one of a set of words (`status {unpaid, paid}`), a whole number (`int`), `bool`, or a reference to another record (`product -> product`), which may be none. There is always a `user` type with a `role` field: every call has a caller.
- **Calls.** `call NAME(ARG, ...) as user u`. An argument is a record of some type that exists now (`order o`), a value (`int qty`, `bool active`), or one of a set of words (`{low, high} level`).
- **Cases.** A call holds `case CONDITION -> OUTCOME` lines and ends with `else -> OUTCOME`. The first case whose condition holds decides. A condition is tests joined by `and`: a path compared with a value, another path or a set (`=`, `!=`, `<`, `<=`, `>`, `>=`, `in {..}`), or `is none` and `is not none`. A path is an argument (`qty`, `u`), a field of one (`o.status`), or one step through a reference (`o.product.stock`), never more.
- **Outcomes.** A status code, then effects separated by commas: `PATH = VALUE` (a value, another path, or `none`), `PATH += VALUE` and `PATH -= VALUE`, `new TYPE(field=VALUE, ...)` (at most one per outcome), and `delete ARG`.
- **An app's own words.** If a field's own words include `none`, `true` or `false`, then `= none` there means that word. `is none` always means empty: in a condition, and also in an outcome of such a field (`o.paid is none` empties it).
- **Expect lines.** `expect TYPE.FIELD OP VALUE`, or several tests over one record type joined by `and`, say what should hold for every record of that type in every state. You write them; FlintAM never learns them, but it looks for calls that break them.

There is no arithmetic beyond `+=` and `-=`, no searching for a record by its values, and no loops. A schema file is the same text with no cases: the records, the `call` lines, and the `expect` lines.

## Adding a game

Write a `.flint` file and put it in `src/flint/games/`, or in any folder listed in the `FLINT_GAMES_PATH` environment variable. Then run:

```
flint check your-game
```

It proves every level can be won and reports the fewest actions each one needs.
