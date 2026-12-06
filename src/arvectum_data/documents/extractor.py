from __future__ import annotations

import codecs
import io
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from .legacy_xls_tables import (
    _extract_xls as _extract_xls,
    _format_xls_cell as _format_xls_cell,
)
from .legacy_word_tables import (
    _WvHtmlTableProjector as _WvHtmlTableProjector,
    _project_wvhtml_tables as _project_wvhtml_tables,
)


EXTRACTED_STATUS = "extracted"
FAILED_STATUS = "failed"
UNSUPPORTED_STATUS = "unsupported"
EMPTY_STATUS = "empty"
_MACOS_TEXTUTIL = Path("/usr/bin/textutil")
_TEXTUTIL_TIMEOUT_SECONDS = 30
# Bounded, fixed locations for the wvHtml legacy-Word converter.  The binary
# is never resolved through PATH and never influenced by document content.
_WVHTML_CANDIDATES = (
    Path("/opt/homebrew/bin/wvHtml"),
    Path("/usr/local/bin/wvHtml"),
    Path("/usr/bin/wvHtml"),
)
_WVHTML_TIMEOUT_SECONDS = 30
# Generated HTML is parsed, never rendered.  The bound guards the HTML parser
# against pathological converter output; ordinary procurement documents are
# orders of magnitude smaller.
_WVHTML_MAX_HTML_BYTES = 16 * 1024 * 1024
# Conservative OOXML expansion budgets. The upload-size limit only bounds the
# compressed archive; malicious XML members can be orders of magnitude larger.
_MAX_OOXML_MEMBER_BYTES = 64 * 1024 * 1024
_MAX_OOXML_TOTAL_BYTES = 256 * 1024 * 1024

_SUPPORTED_EXTENSIONS = (
    ".txt",
    ".md",
    ".doc",
    ".docx",
    ".odt",
    ".rtf",
    ".pdf",
    ".xlsx",
    ".pptx",
    ".xls",
    ".html",
    ".htm",
    ".xml",
    ".csv",
    ".json",
)


def extract_text(local_path: str, max_chars: int = 2_000_000) -> tuple[str, str]:
    declared_ext = Path(local_path).suffix.lower()
    try:
        with open(local_path, "rb") as f:
            content = f.read()
    except OSError as e:
        return FAILED_STATUS, f"File read error: {e}"
    if not content:
        return EMPTY_STATUS, ""

    # Public EIS attachments are not guaranteed to have a trustworthy suffix.
    # Prefer deterministic file signatures/container members where they identify
    # a supported format unambiguously; otherwise preserve the declared suffix.
    detected_ext = _sniff_supported_extension(content)
    ext = detected_ext or declared_ext
    result = _extract_by_ext(ext, content, max_chars, local_path=local_path)
    if result is None or not result.strip():
        if _is_unsupported_ext(ext):
            return UNSUPPORTED_STATUS, (result or "")
        return EMPTY_STATUS, (result or "")
    return EXTRACTED_STATUS, result[:max_chars]


def _sniff_supported_extension(content: bytes) -> str | None:
    """Identify supported PDF/OOXML formats without trusting the filename.

    Only deterministic signatures are accepted.  ZIP containers are inspected
    through their canonical OOXML member names and are never unpacked here.
    """

    if content.startswith(b"%PDF-"):
        return ".pdf"
    if not content.startswith(b"PK"):
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            # ODF has a fixed ZIP mimetype marker; do not trust only the .odt suffix.
            if "content.xml" in archive.namelist() and "mimetype" in archive.namelist():
                marker = archive.getinfo("mimetype")
                if marker.file_size <= 128 and archive.read(marker) == b"application/vnd.oasis.opendocument.text":
                    return ".odt"
            try:
                archive.getinfo("word/document.xml")
                return ".docx"
            except KeyError:
                pass
            try:
                archive.getinfo("xl/workbook.xml")
                return ".xlsx"
            except KeyError:
                pass
            try:
                archive.getinfo("ppt/presentation.xml")
                return ".pptx"
            except KeyError:
                pass
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return None
    return None


def _extract_by_ext(
    ext: str,
    content: bytes,
    max_chars: int,
    *,
    local_path: str | None = None,
) -> str | None:
    if ext in (".txt", ".md"):
        return _extract_txt(content)
    if ext in (".doc", ".rtf"):
        return (
            _extract_legacy_office(local_path, max_chars, ext=ext)
            if local_path is not None
            else ""
        )
    if ext == ".odt":
        return _extract_odt(content, max_chars)
    if ext == ".docx":
        return _extract_docx(content)
    if ext == ".pdf":
        return _extract_pdf(content, max_chars)
    if ext == ".xlsx":
        return _extract_xlsx(content)
    if ext == ".pptx":
        return _extract_pptx(content)
    if ext == ".xls":
        return _extract_xls(content)
    if ext in (".html", ".htm"):
        return _extract_html(content)
    if ext == ".xml":
        return _extract_xml(content)
    if ext == ".csv":
        return _extract_txt(content)
    if ext == ".json":
        return _extract_txt(content)
    return None



