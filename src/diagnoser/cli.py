"""The `diagnoser` command line.

Agents can run any subcommand with any flag, so the CLI holds no owner-only
action (PLAN §4.5): those live on the page or the Form. `ALLOWLIST` is the
complete set of subcommands, and a test checks the parser against it.

Output rule: commands print only counts, labels, profile tokens and doc_ids,
never names, identifiers, file names or paths. Everything printed passes
through `redact()`, errors included; tracebacks go to `.local/logs/`.

Exit codes: 0 ok; 1 a check failed or an internal error; 2 bad input or not
available yet; 3 a gate refused.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from diagnoser import __version__, gates
from diagnoser.config import ConfigError, Context
from diagnoser.errors import EXIT_FAIL, EXIT_OK, EXIT_USAGE, DiagnoserError, UserError, log_exception, redact

# name -> (milestone, one-line help).
ALLOWLIST: dict[str, tuple[str, str]] = {
    "init": ("M0", "create the data-root layout and this machine's config"),
    "guard": ("M0", "generate the agents' deny rules and hooks (previews unless --apply)"),
    "doctor": ("M0", "check this machine's setup"),
    "rebuild": ("M0", "recreate the cache from the files"),
    "backup": ("M0", "write an age-encrypted backup to an external disk (--check: open one and check it, writing nothing)"),
    "restore": ("M0", "write a backup's files into a new, empty data root, and its raw files into a folder you name; "
                      "then lay out the data root as init does, and write machine.toml if absent (your own terminal only)"),
    "serve": ("M0", "open the local page in Edge"),
    "shortcut": ("M0", "create the desktop shortcut that opens the page"),
    "set-gemini-key": ("M0", "store the Gemini API key in the system keyring (your own terminal only)"),
    "inventory": ("M1", "hash, count and classify the raw roots' files into private/inventory.json"),
    "extract": ("M1", "extract inventoried documents into staging/ for review on the page"),
    "import": ("M1", "import FHIR bundles dropped in inbox/ into verified/, Garmin exports, wearable CSVs that match a saved source mapping, each profile's Genome medication card, and the phone Form's responses as events"),
    "query": ("M1", "run one read-only SELECT on the cache; prints scrubbed rows"),
    "doc": ("M1", "one document from the cache as JSON, scrubbed"),
    "label": ("M2", "the drug label excerpt for one medication-log item, from the openFDA cache (--full for all of it), and NIH's supplement entry"),
    "context": ("M3", "the evidence for one issue, pseudonymized, as JSON, for a differential"),
    "literature": ("M3", "search PubMed for a differential, with a query built only from the context's names, and record what was sent"),
    "record-differential": ("M3", "check a differential's output against the evidence, and write it as a run"),
    "clarify": ("M3", "ask the owner clarifying questions about one issue, for a differential; the owner answers them on the page"),
    "map": ("M1", "propose a LOINC code for a test name; the owner confirms it on the page"),
    "source": ("M1", "inspect unmatched table headers or propose a source mapping; the owner confirms it on the page"),
    "regimen": ("M2", "propose a medication-log entry for a profile; the owner confirms it on the page"),
    "brief": ("M4", "the one-page brief: render it for a profile into exports/, show it pseudonymized, or draft its questions"),
    "share-check": ("M6", "check the copy you would share for personal strings (your own terminal only); details are on the page"),
}

# The commands behind the encryption check, and the ones the agent-settings gate covers too (PLAN §4.5).
READ_COMMANDS = ("query", "doc", "context", "label", "brief", "map", "source", "regimen", "literature", "record-differential", "clarify")
REAL_DATA_COMMANDS = ("extract", "import", *READ_COMMANDS)


class _Out:
    def __init__(self, labels: dict[str, str]):
        self.labels = labels

    def __call__(self, text: str = "", err: bool = False) -> None:
        print(redact(text, self.labels), file=sys.stderr if err else sys.stdout)


def _write_log(ctx: Context, prefix: str, text: str) -> str:
    ctx.logs_dir.mkdir(parents=True, exist_ok=True)
    name = f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.txt"
    (ctx.logs_dir / name).write_text(text + "\n", encoding="utf-8")
    return name


# ---- commands --------------------------------------------------------------------


def cmd_init(ctx: Context, args, out: _Out) -> int:
    from diagnoser.datainit import init_root

    records = Path(args.records) if args.records else None
    rep, notes = init_root(ctx, Path(args.root), machine_id=args.machine_id, records=records)
    for note in notes:
        out(note)
    log = _write_log(ctx, "layout", rep.details())
    out(f"Data root ready: {rep.summary()}. Details: .local/logs/{log}")
    return EXIT_OK if rep.ok else EXIT_FAIL


def cmd_guard(ctx: Context, args, out: _Out) -> int:
    from diagnoser.guard import rules

    try:
        cfg = ctx.load()
    except ConfigError as exc:
        raise UserError(str(exc)) from None
    gen = rules.generate(ctx, cfg)
    names = rules.write_previews(ctx, gen)
    out(
        f"Generated {len(gen.claude_rules)} Claude Code deny rules with a Bash|PowerShell hook, and "
        f'{len(gen.agy_rules)} Antigravity deny rules with a PreToolUse hook (matcher "") '
        f"for {len(gen.denied)} denied folder(s)."
    )
    out(f"Previews in .local/guard/: {', '.join(names)}.")
    for note in gen.notes:
        out(f"Note: {note}")
    if not (args.apply or args.apply_global):
        out("Nothing else was changed. After reviewing them, run `uv run diagnoser guard --apply` (this repo) "
            "and `uv run diagnoser guard --apply-global` (your Claude Code and Antigravity user config, for every folder).")
        return EXIT_OK
    if args.apply:
        for line in rules.apply_project(ctx, gen):
            out(f"Applied: {line}")
    if args.apply_global:
        for line in rules.apply_global(ctx, gen):
            out(f"Applied: {line}")
    out("Originals were backed up to .local/guard/backup/. Paste .local/guard/antigravity-app-rules.txt into the Antigravity App by hand.")
    return EXIT_OK


def cmd_doctor(ctx: Context, args, out: _Out) -> int:
    from diagnoser.doctor import format_report, run_doctor

    checks, log = run_doctor(ctx)
    text, code = format_report(checks, log)
    out(text)
    return code


def _real_data_gate(ctx: Context, what: str, out: _Out):
    cfg = ctx.require()
    warning = gates.check_encryption(ctx, cfg, what=what)
    if warning:
        out(warning, err=True)
    return cfg


def cmd_rebuild(ctx: Context, args, out: _Out) -> int:
    from diagnoser import differentials, followups, issues, normalize, regimen, regimen_propose, set_ranges, skipped
    from diagnoser.rebuild import run_rebuild

    cfg = _real_data_gate(ctx, "rebuild", out)
    counts, removed = run_rebuild(ctx, cfg)
    extra = f" Removed {removed} interrupted write(s)." if removed else ""
    records = sum(n for k, n in counts.items() if k not in ("profiles", "documents", "events", *skipped.COUNTS, "phone_answers_twice", "decisions_untraced", *normalize.COUNTS, *followups.COUNTS, *regimen.COUNTS, *regimen_propose.COUNTS, *issues.COUNTS, *differentials.COUNTS,
                                                            *set_ranges.COUNTS))
    out(
        f"Rebuilt the cache: {counts['profiles']} profile(s), {counts['documents']} document(s), "
        f"{counts['events']} event(s), {records} record(s).{extra}"
    )
    for notice in skipped.notices(ctx.cache_db):
        out(f"  {notice.line()}")
    if counts.get("phone_answers_twice"):
        out(f"  Counted {counts['phone_answers_twice']} phone answer(s) once that both machines had imported.")
    out(f"  {normalize.summary(counts)}")
    skipped = f", {counts['regimen_events_skipped']} log event(s) skipped" if counts.get("regimen_events_skipped") else ""
    if counts.get("regimen_proposals"):
        skipped += f", {counts['regimen_proposals']} agent proposal(s) waiting on the page"
    if counts.get("regimen_proposals_skipped"):
        skipped += f", {counts['regimen_proposals_skipped']} proposal(s) skipped"
    out(f"  Medications: {counts.get('regimen_items', 0)} item(s), {counts.get('regimen_periods', 0)} period(s){skipped}.")
    tail = "".join(
        f", {counts[k]} {label}" for k, label in (
            ("issue_checkins_unmatched", "check-in(s) naming no issue"), ("issue_events_skipped", "issue event(s) skipped"),
            ("red_flag_hits", "red-flag hit(s)"),
        ) if counts.get(k)
    )
    out(f"  Issues: {counts.get('issues', 0)} issue(s), {counts.get('issue_checkins', 0)} check-in(s){tail}.")
    skipped = f", {counts['differential_events_skipped']} event(s) skipped" if counts.get("differential_events_skipped") else ""
    out(f"  Differentials: {counts.get('differential_runs', 0)} run(s), {counts.get('exclusions', 0)} exclusion(s){skipped}.")
    if counts.get("set_ranges") or counts.get("set_range_events_skipped"):
        skipped = f", {counts['set_range_events_skipped']} event(s) skipped" if counts.get("set_range_events_skipped") else ""
        out(f"  Set ranges: {counts.get('set_ranges', 0)} range(s) accepted{skipped}.")
    if counts.get("decisions_untraced"):
        out(f"  {counts['decisions_untraced']} decision(s) on a row that can't be found: a correction isn't synced yet, or an older version made it. "
            "They apply to nothing, so a dropped row may be back. Sync the other machine and rebuild; if it stays, check those rows and decide again on the page. "
            "The count can stay after that, if the correction changed the row itself.")
    return EXIT_OK


def cmd_inventory(ctx: Context, args, out: _Out) -> int:
    from diagnoser import formats, inventory
    from diagnoser.guard.rules import generate, rule_file_status

    cfg = _real_data_gate(ctx, "inventory", out)
    if not cfg.raw_roots:
        raise UserError(
            "machine.toml has no [raw_roots] yet. Add them (r1 = \"<folder>\"), run `uv run diagnoser guard --apply` "
            "so agents' file tools are denied them too, then run the inventory again."
        )
    rules_ok = all(s == "ok" for s, title, _ in rule_file_status(ctx, generate(ctx, cfg)) if title == "Claude Code rules")
    if not rules_ok:
        out("warning: the Claude Code deny rules don't cover every folder in machine.toml; run `uv run diagnoser guard --apply`.", err=True)

    rep = inventory.scan(cfg)
    inventory.write(cfg, rep.inventory)
    for line in inventory.summary_lines(rep):
        out(line)

    text = inventory.details(rep)
    listings = [x for x in [formats.describe_genome(cfg.genome_reports, cfg.exclude, cfg.exclude_patterns), *formats.describe_inbox(cfg.data_root)] if x]
    for listing in listings:
        text += f"\n{listing.title}:\n" + "\n".join(listing.lines) + "\n"
    genome = next((x for x in listings if x.title == "Genome reports"), None)
    if genome:
        out(f"  Genome reports: {genome.files} file(s), {genome.headers} header(s) or key structure(s) recorded.")
    exports = [x for x in listings if x is not genome]
    if exports:
        files = sum(x.files for x in exports)
        out(f"  inbox/: {len(exports)} export(s) listed, {files} file(s) inside, {sum(x.headers for x in exports)} header(s) recorded.")
    log = _write_log(ctx, "inventory", text)
    out(f"Wrote private/inventory.json ({len(rep.inventory.entries)} entries). Names and details: .local/logs/{log}, and the page.")
    return EXIT_OK


def make_transcriber():
    """The Gemini transcriber; tests replace this with a fake."""
    from diagnoser.transcribe import GeminiTranscriber

    return GeminiTranscriber()


def make_second_transcriber(cfg):
    """The transcriber of the owner's second reading model, or None while there is none; tests replace this with a fake."""
    from diagnoser import transcribe

    model = transcribe.second_model(cfg)
    return transcribe.GeminiTranscriber(model) if model else None


