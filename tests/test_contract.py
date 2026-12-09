"""The extraction contract, the transcribers and the cache (PLAN §3, §4.6, §6 M1)."""

import json
import socket
from types import SimpleNamespace

import pytest

from diagnoser import contract, keystore, transcribe
from diagnoser.contract import PROMPT_VERSION, Extraction, validate
from diagnoser.errors import UserError
from diagnoser.transcribe import FakeTranscriber, GeminiTranscriber, PageInput, TranscribeRequest, transcribe_cached

# Pinned: change the prompt or the schema, bump PROMPT_VERSION, then update both lines.
# A failure after only a dependency update (pydantic renders the same schema differently)
# means re-pin under the same version: what Gemini is asked hasn't changed, and a bump
# would pay to re-extract every document.
PINNED = {"extract-2": "c46cab77759997227762199de7554bb499f5619daea7b6133908d67df1bb31a2"}

SHA = "ab" * 32
REPLY = {
    "doc_type": "lab_report",
    "doc_date": "2025-03-14",
    "lab_results": [
        {"page": 1, "analyte": "Hemoglobin A1c", "value": "5.4", "unit": "%", "ref_range": "4.0-5.6"},
        {"page": 1, "analyte": "C reactive protein", "value": "<0.5", "unit": "mg/L", "ref_range": "<5.0"},
    ],
    "follow_ups": [{"page": 1, "text": "Repeat in 3 months"}],
}


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test opened a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _request(sha=SHA):
    return TranscribeRequest(sha256=sha, pages=(PageInput(1, b"\x89PNG fake", "Hemoglobin A1c 5.4 %"),))


def test_the_prompt_and_schema_are_pinned_to_the_version():
    assert PINNED.get(PROMPT_VERSION) == contract.contract_hash(), "the prompt or schema changed: bump PROMPT_VERSION and re-pin"


def test_values_stay_strings_and_comparators_survive():
    ex = validate(REPLY)
    assert ex.lab_results[1].value == "<0.5"
    assert ex.med_mentions == []


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(patient_name="x"),
        lambda r: r["lab_results"][0].update(mrn="x"),
        lambda r: r["lab_results"][0].update(page=0),
        lambda r: r["lab_results"][0].pop("value"),
        lambda r: r.pop("doc_type"),
    ],
)
def test_a_reply_off_the_contract_is_refused_without_its_values(change):
    reply = json.loads(json.dumps(REPLY))
    change(reply)
    reply["lab_results"][1]["analyte"] = "Quillon planted"
    with pytest.raises(UserError) as exc:
        validate(reply)
    assert "Quillon" not in str(exc.value) and "5.4" not in str(exc.value)


def test_cache_hit_needs_the_same_hash_prompt_and_model(tmp_path, no_network):
    staging = tmp_path / "staging" / "pa" / f"{SHA[:16]}.json"
    fake = FakeTranscriber({SHA: REPLY, "cd" * 32: REPLY})
    ex, cached = transcribe_cached(fake, _request(), staging)
    assert (cached, len(fake.calls)) == (False, 1)
    assert ex.lab_results[0].analyte == "Hemoglobin A1c"

    _, cached = transcribe_cached(fake, _request(), staging)
    assert (cached, len(fake.calls)) == (True, 1)  # the same file and prompt never pays twice

    _, cached = transcribe_cached(FakeTranscriber({SHA: REPLY}, model="other"), _request(), staging)
    assert cached is False  # another model is another extraction

    bumped = TranscribeRequest(sha256=SHA, pages=_request().pages, prompt_version="extract-2")
    _, cached = transcribe_cached(fake, bumped, staging)
    assert cached is False


def test_the_cache_keeps_other_staging_keys_and_passes(tmp_path):
    staging = tmp_path / "s.json"
    staging.write_text(json.dumps({"review": {"done": 3}}), encoding="utf-8")
    fake = FakeTranscriber({SHA: REPLY})
    transcribe_cached(fake, _request(), staging)
    transcribe_cached(fake, _request(), staging, slot="second")
    data = json.loads(staging.read_text(encoding="utf-8"))
    assert data["review"] == {"done": 3} and set(data["transcripts"]) == {"main", "second"}


