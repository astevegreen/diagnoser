"""`diagnoser import`, the Garmin side: the account data export into weekly activity volume, HRV and load (PLAN §6 M2b).

The input is Garmin Connect's "Export Your Data" zip, dropped in `inbox/` as
it comes, unrelated folders and all. The shape below was taken from Garmin's
documented layout and confirmed on a real full export (7 Dec 2026, PLAN §9):
the activity count matched Garmin Connect's, no malformed record was skipped,
and HRV and training load were found. Parsing stays tolerant: unknown files and
fields are ignored, missing files are counted, malformed records are counted
and skipped.

**Shape** (paths inside the zip; `<acct>` is the account's user name):

- Activities: `DI_CONNECT/DI-Connect-Fitness/<acct>_<n>_summarizedActivities.json`,
  one or more parts. Each holds `[{"summarizedActivitiesExport": [<activity>, ...]}]`
  (a bare list of activities, or the object without the outer list, is accepted
  too). The fields read from an activity:
  - `activityId`: number (or digit string), required;
  - `activityType`: the type key (`"running"`, `"cycling"`, `"lap_swimming"`, ...),
    or an object with `typeKey`; a key not in `ACTIVITY_TYPES` is stored as `"other"`;
  - `startTimeGmt`: epoch milliseconds, UTC, required;
  - `startTimeLocal`: epoch milliseconds of the local wall-clock time, written
    as if it were UTC (when it is missing, the UTC time is used);
  - `duration` (timer time) and `movingDuration`: milliseconds;
  - `distance`: centimetres;
  - `activityTrainingLoad`: Garmin's per-activity load, unitless.
  A timestamp may also be a `"YYYY-MM-DD HH:MM:SS"` string.
- HRV: `DI_CONNECT/DI-Connect-Wellness/*healthStatusData*.json`, a list of
  `{"calendarDate": "YYYY-MM-DD", "metrics": [{"type": "HRV", "value": <ms>}, ...]}`;
  or any `*hrv*.json` under `DI-Connect-Wellness/` or `DI-Connect-Metrics/`
  whose entries carry `calendarDate` and `lastNightAvg` (ms).
- Training load: `DI_CONNECT/DI-Connect-Metrics/MetricsAcuteTrainingLoad*.json`,
  a list of `{"calendarDate": "YYYY-MM-DD" | epoch ms, "dailyTrainingLoadAcute",
  "dailyTrainingLoadChronic", "dailyAcuteChronicWorkloadRatio", "timestamp"}`;
  where a day has several entries, the one with the latest `timestamp` wins.

Nothing else is read. The account name, `deviceId`, `userProfileId`, activity
names, locations and the `DI-Connect-User` files are never parsed into what is
stored, and never printed. The activity ID is stored only as `activity_key`, an
HMAC-SHA256 keyed with a random secret in `private/import_key.txt` (made on the
first import, synced and backed up with `private/`), so the key can't be
brute-forced back to the ID. Only keyed values reach `garmin.json`, so
`rebuild` needs no secret. A new secret would key the same activities differently
and they would count twice, so if the file is lost while imports are there, new
exports wait in `inbox/` until it is restored from the backup.

**Which profile.** A profile with `garmin = true` in `private/profiles.toml`
owns the export, so the account name is never needed to match it. That is
the owner's profile only (owner, 1 Dec 2026). With none, or
more than one, the zip stays in `inbox/` and the reason goes to the log.

**Import.** A Garmin zip moves to `imports/<profile>/garmin/<yyyy-mm-dd>-<sha8>/`
beside `garmin.json`, the extract (only the fields above, in the units below),
and an `import_order` counter as in `genome.py`. A byte-identical zip already
imported is dropped from `inbox/` and adds nothing. A later export repeats the
earlier activities; they are counted as already known, and `load` keeps one row
per activity, from the newest import.
An extract that is older or damaged is skipped and reported (`extracts.py`); the
next import writes it again from the zip beside it, or from the same export put
in `inbox/` again. One from newer code refuses until this machine is updated.

**Cache** (`load`, from the extracts only, so `rebuild` derives it from files):

- `garmin_activities`: one row per activity, seconds and metres, the local
  date and its ISO week (`2026-W53`), pace in seconds per km (timer time over
  distance, only when both are above zero);
- `garmin_weekly`, a view: per profile, ISO week (of the local start date) and
  activity type, the count, total time, distance and load, and the pace over
  the activities that have a distance;
- `biometrics_daily` (PLAN §5.1), `source = 'garmin'`: `hrv_overnight` (ms),
  `training_load_acute`, `training_load_chronic` and `acwr`. `source_file` is
  the import folder's name, never a file name from the export.

Output is counts only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import shutil
import sqlite3
import tomllib
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

from diagnoser import extracts
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE, is_junk
from diagnoser.paths import atomic_write_text, nfc

SOURCE = "garmin"
EXTRACT = "garmin.json"
ORDER = "import_order"
EXTRACT_VERSION = 1
OWN_FILES = (EXTRACT, ORDER)
PARSER = "garmin-export-1"
KEY_FILE = "import_key.txt"  # in private/; layout.PRIVATE_FILES lists it
NO_KEY = f"private/{KEY_FILE} is missing, so its activities would count twice; restore it from the backup"
OTHER_KEY = f"private/{KEY_FILE} isn't the one its activities were stored with, so they would count twice; restore it from the backup"
MAX_MEMBER = 64 * 1024 * 1024  # bytes, uncompressed; a summary file this large isn't one

_IMPORT_DIR = re.compile(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{8}")
_ACTIVITIES = re.compile(r"(?:^|/)DI_CONNECT/DI-Connect-Fitness/(?:[^/]*_)?summarizedActivities\.json$", re.IGNORECASE)
_HEALTH_STATUS = re.compile(r"(?:^|/)DI_CONNECT/DI-Connect-Wellness/[^/]*healthStatusData[^/]*\.json$", re.IGNORECASE)
_HRV_FILE = re.compile(r"(?:^|/)DI_CONNECT/DI-Connect-(?:Wellness|Metrics)/[^/]*hrv[^/]*\.json$", re.IGNORECASE)
_LOAD_FILE = re.compile(r"(?:^|/)DI_CONNECT/DI-Connect-Metrics/[^/]*AcuteTrainingLoad[^/]*\.json$", re.IGNORECASE)
_DI_CONNECT = re.compile(r"(?:^|/)DI_CONNECT/", re.IGNORECASE)
# Garmin Connect's activity type keys. Anything else is stored as "other": an export may carry a custom or
# misspelt key, and a name joined by underscores would slip past the scrubber, so only listed keys reach
# the cache, `query` and `context`. Add a key here when the Garmin page shows a real one as "other".
ACTIVITY_TYPES = frozenset({
    # running
    "running", "street_running", "track_running", "trail_running", "treadmill_running", "indoor_running",
    "virtual_run", "ultra_run", "obstacle_run",
    # cycling
    "cycling", "road_biking", "mountain_biking", "gravel_cycling", "indoor_cycling", "virtual_ride", "e_bike_fitness",
    "e_bike_mountain", "recumbent_cycling", "bmx", "cyclocross", "track_cycling", "hand_cycling", "indoor_hand_cycling",
    # walking and hiking
    "walking", "casual_walking", "speed_walking", "indoor_walking", "hiking", "rucking", "mountaineering",
    # swimming
    "swimming", "lap_swimming", "open_water_swimming",
    # gym and fitness
    "fitness_equipment", "strength_training", "cardio", "elliptical", "stair_climbing", "indoor_rowing",
    "floor_climbing", "hiit", "yoga", "pilates", "breathwork", "indoor_climbing", "bouldering", "jump_rope",
    "mobility",
    # water
    "rowing", "paddling", "stand_up_paddleboarding", "kayaking", "surfing", "kiteboarding", "windsurfing", "sailing",
    "whitewater_rafting",
    # winter
    "resort_skiing", "resort_snowboarding", "backcountry_skiing", "backcountry_snowboarding", "cross_country_skiing",
    "skate_skiing", "snowshoeing", "skating", "inline_skating",
    # other sports
    "golf", "tennis", "pickleball", "padel", "badminton", "squash", "table_tennis", "racquetball", "soccer",
    "basketball", "volleyball", "rock_climbing", "boxing", "mixed_martial_arts", "dance", "disc_golf",
    "horseback_riding", "hunting", "fishing", "multi_sport", "triathlon", "duathlon", "transition", "meditation",
    "other", "unknown",
})
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_TS_TEXT = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.\d+)?Z?")

# metric -> unit, for biometrics_daily
METRICS = {"hrv_overnight": "ms", "training_load_acute": None, "training_load_chronic": None, "acwr": None}
_LOAD_FIELDS = {
    "dailyTrainingLoadAcute": "training_load_acute",
    "dailyTrainingLoadChronic": "training_load_chronic",
    "dailyAcuteChronicWorkloadRatio": "acwr",
}

SCHEMA = """
CREATE TABLE garmin_activities (
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    activity_key TEXT NOT NULL,
    activity_type TEXT NOT NULL,
    start_utc TEXT NOT NULL,
    start_local TEXT NOT NULL,
    local_date TEXT NOT NULL,
    iso_week TEXT NOT NULL,
    duration_s REAL,
    moving_s REAL,
    distance_m REAL,
    pace_s_per_km REAL,
    training_load REAL,
    source_file TEXT NOT NULL,
    PRIMARY KEY (profile_id, activity_key)
);
CREATE VIEW garmin_weekly AS
SELECT
    profile_id,
    iso_week,
    activity_type,
    COUNT(*) AS activities,
    SUM(duration_s) AS duration_s,
    SUM(distance_m) AS distance_m,
    ROUND(
        SUM(CASE WHEN distance_m > 0 AND duration_s > 0 THEN duration_s END) * 1000.0
        / SUM(CASE WHEN distance_m > 0 AND duration_s > 0 THEN distance_m END), 1
    ) AS pace_s_per_km,
    SUM(training_load) AS training_load
