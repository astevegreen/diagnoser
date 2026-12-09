"""The local OCR engine (PLAN §3): RapidOCR, offline, and the numbers it finds."""

import socket
import threading

import pytest

from diagnoser import ocr
from diagnoser.fixtures import INVENTORY_CASES
from diagnoser.ocr import Word, numbers


def W(text, x0, y0=100, h=40, cw=20):
    return Word(text, 0.9, (x0, y0, x0 + cw * len(text), y0 + h))


def test_numbers_keep_their_signs_and_ranges_split():
    found = numbers([W("(4.0-5.6)", 0), W("<100", 500), W("mg/dL", 800), W("5.4%", 1000), W("1,234", 1200)])
    assert [n.text for n in found] == ["4.0", "5.6", "<100", "5.4%", "1,234"]
    first = found[0].box
    assert 0 < first[0] < first[2] < 180 / 2  # the left part of "(4.0-5.6)"


def test_rapidocr_lines_without_word_boxes_fall_back_to_the_line():
    from types import SimpleNamespace

    quad = [[100, 100], [300, 100], [300, 140], [100, 140]]
    res = SimpleNamespace(
        boxes=[quad, quad], txts=["AST 31", "12 Example Road"], scores=[0.9, 0.8],
        word_results=((("AST", 0.9, [[100, 100], [160, 100], [160, 140], [100, 140]]), ("31", 0.9, [[180, 100], [220, 100], [220, 140], [180, 140]])),
                      ((),)),
    )
    words = ocr.rapid_words(res)
    assert [w.text for w in words] == ["AST", "31", "12 Example Road"]
    assert words[2].box == (100.0, 100.0, 300.0, 140.0)


def test_the_network_is_blocked_while_the_engine_runs():
    before = socket.create_connection
    with ocr.no_network():
        with pytest.raises(ocr.NetworkBlocked):
            socket.create_connection(("192.0.2.1", 9))
        with pytest.raises(ocr.NetworkBlocked):
            socket.socket().connect(("192.0.2.1", 9))
        with pytest.raises(ocr.NetworkBlocked):
            socket.socket().connect_ex(("192.0.2.1", 9))
        with pytest.raises(ocr.NetworkBlocked):
            socket.getaddrinfo("127.0.0.1", 80)
    assert socket.create_connection is before


def test_no_network_is_thread_scoped_for_concurrent_threads():
    before_connect = socket.socket.connect
    before_create = socket.create_connection
    entered = threading.Event()
    release = threading.Event()
    worker_errors: list[BaseException] = []

    def ocr_worker():
        try:
            with ocr.no_network():
                entered.set()
                with pytest.raises(ocr.NetworkBlocked):
                    socket.create_connection(("192.0.2.1", 9))
                with pytest.raises(ocr.NetworkBlocked):
                    socket.getaddrinfo("127.0.0.1", 80)
                with pytest.raises(ocr.NetworkBlocked):
                    socket.socket().connect(("192.0.2.1", 9))
                with pytest.raises(ocr.NetworkBlocked):
                    socket.socket().connect_ex(("192.0.2.1", 9))
                assert release.wait(timeout=5.0)
        except BaseException as exc:
            worker_errors.append(exc)
            entered.set()

    t = threading.Thread(target=ocr_worker, daemon=True)
    t.start()
    try:
        assert entered.wait(timeout=5.0)
        # This thread is NOT inside ocr.no_network(), so getaddrinfo and socketpair work normally
        infos = socket.getaddrinfo("127.0.0.1", 0, type=socket.SOCK_STREAM)
        assert infos
        s1, s2 = socket.socketpair()
        try:
            s1.sendall(b"ping")
            assert s2.recv(4) == b"ping"
        finally:
            s1.close()
            s2.close()
    finally:
        release.set()
        t.join(timeout=5.0)

    assert not worker_errors
    assert socket.socket.connect is before_connect
    assert socket.create_connection is before_create


def test_doctor_reports_the_engine(monkeypatch):
    from diagnoser import doctor

    checks = []
    monkeypatch.setattr(ocr.RapidOCREngine, "installed", staticmethod(lambda: None))
    doctor._check_ocr(checks)
    assert checks[0].status == "warn" and "uv sync" in checks[0].detail
    monkeypatch.setattr(ocr.RapidOCREngine, "installed", staticmethod(lambda: "3.10.0"))
    doctor._check_ocr(checks)
    assert (checks[1].status, checks[1].detail) == ("ok", "RapidOCR 3.10.0")


@pytest.mark.skipif(ocr.RapidOCREngine.installed() is None, reason="RapidOCR not installed")
@pytest.mark.slow
def test_rapidocr_reads_a_synthetic_scan_offline(fx, tmp_path):
    import pymupdf

    token, rel, *_ = INVENTORY_CASES["scan_text_layer"]
    png = tmp_path / "scan.png"
    with pymupdf.open(fx.cfg.raw_roots[token] / rel) as doc:
        doc[0].get_pixmap(dpi=ocr.DPI, colorspace=pymupdf.csGRAY).save(png)
    with ocr.no_network():
        words = ocr.RapidOCREngine().read(png)
    assert {"5.4", "112", "<100", "2.1"} <= {n.text for n in numbers(words)}
