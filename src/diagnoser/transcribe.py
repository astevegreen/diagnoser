"""Transcribers, and the extraction cache keyed by file hash and prompt version (PLAN §3, §6 M1).

`Transcriber` is the protocol `extract` calls. Two implementations:

- `FakeTranscriber` replays recorded JSON replies, keyed by the document's
  sha256. Tests and `serve --fixtures` use it; it never opens a socket.
- `GeminiTranscriber` calls Gemini through `google-genai`, inline only
  (PLAN §3, §4.6): page images and text go in the request body, with no File
  API upload, no context caching (`cached_content`) and no tools, so no
  grounding. The key comes from `keyring` (keystore.py) and is never printed.
  Tests can't reach it: `tests/conftest.py` replaces `_make_client` with one
  that fails, and a test hands in its own fake client instead.

The cache lives in the staging file, `staging/<profile>/<doc_id>.json`, as the
plan's storage table says, so review resumes on either machine and a second
machine never pays for the same extraction. A cached reply is reused only
when the file hash, the prompt version, the model and the image resolution all match.

A paid reply that can't be used (it breaks the contract, isn't JSON, or was cut
off at the output limit) is kept too, under `transcripts["rejected:<slot>"]`
with the same key and the reason, so the cost is paid once: `extract --all`
skips the document, and only naming its doc_id sends it again. A rerun tries
the kept reply first, in case this build's checks now accept it.

A Gemini call has a timeout that grows with the pages it sends, and the SDK
makes exactly one attempt: its own retry always re-sends after a timeout, and
Gemini may have finished (and billed) that request. `GeminiTranscriber` tries
again itself only on HTTP 500 or 503, up to `ATTEMPTS` in all, and turns every
API failure into a `GeminiError` named by its status code, so `extract` can
stop the run on a rejected key (401, 403) or a used-up quota (429).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from diagnoser.config import same_model
from diagnoser.contract import (
    AUTHOR_LINES, PROMPT, PROMPT_VERSION, TEXT_PROMPT, TEXT_PROMPT_VERSION, Extraction, TextExtraction, validate, validate_text,
)
from diagnoser.errors import UserError
from diagnoser.inventory import is_deleted
from diagnoser.paths import atomic_write_text

DEFAULT_MODEL = "gemini-4-hydrogen"  # owner, 8 Dec 2026: both passes; a poor page is re-sent at a higher resolution
READER = "gemini"  # how a reading, and a pass of the reading test, names this service
SECOND_READER_SLOT = "second_reader"  # another model's reply for auto-read; "second" is this model's own look at poor pages
REJECTED = "rejected:"  # the prefix of a kept, unusable reply's slot in the staging file's transcripts
TOO_LONG = "this document is too long for one request: split it"



def second_model(cfg, first: str | None = DEFAULT_MODEL) -> str:
    """The owner's second reading model, or "" when there is none, or it is the first one under any name (`same_model`):
    a model can't vouch for itself."""
    name = getattr(cfg, "second_model", "") or ""
    return "" if same_model(name, first) else name


class RejectedReply(UserError):
    """A paid reply that can't be used. `raw` is its text (None when there was none), kept in the staging file."""

    def __init__(self, message: str, raw: str | None = None):
        super().__init__(message)
        self.raw = raw


# ---- Gemini's failures, by status code ------------------------------------------------

KEY_CODES = (401, 403)  # the key is wrong, revoked or not allowed this model: every call would fail
_KEY_WORDS = re.compile(r"API_KEY_INVALID|api key (?:not valid|expired)", re.IGNORECASE)  # a key Gemini doesn't know gets a 400, told by its words
QUOTA_CODE = 429  # the quota is used up, for a minute or for the day: every call would fail until it resets
TIMEOUT_CODE = 504  # the time ran out at Gemini's end: a timeout like any other, and never sent again
RETRY_CODES = (500, 503)  # Gemini's own trouble: worth another attempt
ATTEMPTS = 3  # a call that gets 500 or 503 is sent at most this many times in all
RETRY_DELAYS = (5.0, 15.0)  # seconds before the second and the third attempt
TIMEOUT_BASE = 120  # seconds for any call: the prompt, the schema and a short reply
# Seconds more per page: a page's reply is about 900 output tokens at 5-15 s, longer with thinking or an ULTRA_HIGH image.
TIMEOUT_PER_PAGE = 60
TIMEOUT_MAX = 1800
TEXT_LINES_PER_PAGE = 60  # a text document's lines are counted as pages of this many