FROM garmin_activities
GROUP BY profile_id, iso_week, activity_type;
"""  # biometrics_daily, which Garmin also fills, is in biometrics.SCHEMA


@dataclass
class GarminReport:
    imported: int = 0
    already: int = 0
    unmatched: int = 0
    activities: int = 0
    new_activities: int = 0
    hrv_days: int = 0
    load_days: int = 0
    malformed: int = 0
    missing: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)  # inbox names and reasons, for the log only
    repaired: int = 0  # import folders whose extract was written again from the archived original
    skipped_folders: list[str] = field(default_factory=list)  # import folders this run couldn't read, and why

    def miss(self, what: str) -> None:
        self.missing[what] = self.missing.get(what, 0) + 1


class _Bad(ValueError):
    """One record isn't shaped as the export is."""


# ---- parsing ----------------------------------------------------------------------


def _num(v, *, required: bool = False) -> float | None:
    """A finite, non-negative number, or None; raises _Bad."""
    if v is None or v == "":
        if required:
            raise _Bad("a required number is missing")
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise _Bad("not a number")
    try:
        n = float(v)
    except ValueError:
        raise _Bad("not a number") from None
    if not math.isfinite(n) or n < 0:
        raise _Bad("out of range")
    return n


def _when(v) -> datetime:
    """Epoch milliseconds, or a "YYYY-MM-DD HH:MM:SS" string, as a naive datetime; raises _Bad."""
    if isinstance(v, str) and (m := _TS_TEXT.fullmatch(v.strip())):
        try:
            return datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}")
        except ValueError:
            raise _Bad("not a timestamp") from None
    ms = _num(v, required=True)
    try:
        return datetime(1970, 1, 1) + timedelta(milliseconds=ms)
    except OverflowError:
        raise _Bad("timestamp out of range") from None


