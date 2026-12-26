"""A movable date for the practice copy, so one round can cover months.

`install(start)` loads the whole app first, because its data models and libraries need the real `date` class while they
are defined, and then gives every `diagnoser` module a stand-in under the same name. Imports inside functions find the
stand-in in `datetime` itself. The clock then runs on from `start`; given a day without a time, it keeps the real time of
day. Only the practice process ever calls this: it can't be undone.
"""

from __future__ import annotations

import datetime as _dt
import importlib
import pkgutil
import sys

_real_date, _real_datetime = _dt.date, _dt.datetime


def _load_app() -> None:
    import pydantic.v1  # noqa: F401  (its classes can't be built on the stand-ins)

    import diagnoser

    for module in pkgutil.walk_packages(diagnoser.__path__, "diagnoser."):
        if not module.name.endswith("__main__"):
            importlib.import_module(module.name)


def install(start: _real_date) -> None:
    _load_app()
    # Counted in local time, so that the hour stays right across a change to summer time.
    offset = start - _real_datetime.now() if isinstance(start, _real_datetime) else start - _real_datetime.now().date()

    class _AnyDate(type):
        def __instancecheck__(cls, obj):
            return isinstance(obj, _real_date)

    class _AnyDatetime(type):
        def __instancecheck__(cls, obj):
            return isinstance(obj, _real_datetime)

    class date(_real_date, metaclass=_AnyDate):
        @classmethod
        def today(cls):
            d = _real_datetime.now() + offset
            return cls(d.year, d.month, d.day)

    class datetime(_real_datetime, metaclass=_AnyDatetime):
        @classmethod
        def now(cls, tz=None):
            # Moved as local time, then given its zone. Moving a UTC time by whole days is an hour off once summer time
            # starts or ends in between, so a UTC stamp near midnight would be another day than `today`.
            t = _real_datetime.now() + offset
            if tz is not None:
                t = t.astimezone(tz)
            return cls(t.year, t.month, t.day, t.hour, t.minute, t.second, t.microsecond, tzinfo=t.tzinfo, fold=t.fold)

        @classmethod
        def today(cls):
            return cls.now()

        @classmethod
        def utcnow(cls):
            return cls.now(_dt.timezone.utc).replace(tzinfo=None)

    for name, module in list(sys.modules.items()):
        if name == "diagnoser" or name.startswith("diagnoser."):
            for key, value in list(vars(module).items()):
                if value is _real_date:
                    setattr(module, key, date)
                elif value is _real_datetime:
                    setattr(module, key, datetime)
    _dt.date, _dt.datetime = date, datetime