def cmd_extract(ctx: Context, args, out: _Out) -> int:
    from diagnoser import extract, review, setup_page

    if args.probe:  # one synthetic page: no data root, no documents
        if args.dry_run or args.all or args.doc_ids or args.text_as_note or args.yes:
            raise UserError("--probe stands alone: it sends one synthetic page, so it can't go with --dry-run, --all, --yes, --text-as-note or doc_ids")
        lines = extract.probe(make_transcriber())
        for line in lines:
            out(line)
        return EXIT_FAIL if lines[0].startswith("rejected") else EXIT_OK
    cfg = _real_data_gate(ctx, "extract", out)
    if not args.doc_ids and not args.all:
        raise UserError("name the documents (`extract <doc_id> ...`) or extract every pending one (`extract --all`)")
    named, as_note = args.doc_ids or None, bool(args.text_as_note)
    if args.dry_run:  # counts what a run would send, under the model a run uses, without a key
        from diagnoser.transcribe import DEFAULT_MODEL

        plan = extract.dry_run(cfg, DEFAULT_MODEL, named, text_as_note=as_note)
        for line in extract.dry_run_lines(plan) + extract.doubted_lines(setup_page.doubted_ids(cfg, plan.send_ids)):
            out(line)
        return EXIT_OK
    transcriber = make_transcriber()
    plan = extract.dry_run(cfg, getattr(transcriber, "model", None), named, text_as_note=as_note)
    whose = setup_page.doubted_ids(cfg, plan.send_ids)
    if plan.over and not args.yes:
        for line in extract.dry_run_lines(plan) + extract.doubted_lines(whose):
            out(line)
        raise UserError(f"this run would send {plan.pages} pages, over this machine's ceiling of {plan.ceiling}; "
                        "check the estimate above, then run it again with --yes, or name fewer documents")
    if plan.pages:
        out(f"Sending {plan.pages} page(s) to Gemini: {extract.estimate(plan.pages)} (an estimate).")
        for line in extract.second_line(plan):
            out(line)
    for line in extract.doubted_lines(whose, dry=False) + extract.new_copy_lines(plan, dry=False):
        out(line)
    doubted = review.dates_in_doubt(cfg.data_root) if cfg.auto_read_digital_labs else {}
    rep = extract.run_extract(
        cfg, transcriber, named, on_error=lambda exc: log_exception(ctx.logs_dir, exc), text_as_note=as_note,
        second_transcriber=make_second_transcriber(cfg) if plan.second_pages else None,
    )
    for line in extract.summary(rep):
        out(line)
    if cfg.auto_read_digital_labs and (note := review.doubts_note(doubted, review.dates_in_doubt(cfg.data_root))):
        out(f"{note}. Trends still counts them: run `uv run diagnoser rebuild` now to leave them out until then.")
    if rep.problems or rep.usage:
        log = _write_log(ctx, "extract", "\n".join(rep.problems + rep.usage))
        what = "Skipped documents and Gemini tokens, per document" if rep.problems else "Gemini tokens per document"
        out(f"{what}: .local/logs/{log}.")
    return EXIT_OK