def _day(v) -> str:
    """A calendar date, as "YYYY-MM-DD" or epoch milliseconds; raises _Bad."""
    if isinstance(v, str) and _DAY.fullmatch(v.strip()):
        try:
            return date.fromisoformat(v.strip()).isoformat()
        except ValueError:
            raise _Bad("not a date") from None
    return _when(v).date().isoformat()


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def iso_week(day: date) -> str:
    y, w, _ = day.isocalendar()
    return f"{y}-W{w:02d}"


_KEY_TEXT = re.compile(r"[0-9a-f]{64}")


def import_secret(root: Path) -> bytes:
    """The data root's secret for keying activity IDs, from private/import_key.txt; made on first use."""
    path = root / "private" / KEY_FILE
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if not _KEY_TEXT.fullmatch(text):
            raise UserError(f"private/{KEY_FILE} isn't 64 hex characters; restore it from the backup")
        return bytes.fromhex(text)
    key = secrets.token_bytes(32)
    atomic_write_text(path, key.hex() + "\n")
    return key


def activity_key(activity_id, secret: bytes) -> str:
    """The stored stand-in for an activity ID: keyed, so it can't be reversed without the secret."""
    return hmac.new(secret, f"garmin-activity:{activity_id}".encode(), hashlib.sha256).hexdigest()[:32]