class _ODTTreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError("ODT DTDs are not allowed")


def _extract_odt(content: bytes, max_chars: int) -> str:
    """Extract ODF text paragraphs and table rows directly, without subprocesses.

    Only the canonical content.xml is read, with an explicit decompression
    budget. No OCR, hidden macro execution, external entities or non-ODT ZIPs.
    """
    if not content.startswith(b"PK") or max_chars < 1:
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            if (len(names) > 250 or names.count("content.xml") != 1
                    or names.count("mimetype") != 1
                    or archive.getinfo("mimetype").file_size > 128
                    or archive.read("mimetype") != b"application/vnd.oasis.opendocument.text"):
                return ""
            info = archive.getinfo("content.xml")
            if (info.flag_bits & 0x1 or info.file_size > 8 * 1024 * 1024
                    or (info.compress_size > 0 and info.file_size / info.compress_size > 300)):
                return ""
            raw = archive.read(info)
        if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
            return ""
        root = ElementTree.fromstring(raw, parser=ElementTree.XMLParser(target=_ODTTreeBuilder()))
        def local(tag: str) -> str:
            return tag.rsplit("}", 1)[-1]
        if local(root.tag) != "document-content":
            return ""
        ns = {"office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0"}
        body = root.find(".//office:body/office:text", ns)
        if body is None:
            return ""

        def text_of(node: ElementTree.Element) -> str:
            pieces = [node.text or ""]
            for child in node:
                name = local(child.tag)
                if name == "s":
                    raw_count = next((val for key, val in child.attrib.items()
                                      if local(key) == "c"), "1")
                    try:
                        count = min(24, max(1, int(raw_count)))
                    except ValueError:
                        count = 1
                    pieces.append(" " * count)
                elif name == "tab":
                    pieces.append("\t")
                elif name == "line-break":
                    pieces.append("\n")
                else:
                    pieces.append(text_of(child))
                pieces.append(child.tail or "")
            return "".join(pieces)

        lines: list[str] = []

        def walk(node: ElementTree.Element) -> None:
            tag = local(node.tag)
            if tag == "table-row":
                cells = []
                for child in node:
                    if local(child.tag) not in ("table-cell", "covered-table-cell"):
                        continue
                    paragraphs = [text_of(p).strip() for p in child.iter()
                                  if local(p.tag) in ("p", "h")]
                    cells.append(" ".join(p for p in paragraphs if p))
                if cells:
                    lines.append("\t".join(cells))
                return
            if tag in ("p", "h"):
                value = text_of(node).strip()
                if value:
                    lines.append(value)
                return
            for child in node:
                walk(child)

        walk(body)
        return "\n".join(lines)[:max_chars]
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile,
            zipfile.LargeZipFile, ElementTree.ParseError):
        return ""

def _is_unsupported_ext(ext: str) -> bool:
    return ext not in _SUPPORTED_EXTENSIONS


# In legacy Russian archives CP1251 and KOI8-R can both decode the same bytes.
# Select KOI8-R only with meaningful Russian-language evidence; CP1251 remains
# the fallback for short or ambiguous payloads (compatible with older imports).
_RU_TRIGRAMS = (
    "про", "ени", "ого", "ост", "ние", "ств", "при", "зак", "тех",
    "док", "ени", "ова", "ани", "тер", "тор", "пол", "ель", "раб",
)


def _russian_readability(text: str) -> int:
    lower = text.lower()
    return sum(lower.count(trigram) for trigram in _RU_TRIGRAMS)


def _extract_txt(content: bytes) -> str:
    if content.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return content.decode("utf-32")
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return content.decode("utf-16")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass

    cp1251 = content.decode("cp1251", errors="replace")
    koi8 = content.decode("koi8-r", errors="replace")
    if _russian_readability(koi8) >= _russian_readability(cp1251) + 2:
        return koi8
    return cp1251


