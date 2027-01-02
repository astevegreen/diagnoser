"""Word files and saved web pages as lines (PLAN §6.4 route B): doclines.py, docx_lines.py, html_lines.py.

Every file is built here, hostile ones included. What matters: a result keeps
its name, value, unit and range on one line; nothing hidden, deleted or struck
out reads as a result; and no file can make the reader fetch, hang or fill the
memory.
"""

import json
import time
import zipfile
from types import SimpleNamespace

import pytest

from diagnoser import doclines, docx_lines, extract, html_lines, inventory, pages, review_screen, textdoc
from diagnoser.contract import TEXT_PROMPT_VERSION
from diagnoser.errors import UserError
from diagnoser.fixtures import ADDRESS, EMAIL, OWNER, PHONE
from diagnoser.inventory import sha256_file
from diagnoser.transcribe import FakeTranscriber

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
STRICT = "http://purl.oclc.org/ooxml/wordprocessingml/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = (
    f'xmlns:w="{W}" xmlns:r="{R}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" xmlns:wps="urn:wps"'
)
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"


def p(text="", *, ppr="", rpr=""):
    return f"<w:p>{ppr and f'<w:pPr>{ppr}</w:pPr>'}{r(text, rpr)}</w:p>"


def r(text, rpr=""):
    return f'<w:r>{rpr and f"<w:rPr>{rpr}</w:rPr>"}<w:t xml:space="preserve">{text}</w:t></w:r>'


def tc(content="", pr=""):
    return f"<w:tc>{pr and f'<w:tcPr>{pr}</w:tcPr>'}{content if content.startswith('<') else p(content)}</w:tc>"


def tr(*cells, pr=""):
    return f"<w:tr>{pr and f'<w:trPr>{pr}</w:trPr>'}{''.join(c if c.startswith('<w:tc') else tc(c) for c in cells)}</w:tr>"


def tbl(*rows):
    return f"<w:tbl>{''.join(rows)}</w:tbl>"


def docx(path, body, *, parts=None, rels="", main="word/document.xml", ns=NS, compress=zipfile.ZIP_DEFLATED, prolog=""):
    """A Word file whose main part holds `body`. `parts` are further parts by name, `rels` the main part's links."""
    folder, name = main.rsplit("/", 1)
    with zipfile.ZipFile(path, "w", compress) as z:
        z.writestr("_rels/.rels", f'<Relationships xmlns="{RELS}"><Relationship Id="a" Type="{R}/officeDocument" Target="{main}"/></Relationships>')
        z.writestr(main, f"{prolog}<w:document {ns}><w:body>{body}</w:body></w:document>")
        z.writestr(f"{folder}/_rels/{name}.rels", f'<Relationships xmlns="{RELS}">{rels}</Relationships>')
        for part, xml in (parts or {}).items():
            z.writestr(part, xml)
    return path


def rel(rid, kind, target):
    return f'<Relationship Id="{rid}" Type="{R}/{kind}" Target="{target}"/>'


@pytest.fixture
def word(tmp_path):
    def read(body, **kw):
        out = textdoc.read_document(docx(tmp_path / "a.docx", body, **kw), "docx")
        read.left_out = out.left_out
        return out.lines
    return read


@pytest.fixture
def web(tmp_path):
    def read(markup, encoding="utf-8"):
        path = tmp_path / "a.html"
        path.write_bytes(markup if isinstance(markup, bytes) else markup.encode(encoding))
        out = textdoc.read_document(path, "html")
        read.left_out, read.encoding = out.left_out, out.encoding
        return out.lines
    return read


# ---- web pages: what a reader sees


def test_a_table_row_is_one_line_with_its_cells_in_place(web):
    assert web("""<h1>Results</h1><table>
        <tr><th>Test</th><th>Result</th><th>Flag</th><th>Range</th></tr>
        <tr><td><b>Hemoglobin A1c</b></td><td> 5.4 <br>%</td><td></td><td>4.0&ndash;5.6</td></tr>
        <tr><td colspan=2>TSH</td><td>H</td><td>0.4-4.0</td></tr>
        </table><p>Done</p>""") == [
        "Results", "Test | Result | Flag | Range", "Hemoglobin A1c | 5.4 % | | 4.0–5.6", "TSH | | H | 0.4-4.0", "Done",
    ]