def _activity_type(v) -> str:
    if isinstance(v, dict):
        v = v.get("typeKey")
    if not isinstance(v, str) or not v.strip():
        return "unknown"
    return allowed_type(v.strip().lower().replace(" ", "_"))


def allowed_type(t: str) -> str:
    """The key if Garmin lists it (ACTIVITY_TYPES), else "other"."""
    return t if t in ACTIVITY_TYPES else "other"


def parse_activity(a, secret: bytes) -> dict:
    """One activity, reduced to the stored fields in seconds and metres; raises _Bad."""
    if not isinstance(a, dict):
        raise _Bad("an activity isn't an object")
    aid = a.get("activityId")
    if isinstance(aid, bool) or not isinstance(aid, (int, str)) or not str(aid).strip().isdigit():
        raise _Bad("activityId is missing")
    utc = _when(a.get("startTimeGmt"))
    local = _when(a["startTimeLocal"]) if a.get("startTimeLocal") is not None else utc
    duration = _num(a.get("duration"))
    moving = _num(a.get("movingDuration"))
    distance = _num(a.get("distance"))
    load = _num(a.get("activityTrainingLoad"))
    out = {
        "key": activity_key(int(str(aid).strip()), secret),
        "type": _activity_type(a.get("activityType")),
        "start_utc": _iso(utc) + "Z",
        "start_local": _iso(local),
        "duration_s": None if duration is None else round(duration / 1000, 3),
        "moving_s": None if moving is None else round(moving / 1000, 3),
        "distance_m": None if distance is None else round(distance / 100, 2),
        "training_load": load,
    }
    return out


def pace(duration_s: float | None, distance_m: float | None) -> float | None:
    """Seconds per kilometre, or None without both a time and a distance."""
    if not duration_s or not distance_m:
        return None
    return round(duration_s * 1000 / distance_m, 1)


def _activity_list(obj) -> list:
    """The activities in one summarizedActivities file, whichever accepted wrapping it uses."""
    if isinstance(obj, dict):
        obj = [obj]
    if not isinstance(obj, list):
        raise _Bad("not a list")
    out: list = []
    for item in obj:
        if isinstance(item, dict) and "summarizedActivitiesExport" in item:
            inner = item["summarizedActivitiesExport"]
            if not isinstance(inner, list):
                raise _Bad("summarizedActivitiesExport isn't a list")
            out.extend(inner)
        else:
            out.append(item)
    return out


def _entries(obj) -> list:
    if isinstance(obj, dict):
        return [obj]
    if not isinstance(obj, list):
        raise _Bad("not a list")
    return obj


