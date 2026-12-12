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
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from diagnoser.contract import (
    PROMPT, PROMPT_VERSION, TEXT_PROMPT, TEXT_PROMPT_VERSION, Extraction, TextExtraction, validate, validate_text,
)
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text

DEFAULT_MODEL = "gemini-4-hydrogen"  # owner, 8 Dec 2026: both passes; a poor page is re-sent at a higher resolution
# The most a reply may spend (thinking included). Gemini's documented ceiling, set so a runaway reply stops
# there and reads as "too long" rather than "not JSON"; lower it only with the owner's cost estimate.
MAX_OUTPUT_TOKENS = 65536
REJECTED = "rejected:"  # the prefix of a kept, unusable reply's slot in the staging file's transcripts
TOO_LONG = "this document is too long for one request: split it"


class RejectedReply(UserError):
    """A paid reply that can't be used. `raw` is its text (None when there was none), kept in the staging file."""

    def __init__(self, message: str, raw: str | None = None):
        super().__init__(message)
        self.raw = raw


@dataclass(frozen=True)
class PageInput:
    page: int  # 1-based
    image_png: bytes
    text_layer: str | None = None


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


def _make_client(api_key: str):
    from google import genai

    return genai.Client(api_key=api_key)


def _count(meta, name: str) -> int:
    value = getattr(meta, name, None)
    return value if isinstance(value, int) else 0


class GeminiTranscriber:
    def __init__(self, model: str = DEFAULT_MODEL, client=None):
        self.model = model
        self._client = client
        self.usage: list[dict[str, int]] = []  # token counts per call, read by `extract` for its log

    def _get_client(self):
        if self._client is None:
            from diagnoser import keystore

            key = keystore.get_gemini_key()
            if not key:
                raise UserError("no Gemini API key is stored; the owner runs `uv run diagnoser set-gemini-key` in their own terminal")
            self._client = _make_client(key)
        return self._client

    def config(self, text: bool = False):
        from google.genai import types

        # Inline only: no tools (no grounding), no cached_content, no File API.
        return types.GenerateContentConfig(
            system_instruction=TEXT_PROMPT if text else PROMPT,
            response_mime_type="application/json",
            response_schema=TextExtraction if text else Extraction,
            temperature=0,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )

    def contents(self, request: TranscribeRequest) -> list:
        from google.genai import types

        if request.text is not None:  # route B: the numbered lines alone, no image
            return [types.Part.from_text(text="The document's lines, numbered:\n" + request.text)]
        resolution = types.PartMediaResolution(level=request.media_resolution) if request.media_resolution else None
        parts = []
        for p in request.pages:
            parts.append(types.Part.from_text(text=f"Page {p.page}."))
            parts.append(types.Part.from_bytes(data=p.image_png, mime_type="image/png", media_resolution=resolution))
            if p.text_layer:
                parts.append(types.Part.from_text(text=f"Text layer of page {p.page}:\n{p.text_layer}"))
        if request.hint:
            parts.append(types.Part.from_text(text=request.hint))
        return parts

    def transcribe(self, request: TranscribeRequest) -> dict:
        if request.prompt_version != request.expected_version:
            raise UserError(f"this build sends prompt {request.expected_version}, not {request.prompt_version}")
        resp = self._get_client().models.generate_content(
            model=self.model, contents=self.contents(request), config=self.config(request.text is not None)
        )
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
    """What a cached reply was asked with: the file hash, prompt version, model, pages, converter and resolution."""
    return {"sha256": request.sha256, "prompt_version": request.prompt_version, "model": model} | (
        {"pages": pages} if pages is not None else {}
    ) | ({"converter": request.converter} if request.converter else {}) | (
        {"media_resolution": request.media_resolution} if request.media_resolution else {}
    )


def _matches(entry, key: dict) -> bool:
    fields = ("sha256", "prompt_version", "model", "pages", "converter", "media_resolution")
    return isinstance(entry, dict) and all(entry.get(f) == key.get(f) for f in fields)


def _cached(staging: dict, request: TranscribeRequest, model: str, slot: str, pages: list[int] | None) -> dict | None:
    entry = staging.get("transcripts", {}).get(slot)
    return entry["reply"] if _matches(entry, _key(request, model, pages)) else None


def _write(staging_path: Path, staging: dict) -> None:
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(staging_path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def rejected_slots(staging: dict, sha256: str, prompt_versions: tuple[str, ...]) -> list[str]:
    """The passes whose kept reply was refused, for this file and a prompt this build still sends."""
    return sorted(
        slot.removeprefix(REJECTED)
        for slot, entry in staging.get("transcripts", {}).items()
        if slot.startswith(REJECTED) and isinstance(entry, dict)
        and entry.get("sha256") == sha256 and entry.get("prompt_version") in prompt_versions
    )


def transcribe_cached(
    transcriber: Transcriber, request: TranscribeRequest, staging_path: Path, slot: str = "main", pages: list[int] | None = None
) -> tuple[Extraction | TextExtraction, bool]:
    """The validated extraction for a document, from the staging file's cache or the transcriber.

    `slot` names the pass ("main", or "second" for a poor page extracted twice);
    `pages` names the pages a partial pass sent, and is part of its cache key.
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
    transcripts = staging.setdefault("transcripts", {})
    key = _key(request, transcriber.model, pages)
    kept = transcripts.get(REJECTED + slot)
    if _matches(kept, key) and isinstance(kept.get("reply"), dict):
        try:
            extraction = check(kept["reply"])
        except UserError:
            pass
        else:  # this build accepts what it refused before: no second payment
            transcripts[slot] = key | {"reply": kept["reply"]}
            transcripts.pop(REJECTED + slot)
            _write(staging_path, staging)
            return extraction, True
    try:
        reply = transcriber.transcribe(request)
        extraction = check(reply)
    except RejectedReply as exc:
        _reject(staging_path, staging, slot, key, exc.raw, str(exc))
        raise UserError(f"{exc} (Gemini was paid once; the reply is kept; name the doc_id to send it again)") from None
    except UserError as exc:
        if reply is None:  # the transcriber refused before sending: nothing was paid
            raise
        _reject(staging_path, staging, slot, key, reply, str(exc))
        raise UserError("Gemini was paid once; its reply didn't fit the contract (kept; name the doc_id to send it again)") from None
    transcripts[slot] = key | {"reply": reply}
    transcripts.pop(REJECTED + slot, None)
    _write(staging_path, staging)
    return extraction, False


def _reject(staging_path: Path, staging: dict, slot: str, key: dict, reply, error: str) -> None:
    staging["transcripts"][REJECTED + slot] = key | {"reply": reply, "error": error}
    _write(staging_path, staging)