def test_a_cell_that_spans_rows_holds_its_column(web):
    assert web("<table><tr><td rowspan=2>Lipids</td><td>LDL</td><td>112</td></tr><tr><td>HDL</td><td>50</td></tr>"
               "<tr><td>TSH</td><td>x</td><td>2.1</td></tr></table>") == ["Lipids | LDL | 112", "| HDL | 50", "TSH | x | 2.1"]


def test_unclosed_tags_close_where_a_browser_closes_them(web):
    assert web("<table><tr><td>A1c<td>5.4<tr><td>TSH<td>2.1</table><ul><li>one<li>two</ul><p>a<p>b<div>c") == [
        "A1c | 5.4", "TSH | 2.1", "- one", "- two", "a", "b", "c",
    ]
    # An unclosed hidden paragraph hides only itself.
    assert web("<p hidden>secret<p>shown<table><tr><td style='display:none'>x<td>y<td>z</table>") == ["shown", "y | z"]


def test_a_layout_table_comes_out_line_by_line(web):
    assert web("<table><tr><td>Menu</td><td><p>Intro</p><table><tr><td>TSH</td><td>2.1</td></tr></table></td></tr></table>") == [
        "Menu", "Intro", "TSH | 2.1",
    ]


def test_a_long_comment_or_an_inner_table_leaves_the_result_on_one_line(web):
    comment = "".join(f"<p>comment {n}</p>" for n in range(14))
    row = "<table><tr><td>TSH</td><td>2.1</td><td>{}</td><td>mIU/L</td><td>0.4-4.0</td></tr></table>"
    assert web(row.format(comment)) == ["TSH | 2.1 | | mIU/L | 0.4-4.0", *(f"comment {n}" for n in range(14))]
    inner = "<table><tr><td>2.1</td><td>mIU/L</td></tr>{}</table>"
    one = "<table><tr><td>TSH</td><td>" + inner + "</td><td>0.4-4.0</td></tr></table>"
    assert web(one.format("")) == ["TSH | 2.1 | mIU/L | 0.4-4.0"]
    assert web(one.format("<tr><td>note</td></tr>")) == ["TSH | | 0.4-4.0", "2.1 | mIU/L", "note"]


def test_a_list_shows_only_what_is_chosen(web):
    options = "<option>Diabetes<option{}>Asthma</select>"
    assert web("<p>Seen<select>" + options.format("")) == ["Seen Diabetes"]  # a drop-down shows its first entry
    for kind in ("multiple", "size=4"):
        assert web(f"<p>Seen<select {kind}>" + options.format("")) == ["Seen"]
        assert web(f"<p>Seen<select {kind}>" + options.format(" selected")) == ["Seen Asthma"]


@pytest.mark.parametrize("markup", ["<p {}>m</p>", "<span {}>m</span>", "<table><tr><td {}>m</td></tr></table>", "<div {}><p>m</p></div>"])
def test_a_symbol_font_on_any_element_counts(web, markup):
    assert web(markup.format('style="font-family:Symbol"') + "<p>m</p>") == ["\u03bc", "m"]


def test_a_mark_the_converter_writes_never_hides_a_listed_identity(web):
    mask = textdoc.Masker(["Jane Sample", "AB-123-456"])
    lines = web("<p><s>Jane</s> Sample</p><p>Jane <sup>S</sup>ample</p><p>AB<sup>-</sup>123-456 and 10<sup>9</sup>/L</p>"
                "<p><s>Jane Sample 5.4</s> 5.6</p>")
    assert mask.lines(lines) == [
        "[struck out: [redacted]][redacted]", "[redacted]", "[redacted] and 10^9/L", "[struck out: [redacted] 5.4] 5.6",
    ]
    # A name that a strike cuts in two leaves the strike's marks, which say which value is crossed out.
    cut = web("<p>Jane <s>Sample 5.4</s> 5.6</p><p><s>5.4 Jane</s> Sample 5.6</p><p><s>Jane <sup>S</sup>ample 5.4</s> 5.6</p>")
    assert mask.lines(cut) == [
        "[redacted][struck out: [redacted] 5.4] 5.6", "[struck out: 5.4 [redacted]][redacted] 5.6", "[struck out: [redacted] 5.4] 5.6",
    ]
    assert [mask(line) for line in lines] == mask.lines(lines)