KEY_REJECTED = "key rejected"
QUOTA_REACHED = "quota reached"
UNAVAILABLE = "Gemini unavailable, try later"
TIMED_OUT = "Gemini didn't answer in time; not sent again, as it may have finished and been billed; run it again by doc_id"
UNREACHABLE = "Gemini unreachable (network); try later"
CUT_OFF = "the connection to Gemini broke off; not sent again, as it may have finished and been billed; run it again by doc_id"


class GeminiError(UserError):
    """A Gemini call that failed with no reply. `stops` says every later call would fail the same way.

    The message is the same for every document a failure hits (the status code, never a log name),
    so `extract` groups them. `kind` is KEY_REJECTED, QUOTA_REACHED, UNAVAILABLE, or "timeout",
    "network" or "request"; `code` is the HTTP status when there was one."""

    def __init__(self, message: str, kind: str, code: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.model = ""  # which reader of a pair it was, once somebody has said

    @property
    def stops(self) -> bool:
        return self.kind in (KEY_REJECTED, QUOTA_REACHED)

    @property
    def unavailable(self) -> bool:
        """Gemini's own trouble (500/503 after the retries, a timeout or 504, the network): three in a row stop the run."""
        return self.kind in (UNAVAILABLE, "timeout", "network")


class Cancelled(Exception):
    """The owner cancelled while a call waited to be tried again; the document is left waiting."""


def timeout_seconds(request: "TranscribeRequest") -> int:
    """How long one call may take: a base, plus a share per page sent (a text document's lines counted as pages)."""
    if request.text is not None:
        units = request.text.count("\n") // TEXT_LINES_PER_PAGE + 1
    else:
        units = max(1, len(request.pages))
    return min(TIMEOUT_MAX, TIMEOUT_BASE + TIMEOUT_PER_PAGE * units)


def _is_httpx(exc: BaseException, name: str) -> bool:
    """Whether it is httpx's exception of that name, or a kind of it."""
    return any(c.__name__ == name and c.__module__.startswith("httpx") for c in type(exc).__mro__)


def gemini_error(exc: BaseException, tries: int = 1) -> GeminiError | None:
    """The `GeminiError` for an exception from a Gemini call, or None when it isn't an API or network failure."""
    from google.genai import errors

    if isinstance(exc, errors.APIError):
        code = exc.code if isinstance(exc.code, int) else None
        if code in KEY_CODES or (code == 400 and _KEY_WORDS.search(str(exc))):
            return GeminiError(f"Gemini: {KEY_REJECTED} (HTTP {code})", KEY_REJECTED, code)
        if code == QUOTA_CODE:
            return GeminiError(f"Gemini: {QUOTA_REACHED} (HTTP {code})", QUOTA_REACHED, code)
        if code in RETRY_CODES:
            return GeminiError(f"{UNAVAILABLE} (HTTP {code}, {tries} tries)", UNAVAILABLE, code)
        if code == TIMEOUT_CODE:
            return GeminiError(TIMED_OUT, "timeout", code)
        return GeminiError(f"Gemini refused the request (HTTP {code}); run it again by doc_id", "request", code)
    if _is_httpx(exc, "TimeoutException"):
        return GeminiError(TIMED_OUT, "timeout")
    if _is_httpx(exc, "ConnectError"):  # nothing was sent
        return GeminiError(UNREACHABLE, "network")
    if _is_httpx(exc, "TransportError"):  # cut off while sending or while waiting for the reply
        return GeminiError(CUT_OFF, "network")
    return None


@dataclass(frozen=True)
class PageInput:
    page: int  # 1-based
    image: bytes | None  # None: only the text is sent, for a digital page of a personal document (sending.py)
    text_layer: str | None = None
    mime: str = "image/png"  # a scan page goes as JPEG (extract.py)


@dataclass(frozen=True)
class TranscribeRequest:
    sha256: str
    pages: tuple[PageInput, ...]
    prompt_version: str = PROMPT_VERSION
    hint: str | None = None  # an extra instruction, such as "second pass of a poor page"
    text: str | None = None  # a text document's numbered, masked lines, sent alone (PLAN §6.4 route B)
    converter: str | None = None  # the version of what made `text`; part of the cache key
    # A google-genai PartMediaResolutionLevel for every page image; None keeps the model's default. Part of the cache key.
    media_resolution: str | None = None
    # For a personal document: who wrote it, and the mark of what the owner approved. Part of the cache key.
    author: str | None = None
    approved: str | None = None
    # Called right before every request, with `sent=True` before one that is tried again; what it raises stops it. No part
    # of what is asked, so of no key either.
    before: Callable[..., None] | None = field(default=None, compare=False, repr=False)

    @property
    def expected_version(self) -> str:
        return TEXT_PROMPT_VERSION if self.text is not None else PROMPT_VERSION


class Transcriber(Protocol):
    model: str

    def transcribe(self, request: TranscribeRequest) -> dict:
        """The raw JSON reply for one document. Callers validate it with `contract.validate`."""
        ...


@dataclass
class FakeTranscriber:
    """Replays recorded replies by document sha256; records every request it gets."""

    replies: dict[str, dict]
    model: str = "fake"
    calls: list[TranscribeRequest] = field(default_factory=list)
    usage: list[dict[str, int]] = field(default_factory=list)  # token counts per call; the fake reports none

    @classmethod
    def from_folder(cls, folder: Path, model: str = "fake") -> "FakeTranscriber":
        """Recordings named `<sha256>.json`."""
        return cls({p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))}, model)

    def transcribe(self, request: TranscribeRequest) -> dict:
        self.calls.append(request)
        if request.sha256 not in self.replies:
            raise UserError(f"the fake transcriber has no recording for document {request.sha256[:16]}")
        return json.loads(json.dumps(self.replies[request.sha256]))


