"""The error logs in `.local/logs/`."""

from diagnoser import errors


def test_two_errors_in_one_clock_tick_keep_both_logs(tmp_path, monkeypatch):
    class Clock(errors.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 2, tzinfo=tz)

    monkeypatch.setattr(errors, "datetime", Clock)
    names = [errors.log_exception(tmp_path, ValueError(f"synthetic {n}")) for n in range(3)]
    assert len(set(names)) == 3 and all(n.startswith("error-20260102T000000000000Z") and n.endswith(".log") for n in names)
    assert [f"synthetic {n}" in (tmp_path / name).read_text(encoding="utf-8") for n, name in enumerate(names)] == [True] * 3
