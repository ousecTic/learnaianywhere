#!/usr/bin/env python3
"""Makes the course's video transcripts as Word and PDF files, from the captions.

Transcripts are never kept or edited by hand: they are made from the .vtt captions
in Google Drive, so after a caption is fixed this script is simply run again. The
text follows the course player's own transcript (transcriptText in
course/player/index.html): cue numbers, timings, NOTE and STYLE blocks are dropped,
tags removed, lines joined, and the cues grouped into paragraphs of about five that
end where a sentence ends. A caption line wholly in square brackets describes what
is shown rather than said; it stands on its own line, in italics, after the words
"Picture description:".

    python -I scripts/transcripts.py team4tech [--package en] [--out build/team4tech]
    python -I scripts/transcripts.py build --list LIST.json --vtt-dir DIR --out DIR

team4tech  Downloads the package's captions fresh from Drive and writes, for each
           page of the Team4Tech teacher section (the Introduction and the four
           lessons), a folder such as "1 Lesson 1 - What is AI" holding that page's
           transcript (.docx and .pdf, named with the course version) and its
           captions renamed in order, such as "Lesson 1 - 2 - What is AI.vtt". The
           captions are kept byte for byte as Drive has them.
build      Writes the transcript files from captions already on disk. LIST.json:
             {"title": "...", "lang": "en-US", "rtl": false, "font": "Calibri",
              "labels": {"video": "Video {n}: {title}", "picture": "Picture description:"},
              "documents": [{"file": "name without extension", "heading": "Lesson 1: What is AI",
                             "videos": [{"title": "Objectives", "vtt": "path under --vtt-dir"}]}]}
           Only "documents" is required; the rest default to English.

Each Word file has a real Title, a Heading 1 for the page and a Heading 2 per
video, and its language set (and right-to-left text when rtl is true, for Arabic
and Urdu; font sets the font for every script, for Hindi and Urdu). The PDF is
exported from that Word file by Microsoft Word, or LibreOffice if Word isn't
installed, as a tagged PDF (headings, paragraphs and reading order), and checked
for its tags, language and headings before the script finishes.
"""

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_course as course  # noqa: E402

REPO = course.REPO
UNSAFE = course.UNSAFE

ENGLISH = {"video": "Video {n}: {title}", "picture": "Picture description:"}


class TranscriptError(Exception):
    pass


# --- The transcript text: the player's transcriptText, line for line ---------------

SENTENCE_END = re.compile(r"[.!?।۔؟][\"”']?$")


def transcript_blocks(vtt):
    """[(text, is_picture_description)] for a WebVTT caption file's text."""
    parts = []
    for block in re.split(r"\n\n+", vtt.replace("\r", "")):
        lines = [l for l in block.split("\n")
                 if l and l != "WEBVTT" and "-->" not in l and not re.fullmatch(r"\d+", l)
                 and not re.match(r"(NOTE|STYLE)\b", l)]
        spoken = []
        for l in lines:
            l = re.sub(r"<[^>]*>", "", l).strip()
            if re.fullmatch(r"\[[^\]]+\]", l):
                if spoken:
                    parts.append((" ".join(spoken), False))
                    spoken = []
                parts.append((l[1:-1], True))
            elif l:
                spoken.append(l)
        if spoken:
            parts.append((" ".join(spoken), False))
    # Paragraphs of about five cues, each ending where a sentence ends; a description
    # ends the paragraph before it.
    blocks, cur = [], []
    for text, desc in parts:
        if desc:
            if cur:
                blocks.append((" ".join(cur), False))
                cur = []
            blocks.append((text, True))
            continue
        cur.append(text)
        if len(cur) >= 5 and SENTENCE_END.search(text):
            blocks.append((" ".join(cur), False))
            cur = []
    if cur:
        blocks.append((" ".join(cur), False))
    return blocks


def read_vtt(path):
    # utf-8-sig, as the course build reads captions: a byte order mark isn't text.
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


# --- Word -------------------------------------------------------------------------

def _run_props(font, size=None, bold=False, italic=False, rtl=False):
    p = f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:cs="{font}" w:eastAsia="{font}"/>'
    if bold:
        p += "<w:b/><w:bCs/>"
    if italic:
        p += "<w:i/><w:iCs/>"
    if size:
        p += f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
    if rtl:
        p += "<w:rtl/>"
    return p


