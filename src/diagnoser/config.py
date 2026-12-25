"""The run context and the per-machine config, `.local/machine.toml`.

Nothing here hard-codes a path: the repo root comes from this file's location,
the app-data folder from platformdirs (`%LOCALAPPDATA%\\Diagnoser` on Windows),
and everything else from machine.toml, which the owner edits by hand (raw
roots, extra denied paths, each profile's time zone) or the page writes (the
agent-data-settings confirmation). There is deliberately no CLI flag or environment variable that
points Diagnoser at a different config.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

from diagnoser.paths import is_exclude_pattern, nfc

APP_NAME = "Diagnoser"
# An extract run over this many pages asks first, and a document over it is refused (owner, 12 Dec 2026).
EXTRACT_PAGE_CEILING = 50
MACHINE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
ROOT_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# The second reading model has to be another Gemini model: the same service, key and terms as the first.
SECOND_MODEL_RE = re.compile(r"gemini-[a-z0-9](?:[a-z0-9.-]{0,58}[a-z0-9])?")

SECOND_MODEL_SHAPE = "a Gemini model's name in small letters, starting with gemini-"

# The parts of a model's name that say which release of it this is, not which model: 001, v2, 20261201, latest, preview, dec.
_RELEASE_RE = re.compile(
    r"(?:v|r|rc|alpha|beta|exp|preview)?\d+|latest|preview|exp|experimental|stable|nightly|ga|rc|alpha|beta|thinking|customtools|"
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)


def same_model(a: str | None, b: str | None) -> bool:
    """Whether two names can mean one model, so that neither can vouch for what the other read.

    A versioned, dated, "-latest" or "-preview" name is the model it is a release of. Google can point such a name at
    another release at any time, so a doubt counts as the same: a name without a generation ("gemini-flash-latest") is
    the same as that model of any generation, and one that names no model at all ("gemini-exp-1206") as every model."""
    if not a or not b:
        return False
    (gen_a, words_a), (gen_b, words_b) = _model_parts(a), _model_parts(b)
    if not words_a or not words_b:
        return True
    return words_a == words_b and (not gen_a or not gen_b or gen_a == gen_b)


def _model_parts(name: str) -> tuple[tuple[int, ...], list[str]]:
    """A model's generation ("4.0" and "4" alike) and the words that tell it from its siblings, in any order."""
    parts = [p for p in re.split(r"[^a-z0-9]+", name.strip().lower().rsplit("/", 1)[-1]) if p]
    if parts and parts[0] == "gemini":
        parts = parts[1:]
    generation: list[int] = []
    for part in parts:
        if not re.fullmatch(r"v?\d{1,2}", part):
            break
        generation.append(int(part.removeprefix("v")))
    while len(generation) > 1 and generation[-1] == 0:
        generation.pop()
    return tuple(generation), sorted(p for p in parts if not _RELEASE_RE.fullmatch(p))


class ConfigError(Exception):
    """machine.toml is missing or malformed."""


def repo_root() -> Path:
    # src/diagnoser/config.py -> the repo (editable install from the checkout).
    return Path(__file__).resolve().parents[2]


def app_data_dir() -> Path:
    from platformdirs import user_data_dir

    return Path(user_data_dir(APP_NAME, appauthor=False, roaming=False))


@dataclass
class AgentSettings:
    """The settings gate (PLAN §4.5): confirmed on the page, per machine."""

    claude_training_off: bool = False
    antigravity_telemetry_off: bool = False
    confirmed_at: str | None = None
    not_used: bool = False

    @property
    def confirmed(self) -> bool:
        return bool(self.claude_training_off and self.antigravity_telemetry_off and self.confirmed_at)

    @property
    def settled(self) -> bool:
        return self.confirmed or self.not_used


