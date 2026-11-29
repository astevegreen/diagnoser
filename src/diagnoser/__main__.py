"""`python -m diagnoser`. Under pythonw.exe (the desktop shortcut) there is no
console, so a failure is shown in a message box instead of being lost."""

from __future__ import annotations

import io
import sys


def _run() -> int:
    from diagnoser.cli import main

    if sys.stdout is not None and sys.stderr is not None:
        return main()
    out, err = io.StringIO(), io.StringIO()
    sys.stdout, sys.stderr = out, err
    code = main()
    if code:
        from diagnoser import winsys

        text = (err.getvalue() or out.getvalue() or "Diagnoser stopped with an error.").strip()
        winsys.message_box("Diagnoser", text[:1500])
    return code


if __name__ == "__main__":
    sys.exit(_run())