def rxnav_client():
    """The RxNorm client `import --refs` uses; tests replace it with one replaying recordings."""
    from diagnoser.rxnorm import RxNavClient

    return RxNavClient()


def label_client():
    """The openFDA client `import --refs` uses; tests replace it with one replaying recordings."""
    from diagnoser.labels import OpenFDAClient

    return OpenFDAClient()


def dsld_client():
    """The NIH supplement client `import --refs` uses; tests replace it with one replaying responses."""
    from diagnoser.dsld import DSLDClient

    return DSLDClient()


def _fetch_refs(root: Path, out: _Out) -> int:
    """Look up what the three reference caches lack; returns how many lookups got no answer."""
    from diagnoser import dsld, labels, rxnorm

    failed = 0
    for module, client_of in ((rxnorm, rxnav_client), (labels, label_client), (dsld, dsld_client)):
        client = client_of()
        try:
            counts = module.refresh(root, client, module.pending_names(root))
        finally:
            getattr(client, "close", lambda: None)()
        out(module.summary(counts))
        failed += counts["failed"]
    return failed


@dataclass(frozen=True)
class Importer:
    """One importer that `import`, `backup` and the page's Import step all run."""

    key: str
    label: str  # how the page names its count
    run: Callable[[Any], Any]  # cfg -> that importer's report
    summary: Callable[[Any], str]


def _run_phone(cfg, cache_db: Path | None = None) -> Any:
    from diagnoser import phone

    rep = phone.run_import(cfg.data_root, cfg.machine_id, cache_db)
    rep.choices_kept = phone.write_choices(cfg.data_root) is None
    return rep


def importers(cache_db: Path | None = None) -> tuple[Importer, ...]:
    """The one list, in run order (Garmin zips and wearable CSVs first, so FHIR doesn't count them as files left over).
    `cache_db` is the records database, which the phone's importer asks before it takes a list with nothing on it."""
    from diagnoser import fhir, garmin, genome, phone, wearables

    return (
        Importer("garmin", "Garmin export(s)", lambda c: garmin.run_import(c.data_root), garmin.summary),
        Importer("wearables", "wearable file(s)", lambda c: wearables.run_import(c.data_root), wearables.summary),
        Importer(
            "fhir", "FHIR bundle(s)",
            lambda c: fhir.run_import(c.data_root, c.machine_id, zones={p: c.zone(p) for p in c.time_zones}),
            fhir.summary,
        ),
        Importer("genome", "Genome card(s)", lambda c: genome.run_import(c.data_root, c.genome_reports), genome.summary),
        Importer("phone", "phone check-in(s)", lambda c: _run_phone(c, cache_db), phone.summary),
    )


IMPORT_OUTPUT_ORDER = ("fhir", "genome", "garmin", "wearables", "phone")  # how `import` has always printed them


