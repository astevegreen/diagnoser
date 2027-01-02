"""No page tells a person to type a command: a message names the button or the page to use, or the person who set this up
(serve/page_words.py). The command line keeps its commands."""

import ast
import re
from dataclasses import replace
from pathlib import Path

import pytest

import diagnoser
from diagnoser import brief, config, gates, setup_fixes, versioning
from diagnoser.serve import banner_links, tasks
from diagnoser.serve.page_words import HELPER, INSTEAD, page_words, unplaced

SRC = Path(diagnoser.__file__).parent
COMMAND = re.compile(r"uv run|git pull|uv sync|[Tt]erminal")
# Only the command line and its AI tools print these.
CLI_ONLY = {"cli.py", "doctor.py", "query.py", "literature.py", "differential_record.py", "evidence.py", "genome_reports.py", "guard"}


def _texts():
    """Every text in the code that names a command and could reach a page, f-string pieces joined."""
    for path in sorted(SRC.rglob("*.py")):
        if path.relative_to(SRC).parts[0] in CLI_ONLY or path.name == "page_words.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body and isinstance(n.body[0], ast.Expr)}
        parts = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                text = "".join(v.value if isinstance(v, ast.Constant) else "backup --check" if "command" in ast.unparse(v) else "X" for v in node.values)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs | parts:
                text = node.value
            else:
                continue
            if "uv run diagnoser" in text or "uv sync" in text:
                yield path.name, text


# An instruction starts its sentence or its clause, and nothing hangs on its end as on a thing's name.
_PUT_IN = "|".join(re.escape(w) for w in sorted({HELPER, *INSTEAD.values()}, key=len, reverse=True))
_CLAUSE = re.compile(rf"(?:^|[.;:!]\s|,\s|\s\(|\b(?:then|and|or)\s)(?:{_PUT_IN})(?=$|[.,;:)]|\s(?:to|first|if|and|or|then)\b)", re.IGNORECASE)
_SUBJECT = re.compile(rf"\b(?:the|a|this|your)\s\w+\s(?:and|or)\s(?:{_PUT_IN})", re.IGNORECASE)  # "the page and ask ..."


def _broken(said):
    """Whether an instruction put in place of a command stands where a sentence can't take one."""
    return len(re.findall(_PUT_IN, said, re.IGNORECASE)) != len(_CLAUSE.findall(said)) or bool(_SUBJECT.search(said))


def test_every_message_with_a_command_reads_without_one_on_the_page():
    texts = list(_texts())
    assert len(texts) > 30
    for name, text in texts:
        said = page_words(text)
        assert "uv run" not in said and "uv sync" not in said, f"{name}: {said}"
        assert not unplaced(text), f"{name}: {unplaced(text)} isn't something to run there; give the text a phrase of its own in page_words"
        assert not _broken(said), f"{name}: {said}"


def test_the_guard_sees_a_sentence_that_a_substitution_breaks():
    for text in ("The page and `uv run diagnoser rebuild`'s files say where.", "It is in the log of `uv run diagnoser doctor`.", "`uv run diagnoser serve` shows it."):
        assert unplaced(text), text
    for said in (f"The page and {HELPER}'s log say where.", f"It is in the log of {HELPER}.", f"The page and {HELPER}, both say where.",
                 f"Ask {HELPER} shows it."):
        assert _broken(said), said
    assert not _broken(f"There is no key; {HELPER} to check the paths, then press Update database on Setup first.")


@pytest.mark.parametrize("path", sorted((SRC / "serve" / "templates").glob("*.html")), ids=lambda p: p.name)
def test_no_page_shows_a_command(path):
    text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"), flags=re.S)
    assert not COMMAND.search(text), path.name


@pytest.mark.parametrize(("said", "want"), [
    (brief.PAPERS_STALE, "run Update database on Setup and try again. If that update"),
    (versioning.cache_refusal("older"), "Press Update database on Setup, then try again"),
    (versioning.cache_refusal("newer"), "Ask the person who set this up to update Diagnoser on this computer, then try again"),
    ("there is no cache yet; run `uv run diagnoser rebuild` first", "there is no records database yet; press Update database on Setup first"),
    ("this machine has no config yet: run `uv run diagnoser init <data root>` first", "this machine has no config yet: ask the person who set this up"),
    ("the data root fails the check (1 unexpected). Run `uv run diagnoser doctor`.", "the data root fails the check (1 unexpected). Ask the person who set this up."),
    ("Three files were left out. The page and `uv run diagnoser doctor`'s log say where. Mend them.", "Three files were left out. The page says where. Mend them."),
    ("health terms (no cache: run `uv run diagnoser rebuild`)", "health terms (no cache: press Update database on Setup)"),
    ("Gemini refused the API key; the owner stores a new one with `uv run diagnoser set-gemini-key`.", "Gemini refused the API key; put a key in under AI reader key on Setup."),
    ("No backup key yet. Make one on Setup under Encrypted backup, or run `uv run diagnoser backup --new-key` in your own terminal.",
     "No backup key yet. Make one on Setup under Encrypted backup."),
])
def test_a_command_becomes_the_place_to_go(said, want):
    assert want in page_words(said)


def test_a_message_with_no_command_is_left_as_it_is():
    for text in ("", "Saved.", "ran `diagnoser` in the past"):
        assert page_words(text) == text


def test_the_named_buttons_are_links_and_the_filter_and_a_task_use_the_words():
    for words in INSTEAD.values():
        assert banner_links.find(words), words
    html = banner_links.linked("there is no cache yet; run `uv run diagnoser rebuild` first")
    assert html == 'there is no records database yet; press <a href="/setup#update-database">Update database on Setup</a> first'
    task = tasks.TaskState(task_id="t", kind="extract", status="failed", error="run `uv run diagnoser inventory`")
    assert task.to_dict()["error"] == "press Scan record folders on Setup"
    assert [x["href"] for x in task.to_dict()["links"]] == ["/setup#step-inventory"]


def test_a_refused_step_on_setup_names_no_command_and_still_offers_its_fix(fx):
    for text, href in (
        ("no Gemini API key is stored; the owner runs `uv run diagnoser set-gemini-key` in their own terminal", "/setup#gemini-key"),
        ("No backup key yet. Make one on Setup under Encrypted backup, or run `uv run diagnoser backup --new-key` in your own terminal.", "/setup/backup/key"),
        ("no record folders are set up", "/#layout"),
        ("private/identities.json is missing, so nothing can be scrubbed; restore it, then run `uv run diagnoser doctor`", "/setup#identities"),
    ):
        plain, fixes = setup_fixes.explain_error(fx.ctx, fx.cfg, text)
        assert not COMMAND.search(plain) and fixes[0].href == href, plain
    assert "uv run" not in setup_fixes.redact_message(fx.ctx, fx.cfg, "run `uv run diagnoser rebuild`")


def test_the_command_line_keeps_its_commands(fx):
    cfg = replace(fx.cfg, agent_settings=type(fx.cfg.agent_settings)())
    with pytest.raises(gates.GateRefused, match="uv run diagnoser serve") as got:
        gates.require_agent_settings(cfg, what="Read")
    assert "under Agent data settings on the Home page" in page_words(str(got.value))
    fx.ctx.save(replace(fx.cfg, data_root=None))
    with pytest.raises(config.ConfigError, match="uv run diagnoser init"):
        fx.ctx.require()