def _styles(lang, rtl, font):
    bidi = "<w:bidi/>" if rtl else ""
    jc = '<w:jc w:val="right"/>' if rtl else ""

    def para_style(sid, name, ppr, rpr, outline=None, next_style="Normal"):
        lvl = f'<w:outlineLvl w:val="{outline}"/>' if outline is not None else ""
        return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/>'
                f'<w:basedOn w:val="Normal"/><w:next w:val="{next_style}"/><w:uiPriority w:val="9"/><w:qFormat/>'
                f'<w:pPr>{ppr}{lvl}</w:pPr><w:rPr>{rpr}</w:rPr></w:style>')

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        f'{_run_props(font, 24, rtl=rtl)}<w:lang w:val="{lang}" w:eastAsia="{lang}" w:bidi="{lang}"/>'
        '</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
        f'<w:spacing w:after="200" w:line="300" w:lineRule="auto"/>{bidi}'
        '</w:pPr></w:pPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/>'
        f'<w:pPr>{bidi}{jc}</w:pPr><w:rPr><w:color w:val="1A1A1A"/></w:rPr></w:style>'
        + para_style("Title", "Title", f'<w:keepNext/><w:spacing w:after="360"/>{bidi}',
                     _run_props(font, 44, bold=True, rtl=rtl))
        + para_style("Heading1", "heading 1", f'<w:keepNext/><w:keepLines/><w:spacing w:before="360" w:after="200"/>{bidi}',
                     _run_props(font, 34, bold=True, rtl=rtl), 0)
        + para_style("Heading2", "heading 2", f'<w:keepNext/><w:keepLines/><w:spacing w:before="320" w:after="160"/>{bidi}',
                     _run_props(font, 28, bold=True, rtl=rtl), 1)
        + para_style("PictureDescription", "Picture Description", f"{bidi}{jc}",
                     _run_props(font, italic=True, rtl=rtl))
        + '</w:styles>')


def _para(style, text, rtl):
    t = escape(text)
    r = "<w:rPr><w:rtl/></w:rPr>" if rtl else ""
    return (f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
            f'<w:r>{r}<w:t xml:space="preserve">{t}</w:t></w:r></w:p>')