def _extract_legacy_office(local_path: str, max_chars: int, *, ext: str = ".doc") -> str:
    """Extract legacy Word text, preferring table structure for .doc files.

    Legacy ``.doc`` files first attempt a structure-preserving wvHtml
    conversion whose tables are projected into the same tab-separated row
    convention used by native DOCX/XLSX extraction.  Any wvHtml failure
    (missing binary, timeout, nonzero exit, oversized or table-less output)
    falls back to the pre-existing textutil plain-text conversion.  ``.rtf``
    keeps the textutil path.  No table geometry is ever inferred from flat
    prose: only real ``<tr>`` rows with real ``<td>``/``<th>`` cells qualify.
    """

    if ext == ".doc":
        structured = _extract_legacy_word_with_wvhtml(local_path, max_chars)
        if structured:
            return structured
    if not _MACOS_TEXTUTIL.is_file():
        return ""
    try:
        completed = subprocess.run(
            [
                str(_MACOS_TEXTUTIL),
                "-convert",
                "txt",
                "-stdout",
                "-encoding",
                "UTF-8",
                local_path,
            ],
            capture_output=True,
            check=False,
            timeout=_TEXTUTIL_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode != 0 or not completed.stdout:
        return ""
    return _extract_txt(completed.stdout)[:max_chars]


def _resolve_wvhtml() -> Path | None:
    """Return the first usable fixed-location wvHtml binary, if any."""

    for candidate in _WVHTML_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def _extract_legacy_word_with_wvhtml(local_path: str, max_chars: int) -> str:
    """Project legacy Word tables through wvHtml into tab-separated rows.

    The source file is copied into a temporary directory first because wvHtml
    may emit sidecar files (e.g. ``.wmf``) next to its inputs; the original
    stays read-only and every generated file is discarded with the directory.
    Returns an empty string unless at least one multi-cell table row survives
    projection, in which case callers fall back to plain-text extraction.
    """

    executable = _resolve_wvhtml()
    if executable is None:
        return ""
    try:
        with open(local_path, "rb") as handle:
            source_bytes = handle.read()
    except OSError:
        return ""
    if not source_bytes:
        return ""
    try:
        with tempfile.TemporaryDirectory(prefix="wvhtml-") as workdir:
            work_path = Path(workdir)
            input_path = work_path / f"source{Path(local_path).suffix.lower() or '.doc'}"
            output_path = work_path / "converted.html"
            try:
                input_path.write_bytes(source_bytes)
            except OSError:
                return ""
            try:
                completed = subprocess.run(
                    [str(executable), str(input_path), str(output_path)],
                    capture_output=True,
                    check=False,
                    timeout=_WVHTML_TIMEOUT_SECONDS,
                )
            except (OSError, subprocess.SubprocessError):
                return ""
            # A nonzero exit (wvHtml is known to segfault on some files) may
            # still leave partial HTML behind.  Never consume it.
            if completed.returncode != 0:
                return ""
            try:
                if not output_path.is_file():
                    return ""
                if output_path.stat().st_size == 0:
                    return ""
                if output_path.stat().st_size > _WVHTML_MAX_HTML_BYTES:
                    return ""
                html_bytes = output_path.read_bytes()
            except OSError:
                return ""
            return _project_wvhtml_tables(html_bytes, max_chars)
    except OSError:
        return ""


def _safe_ooxml_archive(archive: zipfile.ZipFile) -> bool:
    total = 0
    for member in archive.infolist():
        size = member.file_size
        total += size
        if size > _MAX_OOXML_MEMBER_BYTES or total > _MAX_OOXML_TOTAL_BYTES:
            return False
        # ZIP bombs often contain highly repetitive XML. Use a generous ratio
        # so ordinary compressed Office files remain supported.
        if size > 1_048_576 and size > max(1, member.compress_size) * 1_000:
            return False
    return True


def _extract_docx(content: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            if not _safe_ooxml_archive(z):
                return ""
            xml_content = z.read("word/document.xml")
        root = ElementTree.fromstring(xml_content)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        body = root.find("w:body", ns)
        if body is None:
            return ""

        blocks: list[str] = []
        for child in body:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                paragraph_text = "".join(
                    t.text or ""
                    for t in child.iter(
                        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"
                    )
                ).strip()
                if paragraph_text:
                    blocks.append(paragraph_text)
            elif tag == "tbl":
                for row in child.findall("w:tr", ns):
                    cells: list[str] = []
                    for cell in row.findall("w:tc", ns):
                        cell_text = "".join(
                            t.text or ""
                            for t in cell.iter(
                                "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"
                            )
                        ).strip()
                        cells.append(cell_text)
                    normalized_cells = [cell for cell in cells if cell]
                    if normalized_cells:
                        blocks.append("\t".join(normalized_cells))
        return "\n".join(blocks)
    except Exception:
        return ""



def _extract_pptx(content: bytes) -> str:
    """Extract PPTX slide text in presentation order, preserving slide/table locators.

    Data Platform owns format-aware extraction. Native XML only; images, drawings,
    charts and embedded objects without text are deliberately not OCR'd.
    """
    import re

    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    pattern = re.compile(r"ppt/slides/slide([0-9]+)\.xml\Z")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if not _safe_ooxml_archive(archive):
                return ""
            names = archive.namelist()
            ordered = sorted(
                (name for name in names if pattern.fullmatch(name)),
                key=lambda name: int(pattern.fullmatch(name).group(1)),
            )
            if not ordered:
                return ""
            if "ppt/presentation.xml" in names and "ppt/_rels/presentation.xml.rels" in names:
                presentation_bytes = archive.read("ppt/presentation.xml")
                relation_bytes = archive.read("ppt/_rels/presentation.xml.rels")
                if any(b"<!DOCTYPE" in v.upper() or b"<!ENTITY" in v.upper()
                       for v in (presentation_bytes, relation_bytes)):
                    return ""
                root = ElementTree.fromstring(presentation_bytes)
                rel_root = ElementTree.fromstring(relation_bytes)
                rels = {
                    item.get("Id"): item.get("Target")
                    for item in rel_root.iter(f"{{{rel_ns}}}Relationship")
                }
                true_order = []
                for slide in root.iter(f"{{{p_ns}}}sldId"):
                    target = rels.get(slide.get(f"{{{r_ns}}}id"))
                    if not target:
                        continue
                    candidate = "ppt/" + target.lstrip("/")
                    # Some packages use ../slides/slideN.xml links; restrict to
                    # known files in the fixed slide directory, never traverse.
                    if candidate not in ordered:
                        candidate = "ppt/slides/" + target.rsplit("/", 1)[-1]
                    if candidate in ordered and candidate not in true_order:
                        true_order.append(candidate)
                if true_order:
                    ordered = true_order + [x for x in ordered if x not in true_order]
            lines = []
            for ordinal, name in enumerate(ordered, 1):
                xml = archive.read(name)
                if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
                    return ""
                root = ElementTree.fromstring(xml)
                slide_lines = []
                for element in root.iter():
                    if element.tag == f"{{{p_ns}}}sp":
                        tx = element.find(f"{{{p_ns}}}txBody")
                        if tx is None:
                            continue
                        for para in tx.iter(f"{{{a_ns}}}p"):
                            line = "".join(
                                node.text or "" for node in para.iter(f"{{{a_ns}}}t")
                            ).strip()
                            if line:
                                slide_lines.append(line)
                    elif element.tag == f"{{{a_ns}}}tbl":
                        for row in element.iter(f"{{{a_ns}}}tr"):
                            cells = []
                            for cell in row.findall(f"{{{a_ns}}}tc"):
                                value = " ".join(
                                    "".join(t.text or "" for t in para.iter(f"{{{a_ns}}}t"))
                                    for para in cell.iter(f"{{{a_ns}}}p")
                                ).strip()
                                cells.append(value)
                            if any(cells):
                                slide_lines.append("\t".join(cells))
                if slide_lines:
                    lines.append(f"=== Slide {ordinal} ({name}) ===")
                    lines.extend(slide_lines)
            return "\n".join(lines)
    except (OSError, ValueError, ElementTree.ParseError,
            zipfile.BadZipFile, zipfile.LargeZipFile, KeyError):
        return ""

def _extract_pdf(content: bytes, max_chars: int) -> str:
    from .pdf_pipeline import extract_pdf_cascade

    return extract_pdf_cascade(content, max_chars=max_chars).text


def _extract_xlsx(content: bytes) -> str:
    try:
        import openpyxl
    except ImportError:
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if not _safe_ooxml_archive(archive):
                return ""
        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        lines = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            sheet_lines = []
            for row in ws.iter_rows(values_only=True):
                vals = [str(v) if v is not None else "" for v in row]
                sheet_lines.append("\t".join(vals))
            if sheet_lines:
                lines.append(f"=== {sheet_name} ===")
                lines.extend(sheet_lines)
        wb.close()
        return "\n".join(lines)
    except Exception:
        return ""






def _extract_html(content: bytes) -> str:
    text = _extract_txt(content)
    import re

    clean = re.sub(
        r"<script[^>]*>.*?</script>",
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    clean = re.sub(
        r"<style[^>]*>.*?</style>",
        "",
        clean,
        flags=re.DOTALL | re.IGNORECASE,
    )
    clean = re.sub(r"<[^>]+>", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:500_000]


def _extract_xml(content: bytes) -> str:
    """Return deterministic, parseable XML rather than destroying element names.

    Downstream EIS metadata and purchase-object extractors are intentionally
    namespace-agnostic but require the XML element structure.  The previous
    plain-text projection stripped every tag, making authoritative EIS fields
    such as ``maxPrice``, ``purchaseObject`` and ``OKPD2`` impossible to recover.
    Parsing and re-serializing also rejects malformed XML instead of passing an
    arbitrary tag-like string into structured extractors.
    """

    try:
        root = ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError):
        try:
            text = _extract_txt(content)
            root = ElementTree.fromstring(text)
        except (ElementTree.ParseError, ValueError):
            return ""
    return ElementTree.tostring(root, encoding="unicode", method="xml")