@dataclass
class ImportRun:
    reports: dict[str, Any] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)  # key -> the exception class only: never a file name
    refused: UserError | None = None  # the first importer to refuse with the project's own message (unusable list, key)

    def problems(self) -> list[str]:
        out: list[str] = []
        for key in IMPORT_OUTPUT_ORDER:
            rep = self.reports.get(key)
            out += getattr(rep, "problems", [])
            out += [f"import folder skipped: {s}" for s in getattr(rep, "skipped_folders", [])]
            out += [f"second copy of a phone response, with different contents: {s}" for s in getattr(rep, "copies_differ", [])]
        return out

    def failure_notes(self) -> list[str]:
        labels = {s.key: s.label for s in importers()}
        return [f"{labels[k]}: the importer stopped ({why}); the others still ran" for k, why in self.failed.items()]


def run_all_imports(cfg, on_step=None, check_cancel=None, cache_db: Path | None = None) -> ImportRun:
    """Run every importer, each in its own try: one that fails is recorded and the rest still run.

    `on_step(done, total)` follows progress; `check_cancel(done)` may raise to stop between importers (the page's).
    """
    steps = importers(cache_db)
    run = ImportRun()
    if on_step is not None:
        on_step(0, len(steps))
    for i, step in enumerate(steps):
        if check_cancel is not None:
            check_cancel(i)
        try:
            run.reports[step.key] = step.run(cfg)
        except Exception as exc:  # noqa: BLE001 - isolation is the point; only the class name is reported
            run.failed[step.key] = type(exc).__name__
            if isinstance(exc, UserError) and run.refused is None:
                run.refused = exc
        if on_step is not None:
            on_step(i + 1, len(steps))
    return run


def run_imports(ctx: Context, cfg, out) -> str | None:
    """Every importer `import` runs, for `import` and `backup` alike (PLAN §4.4); returns the log's name, if any."""
    return run_imports_checked(ctx, cfg, out)[0]


def run_imports_checked(ctx: Context, cfg, out, left: list[str] | None = None) -> tuple[str | None, list[str]]:
    """Prints counts only; the problems go to an import log, whose name is returned (None when there were none).

    One importer stopping does not stop the rest: it is printed and logged, and the second value lists the
    exception classes that stopped (empty when none did). `left` gets the problems themselves, for the page: they
    can name files, so they are never printed.
    """
    run = run_all_imports(cfg, cache_db=ctx.cache_db)
    if run.refused is not None:
        # A deliberate refusal still refuses the command (and the backup) once the rest has run, but what the
        # others found (quarantined phone responses, files left behind) is logged first. No counts are printed.
        if run.problems() or run.failed:
            _write_log(ctx, "import", "\n".join(run.problems() + run.failure_notes()))
        raise run.refused
    by_key = {s.key: s for s in importers()}
    for key in IMPORT_OUTPUT_ORDER:
        if key in run.reports:
            out(by_key[key].summary(run.reports[key]))
    notes = run.failure_notes()
    for note in notes:
        out(note, err=True)
    if left is not None:
        left += run.problems()
    problems = run.problems() + notes
    if problems:
        log = _write_log(ctx, "import", "\n".join(problems))
        out(f"Files left in inbox/, and why (and import folders skipped, phone responses quarantined or queued): .local/logs/{log}. "
            "Queued responses are also on the Phone queue page; quarantined ones are only in imports/phone/quarantine/.")
        return log, sorted(set(run.failed.values()))
    return None, []


def cmd_import(ctx: Context, args, out: _Out) -> int:
    cfg = _real_data_gate(ctx, "import", out)
    _log, failed = run_imports_checked(ctx, cfg, out)
    if args.refs:
        _fetch_refs(cfg.data_root, out)
    return EXIT_FAIL if failed else EXIT_OK  # an importer that stopped is not a clean run, though the rest ran


def cmd_backup(ctx: Context, args, out: _Out) -> int:
    from diagnoser import backup

    if args.add_key and not args.new_key:
        raise UserError("--add-key goes with --new-key: `uv run diagnoser backup --new-key --add-key`")
    if args.check:
        if args.new_key or args.dest:
            raise UserError("--check takes only the archive: `uv run diagnoser backup --check <file.tar.age>`")
        _restore_gate(ctx, "backup --check", out)
        identity = backup.read_secret("backup --check")
        out(backup.check_archive(Path(args.check), identity))
        return EXIT_OK
    if args.new_key:
        out(backup.new_key(ctx, say=out, add=args.add_key))
        return EXIT_OK
    if not args.dest:
        raise UserError("give the destination folder, on an external disk: `uv run diagnoser backup <folder>`")
    cfg = _real_data_gate(ctx, "backup", out)
    out(backup.run_backup(ctx, cfg, Path(args.dest), say=out))
    return EXIT_OK


def _restore_gate(ctx: Context, what: str, out: _Out, root: Path | None = None, raw_to: Path | None = None) -> None:
    """The encryption check for `restore` and `backup --check`, which may run before this machine has a machine.toml."""
    import dataclasses

    from diagnoser import winsys
    from diagnoser.config import MachineConfig

    try:
        cfg = ctx.load()
    except ConfigError as exc:
        raise UserError(str(exc)) from None
    if cfg is None:  # a new machine: judged as `init` would mark it
        cfg = MachineConfig(machine_id="desktop", portable=winsys.has_battery())
    cfg = dataclasses.replace(
        cfg,
        data_root=root or cfg.data_root,
        raw_roots={**cfg.raw_roots, **({"restore": raw_to} if raw_to else {})},
    )
    warning = gates.check_encryption(ctx, cfg, what=what)
    if warning:
        out(warning, err=True)


def cmd_restore(ctx: Context, args, out: _Out) -> int:
    from diagnoser import backup

    root = Path(args.root)
    raw_to = Path(args.originals_to) if args.originals_to else None
    _restore_gate(ctx, "restore", out, root, raw_to)
    backup.restore_targets(ctx, root, raw_to)  # refuse a bad target before asking for the key
    identity = backup.read_secret("restore")
    msg, ok = backup.run_restore(
        ctx, Path(args.archive), root, identity, raw_to=raw_to, skip_raw=args.skip_originals, into_existing=args.into_existing
    )
    out(msg)
    return EXIT_OK if ok else EXIT_FAIL


