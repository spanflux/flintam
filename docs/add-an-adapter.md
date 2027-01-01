# Add an adapter

An adapter is how FlintAM reaches a system it can try. FlintAM learns every world of records through the same small interface: it can reset the system, make a call, read a record back, and list the records of a type. Services and APIs come with the HTTP adapter (see [FlintAM finds out](finds-out.md)). If you have another kind of system FlintAM could try, an adapter is the way in.

## The interface

The interface is in `src/flint/adapters/base.py`:

```python
class Adapter(Protocol):
    schema: Schema
    calls_made: int  # calls plus reads
    resets: int

    def reset(self) -> None: ...

    def call(self, c: Call) -> Outcome: ...

    def read(self, ref: Ref) -> dict[str, Value] | None: ...

    def list(self, type: str) -> list[int]: ...
```

- `schema` is the system's records and calls, written in the [records dialect](rule-language.md#the-records-dialect) with no cases and read with `parse_schema`.
- `reset()` puts the system back to the same starting records, with the same ids and values, every time. FlintAM starts every try with it, so the same seed gives the same rules.
- `call(c)` makes one call. `c.name` is the call, `c.args` the arguments as `(name, value)` pairs (a record argument is its id), and `c.caller` the id of the user making it. It returns an `Outcome`: a result code, the body if there is one, and `created=(type, id)` when the call made a new record. A record that doesn't exist is an answer like any other (404), not an error.
- `read(ref)` returns the fields of one record, `ref` being `(type, id)`, or `None` if it doesn't exist. A reference field holds the id it points to, or `None`.
- `list(type)` returns the ids of every record of a type.
- `calls_made` counts every call, read and list, which is what the call budget counts. `resets` counts resets.

That is all FlintAM knows about a system. It never reads its code.

## The smallest adapter

`MemoryAdapter` in `src/flint/adapters/memory.py` is the smallest one: it runs a world written in the rule language, in memory. The tests use it to give FlintAM a system whose true rules are known.

Here is an adapter written from scratch, for a door that locks, kept in a plain Python object:

```python
from flint.records.lang import format_world, parse_schema
from flint.records.mind import learn
from flint.records.schema import Call, Outcome

SCHEMA = parse_schema("""
world doors
record user
  role {guest, owner}
record door
  state {open, closed, locked}
call close(door d) as user u
call lock(door d) as user u
call unlock(door d) as user u
""")


class DoorAdapter:
    schema = SCHEMA

    def __init__(self):
        self.calls_made = 0
        self.resets = 0
        self.reset()

    def reset(self):
        self.users = {1: "guest", 2: "owner"}
        self.doors = {1: "open", 2: "closed"}
        self.resets += 1

    def call(self, c: Call) -> Outcome:
        self.calls_made += 1
        d = dict(c.args)["d"]
        if d not in self.doors:
            return Outcome(404)
        state = self.doors[d]
        if c.name == "close":
            if state != "open":
                return Outcome(409)
            self.doors[d] = "closed"
        elif c.name == "lock":
            if state != "closed":
                return Outcome(409)
            self.doors[d] = "locked"
        elif c.name == "unlock":
            if self.users.get(c.caller) != "owner":
                return Outcome(403)
            if state != "locked":
                return Outcome(409)
            self.doors[d] = "closed"
        return Outcome(200)

    def read(self, ref):
        self.calls_made += 1
        rtype, rid = ref
        if rtype == "user":
            return {"role": self.users[rid]} if rid in self.users else None
        return {"state": self.doors[rid]} if rid in self.doors else None

    def list(self, rtype):
        self.calls_made += 1
        return sorted(self.users if rtype == "user" else self.doors)


result = learn(DoorAdapter(), SCHEMA, seed=0, max_calls=300)
print(format_world(result.world))
print(f"{result.calls} calls in {len(result.tries)} tries")
```

It prints the rules FlintAM learned, which are the door's real rules:

```
call close(door d) as user u
  case d.state = open -> 200, d.state = closed
  else                -> 409

call lock(door d) as user u
  case d.state = closed -> 200, d.state = locked
  else                  -> 409

call unlock(door d) as user u
  case u.role = owner and d.state != locked -> 409
  case u.role = owner                       -> 200, d.state = closed
  else                                      -> 403

57 calls in 24 tries
```

## Adapters nobody has written yet

Spreadsheets and simulations would fit the same interface. We don't plan them, so take them as examples of how an adapter would look. A spreadsheet adapter would hold a sheet's input cells and output cells as records: a call sets input cells, and the outcome is the output cells read back; reset reloads the file. It needs one new thing in the rule language, arithmetic effects, so that a rule can say a cell is another cell times a rate. The simulation adapter would hold the settings and the measured outputs: a call is "run with these settings". Neither changes the interface above.

The HTTP adapter (`src/flint/adapters/http.py`) shows what a real adapter adds around the interface: the [sandbox](finds-out.md#the-sandbox), so it only acts where it is allowed to, and a configuration file for what the system's own description can't say. An adapter for any system that can change data should keep the same limits: a reset, an allow list, a budget, and no secrets written to files.

If you write an adapter, open an issue or a pull request; [Contributing](../CONTRIBUTING.md) says how.
