# Rule language cheat sheet

This page covers the game rules dialect. For the full explanation, see [The grid world and its rule language](rule-language.md).

## Game file sections

Write these sections in order. `kinds` is optional; `lose` may be omitted.

```text
game Reach
layers background solid
objects
  floor background 0
  goal background 3
  wall solid 5
  player solid 2
legend
  . = floor
  # = floor wall
  P = floor player
  G = goal
rules
  on move >: [ player | no solid ] -> [ | player ]
win
  some player on goal
levels
#####
#P.G#
#####
```

## Rule words

| Word | Meaning | Example |
| --- | --- | --- |
| `on` | Run for a particular action. | `on left left: [ player \| no solid ] -> [ \| player ]` |
| `every` | Run after each action. | `every any: [ crate pad ] -> [ placed pad ]` |
| `repeat` | Repeat a changing rule during the same turn. | `on move > repeat: [ player ice \| no solid ] -> [ ice \| player ]` |
| `also` | Let an `on` rule run alongside the first matching rule. | `on left right also: [ twin \| no solid ] -> [ \| twin ]` |
| `when` | Require a condition before the rule fires. | `on act any: [ player \| switch ] -> [ player \| switch ] when some key` |
| `then` | Add an effect anywhere on the grid. | `on act any: [ player \| switch ] -> [ player \| switch ] then one door ->` |
| `one` | Change the first matching object in reading order. | `then one wall -> floor` |
| `all` | In a condition, require every object to match; in an effect, change every match. | `when all crate on pad then all crate -> placed` |
| `some` | Require at least one matching object. | `when some key` |
| `no` | Require that an object or layer is absent. | `[ player \| no solid ]` |
| `and` | Require multiple conditions together. | `when some key and no door` |

The direction in a rule is `>` (the move direction), one of `up`, `down`, `left`, `right`, or `any`. See [Rules](rule-language.md#rules) for how patterns and effects work.
