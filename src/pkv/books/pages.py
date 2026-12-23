"""Turn a PDF or EPUB into page texts, offline. Scanned pages go through the text recognition built into Windows."""
import posixpath
import re
import struct
import subprocess
import tempfile
import zipfile
import zlib
from html import unescape
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

from ..errors import PKVError

_MAX_CHAPTER = 16 * 1024**2


def _pdfium():
    try:
        import pypdfium2
    except ModuleNotFoundError as exc:
        raise PKVError("BACKEND_UNAVAILABLE", "PDF files need the pinned pypdfium2 package.") from exc
    return pypdfium2


def open_pdf(path):
    pdfium = _pdfium()
    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as exc:
        raise PKVError("UNSUPPORTED_FORMAT", "This PDF is damaged or needs a password.") from exc


def _png(bitmap):
    """Write a PNG with the standard library, from pdfium's gray or blue-green-red pixels."""
    width, height, stride, channels = bitmap.width, bitmap.height, bitmap.stride, bitmap.n_channels
    data = bytes(bitmap.buffer)
    rows = []
    for y in range(height):
        row = data[y * stride:y * stride + width * channels]
        if channels >= 3:
            pixels = bytearray(width * 3)
            pixels[0::3], pixels[1::3], pixels[2::3] = row[2::channels], row[1::channels], row[0::channels]
            row = bytes(pixels)
        rows.append(b"\x00" + row)

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", width, height, 8, 0 if channels == 1 else 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b"")


def page_picture(path, number, *, longest=1400, box=None, gray=False):
    """Draw one page, or a part of it given as (left, top, right, bottom) in percent, as a PNG."""
    pdf = open_pdf(path)
    try:
        if not 0 <= number < len(pdf):
            raise PKVError("NOT_FOUND", "That page does not exist.")
        page = pdf[number]
        width, height = page.get_size()
        crop = (0, 0, 0, 0)
        if box is not None:
            left, top, right, bottom = box
            if not (0 <= left < right <= 100 and 0 <= top < bottom <= 100):
                raise PKVError("INVALID_INPUT", "Give the area as left, top, right and bottom in percent of the page.")
            crop = (width * left / 100, height * (100 - bottom) / 100, width * (100 - right) / 100, height * top / 100)
        shown = max(width - crop[0] - crop[2], height - crop[1] - crop[3])
        return _png(page.render(scale=min(longest / shown, 6), crop=crop, grayscale=gray))
    finally:
        pdf.close()


def _recognize(path, numbers):
    """Read scanned pages with Windows' own offline text recognition."""
    script = Path(__file__).with_name("ocr.ps1")
    found = {}
    for start in range(0, len(numbers), 40):
        with tempfile.TemporaryDirectory(prefix="pkv-ocr-") as folder:
            for number in numbers[start:start + 40]:
                Path(folder, f"{number:05}.png").write_bytes(page_picture(path, number, longest=2200, gray=True))
            try:
                done = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Folder", folder],
                    capture_output=True, timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise PKVError("BACKEND_UNAVAILABLE", "Windows text recognition did not run.") from exc
            if done.returncode:
                raise PKVError("BACKEND_UNAVAILABLE", "Windows text recognition failed.")
            for number in numbers[start:start + 40]:
                result = Path(folder, f"{number:05}.txt")
                if result.is_file():
                    found[number] = result.read_text(encoding="utf-8").strip()
    return found


def read_pdf(path, *, recognize=_recognize):
    """Return page texts, the table of contents, the file's own title and author, and which pages were recognized."""
    pdf = open_pdf(path)
    try:
        texts, scanned = [], []
        for number in range(len(pdf)):
            page = pdf[number]
            words = page.get_textpage().get_text_range().replace("\r\n", "\n").replace("\x00", "").strip()
            texts.append(words)
            if len(words) < 60 and any(item.type != 1 for item in page.get_objects(max_depth=2)):  # 1 is text
                scanned.append(number)
        about = {key: " ".join(str(value).split()) for key, value in pdf.get_metadata_dict().items()}
        contents = []
        for mark in pdf.get_toc():
            target = mark.get_dest()
            index = target.get_index() if target else None
            title = " ".join(mark.get_title().split())
            if index is not None and title:
                contents.append({"title": title[:200], "level": mark.level, "page": index + 1})
    finally:
        pdf.close()
    recognized = []
    if scanned:
        for number, words in recognize(path, scanned).items():
            if len(words) > len(texts[number]):
                texts[number] = words
                recognized.append(number + 1)
    return {"pages": texts, "contents": contents, "title": about.get("Title", ""), "author": about.get("Author", ""), "recognized": recognized}


def _strip(markup):
    markup = re.sub(r"<(script|style|head)\b.*?</\1>", "", markup, flags=re.S | re.I)
    markup = re.sub(r"<br\b[^>]*>|</(?:p|div|h[1-6]|li|tr|blockquote)>", "\n", markup, flags=re.I)
    lines = (" ".join(line.split()) for line in unescape(re.sub(r"<[^>]+>", "", markup)).splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def read_epub(path):
    """Return the parts of an EPUB in reading order. An EPUB has no fixed pages, so each part is cut into page-sized pieces."""
    try:
        with zipfile.ZipFile(path) as package:
            def part(name):
                info = package.getinfo(name)
                if info.file_size > _MAX_CHAPTER:
                    raise PKVError("BUDGET_EXCEEDED", "A part of this EPUB is too large.")
                return package.read(info).decode("utf-8", errors="replace")

            def tree(name):
                text = part(name)
                if "<!ENTITY" in text:
                    raise PKVError("UNSUPPORTED_FORMAT", "This EPUB uses an unsafe definition.")
                return ElementTree.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", text).encode("utf-8"))

            root = next(item.get("full-path") for item in tree("META-INF/container.xml").iter() if item.tag.endswith("}rootfile"))
            book = tree(root)
            items = {item.get("id"): item.get("href") for item in book.iter() if item.tag.endswith("}item")}
            order = [items[item.get("idref")] for item in book.iter() if item.tag.endswith("}itemref") and item.get("idref") in items]

            def named(name):
                return " ".join(next((item.text or "" for item in book.iter() if item.tag.endswith("}" + name)), "").split())

            pages, contents = [], []
            for href in order:
                markup = part(posixpath.normpath(posixpath.join(posixpath.dirname(root), unquote(href))))
                words = _strip(markup)
                if not words:
                    continue
                heading = re.search(r"<h[1-3]\b[^>]*>(.*?)</h[1-3]>", markup, re.S | re.I)
                if heading and _strip(heading[1]):
                    contents.append({"title": " ".join(_strip(heading[1]).split())[:200], "level": 0, "page": len(pages) + 1})
                pages += [words[start:start + 3000] for start in range(0, len(words), 3000)]
            return {"pages": pages, "contents": contents, "title": named("title"), "author": named("creator"), "recognized": []}
    except (KeyError, StopIteration, zipfile.BadZipFile, ElementTree.ParseError, OSError) as exc:
        raise PKVError("UNSUPPORTED_FORMAT", "This EPUB is damaged.") from exc