class _Export:
    """A Garmin export zip, read in memory; only the files named in the module docstring are opened."""

    def __init__(self, zf: zipfile.ZipFile):
        self.names = [i for i in zf.infolist() if not i.is_dir() and not is_junk(PurePosixPath(i.filename).name)
                      and not i.filename.startswith("__MACOSX/")]
        self.zf = zf

    @property
    def is_garmin(self) -> bool:
        return any(_DI_CONNECT.search(i.filename) for i in self.names)

    def members(self, pattern: re.Pattern) -> list[zipfile.ZipInfo]:
        return sorted((i for i in self.names if pattern.search(i.filename)), key=lambda i: i.filename)

    def read_json(self, info: zipfile.ZipInfo):
        if info.file_size > MAX_MEMBER:
            raise _Bad("too large")
        try:
            return json.loads(self.zf.read(info).decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError, zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError) as exc:
            raise _Bad("unreadable") from exc


def extract(zf: zipfile.ZipFile, rep: GarminReport, secret: bytes) -> dict:
    """The stored fields of one export, with counts added to rep."""
    ex = _Export(zf)
    acts: dict[str, dict] = {}
    files = ex.members(_ACTIVITIES)
    if not files:
        rep.miss("activities file")
    for info in files:
        try:
            items = _activity_list(ex.read_json(info))
        except _Bad:
            rep.malformed += 1
            continue
        for a in items:
            try:
                p = parse_activity(a, secret)
            except _Bad:
                rep.malformed += 1
                continue
            acts[p["key"]] = p  # an activity in two parts of one export is kept once

    daily: dict[tuple[str, str], tuple[float, float]] = {}  # (date, metric) -> (order, value)
    seq = 0  # entries in file order, so a later entry for the same day wins

    def put(day: str, metric: str, value: float, order: float) -> None:
        if (day, metric) not in daily or order >= daily[(day, metric)][0]:
            daily[(day, metric)] = (order, value)

    hrv_files = ex.members(_HEALTH_STATUS)
    hrv_files += [i for i in ex.members(_HRV_FILE) if i not in hrv_files]
    if not hrv_files:
        rep.miss("HRV file")
    for info in hrv_files:
        try:
            entries = _entries(ex.read_json(info))
        except _Bad:
            rep.malformed += 1
            continue
        for e in entries:
            seq += 1
            try:
                if not isinstance(e, dict):
                    raise _Bad("not an object")
                day = _day(e.get("calendarDate"))
                values = []
                if isinstance(e.get("metrics"), list):
                    values = [m.get("value") for m in e["metrics"] if isinstance(m, dict) and str(m.get("type", "")).upper() == "HRV"]
                elif "lastNightAvg" in e:
                    values = [e["lastNightAvg"]]
                for v in values:
                    if (x := _num(v)) is not None:
                        put(day, "hrv_overnight", x, seq)
            except _Bad:
                rep.malformed += 1

    load_files = ex.members(_LOAD_FILE)
    if not load_files:
        rep.miss("training-load file")
    for info in load_files:
        try:
            entries = _entries(ex.read_json(info))
        except _Bad:
            rep.malformed += 1
            continue
        for e in entries:
            seq += 1
            try:
                if not isinstance(e, dict):
                    raise _Bad("not an object")
                day = _day(e.get("calendarDate"))
                ts = _num(e.get("timestamp"))
                order = ts if ts is not None else float(seq)  # an entry with a timestamp beats one without
                got = {metric: _num(e.get(k)) for k, metric in _LOAD_FIELDS.items()}
                if all(v is None for v in got.values()):
                    raise _Bad("no load values")
                for metric, v in got.items():
                    if v is not None:
                        put(day, metric, v, order)
            except _Bad:
                rep.malformed += 1

    rows = [{"date": d, "metric": m, "value": v, "unit": METRICS[m]} for (d, m), (_, v) in sorted(daily.items())]
    rep.hrv_days += len({r["date"] for r in rows if r["metric"] == "hrv_overnight"})
    rep.load_days += len({r["date"] for r in rows if r["metric"] != "hrv_overnight"})
    return {
        "version": EXTRACT_VERSION,
        "parser": PARSER,
        "activities": sorted(acts.values(), key=lambda a: (a["start_utc"], a["key"])),
        "daily": rows,
    }