def http_options(timeout_s: int | None = None):
    """google-genai's HTTP options: one attempt only (its retry re-sends after a timeout), and the timeout in milliseconds."""
    from google.genai import types

    return types.HttpOptions(
        timeout=timeout_s * 1000 if timeout_s else None, retry_options=types.HttpRetryOptions(attempts=1)
    )


def _make_client(api_key: str):
    from google import genai

    return genai.Client(api_key=api_key, http_options=http_options())


def _count(meta, name: str) -> int:
    value = getattr(meta, name, None)
    return value if isinstance(value, int) else 0


class GeminiTranscriber:
    def __init__(self, model: str = DEFAULT_MODEL, client=None, sleep=None):
        self.model = model
        self._client = client
        self._sleep = sleep  # tests hand in one that doesn't wait
        self.cancel = None  # a threading.Event `extract` sets: checked between attempts
        self.usage: list[dict[str, int]] = []  # token counts per call, read by `extract` for its log
        self.answered_by = ""  # the model version Gemini says wrote the last reply

    def _get_client(self):
        if self._client is None:
            from diagnoser import keystore

            key = keystore.get_gemini_key()
            if not key:
                raise UserError("no Gemini API key is stored; the owner runs `uv run diagnoser set-gemini-key` in their own terminal")
            self._client = _make_client(key)
        return self._client

    def prepare(self) -> None:
        """Everything a request needs besides itself; a UserError when there is no key."""
        self._get_client()

    def config(self, text: bool = False, timeout_s: int | None = None):
        from google.genai import types

        # Inline only: no tools (no grounding), no cached_content, no File API.
        return types.GenerateContentConfig(
            system_instruction=TEXT_PROMPT if text else PROMPT,
            response_mime_type="application/json",
            response_schema=TextExtraction if text else Extraction,
            temperature=0,
            # No max_output_tokens: the model's own maximum applies. A reply cut off there says
            # finish_reason MAX_TOKENS, which `transcribe` reads as "too long", not "not JSON".
            http_options=http_options(timeout_s),
        )

    def contents(self, request: TranscribeRequest) -> list:
        from google.genai import types

        wrote = types.Part.from_text(text=AUTHOR_LINES[request.author or "provider"])
        if request.text is not None:  # route B: the numbered lines alone, no image
            return [wrote, types.Part.from_text(text="The document's lines, numbered:\n" + request.text)]
        resolution = types.PartMediaResolution(level=request.media_resolution) if request.media_resolution else None
        parts = [wrote]
        for p in request.pages:
            if p.image is None:
                parts.append(types.Part.from_text(text=f"Page {p.page}, its text layer only (no image is given):\n{p.text_layer or ''}"))
                continue
            parts.append(types.Part.from_text(text=f"Page {p.page}."))
            parts.append(types.Part.from_bytes(data=p.image, mime_type=p.mime, media_resolution=resolution))
            if p.text_layer:
                parts.append(types.Part.from_text(text=f"Text layer of page {p.page}:\n{p.text_layer}"))
        if request.hint:
            parts.append(types.Part.from_text(text=request.hint))
        return parts

    def _pause(self, seconds: float) -> None:
        if self._sleep is not None:
            self._sleep(seconds)
        elif self.cancel is not None:
            self.cancel.wait(seconds)  # wakes at once on cancel
        else:
            time.sleep(seconds)

    def _cancelled(self) -> bool:
        return self.cancel is not None and self.cancel.is_set()

    def _send(self, request: TranscribeRequest):
        """One call, tried again only on HTTP 500 or 503; any API or network failure becomes a `GeminiError`.

        A timeout or a connection that broke off is never tried again: Gemini may have finished the request and billed it."""
        client = self._get_client()
        contents = self.contents(request)
        config = self.config(request.text is not None, timeout_seconds(request))
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return client.models.generate_content(model=self.model, contents=contents, config=config)
            except Exception as exc:
                err = gemini_error(exc, attempt)
                if err is None:
                    raise
                if err.code not in RETRY_CODES or attempt == ATTEMPTS:
                    raise err from exc
            if self._cancelled():
                raise Cancelled()
            self._pause(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS)) - 1])
            if self._cancelled():
                raise Cancelled()
            if request.before is not None:
                request.before(sent=True)
        raise AssertionError("unreachable")  # pragma: no cover

    def transcribe(self, request: TranscribeRequest) -> dict:
        if request.prompt_version != request.expected_version:
            raise UserError(f"this build sends prompt {request.expected_version}, not {request.prompt_version}")
        self.answered_by = ""
        resp = self._send(request)
        self.answered_by = str(getattr(resp, "model_version", None) or "")[:100]
        meta = getattr(resp, "usage_metadata", None)
        self.usage.append({
            "prompt": _count(meta, "prompt_token_count"),
            "output": _count(meta, "candidates_token_count"),
            "thinking": _count(meta, "thoughts_token_count"),
        })
        candidates = getattr(resp, "candidates", None) or []
        finish = getattr(candidates[0], "finish_reason", None) if candidates else None
        finish = str(getattr(finish, "value", finish) or "")
        text = getattr(resp, "text", None)
        if finish == "MAX_TOKENS":
            raise RejectedReply(TOO_LONG, text)
        if finish not in ("", "STOP", "FINISH_REASON_UNSPECIFIED"):
            raise RejectedReply(f"Gemini stopped before the reply was done ({finish})", text)
        try:
            return json.loads(text)
        except (TypeError, json.JSONDecodeError):
            raise RejectedReply("Gemini's reply wasn't JSON", text) from None