def write_docx(path, title, heading, videos, lang="en-US", rtl=False, font="Calibri", labels=ENGLISH):
    """videos: [(video heading, [(text, is_picture_description)])]."""
    body = [_para("Title", title, rtl), _para("Heading1", heading, rtl)]
    for vhead, blocks in videos:
        body.append(_para("Heading2", vhead, rtl))
        for text, desc in blocks:
            body.append(_para("PictureDescription", f'{labels["picture"]} {text}', rtl) if desc
                        else _para("Normal", text, rtl))
    sect = ('<w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
            '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
            + ("<w:bidi/>" if rtl else "") + '</w:sectPr>')
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:body>{"".join(body)}{sect}</w:body></w:document>')
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{escape(title)} – {escape(heading)}</dc:title><dc:language>{lang}</dc:language>'
            '<dc:creator>Learn AI Anywhere</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>')
    settings = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:themeFontLang w:val="{lang}" w:bidi="{lang}"/></w:settings>')
    files = {
        "[Content_Types].xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>',
        "_rels/.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '</Relationships>',
        "word/_rels/document.xml.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>'
            '</Relationships>',
        "word/document.xml": document,
        "word/styles.xml": _styles(lang, rtl, font),
        "word/settings.xml": settings,
        "docProps/core.xml": core,
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, xml in files.items():
            z.writestr(name, xml.encode("utf-8"))


# --- PDF ----------------------------------------------------------------------------

WORD_EXPORT = r"""
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
try {
  foreach ($pair in ($env:TRANSCRIPT_PAIRS -split "`n")) {
    if (-not $pair) { continue }
    $src, $dst = $pair -split "`t"
    $doc = $word.Documents.Open($src, $false, $true, $false)
    try {
      # 17 = PDF, 0 = for print, 0 = whole document, 0 = content only, include
      # properties, keep IRM, 1 = bookmarks from headings, document structure tags,
      # bitmap missing fonts, not PDF/A.
      $doc.ExportAsFixedFormat($dst, 17, $false, 0, 0, 1, 1, 0, $true, $true, 1, $true, $true, $false)
    } finally { $doc.Close(0) }
  }
} finally { $word.Quit() }
"""


def word_installed():
    if os.name != "nt":
        return False
    r = subprocess.run(["reg", "query", r"HKCR\Word.Application\CurVer"], capture_output=True)
    return r.returncode == 0


def soffice():
    for name in ("soffice", "soffice.exe"):
        if shutil.which(name):
            return shutil.which(name)
    for path in (r"C:\Program Files\LibreOffice\program\soffice.exe",
                 "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if os.path.exists(path):
            return path
    return None


def to_pdf(pairs):
    """Export each (docx, pdf) as a tagged PDF, with Word or else LibreOffice."""
    if not pairs:
        return
    if word_installed():
        env = dict(os.environ, TRANSCRIPT_PAIRS="\n".join(f"{os.path.abspath(a)}\t{os.path.abspath(b)}" for a, b in pairs))
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", WORD_EXPORT],
                           env=env, capture_output=True, text=True)
        if r.returncode != 0:
            raise TranscriptError(f"Word could not export the PDFs: {r.stderr.strip() or r.stdout.strip()}")
        return
    office = soffice()
    if not office:
        raise TranscriptError("making a PDF needs Microsoft Word or LibreOffice")
    flt = 'pdf:writer_pdf_Export:{"UseTaggedPDF":{"type":"boolean","value":"true"},' \
          '"ExportBookmarks":{"type":"boolean","value":"true"}}'
    for docx, pdf in pairs:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([office, "--headless", "--convert-to", flt, "--outdir", tmp, docx],
                           check=True, capture_output=True)
            shutil.move(os.path.join(tmp, os.path.splitext(os.path.basename(docx))[0] + ".pdf"), pdf)


def set_pdf_lang(path, lang):
    """Word tags each element with its language but gives the whole PDF the language of
    Word's own menus; set the document's language to the transcript's."""
    import pymupdf  # as the course build uses

    doc = pymupdf.open(path)
    doc.xref_set_key(doc.pdf_catalog(), "Lang", f"({lang})")
    doc.saveIncr()
    doc.close()


def check_pdf(path, lang, headings):
    """Stops unless the PDF is tagged, has its language and has these headings, in order."""
    import pymupdf

    doc = pymupdf.open(path)
    cat = doc.pdf_catalog()
    problems = []
    if doc.xref_get_key(cat, "StructTreeRoot")[0] == "null":
        problems.append("no tags (StructTreeRoot)")
    kind, mark = doc.xref_get_key(cat, "MarkInfo")
    if kind == "xref":
        mark = doc.xref_object(int(mark.split()[0]))
    if not re.search(r"/Marked\s+true", mark):
        problems.append("not marked as tagged (MarkInfo)")
    got_lang = doc.xref_get_key(cat, "Lang")[1].strip("()")
    if got_lang != lang:
        problems.append(f"language is {got_lang!r}, not {lang!r}")
    roles = [doc.xref_get_key(x, "S")[1] for x in range(1, doc.xref_length()) if doc.xref_get_key(x, "Type")[1] == "/StructElem"]
    for tag, want in (("/H1", 1), ("/H2", len(headings) - 1)):
        if roles.count(tag) != want:
            problems.append(f"{roles.count(tag)} {tag[1:]} tags, expected {want}")
    # Compared without spaces and line breaks: right-to-left lines mixed with numbers
    # come out of the PDF broken in different places.
    text = re.sub(r"\s+", "", "".join(p.get_text() for p in doc))
    at = 0
    for h in headings:
        h = re.sub(r"\s+", "", h)
        i = text.find(h, at)
        if i < 0:
            problems.append(f"heading {h!r} missing or out of order")
            break
        at = i + len(h)
    doc.close()
    if problems:
        raise TranscriptError(f"{path}: " + "; ".join(problems))


# --- Commands -----------------------------------------------------------------------

def build(spec, vtt_dir, out):
    """Write each document of the spec (see the docstring) as .docx and .pdf in out."""
    labels = {**ENGLISH, **spec.get("labels", {})}
    lang, rtl, font = spec.get("lang", "en-US"), spec.get("rtl", False), spec.get("font", "Calibri")
    title = spec.get("title", "Video Transcripts")
    pairs, checks = [], []
    for d in spec["documents"]:
        videos = []
        for n, v in enumerate(d["videos"], 1):
            head = labels["video"].format(n=n, title=v["title"])
            blocks = transcript_blocks(read_vtt(os.path.join(vtt_dir, v["vtt"])))
            if not blocks:
                raise TranscriptError(f'{v["vtt"]}: no text in the captions')
            videos.append((head, blocks))
        base = os.path.join(out, d["file"])
        os.makedirs(os.path.dirname(base), exist_ok=True)
        write_docx(base + ".docx", title, d["heading"], videos, lang, rtl, font, labels)
        pairs.append((base + ".docx", base + ".pdf"))
        checks.append((base + ".pdf", [d["heading"]] + [h for h, _b in videos]))
    to_pdf(pairs)
    for pdf, headings in checks:
        set_pdf_lang(pdf, lang)
        check_pdf(pdf, lang, headings)
    return [p for pair in pairs for p in pair]


def cmd_team4tech(package_id, out):
    settings = course.load_settings()
    version = settings["course"]["version"]
    package = next((p for p in settings["packages"] if p["id"] == package_id), None)
    if not package:
        raise TranscriptError(f"no package {package_id!r} in course/settings.json")
    sections, items, _acts = course.media_items(settings, package)
    if package_id != "en":
        raise TranscriptError("only the English Team4Tech set is laid out so far (page names and labels)")

    documents, downloads = [], []
    for section, folder_name in sorted(sections.items()):
        if section == 0:
            short, heading, page = "Introduction", "Introduction", "0 Introduction"
        else:
            head, _sep, rest = folder_name.partition(" - ")
            short, heading = folder_name.strip(), f"{head.strip()}: {rest.strip()}"
            page = f"{section} {short}"
        page = UNSAFE.sub("", page)
        videos = []
        for n, (_s, _num, video, caption) in enumerate([i for i in items if i[0] == section], 1):
            title = course.NUMBER_PREFIX.sub("", video.name[:-4].strip())
            vtt = os.path.join(page, UNSAFE.sub("", f"{short.split(' - ')[0]} - {n} - {title}.vtt"))
            videos.append({"title": title, "vtt": vtt})
            downloads.append((caption, vtt))
        documents.append({"file": os.path.join(page, UNSAFE.sub("", f"{short} - Transcripts v{version}")),
                          "heading": heading, "videos": videos})

    # Clear what an earlier run wrote, so a renamed video leaves no stale caption behind.
    for d in documents:
        folder = os.path.join(out, os.path.dirname(d["file"]))
        if os.path.isdir(folder):
            for name in os.listdir(folder):
                if name.endswith((".vtt", ".docx", ".pdf", ".part")):
                    os.remove(os.path.join(folder, name))
        os.makedirs(folder, exist_ok=True)
    for caption, rel in downloads:
        course.download_file(caption, os.path.join(out, rel), course.is_vtt)
        print(f"  downloaded {rel}")

    spec = {"title": f'{settings["course"]["name"]} (v{version}): Video Transcripts',
            "lang": "en-US", "rtl": False, "font": "Calibri", "labels": ENGLISH, "documents": documents}
    for path in build(spec, out, out):
        print(f"  wrote {os.path.relpath(path, out)}")
    print(f"{len(downloads)} captions and {len(documents)} transcripts in {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("team4tech")
    t.add_argument("--package", default="en")
    t.add_argument("--out", default=os.path.join(REPO, "build", "team4tech"))
    b = sub.add_parser("build")
    b.add_argument("--list", required=True)
    b.add_argument("--vtt-dir", required=True)
    b.add_argument("--out", required=True)
    args = ap.parse_args()
    try:
        if args.cmd == "team4tech":
            cmd_team4tech(args.package, os.path.abspath(args.out))
        else:
            with open(args.list, encoding="utf-8") as f:
                spec = json.load(f)
            for path in build(spec, args.vtt_dir, args.out):
                print(f"  wrote {path}")
    except (TranscriptError, course.BuildError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