def cmd_serve(ctx: Context, args, out: _Out) -> int:
    from diagnoser.serve.launcher import serve

    if args.tour and not args.fixtures:
        raise UserError("the tour runs on the demo data: `uv run diagnoser serve --fixtures --tour`")
    return serve(ctx, fixtures=args.fixtures, say=out, tour=args.tour)


def cmd_shortcut(ctx: Context, args, out: _Out) -> int:
    from diagnoser.shortcut import create_shortcut

    out(create_shortcut(ctx, Path(args.dest) if args.dest else None))
    return EXIT_OK


def cmd_set_gemini_key(ctx: Context, args, out: _Out) -> int:
    from diagnoser import keystore

    out(keystore.set_gemini_key())
    return EXIT_OK


def _read_gate(ctx: Context, what: str, out: _Out):
    cfg = _real_data_gate(ctx, what, out)
    gates.require_agent_settings(cfg, what=what)
    return cfg


BEHIND = {
    "behind": "Note: the database is behind the files. Something was added, changed or removed since it was last updated, so this "
              "answer can be out of date or incomplete. The owner updates it with Update database on Setup.",
    "unchecked": "Note: nothing could tell whether the database is behind the files, so this answer can be out of date or incomplete.",
    "older": "Note: the database was made by an older version of Diagnoser, so this answer can be incomplete. The owner updates it with "
             "Update database on Setup.",
    "newer": "Note: the database was made by a newer version of Diagnoser than the one on this computer, so this answer can be wrong or "
             "incomplete. The owner updates Diagnoser on this computer.",
}


def _say_if_behind(ctx: Context, root: Path, out: _Out) -> None:
    """What an agent's command says beside its answer when the database is behind the files (ARCHITECTURE 4.4). Called before
    the database is read: "no document" for a paper checked since is the answer that needs it most."""
    from diagnoser import brief, versioning
    from diagnoser.rebuild import SCHEMA_VERSION

    if not ctx.cache_db.exists():
        return  # the command itself says that there is none
    state = versioning.cache_skew(ctx.cache_db, SCHEMA_VERSION) or brief.cache_state(root, ctx.cache_db, for_agents=True)
    if note := BEHIND.get(state):
        out(note, err=True)


def cmd_query(ctx: Context, args, out: _Out) -> int:
    from diagnoser import query
    from diagnoser.agent_scrub import for_agents

    cfg = _read_gate(ctx, "query", out)
    if not args.sql:
        raise UserError('give one SELECT, quoted: `uv run diagnoser query "SELECT ..."`')
    scrub = for_agents(cfg.data_root)
    _say_if_behind(ctx, cfg.data_root, out)
    names, rows, more = query.run_query(ctx.cache_db, args.sql, scrub, args.limit)
    out("	".join(names))
    for r in rows:
        out("	".join(r))
    out(f"({len(rows)} row(s){', more not shown; add LIMIT or --limit' if more else ''})", err=True)
    return EXIT_OK


def cmd_doc(ctx: Context, args, out: _Out) -> int:
    from diagnoser import query
    from diagnoser.agent_scrub import for_agents

    cfg = _read_gate(ctx, "doc", out)
    if not args.doc_id:
        raise UserError("give a doc_id: `uv run diagnoser doc <doc_id>`")
    scrub = for_agents(cfg.data_root)
    _say_if_behind(ctx, cfg.data_root, out)
    out(query.dump_document(query.document(ctx.cache_db, args.doc_id, scrub)))
    return EXIT_OK


def cmd_map(ctx: Context, args, out: _Out) -> int:
    from diagnoser import mappings, trends

    cfg = _read_gate(ctx, "map propose", out)
    _say_if_behind(ctx, cfg.data_root, out)
    conn = trends.open_cache(ctx.cache_db)
    if conn is None:
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    conn.row_factory = None
    try:
        made = mappings.propose(cfg.data_root, conn, args.name, args.loinc, args.unit, cfg.machine_id, specimen=args.specimen,
                                 no_specimen=args.no_specimen)
    finally:
        conn.close()
    out(f"Proposed a LOINC code for one test name{'' if args.specimen is None else ' and specimen'}, under profile {made.profile}: "
        f"{made.rows} result(s), {made.unrecorded} of them with no specimen recorded. "
        "It changes nothing until the owner confirms it on the page (Mappings).")
    if made.specimens > 1:
        out(f"Those results carry {made.specimens} different specimens, and this one code would cover them all. "
            "Propose a code for each with `--specimen`.")
    return EXIT_OK


def cmd_source(ctx: Context, args, out: _Out) -> int:
    from diagnoser import sources

    if args.source_action == "headers":
        cfg = _read_gate(ctx, "source headers", out)
        res = sources.unmatched_headers(cfg)
        if not res["inbox"] and not res["tabular"]:
            out("No unmatched CSV or TSV files in inbox/ or raw roots.")
            return EXIT_OK
        for item in res["inbox"]:
            if item["headers"] is None:
                out(f"{item['label']}: no header found")
            else:
                cols = ", ".join(f"{i}: {c}" for i, c in enumerate(item["headers"], 1))
                out(f"{item['label']}: {cols}")
        for item in res["tabular"]:
            if item["headers"] is None:
                out(f"{item['doc_id']} ({item['profile']}): no header found")
            else:
                cols = ", ".join(f"{i}: {c}" for i, c in enumerate(item["headers"], 1))
                out(f"{item['doc_id']} ({item['profile']}): {cols}")
        return EXIT_OK

    cfg = _read_gate(ctx, "source propose", out)
    if not args.profile or not args.name or not args.spec:
        raise UserError("give `uv run diagnoser source propose <profile> <source> --spec <json>`")
    raw = sys.stdin.read() if args.spec == "-" else args.spec
    try:
        spec = json.loads(raw)
    except json.JSONDecodeError:
        raise UserError("the mapping spec isn't valid JSON") from None
    sources.propose(cfg.data_root, args.profile, args.name, spec, cfg.machine_id)
    out(f"Proposed source mapping {args.name} for profile {args.profile}. It changes nothing until the owner confirms it on the page (Sources).")
    return EXIT_OK