# ---- the cache ----------------------------------------------------------------------


def _key(request: TranscribeRequest, model: str, pages: list[int] | None) -> dict:
    """What a cached reply was asked with: the file hash, prompt version, model, pages, converter and resolution, and
    for a personal document its author and what was approved. A clinic's keeps the key it had before authors."""
    return {"sha256": request.sha256, "prompt_version": request.prompt_version, "model": model} | (
        {"pages": pages} if pages is not None else {}
    ) | ({"converter": request.converter} if request.converter else {}) | (
        {"media_resolution": request.media_resolution} if request.media_resolution else {}
    ) | ({"author": request.author, "approved": request.approved} if request.approved else {})


def _matches(entry, key: dict) -> bool:
    fields = ("sha256", "prompt_version", "model", "pages", "converter", "media_resolution", "author", "approved")
    return isinstance(entry, dict) and all(entry.get(f) == key.get(f) for f in fields)


def _cached(staging: dict, request: TranscribeRequest, model: str, slot: str, pages: list[int] | None) -> dict | None:
    entry = staging.get("transcripts", {}).get(slot)
    return entry["reply"] if _matches(entry, _key(request, model, pages)) else None


def one_model(first: tuple[str, str], second: tuple[str, str]) -> bool:
    """Whether two readings came from one model, each given as the name asked for and the version Gemini says answered."""
    return any(same_model(a, b) for a in first for b in second)


def read_by_one_model(staging_path: Path) -> bool:
    """`one_model` for a document's kept replies: the first reading's and the second model's."""
    kept = json.loads(staging_path.read_text(encoding="utf-8")).get("transcripts", {})
    entries = (kept.get("main") or {}, kept.get(SECOND_READER_SLOT) or {})  # gone if the file was deleted meanwhile: nothing then counts
    first, second = ((e.get("model") or "", e.get("model_version") or "") for e in entries)
    return one_model(first, second)


def has_reply(staging: dict, request: TranscribeRequest, model: str) -> bool:
    """Whether the first pass of this request would come from the cache."""
    return _cached(staging, request, model, "main", None) is not None


