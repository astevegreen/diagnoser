"""Exit codes, error types, and the redaction applied to anything printed.

Output rule (PLAN §4.5): commands print only profile tokens, doc_ids and
pseudonymized data, never names, identifiers, file names or paths. Errors are
printed redacted; full tracebacks go to `.local/logs/`.
"""

from __future__ import annotations

import itertools
import re
import traceback
from datetime import datetime, timezone
from pathlib import Path

EXIT_OK = 0
EXIT_FAIL = 1  # doctor found a failure, or an internal error
EXIT_USAGE = 2  # bad input, or not available in this milestone
EXIT_REFUSED = 3  # a gate refused


class DiagnoserError(Exception):
    exit_code = EXIT_USAGE


class UserError(DiagnoserError):
    """A problem the owner can fix; the message is safe to print."""


class GateRefused(DiagnoserError):
    """The settings gate or the encryption check refused the command."""

    exit_code = EXIT_REFUSED


# A drive-letter path runs to the end of the line or a quote, because Windows
# folder names often contain spaces ("My Drive").
_WIN_PATH = re.compile(r"(?i)(?<![A-Za-z0-9])[a-z]:[\\/][^'\"<>|\r\n]*")
_UNC_PATH = re.compile(r"\\\\[^'\"<>|\r\n]+")
_POSIX_DRIVE_PATH = re.compile(r"(?i)(?<![\w.])/(?:mnt/)?[a-z]/[^'\"<>|\r\n]*")


def _forms(path: str) -> set[str]:
    forms = {path, path.replace("\\", "/")}
    m = re.match(r"(?i)^([a-z]):[\\/](.*)$", path)
    if m:
        rest = m.group(2).replace("\\", "/")
        forms.add(f"/{m.group(1).lower()}/{rest}")
        forms.add(f"/mnt/{m.group(1).lower()}/{rest}")
    return {f.rstrip("\\/") for f in forms if f.strip("\\/")}


def redact(text: str, labels: dict[str, str] | None = None) -> str:
    """Replace known paths with `<label>` and any other absolute path with `<path>`."""
    out = text
    for path, label in sorted((labels or {}).items(), key=lambda kv: -len(kv[0])):
        for form in sorted(_forms(path), key=len, reverse=True):
            out = re.sub(re.escape(form), f"<{label}>", out, flags=re.IGNORECASE)
    out = _UNC_PATH.sub("<path>", out)
    out = _WIN_PATH.sub("<path>", out)
    out = _POSIX_DRIVE_PATH.sub("<path>", out)
    return out


def log_exception(logs_dir: Path, exc: BaseException) -> str:
    """Write the full traceback to the logs folder; return the log's file name."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    for n in itertools.count():  # Windows' clock can give two errors one stamp
        name = f"error-{stamp}{f'-{n}' if n else ''}.log"
        try:
            with open(logs_dir / name, "x", encoding="utf-8", errors="backslashreplace") as fh:  # a file name can hold a lone surrogate
                fh.write(text)
            break
        except FileExistsError:
            continue
    return name
