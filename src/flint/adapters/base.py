"""What every adapter offers, and a wrapper that limits the calls it may make."""

from __future__ import annotations

from typing import Protocol

from flint.records.schema import Call, Outcome, Ref, Schema, Value


class BudgetSpent(Exception):
    """The call budget is used up."""


class AdapterError(RuntimeError):
    """The system could not be reached or answered in a way the adapter can't use."""


class NoAnswer(AdapterError):
    """Nothing answered at the system's address."""


class NothingThere(AdapterError):
    """The system answers, and shows none of the records it had at its start."""


class Refused(AdapterError):
    """The system answered, but not as it has to, with this code."""

    only: str | None = None  # the type it refused to list, when it did show records of other types

    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


class Unreadable(Refused):
    """The system refused to show a record, or to list a type, with this code."""


class Overloaded(AdapterError):
    """The system said that it can't answer this call right now."""


class Adapter(Protocol):
    schema: Schema
    calls_made: int  # calls plus reads
    resets: int

    def reset(self) -> None: ...

    def call(self, c: Call) -> Outcome: ...

    def read(self, ref: Ref) -> dict[str, Value] | None: ...

    def list(self, type: str) -> list[int]: ...


class Counted:
    """Wraps an adapter and refuses the call that would pass `max_calls`,
    counted from when the wrapper was made. `calls_made` stays the inner
    adapter's own count."""

    def __init__(self, inner: Adapter, max_calls: int):
        self.inner = inner
        self.max_calls = max_calls
        self._start = inner.calls_made  # the budget counts from here

    @property
    def used(self) -> int:
        """Calls and reads made through this wrapper's budget."""
        return self.inner.calls_made - self._start

    @property
    def schema(self) -> Schema:
        return self.inner.schema

    @property
    def calls_made(self) -> int:
        return self.inner.calls_made

    @property
    def resets(self) -> int:
        return self.inner.resets

    def missing_fields(self) -> list[tuple[str, str]]:
        """What the inner adapter says of fields that no record had, if it can tell."""
        return getattr(self.inner, "missing_fields", list)()

    def _check(self) -> None:
        if self.used + 1 > self.max_calls:
            raise BudgetSpent(f"budget of {self.max_calls} calls spent")

    def reset(self) -> None:
        self.inner.reset()

    def call(self, c: Call) -> Outcome:
        self._check()
        return self.inner.call(c)

    def read(self, ref: Ref) -> dict[str, Value] | None:
        self._check()
        return self.inner.read(ref)

    def list(self, type: str) -> list[int]:
        self._check()
        return self.inner.list(type)
