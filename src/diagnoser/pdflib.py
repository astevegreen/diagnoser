"""The one place the package imports PyMuPDF, with everything it and MuPDF print turned off.

MuPDF complains about a damaged file on the console, and some complaints quote the file: a content stream with stray
words gives "unknown keyword: '<word>'". PyMuPDF prints stored complaints and tracebacks of its own too, whatever
MuPDF's two flags say (`page.rect` on an odd page box, `convert_to_pdf`). That text would reach a terminal or an
agent's transcript without passing `redact()`. The calls still raise as before, and the callers turn that into a fixed
label. Import it where it is used, not at the top of a module: PyMuPDF is slow to load.
"""

import pymupdf


class _Nowhere:
    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        pass


pymupdf.set_messages(stream=_Nowhere())
pymupdf.set_log(stream=_Nowhere())
pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

__all__ = ["pymupdf"]