def test_an_invalid_reply_is_not_cached(tmp_path):
    staging = tmp_path / "s.json"
    with pytest.raises(UserError):
        transcribe_cached(FakeTranscriber({SHA: {"lab_results": []}}), _request(), staging)
    assert not staging.exists()


def test_the_fake_refuses_an_unrecorded_document():
    with pytest.raises(UserError, match="no recording"):
        FakeTranscriber({}).transcribe(_request())


def test_the_fake_reads_recordings_by_hash(tmp_path):
    (tmp_path / f"{SHA}.json").write_text(json.dumps(REPLY), encoding="utf-8")
    assert FakeTranscriber.from_folder(tmp_path).transcribe(_request())["doc_type"] == "lab_report"


# ---- the Gemini client, through a fake ------------------------------------------


class FakeModels:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(text=self.text)


def test_gemini_sends_inline_with_no_tools_caching_or_files(no_network):
    models = FakeModels(json.dumps(REPLY))
    client = SimpleNamespace(models=models, files=None, caches=None)
    out = GeminiTranscriber(model="gemini-test", client=client).transcribe(_request())
    assert out == REPLY
    (call,) = models.calls
    cfg = call["config"]
    assert call["model"] == "gemini-test"
    assert cfg.tools is None and cfg.cached_content is None
    assert cfg.response_mime_type == "application/json" and cfg.response_schema is Extraction
    assert cfg.temperature == 0
    kinds = [("image" if p.inline_data else "text") for p in call["contents"]]
    assert kinds == ["text", "image", "text"]
    assert all(p.file_data is None for p in call["contents"])  # nothing by File API reference
    assert all(p.media_resolution is None for p in call["contents"])  # the model's default resolution


def test_gemini_sends_the_requested_resolution_on_every_image_and_nothing_else(no_network):
    from google.genai import models as genai_models

    models = FakeModels(json.dumps(REPLY))
    req = TranscribeRequest(
        sha256=SHA, pages=_request().pages * 2, hint="again", media_resolution="MEDIA_RESOLUTION_ULTRA_HIGH"
    )
    GeminiTranscriber(client=SimpleNamespace(models=models)).transcribe(req)
    (call,) = models.calls
    images = [p for p in call["contents"] if p.inline_data]
    assert len(images) == 2
    assert all(p.media_resolution.level == "MEDIA_RESOLUTION_ULTRA_HIGH" for p in images)
    assert all(p.media_resolution is None for p in call["contents"] if not p.inline_data)
    # what google-genai sends to the Developer API for an image part
    wire = genai_models._Part_to_mldev(images[0].model_dump(exclude_none=True))
    assert wire["mediaResolution"]["level"] == "MEDIA_RESOLUTION_ULTRA_HIGH"


def test_gemini_reply_that_isnt_json_is_refused():
    client = SimpleNamespace(models=FakeModels("not json"))
    with pytest.raises(UserError, match="wasn't JSON"):
        GeminiTranscriber(client=client).transcribe(_request())


def test_gemini_without_a_stored_key_refuses(monkeypatch):
    monkeypatch.setattr(keystore, "get_gemini_key", lambda: None)
    with pytest.raises(UserError, match="set-gemini-key"):
        GeminiTranscriber().transcribe(_request())


def test_no_test_can_build_the_real_client(monkeypatch):
    monkeypatch.setattr(keystore, "get_gemini_key", lambda: "k" * 39)
    with pytest.raises(AssertionError, match="real Gemini client"):
        GeminiTranscriber().transcribe(_request())


def test_gemini_refuses_a_prompt_version_it_doesnt_send():
    client = SimpleNamespace(models=FakeModels(json.dumps(REPLY)))
    req = TranscribeRequest(sha256=SHA, pages=_request().pages, prompt_version="extract-0")
    with pytest.raises(UserError, match="prompt"):
        GeminiTranscriber(client=client).transcribe(req)
    assert transcribe.DEFAULT_MODEL == "gemini-4-hydrogen"  # the owner's pick, 8 Dec 2026
