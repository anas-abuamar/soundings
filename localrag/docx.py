"""Write a Word document (.docx) with only the standard library: a title, headings, paragraphs with bold, italic
and code, bullet and numbered lists, tables, code blocks and PNG pictures. Enough for exporting a notebook.

    doc = Docx()
    doc.title("Lobster notes")
    doc.markdown("## Landings\\nValue rose **12%** in 2021.")
    doc.image(png_bytes, "Figure 1")
    open("notes.docx", "wb").write(doc.save())
"""
import io
import re
import struct
import zipfile
from xml.sax.saxutils import escape

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
PAGE_TWIPS = 9360   # 6.5 inches of text width (Letter with 1-inch margins)
EMU_PER_PX = 9525   # at 96 pixels per inch
INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")
INLINE = re.compile(r"(\*\*[^*]+?\*\*|`[^`]+`|(?<![\w*])\*[^*\s][^*]*?\*(?![\w*]))")
LIST = re.compile(r"^\s*([-*•]|\d+[.)])\s+(.*)")


def _t(text):
    return escape(INVALID.sub("", str(text)))


def _runs(text, bold=False, size=None):
    """Runs for one line of Markdown-ish text: **bold**, *italic* and `code`."""
    out = []
    for part in INLINE.split(text):
        if not part:
            continue
        props, body = [], part
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            props.append("<w:b/>")
            body = part[2:-2]
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            props.append('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/><w:shd w:val="clear" w:fill="F2F4F5"/>')
            body = part[1:-1]
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            props.append("<w:i/>")
            body = part[1:-1]
        if bold and "<w:b/>" not in props:
            props.append("<w:b/>")
        if size:
            props.append(f'<w:sz w:val="{size}"/>')
        rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
        out.append(f'<w:r>{rpr}<w:t xml:space="preserve">{_t(body)}</w:t></w:r>')
    return "".join(out)


