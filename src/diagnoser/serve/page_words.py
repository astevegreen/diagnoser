"""Messages as the page says them: the button or page to use, where the command line would name a command.

One message often serves both the command line and the page ("run `uv run diagnoser rebuild`"). The text stays as the command
line prints it, and `page_words` turns it into the page's own words where a page shows it: in the `linked` filter, in
`setup_page.redact_message` and in a background task's result. A command with no button of its own becomes "ask the person who
set this up".
"""

from __future__ import annotations

import re

HELPER = "ask the person who set this up"
# What the page offers instead of a command, as an instruction that can stand mid-sentence.
INSTEAD = {
    "rebuild": "press Update database on Setup",
    "import": "press Import inbox & Garmin on Setup",
    "import --refs": "press Look up medication names on Setup",
    "inventory": "press Scan record folders on Setup",
    "set-gemini-key": "put a key in under AI reader key on Setup",
    "backup --new-key": "make the key on Setup under Encrypted backup",
    "backup --new-key --add-key": "use Add another key on Setup under Encrypted backup",
}

_CMD = r"`uv run diagnoser (?P<cmd>[^`]*)`"
_ANY = r"`uv run diagnoser [^`]*`"
_WHERE = r"(?: in (?:a|your own|their own) terminal| there)?"

# Whole phrases first. The rest names the page's way already, with a command beside it, which is dropped.
_PHRASES = [(re.compile(pattern), words) for pattern, words in (
    (rf"on the page \({_ANY}, then Agent data settings\)", "under Agent data settings on the Home page"),
    (r"restore it, then run `uv run diagnoser doctor`", "open the Privacy list section on Setup, or ask the person who set this up to put the file back"),
    (r"run `uv run diagnoser init` with the same data root, then check .*? and run `uv run diagnoser doctor`", f"{HELPER} to finish it"),
    (r"([Cc])heck the paths with `uv run diagnoser doctor`", f"{HELPER} to check the paths"),
    (r"[Uu]pdate (?:this machine|it) \(git pull, uv sync\)", f"{HELPER} to update Diagnoser on this computer"),
    (r"Update Diagnoser on this computer \(`git pull`, then `uv sync`\), start it again", "Ask the person who set this up to update Diagnoser on this computer"),
    (r"cleaned up by init and rebuild", "tidied away by Update database on Setup"),
    (rf"Run {_ANY}{_WHERE}, or make the key", "Make the key"),
    (rf"\s*\((?:or |[Tt]erminal: ?)(?:run )?{_ANY}\)", ""),
    (rf",? or run {_ANY}{_WHERE}", ""),
)]
_RUN = re.compile(rf"(?:the owner (?:runs|stores a new one with)|(?P<run>[Rr])un) {_CMD}{_WHERE}(?P<first> first)?")
_BARE = re.compile(_CMD)


def _instead(cmd: str) -> str:
    return INSTEAD.get(cmd.strip(), HELPER)


def _run(m: re.Match) -> str:
    said = _instead(m["cmd"])
    if m["run"] == "R":
        said = said[:1].upper() + said[1:]
    return said + (" first" if m["first"] and not said.lower().startswith(HELPER) else "")


def page_words(text: str) -> str:
    """`text` with each command replaced by the button, the page or the person to go to. Other text comes back as it was."""
    if "uv run" not in text and "uv sync" not in text and "by init and rebuild" not in text:
        return text
    for pattern, words in _PHRASES:
        text = pattern.sub(words, text)
    return _BARE.sub(lambda m: _instead(m["cmd"]), _RUN.sub(_run, text))