@dataclass
class MachineConfig:
    machine_id: str = "desktop"
    portable: bool = False
    data_root: Path | None = None
    genome_reports: Path | None = None
    raw_roots: dict[str, Path] = field(default_factory=dict)
    extra_denied: list[Path] = field(default_factory=list)
    exclude: list[Path] = field(default_factory=list)  # inside a raw root; the inventory skips them
    exclude_patterns: list[str] = field(default_factory=list)  # glob patterns (* or ?) in [inventory] exclude
    agent_settings: AgentSettings = field(default_factory=AgentSettings)
    backup_recipients: list[str] = field(default_factory=list)
    backup_destination: Path | None = None  # the folder chosen on Setup or last backed up to, for the home page's one-click backup
    time_zones: dict[str, str] = field(default_factory=dict)  # profile token -> IANA zone name; `import` writes times in it
    extract_page_ceiling: int = EXTRACT_PAGE_CEILING  # [extract] page_ceiling: pages a run sends before it asks first
    auto_read_digital_labs: bool = False  # [extract] auto_read_digital_labs: off by default until owner approves
    second_model: str = ""  # [extract] second_model: another Gemini model that reads again what the checks can't vouch for; "" is none
    auto_lookup_med_names: bool = False  # [medications] auto_lookup_names: opt-in background name lookup after save

    def zone(self, profile: str) -> tzinfo | None:
        """The zone `import` writes the profile's times in; None means this machine's own zone."""
        name = self.time_zones.get(profile)
        return ZoneInfo(name) if name else None

    # ---- TOML ---------------------------------------------------------------
    @classmethod
    def from_toml(cls, text: str) -> "MachineConfig":
        try:
            raw = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"machine.toml isn't valid TOML ({exc.args[0] if exc.args else 'parse error'})") from None
        try:
            cfg = cls._from_tables(raw)
        except (AttributeError, TypeError):  # the value itself isn't quoted: it can be a path or a name
            raise ConfigError(
                "machine.toml has a value of the wrong kind: each section is a [table], each path and raw root a text in quotes, "
                "and each list of paths is in [square brackets]"
            ) from None
        cfg.validate()
        return cfg

    @classmethod
    def _from_tables(cls, raw: dict) -> "MachineConfig":
        machine = raw.get("machine", {})
        paths = raw.get("paths", {})
        agent = raw.get("agent_settings", {})
        raw_excludes = raw.get("inventory", {}).get("exclude", [])
        zones = raw.get("time_zones", {})
        ceiling = raw.get("extract", {}).get("page_ceiling", EXTRACT_PAGE_CEILING)
        if isinstance(ceiling, bool) or not isinstance(ceiling, int):
            raise ConfigError("machine.toml's [extract] page_ceiling must be a whole number of pages, such as 50")
        auto_read = raw.get("extract", {}).get("auto_read_digital_labs", False)
        if not isinstance(auto_read, bool):
            raise ConfigError("machine.toml's [extract] auto_read_digital_labs must be true or false")
        second_model = raw.get("extract", {}).get("second_model", "")
        if not isinstance(second_model, str):
            raise ConfigError(f"machine.toml's [extract] second_model must be {SECOND_MODEL_SHAPE}, or \"\" for none")
        auto_lookup = raw.get("medications", {}).get("auto_lookup_names", False)
        if not isinstance(auto_lookup, bool):
            raise ConfigError("machine.toml's [medications] auto_lookup_names must be true or false")
        if not all(isinstance(v, str) for v in zones.values()):
            raise TypeError("each time zone must be a string")
        if not isinstance(raw_excludes, list):
            raise TypeError("exclude must be a list")
        exclude: list[Path] = []
        exclude_patterns: list[str] = []
        for item in raw_excludes:
            if not isinstance(item, str):
                raise TypeError("exclude entry must be a string")
            if is_exclude_pattern(item):
                exclude_patterns.append(validate_exclude_pattern(item))
            else:
                exclude.append(Path(item))
        return cls(
            machine_id=str(machine.get("id", "desktop")),
            portable=bool(machine.get("portable", False)),
            data_root=_opt_path(paths.get("data_root")),
            genome_reports=_opt_path(paths.get("genome_reports")),
            raw_roots={str(k): Path(v) for k, v in raw.get("raw_roots", {}).items()},
            extra_denied=[Path(p) for p in raw.get("guard", {}).get("extra_denied", [])],
            exclude=exclude,
            exclude_patterns=exclude_patterns,
            agent_settings=AgentSettings(
                claude_training_off=bool(agent.get("claude_training_off", False)),
                antigravity_telemetry_off=bool(agent.get("antigravity_telemetry_off", False)),
                confirmed_at=str(agent.get("confirmed_at") or "") or None,
                not_used=bool(agent.get("not_used", False)),
            ),
            backup_recipients=[str(r) for r in raw.get("backup", {}).get("recipients", [])],
            backup_destination=_opt_path(raw.get("backup", {}).get("destination")),
            time_zones={str(k): v.strip() for k, v in zones.items()},
            extract_page_ceiling=ceiling,
            auto_read_digital_labs=auto_read,
            second_model=second_model.strip(),
            auto_lookup_med_names=auto_lookup,
        )

    def validate(self) -> None:
        if not MACHINE_ID_RE.match(self.machine_id):
            raise ConfigError("machine.id must be lowercase letters, digits and '-', such as 'desktop' or 'laptop'")
        for token in self.raw_roots:
            if not ROOT_TOKEN_RE.match(token):
                raise ConfigError("each [raw_roots] key must be a short lowercase token, such as 'r1'")
        for p in [self.data_root, self.genome_reports, *self.raw_roots.values(), *self.extra_denied, *self.exclude]:
            if p is not None and not p.is_absolute():
                raise ConfigError("every path in machine.toml must be absolute")
        for pat in self.exclude_patterns:
            validate_exclude_pattern(pat)
        if self.extract_page_ceiling < 1:
            raise ConfigError("machine.toml's [extract] page_ceiling must be at least 1 page")
        # The first model's name isn't refused here but ignored (transcribe.second_model): an update that moves the app to
        # the owner's second model mustn't stop it from starting.
        if self.second_model and not SECOND_MODEL_RE.fullmatch(self.second_model):
            raise ConfigError(f"machine.toml's [extract] second_model must be {SECOND_MODEL_SHAPE}, or \"\" for none")
        for token, name in self.time_zones.items():
            if not ROOT_TOKEN_RE.match(token):
                raise ConfigError("machine.toml has a [time_zones] key that isn't a profile token, such as 'pa'")
            try:
                ZoneInfo(name)
            except (KeyError, ValueError, OSError):
                raise ConfigError(
                    "machine.toml has a [time_zones] entry that isn't a time zone Diagnoser knows: use a name such as \"America/New_York\" or \"Europe/London\""
                ) from None

    def to_toml(self) -> str:
        a = self.agent_settings
        lines = [
            "# Diagnoser machine config. Git-ignored, and denied to agents' file tools.",
            "# Edit by hand: raw roots and extra denied paths. The page writes [agent_settings].",
            "",
            "[machine]",
            f"id = {_q(self.machine_id)}",
            "# true on a laptop: commands that read real data refuse while BitLocker reports off.",
            f"portable = {_b(self.portable)}",
            "",
            "[paths]",
        ]
        lines.append(f"data_root = {_q(str(self.data_root))}" if self.data_root else "# data_root = ''")
        lines.append(
            f"genome_reports = {_q(str(self.genome_reports))}"
            if self.genome_reports
            else "# genome_reports = ''  # the Genome repo's reports folder, where present"
        )
        lines += [
            "",
            "# Raw roots: the owner's existing Drive folders, by token. private/profiles.toml",
            "# lists each profile's tokens. A shortcut to a shared folder lives under",
            "# G:\\.shortcut-targets-by-id\\ and must be set 'available offline'.",
            "[raw_roots]",
        ]
        lines += [f"{token} = {_q(str(path))}" for token, path in sorted(self.raw_roots.items())]
        all_excludes = [*(str(p) for p in self.exclude), *self.exclude_patterns]
        lines += [
            "",
            "[inventory]",
            "# Folders, files, or glob patterns (*.pdf, sub/*.md) inside a raw root that the inventory and",
            "# backup skip. Earlier entries are dropped; remove an item to bring them back.",
            f"exclude = [{', '.join(_q(x) for x in all_excludes)}]",
            "",
            "[guard]",
            "# More folders to deny to agents' file tools, on top of the data root, raw roots,",
            "# the Genome reports folder, the app-data folder and .local/.",
            f"extra_denied = [{', '.join(_q(str(p)) for p in self.extra_denied)}]",
            "",
            "# Written by the page (`uv run diagnoser serve`), never by the CLI.",
            "[agent_settings]",
            f"claude_training_off = {_b(a.claude_training_off)}",
            f"antigravity_telemetry_off = {_b(a.antigravity_telemetry_off)}",
            f"not_used = {_b(a.not_used)}",
        ]
        lines.append(f"confirmed_at = {_q(a.confirmed_at)}" if a.confirmed_at else "# confirmed_at = ''")
        lines += [
            "",
            "[backup]",
            "# age public keys (age1...). The matching secret keys live in a password manager.",
            f"recipients = [{', '.join(_q(r) for r in self.backup_recipients)}]",
            "# The external folder chosen on Setup, or the last one a page backup wrote to; the home page's Run encrypted backup uses it.",
            f"destination = {_q(str(self.backup_destination))}" if self.backup_destination else "# destination = ''",
            "",
            "# Each profile's time zone, by token, such as pa = \"America/New_York\". `import` writes a FHIR result's time",
            "# in it, so an evening draw keeps its own day. A profile not listed uses this machine's zone.",
            "[time_zones]",
        ]
        lines += [f"{token} = {_q(name)}" for token, name in sorted(self.time_zones.items())]
        lines += [
            "",
            "# `extract` asks before a run that sends Gemini more pages than this, and refuses a document",
            f"# longer than it (split it). Default {EXTRACT_PAGE_CEILING}.",
            "[extract]",
            f"page_ceiling = {self.extract_page_ceiling}",
            "# Off by default. Only turn on after reviewing silent-error counts and synthetic test-set qualification.",
            f"auto_read_digital_labs = {_b(self.auto_read_digital_labs)}",
            "# Another Gemini model that auto-read sends a page to again when no check can vouch for a result on it. It costs",
            "# more, and is used once both models have passed the reading test on Setup. \"\" is none.",
            f"second_model = {_q(self.second_model)}",
            "",
            "[medications]",
            "# Opt-in: look up new medication and supplement names in the background after saving on Medications",
            "# (sends only the names to RxNav, openFDA and NIH's DSLD). Off by default.",
            f"auto_lookup_names = {_b(self.auto_lookup_med_names)}",
            "",
        ]
        return "\n".join(lines)


