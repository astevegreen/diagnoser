"""The one place the package imports PyMuPDF, with MuPDF's own messages off.

MuPDF prints its complaints about a damaged file to the console, and some of them quote the file: a content stream
with stray words gives "unknown keyword: '<word>'". That text would reach a terminal or an agent's transcript without
passing `redact()`. The calls still raise as before, and the callers turn that into a fixed label.
Import it where it is used, not at the top of a module: PyMuPDF is slow to load.
"""

import pymupdf

pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

__all__ = ["pymupdf"]