def _png_size(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Only PNG pictures can be added.")
    return struct.unpack(">II", data[16:24])


class Docx:
    def __init__(self):
        self.body, self.images, self.lists = [], [], 0

    # -- blocks -------------------------------------------------------------------------------------------------
    def _p(self, inner, style=None, extra=""):
        ppr = f'<w:pStyle w:val="{style}"/>' if style else ""
        self.body.append(f"<w:p><w:pPr>{ppr}{extra}</w:pPr>{inner}</w:p>")

    def title(self, text):
        self._p(_runs(text), "Title")

    def heading(self, text, level=1):
        self._p(_runs(text), f"Heading{min(max(level, 1), 3)}")

    def para(self, text, style=None):
        self._p(_runs(text), style)

    def note(self, text):
        self._p(_runs(text), "Subtle")

    def list_item(self, text, numbered=False, num_id=None):
        self._p(_runs(text), "ListParagraph",
                f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{num_id if numbered else 1}"/></w:numPr>')

    def new_numbered_list(self):
        self.lists += 1
        return self.lists + 1  # numId 1 is bullets; each numbered list gets its own id so it starts at 1

    def code(self, text):
        for line in str(text).split("\n") or [""]:
            self._p(f'<w:r><w:t xml:space="preserve">{_t(line)}</w:t></w:r>', "Code")

    def table(self, rows, header=True, numeric=None):
        """rows: lists of cell strings. numeric: column indexes to right-align."""
        if not rows:
            return
        n = max(len(r) for r in rows)
        width = PAGE_TWIPS // n
        numeric = set(numeric or ())
        out = [f'<w:tbl><w:tblPr><w:tblStyle w:val="Grid"/><w:tblW w:w="{width * n}" w:type="dxa"/>'
               f'<w:tblLayout w:type="autofit"/></w:tblPr><w:tblGrid>' + f'<w:gridCol w:w="{width}"/>' * n +
               "</w:tblGrid>"]
        for i, row in enumerate(rows):
            head = header and i == 0
            trpr = "<w:trPr><w:tblHeader/></w:trPr>" if head else ""
            cells = []
            for j in range(n):
                text = str(row[j]) if j < len(row) else ""
                shade = '<w:shd w:val="clear" w:fill="E1EFF9"/>' if head else ""
                jc = '<w:jc w:val="right"/>' if j in numeric and not head else ""
                cells.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>'
                             f'<w:p><w:pPr><w:pStyle w:val="TableText"/>{jc}</w:pPr>{_runs(text, bold=head)}</w:p></w:tc>')
            out.append(f"<w:tr>{trpr}{''.join(cells)}</w:tr>")
        out.append("</w:tbl>")
        self.body.append("".join(out))
        self._p("", "TableText")  # Word needs a paragraph between a table and what follows

    def image(self, png, caption=None, max_width_px=620, align="center", space_after=0):
        w, h = _png_size(png)
        scale = min(1.0, max_width_px / w)
        cx, cy = int(w * scale * EMU_PER_PX), int(h * scale * EMU_PER_PX)
        self.images.append(png)
        n = len(self.images)
        self.body.append(
            f'<w:p><w:pPr><w:spacing w:after="{space_after}"/><w:jc w:val="{align}"/></w:pPr><w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" '
            f'distR="0"><wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{n}" name="Picture {n}"/>'
            f'<a:graphic xmlns:a="{A}"><a:graphicData uri="{PIC}"><pic:pic xmlns:pic="{PIC}"><pic:nvPicPr>'
            f'<pic:cNvPr id="{n}" name="image{n}.png"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
            f'<a:blip r:embed="rIdImage{n}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm>'
            f'<a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/>'
            f'</a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>')
        if caption:
            self._p(_runs(caption), "Caption")

    def markdown(self, text, base_level=2):
        """The Markdown the app shows: headings, lists, tables, code fences and paragraphs."""
        lines = str(text).replace("\r", "").split("\n")
        i = 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("```"):
                block = []
                for i in range(i + 1, len(lines)):
                    if lines[i].startswith("```"):
                        break
                    block.append(lines[i])
                self.code("\n".join(block))
                i += 1
                continue
            h = re.match(r"^(#{1,6})\s+(.*)", line)
            if h:
                self.heading(h.group(2), min(base_level + len(h.group(1)) - 1, 3))
                i += 1
                continue
            if re.match(r"^\s*\|.*\|\s*$", line) and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
                rows = [[c.strip() for c in line.strip().strip("|").split("|")]]
                i += 2
                while i < len(lines) and re.match(r"^\s*\|.*\|\s*$", lines[i]):
                    rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                    i += 1
                self.table(rows)
                continue
            m = LIST.match(line)
            if m:
                numbered = m.group(1)[0].isdigit()
                num_id = self.new_numbered_list() if numbered else None
                while i < len(lines) and (m := LIST.match(lines[i])):
                    self.list_item(m.group(2), numbered, num_id)
                    i += 1
                continue
            if not line.strip():
                i += 1
                continue
            para = []
            while i < len(lines) and lines[i].strip() and not lines[i].startswith("```") \
                    and not re.match(r"^#{1,6}\s", lines[i]) and not LIST.match(lines[i]):
                para.append(lines[i].strip())
                i += 1
            self.para(" ".join(para))

    # -- the file -----------------------------------------------------------------------------------------------
    def save(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", CONTENT_TYPES)
            z.writestr("_rels/.rels", ROOT_RELS)
            rels = "".join(f'<Relationship Id="rIdImage{n}" Type="{R}/image" Target="media/image{n}.png"/>'
                           for n in range(1, len(self.images) + 1))
            z.writestr("word/_rels/document.xml.rels",
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                       '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                       f'<Relationship Id="rIdStyles" Type="{R}/styles" Target="styles.xml"/>'
                       f'<Relationship Id="rIdNumbering" Type="{R}/numbering" Target="numbering.xml"/>'
                       f"{rels}</Relationships>")
            z.writestr("word/document.xml",
                       f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W}" '
                       f'xmlns:r="{R}" xmlns:wp="{WP}"><w:body>{"".join(self.body)}<w:sectPr>'
                       f'<w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" '
                       f'w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>')
            z.writestr("word/styles.xml", STYLES)
            z.writestr("word/numbering.xml", numbering(self.lists))
            for n, png in enumerate(self.images, 1):
                z.writestr(f"word/media/image{n}.png", png)
        return buf.getvalue()


CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/word/numbering.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/></Types>')
ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/></Relationships>')


def _style(sid, name, ppr="", rpr="", based="Normal", kind="paragraph", extra=""):
    return (f'<w:style w:type="{kind}" w:styleId="{sid}"><w:name w:val="{name}"/>'
            + (f'<w:basedOn w:val="{based}"/>' if based else "") + extra
            + (f"<w:pPr>{ppr}</w:pPr>" if ppr else "") + (f"<w:rPr>{rpr}</w:rPr>" if rpr else "") + "</w:style>")


STYLES = (
    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault>'
    '<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/><w:sz w:val="22"/>'
    '<w:szCs w:val="22"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
    '<w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
    + _style("Normal", "Normal", based=None, extra='<w:qFormat/>')
    + _style("Title", "Title", '<w:spacing w:after="80"/>', '<w:b/><w:sz w:val="44"/><w:color w:val="183C68"/>',
             extra='<w:next w:val="Normal"/><w:qFormat/>')
    + _style("Heading1", "heading 1", '<w:keepNext/><w:spacing w:before="360" w:after="120"/><w:outlineLvl w:val="0"/>',
             '<w:b/><w:sz w:val="32"/><w:color w:val="183C68"/>', extra='<w:next w:val="Normal"/><w:qFormat/>')
    + _style("Heading2", "heading 2", '<w:keepNext/><w:spacing w:before="240" w:after="80"/><w:outlineLvl w:val="1"/>',
             '<w:b/><w:sz w:val="26"/><w:color w:val="0067A3"/>', extra='<w:next w:val="Normal"/><w:qFormat/>')
    + _style("Heading3", "heading 3", '<w:keepNext/><w:spacing w:before="200" w:after="60"/><w:outlineLvl w:val="2"/>',
             '<w:b/><w:sz w:val="23"/>', extra='<w:next w:val="Normal"/><w:qFormat/>')
    + _style("Subtle", "Subtle note", rpr='<w:i/><w:color w:val="5C6873"/><w:sz w:val="20"/>')
    + _style("Caption", "caption", '<w:jc w:val="center"/>', '<w:i/><w:color w:val="5C6873"/><w:sz w:val="18"/>')
    + _style("ListParagraph", "List Paragraph", '<w:spacing w:after="60"/><w:ind w:left="720"/><w:contextualSpacing/>')
    + _style("Code", "Code", '<w:spacing w:after="0" w:line="240" w:lineRule="auto"/><w:shd w:val="clear" w:fill="F2F4F5"/>',
             '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/><w:sz w:val="18"/>')
    + _style("TableText", "Table text", '<w:spacing w:after="0" w:line="240" w:lineRule="auto"/>', '<w:sz w:val="19"/>')
    + '<w:style w:type="table" w:styleId="Grid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>'
    + "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="C9D8E5"/>'
              for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
    + '</w:tblBorders><w:tblCellMar><w:top w:w="40" w:type="dxa"/><w:left w:w="90" w:type="dxa"/>'
      '<w:bottom w:w="40" w:type="dxa"/><w:right w:w="90" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
    + "</w:styles>")


def numbering(n_numbered):
    """numId 1: bullets. numId 2 and up: numbered lists, each restarting at 1."""
    bullet = (f'<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="singleLevel"/><w:lvl w:ilvl="0">'
              '<w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/>'
              '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl></w:abstractNum>')
    decimal = (f'<w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="singleLevel"/><w:lvl w:ilvl="0">'
               '<w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/><w:lvlJc w:val="left"/>'
               '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl></w:abstractNum>')
    nums = '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>' + "".join(
        f'<w:num w:numId="{k}"><w:abstractNumId w:val="1"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/>'
        f'</w:lvlOverride></w:num>' for k in range(2, n_numbered + 2))
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering xmlns:w="{W}">'
            f"{bullet}{decimal}{nums}</w:numbering>")