def validate_exclude_pattern(raw: str) -> str:
    if not isinstance(raw, str):
        raise ConfigError("machine.toml exclude pattern must be a string")
    pat = nfc(raw).strip()
    if not pat or not is_exclude_pattern(pat):
        raise ConfigError("machine.toml exclude pattern must be non-empty and contain '*' or '?'")
    if any(ord(c) < 32 or ord(c) == 127 for c in pat):
        raise ConfigError("machine.toml exclude pattern contains invalid control characters")
    if ".." in [part for part in pat.replace("\\", "/").split("/") if part]:
        raise ConfigError("machine.toml exclude pattern cannot contain '..'")
    return pat


def _opt_path(value: object) -> Path | None:
    return Path(str(value)) if value else None


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _b(v: bool) -> str:
    return "true" if v else "false"


@dataclass
class Context:
    """Where this run finds its repo, `.local/`, app-data folder and home folder.

    The CLI builds it with `discover()`. Tests build it from temporary folders.
    """

    repo: Path
    app_data: Path
    home: Path
    local: Path | None = None

    def __post_init__(self) -> None:
        if self.local is None:
            self.local = self.repo / ".local"

    @classmethod
    def discover(cls) -> "Context":
        return cls(repo=repo_root(), app_data=app_data_dir(), home=Path.home())

    @property
    def machine_toml(self) -> Path:
        return self.local / "machine.toml"

    @property
    def logs_dir(self) -> Path:
        return self.local / "logs"

    @property
    def guard_dir(self) -> Path:
        return self.local / "guard"

    @property
    def cache_db(self) -> Path:
        return self.app_data / "health.sqlite"

    def load(self) -> MachineConfig | None:
        try:
            text = self.machine_toml.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except UnicodeDecodeError:
            raise ConfigError("machine.toml isn't saved as UTF-8: open it in a text editor and save it with that encoding") from None
        except OSError:
            raise ConfigError("machine.toml can't be read: close any program that has it open, and try again") from None
        return MachineConfig.from_toml(text)

    def require(self) -> MachineConfig:
        cfg = self.load()
        if cfg is None:
            raise ConfigError("this machine has no config yet: run `uv run diagnoser init <data root>` first")
        if cfg.data_root is None:
            raise ConfigError("machine.toml has no data_root: run `uv run diagnoser init <data root>`")
        return cfg

    def save(self, cfg: MachineConfig) -> None:
        from diagnoser.paths import atomic_write_text

        cfg.validate()
        self.local.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.machine_toml, cfg.to_toml())

    def path_labels(self, cfg: MachineConfig | None) -> dict[str, str]:
        """Known paths and the labels the redactor prints instead."""
        labels = {str(self.home): "home", str(self.app_data): "app data", str(self.repo): "repo"}
        if cfg is not None:
            if cfg.data_root:
                labels[str(cfg.data_root)] = "data root"
            if cfg.genome_reports:
                labels[str(cfg.genome_reports)] = "genome reports"
            for token, path in cfg.raw_roots.items():
                labels[str(path)] = f"raw root {token}"
            for i, path in enumerate(cfg.extra_denied, 1):
                labels[str(path)] = f"denied path {i}"
            if cfg.backup_destination:
                labels[str(cfg.backup_destination)] = "backup destination"
        return labels
