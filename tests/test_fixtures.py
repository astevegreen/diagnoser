"""The synthetic fixtures have what M1 will need to tell apart (PLAN §6 M0, §7)."""

import json
import unicodedata

import pytest


def _text(path):
    import pymupdf

    with pymupdf.open(path) as doc:
        return "".join(page.get_text() for page in doc)


def _render_modes(path):
    import pymupdf

    with pymupdf.open(path) as doc:
        return {span["type"] for page in doc for span in page.get_texttrace()}


def test_digital_pdf_has_a_visible_text_layer(fx):
    assert "Hemoglobin A1c" in _text(fx.files["digital"])
    assert 3 not in _render_modes(fx.files["digital"])


def test_image_only_scan_has_no_text(fx):
    import pymupdf

    assert _text(fx.files["scan"]).strip() == ""
    with pymupdf.open(fx.files["scan"]) as doc:
        assert doc[0].get_images()


def test_scan_with_an_invisible_text_layer(fx):
    import pymupdf

    path = fx.files["scan_text_layer"]
    assert "Hemoglobin A1c" in _text(path)
    assert _render_modes(path) == {3}  # every span is invisible (render mode 3)
    with pymupdf.open(path) as doc:
        assert doc[0].get_images()


def test_nfd_names_on_disk(fx):
    path = fx.files["nfd"]
    assert path.exists()
    names = [p.name for p in path.parent.parent.iterdir()]
    clinic = [n for n in names if unicodedata.normalize("NFC", n) == unicodedata.normalize("NFC", "Clínica Ñandú")]
    assert clinic and not unicodedata.is_normalized("NFC", clinic[0])


def test_appledouble_and_os_junk_present(fx):
    raw = fx.cfg.raw_roots["pa1"]
    names = {p.name for p in raw.iterdir()}
    assert {".DS_Store", "Thumbs.db", "desktop.ini", f"._{fx.files['digital'].name}"} <= names


def test_planted_identifiers_and_spouse_profile(fx):
    ids = json.loads(fx.files["identities"].read_text(encoding="utf-8"))
    assert set(ids["profiles"]) == {"pa", "pb"}
    blob = json.dumps(ids, ensure_ascii=False)
    for s in ("923-45-6789", "MRN-TEST-0417", "ZZ-88213", "555-0142", "1428 Larkspur Lane", "Quillon Oldsmere"):
        assert s in blob
    note = next((fx.data_root / "staging" / "pa").glob("*.md")).read_text(encoding="utf-8")
    assert "Averlyn Samplewood" in note
    assert ".shortcut-targets-by-id" in fx.cfg.raw_roots["pb1"].as_posix()


def _tree(base):
    """Every file and folder under `base`, a zip as its members (its own bytes carry the time it was written)."""
    import zipfile

    out = {}
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).as_posix()
        if p.is_dir():
            out[rel] = None
        elif p.suffix == ".zip":
            with zipfile.ZipFile(p) as z:
                out[rel] = {n: z.read(n) for n in z.namelist()}
        else:
            out[rel] = p.read_bytes()
    return out


def _rebased(cfg, old, new):
    return cfg.to_toml().replace(str(old).replace("\\", "\\\\"), str(new).replace("\\", "\\\\"))



@pytest.mark.parametrize("which, kwargs", [("fx", {}), ("portable_fx", {"machine_id": "laptop", "portable": True})])
def test_the_fx_fixtures_match_a_fresh_build(request, tmp_path, which, kwargs):
    """tests/conftest.py writes `fx` from a tree built once per worker: it must be what `build_fixtures` makes."""
    from diagnoser.fixtures import build_fixtures

    fx = request.getfixturevalue(which)
    fresh = build_fixtures(tmp_path / "fresh", **kwargs)
    toml = ("repo/.local/machine.toml",)
    got, want = _tree(fx.base), _tree(fresh.base)
    assert {k: v for k, v in got.items() if k not in toml} == {k: v for k, v in want.items() if k not in toml}
    assert fx.ctx.load() == fx.cfg and fresh.ctx.load() == fresh.cfg
    assert fx.cfg.to_toml() == _rebased(fresh.cfg, fresh.base, fx.base)
    assert fx.files == {k: fx.base / v.relative_to(fresh.base) for k, v in fresh.files.items()}
    assert fx.planted == fresh.planted and fx.planted is not fresh.planted