def test_a_name_or_address_over_cells_and_lines_is_masked_in_a_page_and_a_word_file(web, word):
    mask = textdoc.Masker(["Jane Sample", "12 Oak Lane, Springfield, IL 62704"])
    lines = web("<table><tr><td>Jane</td><td>Sample</td></tr><tr><td>TSH</td><td>2.1</td></tr></table>"
                "<p>12 Oak Lane<br>Springfield, IL<br>62704</p><p>LDL 112</p>")
    want = ["[redacted] | [redacted]", "TSH | 2.1", "[redacted]", "[redacted]", "[redacted]", "LDL 112"]
    assert mask.lines(lines) == want
    assert mask.lines(word(tbl(tr(tc(p("Jane")), tc(p("Sample"))), tr(tc(p("TSH")), tc(p("2.1"))))
                           + p("12 Oak Lane") + p("Springfield, IL") + p("62704") + p("LDL 112"))) == want
    assert mask.lines(["[text box] Jane", "[text box] Sample 5.4"]) == ["[text box] [redacted]", "[text box] [redacted] 5.4"]


def test_hidden_text_scripts_and_comments_are_left_out_and_counted(web):
    lines = web("""<html><head><title>My results</title><style>p{}</style><script>var a = "5.9";</script></head><body>
        <!-- LDL 999 --><p>LDL 112</p><p style="display: none">LDL 113</p><p style="color:red; VISIBILITY:hidden">LDL 114</p>
        <div hidden><p>LDL 115</p><script>x</script><p>LDL 116</p></div><p style="font-size:0">LDL 117</p><p style="opacity:0.5">HDL 50</p>
        <template><p>LDL 118</p></template><noscript>LDL 119</noscript><svg><text>LDL 120</text></svg>
        <p style="font-size:0.9em">TSH 2.1</p><!-- unclosed LDL 121""")
    assert lines == ["My results", "LDL 112", "HDL 50", "TSH 2.1"]
    assert web.left_out == {"hidden": 4}
    assert doclines.left_out_words(web.left_out) == "4 hidden passages"


def test_nothing_a_page_points_to_is_read(web, tmp_path):
    (tmp_path / "frame.html").write_text("LDL 999", encoding="utf-8")
    lines = web('<p>LDL 112</p><iframe src="frame.html"></iframe><img src="https://example.invalid/a.png" alt="LDL 113">'
                '<a href="https://example.invalid/?id=000-secret">Open</a><img src="t.gif" width=1 height=1>')
    assert lines == ["LDL 112", "Open"] and web.left_out == {"pictures": 2}  # no address, no alt text; a counting pixel is nothing


def test_powers_footnotes_and_struck_out_values(web):
    assert web("<p>WBC 4.1 x10<sup>9</sup>/L</p><p>TSH 5.4<sup>1</sup></p><p>TSH 5.4 <sup>a</sup></p><p>June 1<sup>st</sup></p>"
               "<p>LDL <s>112</s> 118</p><p>B<sub>12</sub> 400</p>") == [
        "WBC 4.1 x10^9/L", "TSH 5.4^1", "TSH 5.4 ^a", "June 1st", "LDL [struck out: 112] 118", "B12 400",
    ]


def test_the_symbol_font_never_turns_micrograms_into_milligrams(web, word):
    assert web("<p>50 <font face='Symbol'>m</font>g, <span style='font-family:Symbol'>\u00a3</span> 4</p>") == ["50 \u03bcg, \u2264 4"]
    assert word(f'<w:p>{r("50 ")}{r("m", "<w:rFonts w:ascii=&quot;Symbol&quot;/>".replace("&quot;", chr(34)))}{r("g ")}'
                f'<w:r><w:sym w:font="Symbol" w:char="F0A3"/></w:r>{r(" 4 ")}<w:r><w:sym w:font="Webdings" w:char="F041"/></w:r>'
                f'<w:r><w:sym w:font="Wingdings" w:char="F0FE"/></w:r>{r(" yes")}</w:p>') == ["50 \u03bcg \u2264 4 [symbol][x] yes"]


def test_a_forms_answers_read_as_ticked_or_not(web):
    assert web("""<p><input type=checkbox checked> Asthma <input type=checkbox> Diabetes</p>
        <p>Weight <input value="82 kg"> <input type=hidden value="token"><input type=password value="pw"></p>
        <p>Smoker <select><option>Yes<option selected>Never<option>Former</select></p><textarea>two
lines</textarea>""") == ["[x] Asthma [ ] Diabetes", "Weight 82 kg", "Smoker Never", "two", "lines"]


