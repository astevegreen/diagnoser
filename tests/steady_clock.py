"""A clock that never passes midnight, for tests that compare the app's "today" with their own.

A test that works out a day, in its module or in its first line, and then asks the app, fails when the real day changes in
between. Here the day is the one on which this process started, and the clock runs on from its noon, whatever the real
time is. A test file that needs it takes `date` and `datetime` (or `TODAY`) from here, not from `datetime`, and has

    pytestmark = pytest.mark.usefixtures("steady_day")

which gives the same clock to every `diagnoser` module. What a function of the app imports from `datetime` itself when it
runs still gets the real clock, and so do file times and `time.time()`."""

from __future__ import annotations

import datetime as _dt
import functools
import sys
import time
from types import ModuleType

_real_date, _real_datetime = _dt.date, _dt.datetime
_NOON, _STARTED = _real_datetime.combine(_real_date.today(), _dt.time(12)), time.monotonic()


def _now() -> _real_datetime:
    return _NOON + _dt.timedelta(seconds=time.monotonic() - _STARTED)


class _AnyDate(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _real_date)


class _AnyDatetime(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _real_datetime)


class date(_real_date, metaclass=_AnyDate):
    @classmethod
    def today(cls):
        return cls(_NOON.year, _NOON.month, _NOON.day)


class datetime(_real_datetime, metaclass=_AnyDatetime):
    @classmethod
    def now(cls, tz=None):
        t = _now() if tz is None else _now().astimezone(tz)
        return cls(t.year, t.month, t.day, t.hour, t.minute, t.second, t.microsecond, tzinfo=t.tzinfo, fold=t.fold)


TODAY = date.today().isoformat()


@functools.cache
def places() -> list[tuple[ModuleType, str, type]]:
    """Where the app holds the two classes. All of it is loaded first: a module first loaded during a test would otherwise
    miss the stand-ins."""
    from playtest import clock

    clock._load_app()
    stand_ins = {_real_date: date, _real_datetime: datetime}
    return [(module, name, stand_ins[value]) for key, module in list(sys.modules.items()) if key.partition(".")[0] == "diagnoser"
            for name, value in list(vars(module).items()) if isinstance(value, type) and value in stand_ins]
