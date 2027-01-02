"""Photos and scan images (PLAN §6.4): pictures.py, the owner's word on each, and the scan path they take.

Every picture is drawn here. Two things matter most: a picture goes nowhere
until the owner says on the page that it is a document, and what a photo
carries beside its pixels (place, device, time, thumbnail) never leaves the
file.
"""

import io
import json
import struct
import zlib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFile, TiffImagePlugin
from PIL.PngImagePlugin import PngInfo
from test_extract import _reply, no_network  # noqa: F401  (fixture)
from test_scan import FakeEngine, ocr_words

from diagnoser import brief, cli, extract, inventory, pages, pictures, review_pages, setup_papers
from diagnoser.guard.precommit import path_reason
from diagnoser.inventory import sha256_file
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

FORMATS = {"jpg": "JPEG", "png": "PNG", "tif": "TIFF", "webp": "WEBP", "heic": "HEIF"}
SECRETS = (b"PLANTED-MAKER", b"PLANTED-TIME", b"PLANTED-COMMENT", b"PLANTED-XMP", b"PLANTED-TEXT", b"Exif", b"GPS")


@pytest.fixture(autouse=True)
def heif():
    from pillow_heif import register_heif_opener

    register_heif_opener()


def slip(w=600, h=300):
    """A page with a red corner at its top left."""
    img = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, h // 4, h // 4), fill=(255, 0, 0))
    draw.text((h // 2, h // 2), "TSH 2.1 mIU/L", fill="black")
    return img


def exif(orientation=None):
    ex = Image.Exif()
    if orientation:
        ex[0x0112] = orientation
    ex[0x010F], ex[0x0132] = "PLANTED-MAKER", "PLANTED-TIME"
    gps = ex.get_ifd(0x8825)
    gps[1], gps[2] = "N", (12.0, 34.0, 56.0)
    return ex


def save(path, img=None, **kw):
    fmt = path.suffix.lstrip(".")
    (img or slip()).save(path, FORMATS[fmt], **kw)
    return path


def red(px):
    """Which corner of the page is the red one."""
    w, h = px.size
    corners = {"top left": (8, 8), "top right": (w - 9, 8), "bottom left": (8, h - 9), "bottom right": (w - 9, h - 9)}
    return [name for name, at in corners.items() if (c := px.getpixel(at))[0] > 200 and c[1] < 90]


# ---- one page from a picture


@pytest.mark.parametrize("fmt", FORMATS)
def test_the_cameras_rotation_is_applied_once(tmp_path, fmt):
    for orientation, corner in {1: "top left", 3: "bottom right", 6: "top right", 8: "bottom left"}.items():
        # HEIF writers turn the pixels themselves unless the EXIF comes as bytes.
        path = save(tmp_path / f"o{orientation}.{fmt}", exif=exif(orientation).tobytes() if fmt == "heic" else exif(orientation))
        assert pages.sniff(path) == ("image", fmt)
        px, (w, h) = pictures.load_page(path, fmt, 1)
        assert px.size == ((300, 600) if orientation in (6, 8) else (600, 300)) and red(px) == [corner], (fmt, orientation)
        assert (w < h) == (orientation in (6, 8))


def test_an_avif_and_a_burst_jpeg_are_one_page(tmp_path):
    slip().save(tmp_path / "a.avif", "AVIF")
    assert pages.sniff(tmp_path / "a.avif") == ("image", "heic") and pictures.page_count(tmp_path / "a.avif", "heic") == 1
    slip().save(tmp_path / "b.jpg", "MPO", save_all=True, append_images=[slip()])
    assert pictures.page_count(tmp_path / "b.jpg", "jpg") == 1
    slip().save(tmp_path / "c.gif", save_all=True, append_images=[slip(300, 300)])
    assert pictures.page_count(tmp_path / "c.gif", "gif") == 1


def test_a_fax_has_a_page_per_sheet_at_its_true_shape(tmp_path):
    """204 by 98 dots an inch: square pixels would squash it to half its height."""
    path = tmp_path / "fax.tif"
    slip(1728, 1078).convert("1").save(path, compression="group4", dpi=(204, 98), save_all=True, append_images=[slip(1728, 2156).convert("1")])
    assert pictures.page_count(path, "tif") == 2
    assert [round(x) for x in pictures.load_page(path, "tif", 1)[1]] == [610, 792]
    with pictures.page_document(path, "tif", 2) as doc:
        assert doc.page_count == 1 and doc[0].rect.height == pytest.approx(pictures.LONG_SIDE_PT)
    with pytest.raises(pictures.PictureError, match="no page 3"):
        pictures.load_page(path, "tif", 3)


@pytest.mark.parametrize("fmt", FORMATS)
def test_page_sizes_come_from_the_header_and_match_the_page_drawn(tmp_path, monkeypatch, fmt):
    paths = []
    for orientation in range(1, 9):  # a resolution that differs per axis, as a fax's does, where the format can say one
        kw = {"dpi": (204, 98)} if fmt in ("jpg", "png", "tif") else {}
        paths.append(save(tmp_path / f"o{orientation}.{fmt}", exif=exif(orientation).tobytes() if fmt == "heic" else exif(orientation), **kw))
    drawn = [[pictures.load_page(p, fmt, 1)[1]] for p in paths]
    if fmt == "tif":
        paths.append(tmp_path / "fax.tif")
        slip(1728, 1078).convert("1").save(paths[-1], compression="group4", dpi=(204, 98), save_all=True, append_images=[slip(1728, 2156).convert("1")])
        drawn.append([pictures.load_page(paths[-1], fmt, n)[1] for n in (1, 2)])
    monkeypatch.setattr(ImageFile.ImageFile, "load", lambda img: pytest.fail("the picture was decoded"))
    for path, sizes in zip(paths, drawn, strict=False):
        got = pictures.page_sizes(path, fmt)
        assert len(got) == len(sizes) and all(g == pytest.approx(s) for g, s in zip(got, sizes, strict=False)), path.name


def _png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    out, at = [], 8
    while at < len(data):
        size = int.from_bytes(data[at:at + 4], "big")
        out.append((data[at + 4:at + 8], data[at:at + 12 + size]))
        at += 12 + size
    return out


def test_a_pngs_room_is_found_without_decoding_it_wherever_its_rotation_is(tmp_path, monkeypatch):
    """No EXIF block, one after the pixels (where Pillow decodes them all to find it), and a rotation said only in XMP."""
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:Description tiff:Orientation="6"/></x:xmpmeta>'
    plain = save(tmp_path / "plain.png")
    before = save(tmp_path / "before.png", exif=exif(6))
    chunks = _png_chunks(before.read_bytes())
    assert [k for k, _ in chunks].index(b"eXIf") < [k for k, _ in chunks].index(b"IDAT")
    moved = [c for k, c in chunks if k not in (b"eXIf", b"IEND")] + [c for k, c in chunks if k == b"eXIf"] + [c for k, c in chunks if k == b"IEND"]
    after = tmp_path / "after.png"
    after.write_bytes(before.read_bytes()[:8] + b"".join(moved))
    info = PngInfo()
    info.add_itxt("XML:com.adobe.xmp", xmp.decode())
    in_xmp = save(tmp_path / "xmp.png", pnginfo=info)
    drawn = {p: pictures.load_page(p, "png", 1)[1] for p in (plain, after, in_xmp)}
    assert drawn[plain][0] > drawn[plain][1] and drawn[after][0] < drawn[after][1] and drawn[in_xmp][0] < drawn[in_xmp][1]
    monkeypatch.setattr(ImageFile.ImageFile, "load", lambda img: pytest.fail("the picture was decoded"))
    for path, size in drawn.items():
        assert pictures.page_sizes(path, "png") == [pytest.approx(size)], path.name


def test_a_tiff_whose_rotation_is_only_in_xmp_gets_its_room_sideways(tmp_path, monkeypatch):
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:Description tiff:Orientation="6"/></x:xmpmeta>'
    path = tmp_path / "xmp.tif"
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags[700] = xmp
    slip().save(path, tiffinfo=tags)
    px, size = pictures.load_page(path, "tif", 1)
    assert px.size == (300, 600) and red(px) == ["top right"]
    monkeypatch.setattr(ImageFile.ImageFile, "load", lambda img: pytest.fail("the picture was decoded"))
    assert pictures.page_sizes(path, "tif") == [pytest.approx(size)]


def test_a_tiffs_reduced_copy_is_not_a_page(tmp_path):
    small = slip(60, 30)
    info = TiffImagePlugin.ImageFileDirectory_v2()
    info[254] = 1
    small.encoderinfo = {"tiffinfo": info}
    path = tmp_path / "scan.tif"
    slip().save(path, save_all=True, append_images=[small])
    with Image.open(path) as img:
        assert img.n_frames == 2
    assert pictures.page_count(path, "tif") == 1


def test_odd_pixels_stay_legible(tmp_path):
    ramp = Image.linear_gradient("L")
    grey16 = Image.new("I;16", ramp.size)
    grey16.putdata([v * 257 for v in ramp.get_flattened_data()])
    grey16.save(tmp_path / "g16.png")
    lo, hi = pictures.load_page(tmp_path / "g16.png", "png", 1)[0].convert("L").getextrema()
    assert lo <= 2 and hi >= 253  # brought down to 8 bits, not clipped to white
    clear = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    ImageDraw.Draw(clear).rectangle((0, 0, 9, 9), fill=(255, 0, 0, 255))
    clear.save(tmp_path / "clear.png")
    px = pictures.load_page(tmp_path / "clear.png", "png", 1)[0]
    assert px.getpixel((30, 30)) == (255, 255, 255) and px.getpixel((3, 3)) == (255, 0, 0)
    slip().convert("CMYK").save(tmp_path / "ink.jpg")
    assert red(pictures.load_page(tmp_path / "ink.jpg", "jpg", 1)[0]) == ["top left"]
    slip().convert("P").save(tmp_path / "p.png")
    assert red(pictures.load_page(tmp_path / "p.png", "png", 1)[0]) == ["top left"]


# ---- hostile pictures


def png_claiming(w, h):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\0" * 4096)) + chunk(b"IEND", b"")


@pytest.mark.parametrize("size", [(9_434, 9_435), (60_000, 60_000), (2_000_000_000, 2)])
def test_a_pixel_bomb_is_refused_before_it_is_decoded(tmp_path, monkeypatch, size):
    path = tmp_path / "secret name.png"
    path.write_bytes(png_claiming(*size))
    monkeypatch.setattr(Image.Image, "load", lambda self: pytest.fail("decoded"))
    for act in (lambda: pictures.page_count(path, "png"), lambda: pictures.load_page(path, "png", 1)):
        with pytest.raises(pictures.PictureError, match="megapixels|can't be opened") as err:
            act()
        assert "secret" not in str(err.value)


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_damaged_picture_is_refused_in_plain_words(tmp_path, fmt):
    data = save(tmp_path / f"good.{fmt}").read_bytes()
    for n, bad in enumerate((data[: len(data) // 2], data[:40], data[:12] + bytes(range(256)))):
        path = tmp_path / f"secret name {n}.{fmt}"
        path.write_bytes(bad)
        with pytest.raises(pictures.PictureError) as err:
            pictures.load_page(path, fmt, 1)
        assert "secret" not in str(err.value) and err.value.__suppress_context__


def test_only_the_decoder_the_first_bytes_name_runs(tmp_path):
    slip().save(tmp_path / "a.eps", "EPS")
    (tmp_path / "a.eps").rename(tmp_path / "a.jpg")
    assert pages.sniff(tmp_path / "a.jpg")[0] == "other"
    with pytest.raises(pictures.PictureError):
        pictures.page_count(tmp_path / "a.jpg", "jpg")
    (tmp_path / "note.txt").write_text("BMI 23.4 on 3 March, as measured", encoding="utf-8")
    assert pages.sniff(tmp_path / "note.txt") == ("text", "txt")


def test_too_many_pages_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(pictures, "MAX_PAGES", 2)
    slip().save(tmp_path / "a.tif", save_all=True, append_images=[slip(), slip()])
    with pytest.raises(pictures.PictureError, match="over 2 pages"):
        pictures.page_count(tmp_path / "a.tif", "tif")


# ---- the owner's word


LABS = [{"page": 1, "analyte": "TSH", "value": "2.1", "unit": "mIU/L"}]


def photo_with_everything(path):
    """A photo carrying a place, a device, a time, a comment, an XMP packet and a thumbnail."""
    fmt = path.suffix.lstrip(".")
    kw: dict = {"exif": exif(6)}
    if fmt == "png":
        info = PngInfo()
        info.add_text("Comment", "PLANTED-TEXT")
        kw["pnginfo"] = info
    if fmt in ("jpg", "webp", "heic"):
        kw["xmp"] = b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>PLANTED-XMP</x:xmpmeta>"
    if fmt == "jpg":
        kw["comment"] = b"PLANTED-COMMENT"
        thumb = io.BytesIO()
        slip(60, 30).save(thumb, "JPEG", comment=b"PLANTED-COMMENT")
        kw["exif"] = kw["exif"].tobytes() + thumb.getvalue()
    if fmt == "heic":
        kw["exif"] = kw["exif"].tobytes()  # else the writer turns the pixels itself
    return save(path, **kw)


@pytest.fixture(params=["jpg", "png", "tif", "heic"])
def photo(request, fx):
    """A photo in raw root pa1, whose name holds the day it was taken; inventoried and not decided."""
    path = photo_with_everything(fx.cfg.raw_roots["pa1"] / f"IMG 2024-01-02.{request.param}")
    assert b"PLANTED-MAKER" in path.read_bytes()
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    return SimpleNamespace(fx=fx, path=path, fmt=request.param, sha=sha, doc_id=sha[:16], json=fx.data_root / "private" / "inventory.json")


def _entry(ph):
    return inventory.Inventory.load(ph.json).entries[ph.doc_id]


def _fake(ph, labs=LABS):
    return FakeTranscriber({ph.sha: _reply(labs)})


def _run(ph, doc_ids="this", **kw):
    fake, engine = _fake(ph), FakeEngine(ocr_words(["TSH 2.1 mIU/L"]))
    rep = extract.run_extract(ph.fx.cfg, fake, [ph.doc_id] if doc_ids == "this" else doc_ids, engine=engine, **kw)
    return rep, fake, engine


def test_an_undecided_picture_is_listed_and_goes_nowhere(photo, monkeypatch):
    e = _entry(photo)
    assert (e.kind, e.format, e.pages, e.problem) == ("image", photo.fmt, 1, None)
    assert not e.is_document and e.source_kind is None and e.undecided_picture and "not decided yet" in inventory.kinds_brief(e)
    monkeypatch.setattr(pictures, "load_page", lambda *a: pytest.fail("opened"))
    rep, fake, engine = _run(photo)
    assert (rep.staged, rep.skipped, fake.calls, engine.calls) == (0, {extract.UNDECIDED_PICTURE: 1}, [], 0)
    # The fixtures' own photo is undecided too. A run over everything, a dry run and Setup count both, filters or not.
    for kw in ({}, {"limit": 1}, {"file_types": ["text"]}, {"file_types": ["image"]}):
        dry = extract.dry_run(photo.fx.cfg, "fake", None, **kw)
        assert dry.skipped[extract.UNDECIDED_PICTURE] == 2, kw
        assert photo.sha not in [c.sha256 for c in _run(photo, None, **kw)[1].calls]
    _, preview = setup_papers.select_extract_candidates(photo.fx.cfg)
    assert any("not decided" in reason and n == 2 for reason, n in preview.skipped.items())


def test_an_approved_picture_is_read_as_a_scan_without_its_metadata(photo):
    assert inventory.decide_pictures(photo.fx.data_root, {photo.doc_id: "document"}) == 1
    rep, fake, engine = _run(photo)
    assert rep.staged == 1, rep.problems
    (page,) = fake.calls[0].pages
    assert page.mime == "image/jpeg" and page.text_layer is None and engine.calls == 1
    sent, png = Image.open(io.BytesIO(page.image)), review_pages.page_png(photo.fx.cfg, photo.doc_id, 1)
    assert sent.width < sent.height and "top right" in red(sent.convert("RGB"))  # upright
    assert red(Image.open(io.BytesIO(png)).convert("RGB")) == ["top right"]
    path = photo.fx.data_root / "staging" / "pa" / f"{photo.doc_id}.json"
    for data in (page.image, engine.last, png, path.read_bytes()):
        assert not [s for s in SECRETS if s in data]
    assert not sent.getexif() and not {"exif", "comment", "xmp", "icc_profile"} & set(sent.info)
    rec = json.loads(path.read_text(encoding="utf-8"))["record"]
    assert (rec["source_kind"], rec["pages"], rec["lab_results"][0]["value_num"]) == ("scan", 1, 2.1)
    assert rec["doc_date"] != "2024-01-02"  # the day the photo was taken isn't the document's date


def test_an_approved_picture_is_appended_to_a_brief_without_its_metadata(photo):
    import pymupdf

    blank = pymupdf.open()
    blank.new_page()
    pdf, appended, missing = brief.append_pages(photo.fx.cfg, blank.tobytes(), [{"label": "D1", "doc_id": photo.doc_id, "page": 1}])
    assert (appended, missing) == (1, 0)
    doc = pymupdf.open("pdf", pdf)
    assert doc.page_count == 2 and "D1" in doc[1].get_text() and doc[1].rect.width < doc[1].rect.height
    image = doc.extract_image(doc[1].get_images()[0][0])["image"]
    assert not [s for s in SECRETS if s in image or s in pdf]


def test_the_choice_survives_a_rescan_a_move_and_a_scan_already_running(photo):
    fx = photo.fx
    running = inventory.scan(fx.cfg).inventory
    inventory.decide_pictures(fx.data_root, {photo.doc_id: "document"})
    inventory.write(fx.cfg, running)
    assert _entry(photo).picture == "document"
    photo.path.rename(photo.path.with_name(f"moved.{photo.fmt}"))
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    assert _entry(photo).picture == "document" and _entry(photo).path == f"moved.{photo.fmt}"
    running = inventory.scan(fx.cfg).inventory
    inventory.decide_pictures(fx.data_root, {photo.doc_id: None})  # taken back while a scan runs
    inventory.write(fx.cfg, running)
    assert _entry(photo).undecided_picture


def test_a_declined_picture_stays_out_and_asks_no_more(photo):
    inventory.decide_pictures(photo.fx.data_root, {photo.doc_id: "not_document"})
    rep, fake, _ = _run(photo)
    assert rep.skipped == {extract.DECLINED_PICTURE: 1} and not fake.calls
    assert not _entry(photo).undecided_picture and not _entry(photo).is_document


def test_only_pictures_and_known_words_are_taken(photo):
    inv = inventory.Inventory.load(photo.json)
    pdf = next(d for d, e in inv.entries.items() if e.kind == "pdf")
    assert inventory.decide_pictures(photo.fx.data_root, {pdf: "not_document", photo.doc_id: "yes", "0" * 16: "document"}) == 0
    raw = json.loads(photo.json.read_text(encoding="utf-8"))
    raw["documents"][photo.doc_id]["picture"] = "maybe"  # an unknown word in the file is no approval
    photo.json.write_text(json.dumps(raw), encoding="utf-8")
    assert _entry(photo).undecided_picture


def test_a_picture_an_older_scan_listed_is_opened_again_and_not_approved(photo):
    """HEIC files were listed as unreadable; photos already in the inventory wait for the owner like new ones."""
    raw = json.loads(photo.json.read_text(encoding="utf-8"))
    doc = raw["documents"][photo.doc_id]
    doc["classifier"], doc["problem"] = "c2", "unreadable"
    doc.pop("pages"), doc.pop("page_kinds")
    photo.json.write_text(json.dumps(raw), encoding="utf-8")
    inventory.write(photo.fx.cfg, inventory.scan(photo.fx.cfg).inventory)
    e = _entry(photo)
    assert (e.pages, e.page_kinds, e.problem) == (1, ["scan"], None) and e.undecided_picture


def test_the_scan_says_how_many_wait_and_no_command_decides(photo):
    lines = "\n".join(inventory.summary_lines(inventory.scan(photo.fx.cfg)))
    assert "Pictures not decided yet: 2." in lines and "IMG" not in lines
    parser = cli.build_parser()
    for action in parser._subparsers._group_actions[0].choices.values():
        assert not [o for a in action._actions for o in a.option_strings if "picture" in o or "image" in o]


# ---- the page


@pytest.fixture
def client(photo):
    state = ServeState(ctx=photo.fx.ctx, mode="fixtures", port=8765)
    c = TestClient(create_app(state), base_url=state.origin, follow_redirects=False)
    c.headers["origin"] = state.origin
    return c


def test_the_page_asks_saves_and_shows_a_picture(photo, client):
    html = client.get("/inventory").text
    assert "Pictures: which are documents?" in html and f'name="pic-{photo.doc_id}"' in html and "2 picture(s) wait" in html
    got = client.get(f"/inventory/picture/{photo.doc_id}.png")
    assert got.status_code == 200 and got.headers["content-type"] == "image/png" and not [s for s in SECRETS if s in got.content]
    assert red(Image.open(io.BytesIO(got.content)).convert("RGB")) == ["top right"]
    saved = client.post("/inventory/pictures", data={f"pic-{photo.doc_id}": "document"})
    assert saved.headers["location"] == "/inventory?msg=pictures_saved#pictures" and _entry(photo).is_document
    assert client.post("/inventory/pictures", data={f"pic-{photo.doc_id}": "document"}).headers["location"].startswith("/inventory?msg=unchanged")


def test_a_picture_that_is_only_too_large_says_so(photo, client, monkeypatch):
    monkeypatch.setattr(pictures, "MAX_PIXELS", 1000)
    raw = json.loads(photo.json.read_text(encoding="utf-8"))
    for v in raw["documents"].values():
        v["classifier"] = "c2"
    photo.json.write_text(json.dumps(raw), encoding="utf-8")
    inventory.write(photo.fx.cfg, inventory.scan(photo.fx.cfg).inventory)
    assert _entry(photo).problem == pages.TOO_LARGE
    assert "Save a smaller copy as JPG" in client.get("/inventory").text
    inventory.decide_pictures(photo.fx.data_root, {photo.doc_id: "document"})
    rep, fake, _ = _run(photo)
    assert fake.calls == [] and [r for r in rep.skipped if "too large" in r]


def test_marking_the_rest_never_approves_and_leaves_what_was_chosen(photo, client):
    other = next(d for d, e in inventory.Inventory.load(photo.json).entries.items() if e.undecided_picture and d != photo.doc_id)
    client.post("/inventory/pictures", data={f"pic-{photo.doc_id}": "document", f"pic-{other}": "", "rest": "not_document"})
    entries = inventory.Inventory.load(photo.json).entries
    assert entries[photo.doc_id].picture == "document" and entries[other].picture == "not_document"
    client.post("/inventory/pictures", data={f"pic-{other}": "", "rest": "document"})  # only the page's own word works
    assert inventory.Inventory.load(photo.json).entries[other].undecided_picture


def test_the_picture_route_shows_pictures_alone_and_the_post_needs_the_page(photo, client):
    pdf = next(d for d, e in inventory.Inventory.load(photo.json).entries.items() if e.kind == "pdf")
    assert client.get(f"/inventory/picture/{pdf}.png").status_code == 404
    assert client.get("/inventory/picture/nope.png").status_code == 404
    assert client.post("/inventory/pictures", data={f"pic-{photo.doc_id}": "document"}, headers={"origin": "https://example.invalid"}).status_code == 403
    assert _entry(photo).undecided_picture


def test_phone_photos_and_scans_cannot_be_committed_and_page_assets_can():
    assert all(path_reason(f"docs/a{ext}") for ext in (".heic", ".HEIF", ".tif", ".tiff", ".docx"))
    assert not any(path_reason(p) for p in ("docs/tour.png", "docs/a.jpg", "src/diagnoser/serve/templates/base.html"))