def test_encodings(web):
    assert web("<p>Müller 5 µg</p>") == ["Müller 5 µg"] and web.encoding == "utf-8"
    assert web("<p>Müller</p>", "utf-16") == ["Müller"]
    assert web('<meta charset="iso-8859-2"><p>Łódź</p>', "iso-8859-2") == ["Łódź"] and web.encoding.startswith("iso-8859-2")
    assert web('<meta charset="iso-8859-1"><p>\u2013 5</p>', "cp1252") == ["– 5"]
    assert web(b"<p>M\xfcller</p>") == ["Müller"] and web.encoding == "cp1252"  # a guess, which Review marks
    assert web(b'<meta charset="rot13"><p>M\xfcller</p>') == ["Müller"]  # only known charsets, never any codec Python has
    with pytest.raises(ValueError):
        web(b"<p>a\x00b</p>")


def test_marks_that_reorder_text_are_removed(web):
    assert web("<p>LDL \u202e211\u202c mg\u200e/dL\u2028H</p>") == ["LDL 211 mg/dL H"]


def test_preformatted_text_keeps_its_lines_and_spaces(web):
    assert web("<pre>TSH     2.1\nLDL     112</pre>") == ["TSH     2.1", "LDL     112"]


# ---- hostile web pages


@pytest.mark.parametrize("markup", [
    "<div>" * 200_000,
    "<table><tr><td>" * 5_000,
    "<p>" * 299_000,
    "</p>" * 1_000_000,
    "</b>" * 1_000_000 + "x",
    "<" * 2_000_000,
    "<!--" * 500_000,
    "<a " + "b=c " * 500_000 + ">x</a>",
    "<!DOCTYPE " + "[" * 1_000_000,
    "<b>" * 499 + "</i>" * 250_000,
    "&" * 2_000_000,
    '<p style="' + "display:" * 200_000 + '">x</p>',
    '<p style="' + "/*" * 500_000 + '">x</p>',
    "<table><tr>" + "<td colspan=9999 rowspan=9999>" * 100_000,
    " " * 9_000_000 + "x",
    "<sup>1</sup>" * 100_000,
    "x" * 9_000_000,
])
def test_a_hostile_page_ends_soon_and_with_little_text(web, markup):
    start = time.monotonic()
    try:
        lines = web(markup)
    except UserError as exc:
        assert "a.html" not in str(exc)
    else:
        assert sum(map(len, lines)) <= textdoc.MAX_BYTES + 10_000
    assert time.monotonic() - start < 30


def test_a_huge_page_is_refused_before_it_is_read(web):
    with pytest.raises(UserError, match="over 10 MB"):
        web(b" " * 10_000_001)


# ---- Word files: what the finished page shows


def test_word_tables_keep_a_result_on_one_line(word):
    assert word(p("Results") + tbl(
        tr("Test", "Result", "Flag", "Range"),
        tr(tc(p("TSH") ), tc(p("2.1") + p("mIU/L")), "", "0.4-4.0"),
        tr(tc("LDL", '<w:gridSpan w:val="2"/>'), "H", "0-99"),
        tr(tc("Lipids", '<w:vMerge w:val="restart"/>'), "HDL", "50", ">40"),
        tr(tc("ghost", "<w:vMerge/>"), "Trig", "90", "<150".replace("<", "&lt;")),
        tr("LDL old", "130", "", "", pr='<w:del w:id="1" w:author="x"/>'),
        tr("Ferritin", "38", "", "", pr='<w:gridBefore w:val="1"/>'),
    )) == [
        "Results", "Test | Result | Flag | Range", "TSH | 2.1 mIU/L | | 0.4-4.0", "LDL | | H | 0-99", "Lipids | HDL | 50 | >40",
        "| Trig | 90 | <150", "| Ferritin | 38",
    ]