def cmd_regimen(ctx: Context, args, out: _Out) -> int:
    from diagnoser import regimen_propose, trends

    cfg = _read_gate(ctx, "regimen propose", out)
    _say_if_behind(ctx, cfg.data_root, out)
    start, stop = args.start, args.stop
    entry = {
        "name": args.name, "item_kind": args.kind, "ingredients": args.ingredient or [],
        "dose_amount": args.dose, "dose_unit": args.unit,
        "start": {"date": start, "precision": regimen_propose.precision_of(start)},
        "stop": {"date": stop, "precision": regimen_propose.precision_of(stop)} if stop else None,
        "doc_id": args.doc,
    }
    conn = trends.open_cache(ctx.cache_db)
    if conn is None:
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    conn.row_factory = None
    try:
        regimen_propose.propose(cfg.data_root, conn, args.profile, entry, cfg.machine_id)
    finally:
        conn.close()
    out(f"Proposed one medication-log entry under profile {args.profile}. It changes nothing until the owner confirms it on the page "
        "(Medications); run `uv run diagnoser rebuild` to list it there.")
    return EXIT_OK


def cmd_record_differential(ctx: Context, args, out: _Out) -> int:
    from diagnoser import differential_record

    cfg = _read_gate(ctx, "record-differential", out)
    if not (args.issue_id and args.output):
        raise UserError("give an issue id and the output: `uv run diagnoser record-differential <issue_id> <file, or - for standard input>`")
    run, cached = differential_record.record(ctx.cache_db, cfg.data_root, args.issue_id, differential_record.read_output(args.output), args.profile)
    n = len(run["hypotheses"])
    out(f"Recorded run {run['run_id']} for profile {run['profile']}: {n} hypothes{'is' if n == 1 else 'es'}, "
        f"{run['validation']['regimen_items_reviewed']} medication item(s) reviewed, {run['validation']['reopened']} reopened, "
        f"{run['validation']['may_match']} that may match something ruled out.")
    if not cached:
        out("The cache doesn't have it yet: run `uv run diagnoser rebuild`.")
    return EXIT_OK


def cmd_clarify(ctx: Context, args, out: _Out) -> int:
    from diagnoser import clarify, differential_record

    cfg = _read_gate(ctx, "clarify", out)
    if not (args.issue_id and args.questions):
        raise UserError("give an issue id and the questions: `uv run diagnoser clarify <issue_id> <file, or - for standard input>`")
    token, ask_id, n = clarify.propose(ctx.cache_db, cfg.data_root, args.issue_id, differential_record.read_output(args.questions),
                                       cfg.machine_id, args.profile)
    out(f"Asked {n} question(s) under profile {token} ({ask_id}). They change nothing until the owner answers them on the Issues page; "
        "then `uv run diagnoser rebuild`, and `context` lists the answers under `history`.")
    return EXIT_OK


def cmd_literature(ctx: Context, args, out: _Out) -> int:
    from diagnoser import literature

    cfg = _read_gate(ctx, "literature", out)
    if not args.issue_id:
        raise UserError('give an issue id: `uv run diagnoser literature <issue_id> --context <context_hash> --label "..."`')
    token, bundle = literature.context_for(ctx.cache_db, cfg.data_root, args.issue_id, args.context, args.profile)
    parts = literature.terms(bundle, args.label, args.icd10, args.ingredient, args.test, cfg.data_root)
    found = literature.search(cfg.data_root, token, args.issue_id, bundle, parts, cfg.machine_id)
    shown = {k: found[k] for k in ("search_id", "query", "count", "sent", "failed", "papers")} | {
        k: parts[k] for k in ("tests_left_out", "ingredients_left_out")}
    out(json.dumps(shown, indent=1, ensure_ascii=False))
    if parts["tests_left_out"]:
        out(f"{parts['tests_left_out']} test(s) have no standard name, so the search left them out.", err=True)
    if parts["ingredients_left_out"]:
        out(f"{parts['ingredients_left_out']} ingredient(s) have no RxNorm name yet, so the search left them out; "
            "`uv run diagnoser import --refs` looks them up.", err=True)
    if found["failed"]:
        out("PubMed didn't answer. The query was sent and is recorded; try again later.", err=True)
    return EXIT_OK


def cmd_label(ctx: Context, args, out: _Out) -> int:
    from diagnoser import dsld, labels, trends
    from diagnoser.agent_scrub import for_agents

    cfg = _read_gate(ctx, "label", out)
    if not args.item_id:
        raise UserError("give a medication-log item id: `uv run diagnoser label <item_id>` (the ids are in the regimen_items table)")
    _say_if_behind(ctx, cfg.data_root, out)
    conn = trends.open_cache(ctx.cache_db)
    if conn is None:
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    conn.row_factory = None
    try:
        item = labels.item_context(conn, args.item_id)
    finally:
        conn.close()
    if item is None:
        raise UserError("no medication-log item has that id; run `uv run diagnoser rebuild` if it was added since")
    scrub = for_agents(cfg.data_root)
    sections = [(name, labels.cached(cfg.data_root, name)) for name in item["ingredients"]]
    text = labels.render(item, sections, args.full)
    if item["kind"] in dsld.KINDS:
        text += "\n" + dsld.render(cfg.data_root, item["ingredients"])
    out(scrub(text))
    return EXIT_OK


