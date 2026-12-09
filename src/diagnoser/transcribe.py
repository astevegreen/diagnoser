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


class GeminiTranscriber:
    def __init__(self, model: str = DEFAULT_MODEL, client=None):
        self.model = model
        self._client = client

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
        try:
            return json.loads(resp.text)
        except (TypeError, json.JSONDecodeError):
            raise UserError("Gemini's reply wasn't JSON") from None


# ---- the cache ----------------------------------------------------------------------


def _cached(staging: dict, request: TranscribeRequest, model: str, slot: str, pages: list[int] | None) -> dict | None:
    entry = staging.get("transcripts", {}).get(slot)
    if (
        entry
        and entry.get("sha256") == request.sha256
        and entry.get("prompt_version") == request.prompt_version
        and entry.get("model") == model
        and entry.get("pages") == pages
        and entry.get("converter") == request.converter
        and entry.get("media_resolution") == request.media_resolution
    ):
        return entry["reply"]
    return None


def transcribe_cached(
    transcriber: Transcriber, request: TranscribeRequest, staging_path: Path, slot: str = "main", pages: list[int] | None = None
) -> tuple[Extraction | TextExtraction, bool]:
    """The validated extraction for a document, from the staging file's cache or the transcriber.

    `slot` names the pass ("main", or "second" for a poor page extracted twice);
    `pages` names the pages a partial pass sent, and is part of its cache key.
    Returns the extraction and whether it came from the cache. Other keys in the
    staging file (checks, review progress) are kept.
    """
    check = validate_text if request.text is not None else validate
    staging = json.loads(staging_path.read_text(encoding="utf-8")) if staging_path.exists() else {}
    reply = _cached(staging, request, transcriber.model, slot, pages)
    if reply is not None:
        return check(reply), True
    reply = transcriber.transcribe(request)
    extraction = check(reply)
    staging.setdefault("transcripts", {})[slot] = {
        "sha256": request.sha256,
        "prompt_version": request.prompt_version,
        "model": transcriber.model,
        "reply": reply,
    } | ({"pages": pages} if pages is not None else {}) | ({"converter": request.converter} if request.converter else {}) | (
        {"media_resolution": request.media_resolution} if request.media_resolution else {}
    )
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(staging_path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return extraction, False