def test_tracked_changes_read_as_the_finished_text(word):
    body = (f'<w:p>{r("LDL ")}<w:del w:id="1"><w:r><w:delText>112</w:delText></w:r></w:del><w:ins w:id="2">{r("118")}</w:ins>'
            f'<w:moveFrom w:id="3">{r(" gone")}</w:moveFrom><w:moveTo w:id="4">{r(" mg/dL")}</w:moveTo></w:p>'
            '<w:p><w:pPr><w:rPr><w:del w:id="5"/></w:rPr></w:pPr>' + r("one ") + "</w:p>" + p("line")
            + p("A", rpr="<w:rPrChange><w:rPr><w:vanish/><w:strike/></w:rPr></w:rPrChange>"))
    assert word(body) == ["LDL 118 mg/dL", "one line", "A"]
    assert word.left_out == {"deleted": 1}


def test_hidden_struck_and_raised_text_by_run_and_by_style(word):
    styles = (f'<w:styles {NS}><w:style w:styleId="base"><w:rPr><w:vanish/></w:rPr></w:style>'
              '<w:style w:styleId="child"><w:basedOn w:val="base"/></w:style><w:style w:styleId="loop"><w:basedOn w:val="loop"/></w:style>'
              '<w:style w:styleId="old"><w:rPr><w:strike/></w:rPr></w:style></w:styles>')
    body = (p("LDL 1", rpr="<w:vanish/>") + p("LDL 2", ppr='<w:pStyle w:val="child"/>') + p("LDL 3", rpr='<w:rStyle w:val="child"/>')
            + p("LDL 4", ppr='<w:pStyle w:val="child"/>', rpr='<w:vanish w:val="0"/>') + p("LDL 5", ppr='<w:pStyle w:val="loop"/>')
            + p("LDL 6", rpr='<w:rStyle w:val="old"/>') + f'<w:p>{r("10")}{r("9", "<w:vertAlign w:val=" + chr(34) + "superscript" + chr(34) + "/>")}{r("/L")}</w:p>')
    lines = word(body, parts={"word/styles.xml": styles}, rels=rel("s", "styles", "styles.xml"))
    assert lines == ["LDL 4", "LDL 5", "[struck out: LDL 6]", "10^9/L"] and word.left_out == {"hidden": 1}  # one stretch, so one


def test_headers_notes_and_boxes_are_marked(word):
    box = f"<w:txbxContent>{p('Fasting: yes')}{tbl(tr('TSH', '2.1'))}</w:txbxContent>"
    body = (
        f'<w:p>{r("TSH 5.4")}<w:r><w:footnoteReference w:id="7"/></w:r><w:r><mc:AlternateContent><mc:Choice Requires="wps">{box}</mc:Choice>'
        f'<mc:Fallback><w:pict>{box}</w:pict></mc:Fallback></mc:AlternateContent></w:r>{r(" H")}<w:r><w:endnoteReference w:id="2"/></w:r></w:p>'
        '<w:p><w:r><w:commentReference w:id="0"/></w:r></w:p>'
        '<w:sectPr><w:headerReference w:type="first" r:id="h1"/><w:headerReference r:id="h2"/><w:footerReference r:id="f1"/></w:sectPr>'
    )
    parts = {
        "word/header1.xml": f"<w:hdr {NS}>{p('Example Clinic')}</w:hdr>", "word/header2.xml": f"<w:hdr {NS}>{p('Example Clinic')}</w:hdr>",
        "word/footer1.xml": f"<w:ftr {NS}>{p('Page 1')}</w:ftr>",
        "word/footnotes.xml": f'<w:footnotes {NS}><w:footnote w:type="separator" w:id="0">{p("---")}</w:footnote>'
                              f'<w:footnote w:id="3">{p("not referred to")}</w:footnote><w:footnote w:id="7">{p("Repeat in May")}</w:footnote></w:footnotes>',
        "word/endnotes.xml": f'<w:endnotes {NS}><w:endnote w:id="2">{p("High")}</w:endnote></w:endnotes>',
    }
    rels = (rel("h1", "header", "header1.xml") + rel("h2", "header", "/word/header2.xml") + rel("f1", "footer", "footer1.xml")
            + rel("n", "footnotes", "footnotes.xml") + rel("e", "endnotes", "endnotes.xml"))
    assert word(body, parts=parts, rels=rels) == [
        "[header] Example Clinic", "TSH 5.4^1 H^e1", "[text box] Fasting: yes", "[text box] TSH | 2.1",
        "[footer] Page 1", "[footnote] ^1 Repeat in May", "[endnote] ^e1 High",
    ]
    assert word.left_out == {"comments": 1}