# ---- import -----------------------------------------------------------------------


def garmin_profiles(root: Path) -> list[str]:
    """The profile tokens with `garmin = true` in private/profiles.toml."""
    path = root / "private" / "profiles.toml"
    profiles = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {}) if path.exists() else {}
    return sorted(t for t, p in profiles.items() if isinstance(p, dict) and p.get("garmin") is True and re.fullmatch(PROFILE, t))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _order(folder: Path) -> int:
    try:
        return int((folder / ORDER).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def import_dirs(base: Path) -> list[Path]:
    """A profile's Garmin import folders, with or without their extract, oldest first (by `import_order`, then name)."""
    if not base.is_dir():
        return []
    dirs = [d for d in base.iterdir() if d.is_dir() and _IMPORT_DIR.fullmatch(d.name) and extracts.holds_import(d)]
    return sorted(dirs, key=lambda d: (_order(d), d.name))


def _sound(data: dict) -> bool:
    """Whether an extract of this version holds what `load` reads (a hand edit can leave valid JSON that doesn't)."""
    try:
        for a in data.get("activities", []):
            datetime.fromisoformat(a["start_local"])
            if not all(isinstance(a[k], str) for k in ("key", "type", "start_utc")):
                return False
            if not all(a.get(k) is None or extracts.number(a[k]) for k in ("duration_s", "moving_s", "distance_m", "training_load")):
                return False
        return all(isinstance(r["date"], str) and isinstance(r["metric"], str) and extracts.number(r["value"]) for r in data.get("daily", []))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _read_extract(folder: Path, profile: str) -> extracts.Extract:
    """The folder's extract, or why it is skipped; one from newer code refuses (`extracts.Newer`)."""
    return extracts.read(folder / EXTRACT, EXTRACT_VERSION, _sound, f"a Garmin import for profile {profile} ({folder.name})")


def _folders(root: Path) -> list[tuple[str, Path]]:
    """(profile, import folder) of every Garmin import, each profile's oldest first."""
    imports = root / "imports"
    profiles = sorted(p for p in imports.iterdir() if p.is_dir() and p.name != "phone") if imports.is_dir() else []
    return [(p.name, d) for p in profiles for d in import_dirs(p / SOURCE)]


def _repair(root: Path, rep: GarminReport) -> None:
    """Write each unreadable extract again from the zip archived beside it; what can't be is reported and left as it is.

    The folder keeps its place among the imports. The activity keys come out the same, so an activity other folders
    hold as well is still one; without the key file they wouldn't, so then nothing is written."""
    for profile, folder in _folders(root):
        try:
            got = _read_extract(folder, profile)
        except extracts.Newer as exc:
            rep.skipped_folders.append(str(exc))
            continue
        if got.state == extracts.OK:
            continue
        where = extracts.place(folder, got.state, OWN_FILES)
        if got.state in (extracts.WAITING, extracts.EMPTY, extracts.MISSING):
            rep.skipped_folders.append(where)
            continue
        try:
            zipped = extracts.original_of(folder, OWN_FILES, _sha256)
            if zipped is None:
                rep.skipped_folders.append(f"{where}: no whole original there; put the export in inbox/ again")
                continue
            if not (root / "private" / KEY_FILE).is_file():
                rep.skipped_folders.append(f"{where}: {NO_KEY}")
                continue
            with zipfile.ZipFile(zipped) as zf:
                data = extract(zf, GarminReport(), import_secret(root))
            if _keyed_otherwise(got.data, data):
                rep.skipped_folders.append(f"{where}: {OTHER_KEY}")
                continue
            atomic_write_text(folder / EXTRACT, extracts.dump(data))
        except UserError as exc:  # an unusable import key
            rep.skipped_folders.append(f"{where}: {exc}")
            continue
        except (OSError, zipfile.BadZipFile):
            rep.skipped_folders.append(f"{where}: its original couldn't be read; try again later")
            continue
        rep.repaired += 1


def _keys(data: dict) -> set[str]:
    """The activity keys an extract shows, whatever version wrote it."""
    acts = data.get("activities")
    return {a["key"] for a in acts if isinstance(a, dict) and isinstance(a.get("key"), str)} if isinstance(acts, list) else set()


def _keyed_otherwise(old: dict, new: dict) -> bool:
    """Whether two readings of one export share no activity key: the secret was replaced since the older one."""
    before, now = _keys(old), _keys(new)
    return bool(before and now and not before & now)


def _known_keys(base: Path, profile: str, skip: Path | None = None) -> set[str]:
    """Activity keys earlier imports hold (skip: a folder being redone). An older extract gives the keys it shows, so its
    activities aren't counted as new; a damaged one gives none, and the summary says the folder was skipped."""
    return {k for d in import_dirs(base) if d != skip for k in _keys(_read_extract(d, profile).data)}


def _archived(folder: Path, sha: str) -> bool:
    return (folder / EXTRACT).is_file() and any(f.is_file() and f.name not in (EXTRACT, ORDER) and _sha256(f) == sha for f in folder.iterdir())


def run_import(root: Path, today: str | None = None) -> GarminReport:
    """Import every Garmin export zip in inbox/; other zips are left for the other importers.

    First, earlier imports whose extract can't be read are written again from their archived originals (`_repair`)."""
    today = today or date.today().isoformat()
    rep = GarminReport()
    _repair(root, rep)
    inbox = root / "inbox"
    if not inbox.is_dir():
        return rep
    owners = garmin_profiles(root)
    for path in sorted(inbox.iterdir(), key=lambda p: p.name):
        name = nfc(path.name)
        if not path.is_file() or is_junk(name) or not name.lower().endswith(".zip"):
            continue
        try:
            with zipfile.ZipFile(path) as zf:
                if not _Export(zf).is_garmin:
                    continue
                sha = _sha256(path)
                if len(owners) != 1:
                    rep.unmatched += 1
                    why = "no profile has" if not owners else "more than one profile has"
                    rep.problems.append(f"{name}: a Garmin export, but {why} garmin = true in profiles.toml; left in inbox/")
                    continue
                profile = owners[0]
                base = root / "imports" / profile / SOURCE
                existing = next((d for d in sorted(base.glob(f"*-{sha[:8]}")) if d.is_dir()), None) if base.is_dir() else None
                held: dict = {}
                state = extracts.OK  # of the folder this same export already has
                if existing is not None and (existing / EXTRACT).is_file():
                    archived = _archived(existing, sha)
                    try:
                        got = _read_extract(existing, profile)
                        state, held = got.state, got.data
                    except extracts.Newer:
                        if not archived:
                            raise  # only its original is missing, and newer code's extract isn't ours to write over
                    if state == extracts.WAITING and not archived:
                        raise OSError("the extract to replace can't be opened")
                if existing is not None and state in (extracts.OK, extracts.WAITING) and _archived(existing, sha):
                    rep.already += 1
                    drop = True
                else:
                    drop = False
                    if not (root / "private" / KEY_FILE).is_file() and _folders(root):
                        # a new key here would also be used to repair older folders, and their activities would count twice
                        rep.problems.append(f"{name}: {NO_KEY}; left in inbox/")
                        continue
                    known = _known_keys(base, profile, skip=existing)
                    data = extract(zf, rep, import_secret(root))
                    if _keyed_otherwise(held, data):
                        rep.problems.append(f"{name}: {OTHER_KEY}; left in inbox/")
                        continue
        except zipfile.BadZipFile:
            continue  # not a zip at all: not ours
        except OSError:
            rep.problems.append(f"{name}: not readable yet; left in inbox/ for the next run")
            continue
        if drop:
            try:
                path.unlink()  # an identical copy is already archived: nothing is lost
            except OSError:
                rep.problems.append(f"{name}: could not be removed from inbox/; left there for the next run")
            continue
        dest = existing or base / f"{today}-{sha[:8]}"
        dest.mkdir(parents=True, exist_ok=True)
        others = [d for d in import_dirs(base) if d != dest]
        atomic_write_text(dest / EXTRACT, extracts.dump(data))
        if _order(dest) == 0:  # a folder an interrupted run left keeps its place among the imports
            atomic_write_text(dest / ORDER, f"{max((_order(d) for d in others), default=0) + 1}\n")
        rep.skipped_folders = [s for s in rep.skipped_folders if dest.name not in s]  # readable again
        target = dest / name
        n = 1
        while target.exists():
            target = dest / f"{path.stem} ({n}){path.suffix}"
            n += 1
        try:
            if _archived(dest, sha):
                path.unlink()  # only the extract was missing: the original is already there
            else:
                shutil.move(path, target)
        except OSError:
            rep.problems.append(f"{name}: could not be moved out of inbox/; left there for the next run")
            continue
        rep.imported += 1
        rep.activities += len(data["activities"])
        rep.new_activities += sum(1 for a in data["activities"] if a["key"] not in known)
    return rep


# ---- cache ------------------------------------------------------------------------


def load(conn: sqlite3.Connection, root: Path, ids: dict[str, int], skipped: list[str] | None = None) -> dict[str, int]:
    """Load every profile's Garmin extracts into the cache, the newest import winning; returns row counts.

    A folder whose extract is older or damaged is left out and its place added to `skipped`; one from newer code refuses."""
    acts: dict[tuple[str, str], tuple[dict, str]] = {}
    daily: dict[tuple[str, str, str], tuple[dict, str]] = {}
    for profile, d in _folders(root):
        if profile not in ids:
            raise UserError(f"imports/ holds a Garmin export for profile {profile}, which profiles.toml doesn't list")
        got = _read_extract(d, profile)
        if got.state != extracts.OK:
            if skipped is not None:
                skipped.append(extracts.place(d, got.state, OWN_FILES))
            continue
        for a in got.data.get("activities", []):
            acts[(profile, a["key"])] = (a, d.name)
        for r in got.data.get("daily", []):
            daily[(profile, r["date"], r["metric"])] = (r, d.name)
    for (profile, key), (a, folder) in sorted(acts.items()):
        local = datetime.fromisoformat(a["start_local"])
        conn.execute(
            "INSERT INTO garmin_activities (profile_id, activity_key, activity_type, start_utc, start_local, local_date, iso_week, "
            "duration_s, moving_s, distance_m, pace_s_per_km, training_load, source_file) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ids[profile], key, allowed_type(a["type"]), a["start_utc"], a["start_local"], local.date().isoformat(), iso_week(local.date()),
             a.get("duration_s"), a.get("moving_s"), a.get("distance_m"), pace(a.get("duration_s"), a.get("distance_m")),
             a.get("training_load"), f"{SOURCE}/{folder}"),
        )
    for (profile, day, metric), (r, folder) in sorted(daily.items()):
        conn.execute(
            "INSERT INTO biometrics_daily (profile_id, date, source, metric, value, unit, source_file) VALUES (?,?,?,?,?,?,?)",
            (ids[profile], day, SOURCE, metric, r["value"], r.get("unit"), f"{SOURCE}/{folder}"),
        )
    return {"garmin_activities": len(acts), "biometrics_daily": len(daily)}


def summary(rep: GarminReport) -> str:
    line = (
        f"Garmin: {rep.imported} export(s) imported, {rep.activities} activit(ies) ({rep.new_activities} new), "
        f"{rep.hrv_days} HRV day(s), {rep.load_days} training-load day(s); {rep.malformed} malformed record(s) skipped. "
        f"{rep.already} already imported, {rep.unmatched} not matched to a profile."
    )
    if rep.missing:
        line += " Not in the export: " + ", ".join(f"{k} ({n})" for k, n in sorted(rep.missing.items())) + "."
    if rep.skipped_folders and rep.new_activities:
        line += " The new count may include activities a skipped folder also holds; they count once in the database."
    return line + extracts.summary(rep.repaired, rep.skipped_folders)
