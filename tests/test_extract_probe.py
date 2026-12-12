"""`extract --probe`: one synthetic page with the real configuration, accepted or rejected, with the tokens it used.

Everything goes through a fake Gemini client; no real document is read and nothing is written to the data root.
"""

import json
from types import SimpleNamespace

import pytest
from test_contract import REPLY, FailingModels, _api_error
from test_extract import efx, no_network  # noqa: F401  (fixtures)

from diagnoser import cli, extract, transcribe
from diagnoser.transcribe import GeminiTranscriber


def _usage(thinking=None):
    return SimpleNamespace(prompt_token_count=1200, candidates_token_count=300, thoughts_token_count=thinking)


def _reply(thinking=None, text=None):
    return SimpleNamespace(
        text=json.dumps(REPLY) if text is None else text, candidates=[SimpleNamespace(finish_reason="STOP")], usage_metadata=_usage(thinking),
    )


def _gemini(*outcomes):
    models = FailingModels(*outcomes)
    return GeminiTranscriber(model="gemini-test", client=SimpleNamespace(models=models), sleep=lambda s: None), models


def _tree(root):
    return sorted((str(p.relative_to(root)), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*"))


def test_the_probe_page_is_synthetic_and_made_in_memory():
    req = extract.probe_request()
    assert len(req.pages) == 1 and req.pages[0].mime == "image/png" and req.pages[0].image.startswith(b"\x89PNG")
    assert req.pages[0].text_layer == extract.PROBE_TEXT and req.prompt_version == extract.PROMPT_VERSION
    assert extract.probe_request().sha256 == req.sha256  # the same page every time


def test_accepted_without_thinking_tokens(no_network):
    gemini, models = _gemini(_reply())
    lines = extract.probe(gemini)
    (call,) = models.calls
    assert call["model"] == "gemini-test" and call["config"].tools is None  # the real config, one call
    assert lines[0] == "accepted; model gemini-test."
    assert lines[1] == "Tokens: prompt 1200, output 300, thinking 0."
    assert lines[2] == "No thinking tokens were reported." and len(lines) == 3


def test_accepted_with_thinking_tokens_says_the_estimate_may_be_low(no_network):
    lines = extract.probe(_gemini(_reply(thinking=2500))[0])
    assert lines[1] == "Tokens: prompt 1200, output 300, thinking 2500."
    assert "thinks by default" in lines[2] and "may be low" in lines[2]


def test_a_reply_that_is_not_json_still_counts_as_accepted(no_network):
    lines = extract.probe(_gemini(_reply(text="not json"))[0])
    assert lines[0].startswith("accepted; model gemini-test.") and "Tokens: prompt 1200" in lines[1]


@pytest.mark.parametrize(("code", "status"), [(401, "UNAUTHENTICATED"), (403, "PERMISSION_DENIED"), (429, "RESOURCE_EXHAUSTED")])
def test_rejected_by_status(no_network, code, status):
    gemini, models = _gemini(_api_error(code, status))
    (line,) = extract.probe(gemini)
    assert line.startswith(f"rejected: {code}") and len(models.calls) == 1


def test_no_answer_at_all_is_an_error_not_a_rejection(no_network):
    gemini, _ = _gemini(_api_error(503, "UNAVAILABLE"))
    with pytest.raises(transcribe.GeminiError):
        extract.probe(gemini)


def _use(monkeypatch, gemini):
    monkeypatch.setattr(cli, "make_transcriber", lambda: gemini)


def test_cli_probe_accepted_touches_nothing_in_the_data_root(efx, run, monkeypatch):
    _use(monkeypatch, _gemini(_reply(thinking=40))[0])
    before = _tree(efx.data_root)
    code, out, err = run(efx.ctx, "extract", "--probe")
    assert code == 0, err
    assert "accepted; model gemini-test." in out and "thinking 40" in out
    assert _tree(efx.data_root) == before


def test_cli_probe_rejected_exits_nonzero_and_names_the_status(efx, run, monkeypatch):
    _use(monkeypatch, _gemini(_api_error(403, "PERMISSION_DENIED"))[0])
    before = _tree(efx.data_root)
    code, out, err = run(efx.ctx, "extract", "--probe")
    assert code == 1 and out.startswith("rejected: 403")
    assert _tree(efx.data_root) == before


def test_cli_probe_with_no_answer_exits_2_and_stderr_carries_the_status_only(efx, run, monkeypatch):
    _use(monkeypatch, _gemini(_api_error(503, "UNAVAILABLE"))[0])
    code, out, err = run(efx.ctx, "extract", "--probe")
    assert code == 2 and out == ""
    assert "HTTP 503" in err and "synthetic" not in err and "UNAVAILABLE" not in err


@pytest.mark.parametrize("extra",[["--dry-run"], ["--all"], ["--yes"], ["--text-as-note"], ["some-doc-id"]])
def test_cli_probe_stands_alone(efx, run, monkeypatch, extra):
    def no_transcriber():
        raise AssertionError("a bad combination made a transcriber")

    monkeypatch.setattr(cli, "make_transcriber", no_transcriber)
    code, out, err = run(efx.ctx, "extract", "--probe", *extra)
    assert code == 2 and "--probe stands alone" in err