def test_breaks_lists_forms_and_pictures(word):
    body = (
        '<w:p><w:r><w:t>TSH</w:t><w:tab/><w:t>2.1</w:t><w:br/><w:t>non</w:t><w:noBreakHyphen/><w:t>fasting</w:t></w:r></w:p>'
        + p("first", ppr='<w:tabs><w:tab w:val="left" w:pos="1"/></w:tabs><w:numPr><w:numId w:val="2"/></w:numPr>')
        + p("plain", ppr='<w:numPr><w:numId w:val="0"/></w:numPr>')
        + '<w:p><w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:checkBox><w:default w:val="1"/><w:checked w:val="0"/></w:checkBox></w:ffData></w:fldChar>'
          '</w:r><w:r><w:instrText>FORMCHECKBOX</w:instrText></w:r>' + r("Diabetes \u2612 Asthma") + "</w:p>"
        + '<w:p><w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:ddList><w:result w:val="1"/><w:listEntry w:val="Yes"/><w:listEntry w:val="Never"/>'
          '</w:ddList></w:ffData></w:fldChar></w:r></w:p>'
        + "<w:p><w:r><pic:pic/><w:object><v:imagedata/></w:object></w:r></w:p>"
        + "<w:p><m:oMath><m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>40</m:t></m:r></m:den></m:f></m:oMath></w:p>"
    )
    assert word(body) == ["TSH\t2.1", "non-fasting", "- first", "plain", "[ ] Diabetes [x] Asthma", "Never", "1/40"]
    assert word.left_out == {"pictures": 1, "embedded": 1}
    assert doclines.left_out_words(word.left_out) == "1 picture and 1 embedded document"


def test_other_word_files_that_are_sound(word):
    assert word(p("Strict"), ns=f'xmlns:w="{STRICT}"') == ["Strict"]
    assert word(p("Renamed"), main="word/document2.xml") == ["Renamed"]
    assert word(p("Stored"), compress=zipfile.ZIP_STORED) == ["Stored"]


def test_a_file_of_pictures_alone_says_to_save_a_pdf(word, web):
    with pytest.raises(UserError, match="only pictures.*save it as PDF"):
        word("<w:p><w:r><pic:pic/></w:r></w:p>")
    with pytest.raises(UserError, match="only pictures"):
        web("<img src=scan.png>")


# ---- hostile Word files


def refused(path, match="can't be opened"):
    with pytest.raises(doclines.ConvertError, match=match) as err:
        textdoc.read_document(path, "docx")
    assert path.name not in str(err.value) and str(path.parent) not in str(err.value)
    return err.value


def test_entities_are_refused(tmp_path):
    lol = '<!DOCTYPE a [<!ENTITY a "x"><!ENTITY b "&a;&a;&a;"><!ENTITY f SYSTEM "file:///C:/Windows/win.ini">]>'
    refused(docx(tmp_path / "e.docx", p("&f;&b;"), prolog=lol))
    refused(docx(tmp_path / "s.docx", p("a"), parts={"word/styles.xml": f"{lol}<w:styles {NS}/>"}, rels=rel("s", "styles", "styles.xml")))


def test_a_zip_bomb_stops_at_the_limit(tmp_path, monkeypatch):
    path = docx(tmp_path / "bomb.docx", "<w:p/>" + " " * 60_000_000)
    assert path.stat().st_size < 100_000
    refused(path, "unpacks to more")
    # A lying directory changes nothing: the bytes that come out are what is counted.
    monkeypatch.setattr(docx_lines, "MAX_UNPACKED", 1000)
    refused(docx(tmp_path / "small.docx", p("x" * 2000)), "unpacks to more")