def _write(staging_path: Path, staging: dict) -> None:
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(staging_path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def rejected_slots(staging: dict, sha256: str, prompt_versions: tuple[str, ...], model: str, approved: str | None = None) -> list[str]:
    """The passes whose kept reply was refused, for this file, model, approval and a prompt this build still sends."""
    return sorted(
        slot.removeprefix(REJECTED)
        for slot, entry in staging.get("transcripts", {}).items()
        if slot.startswith(REJECTED) and isinstance(entry, dict)
        and entry.get("sha256") == sha256 and entry.get("prompt_version") in prompt_versions and entry.get("model") == model
        and entry.get("approved") == approved
    )


def transcribe_cached(
    transcriber: Transcriber, request: TranscribeRequest, staging_path: Path, slot: str = "main", pages: list[int] | None = None
) -> tuple[Extraction | TextExtraction, bool]:
    """The validated extraction for a document, from the staging file's cache or the transcriber.

    `slot` names the pass ("main", "second" for a poor page extracted twice, or
    SECOND_READER_SLOT for another model's reading);
    `pages` names the pages a partial pass sent, and is part of its cache key.
    The request's `before` is called right before it goes out, never for a kept reply.
    Returns the extraction and whether it came from the cache. Other keys in the
    staging file (checks, review progress) are kept.

    A reply that can't be used is kept under `rejected:<slot>` with its key and
    the reason, and a `UserError` says it was paid for. The next call (the owner
    naming the doc_id) first re-checks a kept reply with the same key, and sends
    the request again only if it still doesn't fit.
    """
    check = validate_text if request.text is not None else validate
    staging = json.loads(staging_path.read_text(encoding="utf-8")) if staging_path.exists() else {}
    reply = _cached(staging, request, transcriber.model, slot, pages)
    if reply is not None:
        return check(reply), True
    transcripts = staging.get("transcripts", {})
    key = _key(request, transcriber.model, pages)
    kept = transcripts.get(REJECTED + slot)
    if _matches(kept, key) and isinstance(kept.get("reply"), dict):
        try:
            extraction = check(kept["reply"])
        except UserError:
            pass
        else:  # this build accepts what it refused before: no second payment
            _keep(staging_path, staging, slot, key | _version(kept.get("model_version")) | {"reply": kept["reply"]}, drop=REJECTED + slot)
            return extraction, True
    if (prepare := getattr(transcriber, "prepare", None)) is not None:
        prepare()  # what stops it before anything goes, such as no key: `before` writes down that a request goes
    if request.before is not None:
        request.before()
    try:
        reply = transcriber.transcribe(request)
        extraction = check(reply)
    except RejectedReply as exc:
        _reject(staging_path, staging, slot, key | _answered(transcriber), exc.raw, str(exc))
        raise UserError(f"{exc} (Gemini was paid once; the reply is kept; name the doc_id to send it again)") from None
    except UserError as exc:
        if reply is None:  # the transcriber refused before sending: nothing was paid
            raise
        _reject(staging_path, staging, slot, key | _answered(transcriber), reply, str(exc))
        raise UserError("Gemini was paid once; its reply didn't fit the contract (kept; name the doc_id to send it again)") from None
    _keep(staging_path, staging, slot, key | _answered(transcriber) | {"reply": reply}, drop=REJECTED + slot)
    return extraction, False


def _version(version: str | None) -> dict:
    """What is kept beside a reply about who wrote it. It isn't part of the reply's key: nobody asks for a version."""
    return {"model_version": version} if version else {}


def _answered(transcriber: Transcriber) -> dict:
    return _version(getattr(transcriber, "answered_by", ""))


def _reject(staging_path: Path, staging: dict, slot: str, key: dict, reply, error: str) -> None:
    _keep(staging_path, staging, REJECTED + slot, key | {"reply": reply, "error": error})


def _keep(staging_path: Path, staging: dict, slot: str, entry: dict, drop: str | None = None) -> None:
    """Add one transcript to the staging file as it is now: the owner may have saved a draft while Gemini read.
    `staging`, as it was before the call, stands in only when the file can't be read any more. A paper that was deleted
    for good meanwhile keeps nothing, not even a reply that was paid for."""
    if staging_path.parent.parent.name == "staging" and is_deleted(staging_path.parents[2], staging_path.stem):
        raise UserError("it was deleted for good while it was being read, so nothing of it was kept")
    try:
        now = json.loads(staging_path.read_text(encoding="utf-8")) if staging_path.exists() else {}
    except (OSError, ValueError):
        now = staging
    transcripts = now.setdefault("transcripts", {})
    transcripts[slot] = entry
    if drop is not None:
        transcripts.pop(drop, None)
    _write(staging_path, now)