def cmd_brief(ctx: Context, args, out: _Out) -> int:
    from diagnoser import brief, brief_agent

    action = args.brief_action
    cfg = _read_gate(ctx, f"brief {action}", out)
    if action != "questions" and args.question:
        raise UserError("--question goes with `brief questions` only")
    if action == "questions" and args.view is not None:
        raise UserError("--view goes with `brief render` and `brief show` only")
    if not args.args or len(args.args) > (2 if action == "show" else 1):
        raise UserError(f"give one profile token: `uv run diagnoser brief {action} <profile>{' [YYYY-MM-DD]' if action == 'show' else ''}`")
    profile = brief.check_profile(args.args[0])
    if action == "show":
        out(brief_agent.show(cfg.data_root, ctx.cache_db, profile, *args.args[1:], view=args.view, cfg=cfg))
    elif action == "questions":
        n = brief_agent.draft(cfg.data_root, ctx.cache_db, profile, args.question or [])
        out(f"Saved {n} drafted question(s) for profile {profile}. A brief made today prints them, with today's date as the drafting day; later, the Briefs page asks whether to print them.")
        if unread := brief_agent.for_page(cfg.data_root, profile, date.today().isoformat())["unread"]:
            out(f"None of these will print until this is fixed: {unread}.")
        elif left := brief_agent.not_printed(cfg.data_root, profile, args.question):
            out(f"Of these, {left} won't print: the brief holds {brief_agent.MAX_QUESTIONS} questions and the owner's own come first, "
                "or the owner set this draft aside. The Briefs page shows the draft unless it was set aside.")
    else:
        path, counts = brief.render(cfg, ctx.cache_db, profile, view=brief.check_view(args.view))
        out(brief.summary(profile, counts))
        out(f"Saved to {path}.")
    return EXIT_OK


def cmd_share_check(ctx: Context, args, out: _Out) -> int:
    from diagnoser import share_check

    # The owner's command: its counts would tell an agent whether a name or term it guessed is in the records.
    if sys.stdin is None or not sys.stdin.isatty():
        raise UserError("share-check runs only from your own terminal, or on the page (`uv run diagnoser serve`, then Share check)")
    rep = share_check.run(ctx, _real_data_gate(ctx, "share-check", out))
    for line in share_check.summary_lines(rep):
        out(line)
    return EXIT_OK if rep.ok else EXIT_FAIL


def cmd_context(ctx: Context, args, out: _Out) -> int:
    from diagnoser import evidence

    cfg = _read_gate(ctx, "context", out)
    if not args.issue_id:
        raise UserError("give an issue id: `uv run diagnoser context <issue_id>`")
    out(evidence.dump(evidence.context(ctx.cache_db, cfg.data_root, args.issue_id, args.profile)))
    return EXIT_OK