def test_damaged_and_foreign_files_are_refused(tmp_path):
    good = docx(tmp_path / "good.docx", p("TSH 2.1")).read_bytes()
    for name, data in {
        "cut.docx": good[: len(good) // 2], "noise.docx": b"PK\x03\x04" + bytes(range(256)) * 8, "head.docx": b"PK\x03\x04",
        "flip.docx": good.replace(b"word/document.xml", b"word/document.xmk", 1),
        "many.docx": good[:-12] + b"\xff\xff" + good[-10:],
        "old.docx": docx_lines._OLE + b"\0" * 600,
    }.items():
        (tmp_path / name).write_bytes(data)
        assert refused(tmp_path / name).problem == "unreadable"
    refused(docx(tmp_path / "xml.docx", "<w:p>"))
    refused(docx(tmp_path / "deep.docx", "<w:p>" * 5000 + "</w:p>" * 5000), "nested too deeply")
    refused(docx(tmp_path / "rows.docx", "<w:tc/>"))
    with zipfile.ZipFile(tmp_path / "sheet.docx", "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
    refused(tmp_path / "sheet.docx")
    locked = tmp_path / "locked.docx"
    locked.write_bytes(docx_lines._OLE + b"\0" * 600 + "EncryptedPackage".encode("utf-16-le"))
    assert refused(locked, "locked with a password").problem == "encrypted"


def test_two_parts_with_one_name_are_refused(tmp_path):
    path = docx(tmp_path / "twice.docx", p("TSH 2.1"))
    with pytest.warns(UserWarning), zipfile.ZipFile(path, "a") as z:
        z.writestr("word/document.xml", f"<w:document {NS}><w:body>{p('TSH 9.9')}</w:body></w:document>")
    refused(path)


def test_a_link_out_of_the_file_is_not_followed(tmp_path):
    out = tmp_path / "outside.xml"
    out.write_text(f"<w:hdr {NS}>{p('outside')}</w:hdr>", encoding="utf-8")
    body = p("TSH 2.1") + '<w:sectPr><w:headerReference r:id="h"/><w:headerReference r:id="x"/></w:sectPr>'
    rels = (rel("h", "header", "../../outside.xml") + f'<Relationship Id="x" Type="{R}/header" TargetMode="External" Target="{out.as_uri()}"/>')
    assert textdoc.read_lines(docx(tmp_path / "l.docx", body, rels=rels), "docx")[0] == ["TSH 2.1"]


def test_too_much_text_says_split_it(word, web):
    with pytest.raises(UserError, match="KB of text; scan the record folders again"):
        word(p("x" * 1000) * 400)
    with pytest.raises(UserError, match="3,000 lines"):
        web("<p>x</p>" * 3001)


# ---- through the inventory, extract, Review and the brief


ROWS = {"doc_type": "lab_report", "doc_date": "2025-03-14",
        "lab_results": [{"line": 3, "analyte": "TSH", "value": "2.1", "unit": "mIU/L", "ref_range": "0.4-4.0"}]}


@pytest.fixture(params=["docx", "html", "htm"])
def doc(request, fx):
    """The same page in each format, inventoried: a patient line, a heading row and one result."""
    fmt = request.param
    who = f"Patient: {OWNER}, {ADDRESS}, phone {PHONE}, {EMAIL}"
    path = fx.cfg.raw_roots["pa1"] / f"results.{fmt}"
    if fmt == "docx":
        docx(path, p(who) + tbl(tr("Test", "Result", "Range"), tr("TSH", "2.1 mIU/L", "0.4-4.0"))
             + '<w:p><w:del w:id="1"><w:r><w:delText>old</w:delText></w:r></w:del></w:p>')
    else:
        path.write_text(f"<p>{who}</p><table><tr><th>Test<th>Result<th>Range<tr><td>TSH<td>2.1 mIU/L<td>0.4-4.0</table><p hidden>old</p>", encoding="utf-8")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    return SimpleNamespace(fx=fx, path=path, fmt=fmt, sha=sha, doc_id=sha[:16], version="docx-1" if fmt == "docx" else "html-1")


def _staged(d):
    return json.loads((d.fx.data_root / "staging" / "pa" / f"{d.doc_id}.json").read_text(encoding="utf-8"))


def _entry(d):
    return inventory.Inventory.load(d.fx.data_root / "private" / "inventory.json").entries[d.doc_id]


def test_the_whole_way_to_review(doc):
    e = _entry(doc)
    assert (e.kind, e.format, e.source_kind, e.lines, e.problem) == ("text", doc.fmt, "text", 3, None)
    fake = FakeTranscriber({doc.sha: ROWS})
    rep = extract.run_extract(doc.fx.cfg, fake, [doc.doc_id])
    assert rep.staged == 1, rep.problems
    (sent,) = fake.calls
    assert sent.converter == doc.version and sent.pages == () and "TSH | 2.1 mIU/L | 0.4-4.0" in sent.text
    assert not any(x in sent.text for x in (OWNER, ADDRESS, PHONE, EMAIL, "old"))
    s = _staged(doc)
    assert s["converter"] == doc.version and s["checks"] == []
    assert s["record"]["extractor_version"] == f"{TEXT_PROMPT_VERSION}+{doc.version}+fake" and s["record"]["lab_results"][0]["value_num"] == 2.1
    page = review_screen.screen(doc.fx.data_root, "pa", doc.doc_id, cfg=doc.fx.cfg)
    assert page["text_lines"][2] == "TSH | 2.1 mIU/L | 0.4-4.0" and page["rendered_markdown"] is None
    assert page["converted"]["left_out"] == ("1 tracked deletion" if doc.fmt == "docx" else "1 hidden passage")
    # Read again, the kept reply answers: nothing is sent.
    again = extract.run_extract(doc.fx.cfg, fake, [doc.doc_id])
    assert again.cached == 1 and len(fake.calls) == 1


def test_kept_as_a_local_note(doc):
    rep = extract.run_extract(doc.fx.cfg, None, [doc.doc_id], text_as_note=True)
    assert rep.staged == 1, rep.problems
    rec = _staged(doc)["record"]
    assert rec["extractor_version"] == f"text-note-{doc.version}" and "TSH | 2.1" in rec["notes"][0]["text"] and OWNER not in rec["notes"][0]["text"]


def test_the_cited_lines_are_appended_to_a_brief(doc):
    import pymupdf

    from diagnoser import brief

    blank = pymupdf.open()
    blank.new_page()
    pdf, appended, missing = brief.append_pages(doc.fx.cfg, blank.tobytes(), [{"label": "D1", "doc_id": doc.doc_id, "lines": [[3, 3]]}])
    assert (appended, missing) == (1, 0)
    text = pymupdf.open("pdf", pdf)[1].get_text()
    assert "3  TSH | 2.1 mIU/L | 0.4-4.0" in text and OWNER not in text


def test_a_rescan_takes_up_files_listed_as_other_and_leaves_the_rest_alone(doc, monkeypatch):
    path = doc.fx.data_root / "private" / "inventory.json"
    inv = inventory.Inventory.load(path)
    before = {k: v.to_json() for k, v in inv.entries.items()}
    for e in inv.entries.values():
        e.classifier = "c2"
        if e.doc_id == doc.doc_id:
            e.kind, e.lines = "other", None
    path.write_text(inv.to_json(), encoding="utf-8")
    read = []
    real = pages.classify_file
    monkeypatch.setattr(inventory, "classify_file", lambda p, kind, fmt: read.append(kind) or real(p, kind, fmt))
    inventory.write(doc.fx.cfg, inventory.scan(doc.fx.cfg).inventory)
    assert {k: v.to_json() for k, v in inventory.Inventory.load(path).entries.items()} == before
    assert "pdf" not in read and "tabular" not in read


def test_a_locked_word_file_and_a_binary_page_in_the_inventory(fx):
    raw = fx.cfg.raw_roots["pa1"]
    (raw / "locked.docx").write_bytes(docx_lines._OLE + "EncryptedPackage".encode("utf-16-le"))
    (raw / "not a page.html").write_bytes(b"<p>" + b"x" * 2000 + b"\x00")
    (raw / "text.docx").write_text("just text", encoding="utf-8")
    (raw / "long.html").write_text("<p>x</p>" * 4000, encoding="utf-8")
    by = {e.path: e for e in inventory.scan(fx.cfg).inventory.entries.values()}
    assert (by["locked.docx"].kind, by["locked.docx"].problem) == ("text", "encrypted")
    assert by["not a page.html"].kind == by["text.docx"].kind == "other"
    assert (by["long.html"].kind, by["long.html"].problem, by["long.html"].part.total) == ("text", None, 2)  # read in parts (long_texts.py)


def test_converters_use_the_standard_library_alone():
    import ast
    import sys
    from pathlib import Path

    for module in (doclines, docx_lines, html_lines):
        for node in ast.walk(ast.parse(Path(module.__file__).read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module] if isinstance(node, ast.ImportFrom) else []
            for name in names:
                top = name.split(".")[0]
                assert top == "diagnoser" or top in sys.stdlib_module_names, name
                assert top not in ("urllib", "http", "socket", "subprocess")