# ---- parser and main ---------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diagnoser",
        description="Diagnoser: local-first health records, possible diagnoses and doctor briefs.",
    )
    parser.add_argument("--version", action="version", version=f"diagnoser {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>", required=True)

    def add(name: str, func):
        p = sub.add_parser(name, help=ALLOWLIST[name][1], description=ALLOWLIST[name][1].capitalize() + ".")
        p.set_defaults(func=func)
        return p

    p = add("init", cmd_init)
    p.add_argument("root", help="the data root, as an absolute path")
    p.add_argument("--machine-id", help="this machine's id in machine.toml (default: desktop, or laptop on battery)")
    p.add_argument("--records", help="a folder of your papers to add as a raw root, as an absolute path")

    p = add("guard", cmd_guard)
    p.add_argument("--apply", action="store_true", help="write .claude/settings.local.json, .agents/hooks.json and the pre-commit hook")
    p.add_argument("--apply-global", action="store_true", help="install the hook for every folder in the Claude Code and Antigravity user config, keeping other entries")

    add("doctor", cmd_doctor)
    add("rebuild", cmd_rebuild)
    add("inventory", cmd_inventory)
    p = add("import", cmd_import)
    p.add_argument("--refs", action="store_true", help="also look up new names on RxNav, openFDA (labels) and NIH's DSLD (supplements); sends only the names")

    p = add("backup", cmd_backup)
    p.add_argument("dest", nargs="?", help="an existing folder on an external disk")
    p.add_argument("--new-key", action="store_true", help="make a backup key pair; saved only after you paste the secret back (your own terminal only)")
    p.add_argument("--add-key", action="store_true", help="with --new-key: add another key when one is already saved")
    p.add_argument("--check", metavar="archive",
                   help="decrypt a backup (a .tar.age file) with its secret key, pasted at a hidden prompt, and check every "
                        "file against the archive's manifest; writes nothing (your own terminal only)")

    p = add("restore", cmd_restore)
    p.add_argument("archive", help="the backup, a .tar.age file")
    p.add_argument("root", help="the data root to restore into, as an absolute path: a new, empty folder")
    p.add_argument("--originals-to", metavar="folder",
                   help="an empty folder for the raw roots' files: each raw root goes in a subfolder named by its token")
    p.add_argument("--skip-originals", action="store_true", help="leave the raw roots' files out, because the raw roots are still there")
    p.add_argument("--into-existing", action="store_true",
                   help="restore into folders that already hold files; a file already there is never overwritten, and "
                        "the restore stops before writing anything if one would be")

    p = add("serve", cmd_serve)
    p.add_argument("--fixtures", action="store_true", help="serve synthetic fixtures instead of real data")
    p.add_argument("--tour", action="store_true", help="with --fixtures: open at the guided tour")

    p = add("shortcut", cmd_shortcut)
    p.add_argument("--dest", help="the folder for the shortcut (default: the desktop)")

    add("set-gemini-key", cmd_set_gemini_key)

    p = add("extract", cmd_extract)
    p.add_argument("doc_ids", nargs="*", metavar="doc_id", help="documents to extract, by doc_id")
    p.add_argument("--all", action="store_true", help="every inventoried document not yet staged or verified")
    p.add_argument("--text-as-note", action="store_true", help="stage text, Word and web-page files locally as scrubbed notes, without calling Gemini")
    p.add_argument("--dry-run", action="store_true", help="count the documents and pages a run would send to Gemini, with an estimate of the cost; sends nothing")
    p.add_argument("--probe", action="store_true",
                   help="send one synthetic page with the real settings and say whether Gemini accepts it, with the tokens used; run this first")
    p.add_argument("--yes", action="store_true",
                   help="go ahead with a run over this machine's page ceiling (machine.toml [extract] page_ceiling, default 50)")

    p = add("query", cmd_query)
    p.add_argument("sql", nargs="?", help="one SELECT statement, quoted")
    p.add_argument("--limit", type=int, default=200, help="rows to print, at most 500 (default 200)")

    p = add("doc", cmd_doc)
    p.add_argument("doc_id", nargs="?", help="the document's doc_id")

    p = add("map", cmd_map)
    p.add_argument("action", choices=("propose",))
    p.add_argument("name", help="the test name as printed, quoted")
    p.add_argument("loinc", help="the proposed LOINC code, as 4548-4")
    p.add_argument("--unit", help="the unit the test is printed in, for the owner to see")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--specimen", help="only the results with this specimen, as printed, such as urine")
    which.add_argument("--no-specimen", action="store_true",
                       help="only the results with no specimen recorded, on reports with no test on urine or another sample")

    p = add("source", cmd_source)
    p.add_argument("source_action", choices=("headers", "propose"))
    p.add_argument("profile", nargs="?", help="the profile token, as pa")
    p.add_argument("name", nargs="?", help="the source slug, as quest-labs")
    p.add_argument("--spec", help="the mapping JSON, or - for standard input")

    p = add("regimen", cmd_regimen)
    p.add_argument("action", choices=("propose",))
    p.add_argument("profile", help="the profile token, as pa")
    p.add_argument("name", help="the medication or supplement as named in the record, quoted")
    p.add_argument("--kind", default="other", choices=("rx", "otc", "vitamin", "supplement", "other"), help="default: other")
    p.add_argument("--ingredient", action="append", help="an ingredient name; repeat for each one")
    p.add_argument("--dose", type=float, help="the dose amount, as 10")
    p.add_argument("--unit", help="the dose unit, as mg")
    p.add_argument("--start", help="when it started: YYYY-MM-DD, YYYY-MM or YYYY (default: unknown)")
    p.add_argument("--stop", help="the first day it was no longer taken, same forms")
    p.add_argument("--doc", help="the doc_id of the record it was read from")

    p = add("label", cmd_label)
    p.add_argument("item_id", nargs="?", help="the medication-log item's id, as it-0123456789abcdef")
    p.add_argument("--full", action="store_true", help="every cached section, unfiltered")

    p = add("context", cmd_context)
    p.add_argument("issue_id", nargs="?", help="the issue's id, as is-0123abcd")
    p.add_argument("--profile", help="the profile token, as pa, when two profiles have an issue with that id")

    p = add("literature", cmd_literature)
    p.add_argument("issue_id", nargs="?", help="the issue's id, as is-0123abcd")
    p.add_argument("--context", help="the bundle's context_hash, from `uv run diagnoser context`")
    p.add_argument("--label", help="the hypothesis's label, quoted: the condition's name only")
    p.add_argument("--icd10", help="the hypothesis's ICD-10 code; the search uses the name a condition in the context gives it")
    p.add_argument("--ingredient", action="append", help="an ingredient of the context's medications; repeat for each, at most 3")
    p.add_argument("--test", action="append", help="a LOINC-coded test of the context's labs, by code or printed name; repeat, at most 3")
    p.add_argument("--profile", help="the profile token, as pa, when two profiles have an issue with that id")

    p = add("record-differential", cmd_record_differential)
    p.add_argument("issue_id", nargs="?", help="the issue's id, as is-0123abcd")
    p.add_argument("output", nargs="?", help="the output's JSON file, or - for standard input")
    p.add_argument("--profile", help="the profile token, as pa, when two profiles have an issue with that id")

    p = add("clarify", cmd_clarify)
    p.add_argument("issue_id", nargs="?", help="the issue's id, as is-0123abcd")
    p.add_argument("questions", nargs="?", help="the questions' JSON file, or - for standard input")
    p.add_argument("--profile", help="the profile token, as pa, when two profiles have an issue with that id")

    p = add("brief", cmd_brief)
    p.add_argument("brief_action", choices=("render", "show", "questions"),
                   help="render <profile> [--view set]: the page and its cited pages, as a PDF in exports/; show <profile> "
                        "[YYYY-MM-DD]: the brief as it stands now, or as saved that day, as scrubbed JSON; "
                        "questions <profile> --question ...: draft its questions")
    p.add_argument("args", nargs="*", metavar="profile", help="the profile token, as pa")
    p.add_argument("--question", action="append", help="one question for the clinician; repeat for 3 to 5, most important first")
    p.add_argument("--view", choices=("printed", "set"),
                   help="render and show: the labs against the range printed by each lab (the default) or your set range; "
                        "a saved brief keeps the view it was rendered in")
    add("share-check", cmd_share_check)
    return parser


def subcommands(parser: argparse.ArgumentParser | None = None) -> set[str]:
    parser = parser or build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    return set()


def main(argv: list[str] | None = None, ctx: Context | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    try:
        args, rest = parser.parse_known_args(argv)
        if rest:  # never quoted, as argparse would: an unquoted question or query can hold a name
            parser.error(f"{len(rest)} unrecognized argument(s); put quotes around a text with spaces")
    except SystemExit as exc:
        return int(exc.code or 0)
    ctx = ctx or Context.discover()
    try:
        cfg = ctx.load()
    except ConfigError:
        cfg = None
    labels = ctx.path_labels(cfg)
    out = _Out(labels)
    try:
        return args.func(ctx, args, out)
    except DiagnoserError as exc:
        out(f"diagnoser {args.command}: {exc}", err=True)
        return exc.exit_code
    except ConfigError as exc:
        out(f"diagnoser {args.command}: {exc}", err=True)
        return EXIT_USAGE
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # anything else: redacted summary here, full traceback in the log
        try:
            name = log_exception(ctx.logs_dir, exc)
            where = f"; details in .local/logs/{name}"
        except OSError:
            where = ""
        out(f"diagnoser {args.command}: internal error ({type(exc).__name__}){where}", err=True)
        return EXIT_FAIL
