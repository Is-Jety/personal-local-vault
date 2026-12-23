"""The book library: page texts, search, page pictures, and the Books section of the vault."""
import re
import sqlite3
from contextlib import closing

from ..config import ensure_plain_path
from ..encoding import digest
from ..errors import PKVError
from ..index.search import refresh
from ..ingest.storage import atomic_bytes, atomic_json, read_json, writer_lock
from ..organize import _body, _notes, _parent, check_body, open_codes
from ..vault.markdown import LINK_PATTERN, file_title, to_ids
from .pages import page_picture, read_epub, read_pdf

# Books hold far more than a topic, so their pages may be longer.
PAGE_CHARS = 30_000
BOOK_ID = re.compile(r"b\d{3,}")
READ_CHARS = 24_000
_SITE = re.compile(r"\s*[(\[][^()\[\]]*(?:\.org|\.net|\.com|\.cc)[^()\[\]]*[)\]]|\b[\w-]+\.(?:net|org|com)_", re.I)
_BY = re.compile(r"^(.*?)\s+by\s+((?:[A-Z][^()]{2,}))$")


def _folder(config):
    path = config.root / "operations" / "books"
    ensure_plain_path(path)
    return path


def _load(config):
    path = _folder(config) / "library.json"
    return read_json(path) if path.is_file() else {}


def _name(stem, about):
    """Work out a title and author from the file name, which owners keep tidier than the data inside most files."""
    clean = " ".join(re.sub(r"\((?:eds?|auth)\.?\)", "", _SITE.sub("", stem).replace("_", " ")).split())
    parts = [part.strip() for part in clean.split(" -- ")]
    if len(parts) > 1:
        return parts[0], about["author"] or parts[1]
    match = _BY.match(clean)
    if match:
        return match[1].strip(), match[2].strip()
    return clean or about["title"] or "Untitled book", about["author"]


def add(vault, files, sources, *, name=None):
    """Read a book, given as one file or as its parts in order, and store its text for reading and searching."""
    config, pages, contents, recognized, about = vault.config, [], [], [], {"title": "", "author": ""}
    for index, path in enumerate(files):
        found = read_epub(path) if path.suffix.lower() == ".epub" else read_pdf(path)
        offset = len(pages)
        if len(files) > 1 and not found["contents"]:
            first = next((" ".join(line.split()) for line in "\n".join(found["pages"][:1]).splitlines() if len(line.strip()) > 3), path.stem)
            contents.append({"title": (found["title"] or first)[:200], "level": 0, "page": offset + 1})
        contents += [{**row, "page": row["page"] + offset} for row in found["contents"]]
        recognized += [number + offset for number in found["recognized"]]
        pages += found["pages"]
        if index == 0:
            about = found
    if not any(pages):
        raise PKVError("UNSUPPORTED_FORMAT", "No text could be read from this book.")
    title, author = _name(name or files[0].stem, about)
    folder = _folder(config)
    folder.mkdir(parents=True, exist_ok=True)
    key = digest([[row["sha256"] for row in sources]])
    with writer_lock(config.root / "operations" / "journal" / "books.lock"):
        library = _load(config)
        known = next((code for code, row in library.items() if row["key"] == key), None)
        code = known or f"b{len(library) + 1:03}"
        atomic_json(folder / f"{code}.json", {"pages": pages, "contents": contents})
        library[code] = {
            "key": key, "title": title[:200], "author": author[:200], "pages": len(pages), "words": sum(len(page.split()) for page in pages),
            "recognized_pages": len(recognized), "unreadable_pages": sum(len(page) < 20 for page in pages), "files": sources,
        }
        _index(config, code, pages)
        atomic_json(folder / "library.json", library)
    publish(vault, code)
    return {"book": code, **{name: library[code][name] for name in ("title", "author", "pages", "words", "recognized_pages")}}


def publish(vault, code):
    """Keep the whole book in the vault's archive folder. A book that came in parts gets a folder of its own."""
    row = _book(vault.config, code)
    folder = "Books" if len(row["files"]) == 1 else "Books/" + file_title(row["title"])
    for part in row["files"]:
        vault.originals.open.put_file(part["sha256"], part["name"], vault.archive, folder=folder, identity=part["source_id"])


def _links(vault, row):
    files = row["files"]
    return [("Open the book" if len(files) == 1 else f"Open the book, part {number}", vault.originals.ensure_file(part["sha256"], part["name"], vault.archive))
            for number, part in enumerate(files, 1)]


def rename(config, code, title, author):
    """Correct a book's title and author, which file names often get wrong."""
    if not BOOK_ID.fullmatch(code) or not title.strip() or max(len(title), len(author)) > 200:
        raise PKVError("INVALID_INPUT", "Give a book code, a title and an author.")
    with writer_lock(config.root / "operations" / "journal" / "books.lock"):
        library = _load(config)
        if code not in library:
            raise PKVError("NOT_FOUND", "That book is not in the library.")
        library[code].update(title=" ".join(title.split()), author=" ".join(author.split()))
        atomic_json(_folder(config) / "library.json", library)
    return {"book": code, "title": library[code]["title"], "author": library[code]["author"]}


def _database(config):
    path = _folder(config) / "search.sqlite"
    ensure_plain_path(path)
    return path


def _index(config, code, pages):
    with closing(sqlite3.connect(_database(config))) as db, db:
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(text, book UNINDEXED, page UNINDEXED, tokenize='porter unicode61')")
        db.execute("DELETE FROM pages WHERE book = ?", (code,))
        db.executemany("INSERT INTO pages VALUES (?, ?, ?)", ((text, code, number) for number, text in enumerate(pages, 1) if text))


def _book(config, code):
    row = _load(config).get(code) if BOOK_ID.fullmatch(code) else None
    if row is None:
        raise PKVError("NOT_FOUND", "That book is not in the library.")
    return row


def _pages_by_book(vault, cloud):
    _, allowed = _notes(vault, cloud)
    return {key: note for key, note in allowed.items() if note["properties"]["type"] == "book"}


def list_books(vault, cloud):
    notes = _pages_by_book(vault, cloud)
    main = {note["properties"].get("book"): key for key, note in notes.items() if _parent(note, notes) is None}
    count = {}
    for note in notes.values():
        count[note["properties"].get("book")] = count.get(note["properties"].get("book"), 0) + 1
    return {"books": [
        {"book": code, **{name: row[name] for name in ("title", "author", "pages", "words", "recognized_pages")},
         "page_id": main.get(code), "vault_pages": count.get(code, 0)}
        for code, row in sorted(_load(vault.config).items(), key=lambda item: int(item[0][1:]))
    ]}


def contents(vault, cloud, code):
    row = _book(vault.config, code)
    rows = read_json(_folder(vault.config) / f"{code}.json")["contents"]
    return {"book": code, "title": row["title"], "author": row["author"], "pages": row["pages"], "contents": rows[:1500]}


def read(vault, cloud, code, page=1):
    """Return text from one page on, up to a limit. Page numbers count from the first page of the file."""
    row = _book(vault.config, code)
    if not 1 <= page <= row["pages"]:
        raise PKVError("NOT_FOUND", f"This book has {row['pages']} pages.")
    pages, parts, size = read_json(_folder(vault.config) / f"{code}.json")["pages"], [], 0
    number = page
    while number <= len(pages):
        text = pages[number - 1] or "[No text on this page]"
        if parts and size + len(text) > READ_CHARS:
            break
        parts.append(f"===== PAGE {number} =====\n\n{text[:READ_CHARS]}\n")
        size += len(text)
        number += 1
    return {"book": code, "text": "\n".join(parts), "next_page": number if number <= len(pages) else None}


def search(vault, cloud, query, code=None, limit=10):
    """Find pages holding all the words."""
    words = re.findall(r"\w+", query)
    if not words:
        raise PKVError("INVALID_INPUT", "Search for at least one word.")
    if code is not None:
        _book(vault.config, code)
    path, library = _database(vault.config), _load(vault.config)
    if not path.is_file():
        return {"results": []}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT book, page, snippet(pages, 0, '', '', ' … ', 40) FROM pages WHERE pages MATCH ? AND (? IS NULL OR book = ?) ORDER BY rank LIMIT ?",
            (" ".join(f'"{word}"' for word in words), code, code, limit)).fetchall()
    return {"results": [{"book": book, "title": library[book]["title"], "page": page, "text": " ".join(text.split())} for book, page, text in rows]}


def _file_for(vault, code, page):
    """Find the archived file that holds a page, and the page's place in that file."""
    for part in _book(vault.config, code)["files"]:
        if page <= part["pages"]:
            if part["name"].lower().endswith(".epub"):
                raise PKVError("UNSUPPORTED_FORMAT", "An EPUB has no page pictures.")
            return vault.archive.blobs / part["sha256"][:2] / part["sha256"], page - 1
        page -= part["pages"]
    raise PKVError("NOT_FOUND", "That page does not exist.")


def picture(vault, code, page, box=None):
    path, number = _file_for(vault, code, page)
    return page_picture(path, number, box=box)


def save_page(vault, cloud, code, *, title, body, page_id=None, revision=None, chapter=False):
    """Save the main page of a book, or one of its chapter pages."""
    row, notes = _book(vault.config, code), _pages_by_book(vault, cloud)
    body = body.strip()
    if not title.strip() or len(title) > 100 or not body:
        raise PKVError("INVALID_INPUT", "A book page needs a title of up to 100 characters and a body.")
    check_body(body, PAGE_CHARS)
    _, allowed = _notes(vault, cloud)
    codes = open_codes(vault, cloud, allowed)
    unknown = [key for key in LINK_PATTERN.findall(body) if key not in allowed and key not in codes]
    if unknown:
        raise PKVError("INVALID_INPUT", f"Link only to existing notes, written as [label](note ID). Unknown: {unknown[0]}")
    main = next((key for key, note in notes.items() if note["properties"].get("book") == code and _parent(note, notes) is None), None)
    if page_id is not None:
        if page_id not in notes or notes[page_id]["properties"].get("book") != code or revision is None:
            raise PKVError("INVALID_INPUT", "To update a page, give its ID and the revision you read.")
    elif chapter and main is None:
        raise PKVError("CONFLICT", "Save the main page of this book first.")
    elif not chapter and main is not None:
        raise PKVError("CONFLICT", f"This book already has the main page {main}. Update it instead.")
    figures = notes[page_id]["properties"].get("figures", []) if page_id else []
    saved = vault.save_generated(
        "book", title=title, body=body, sources=[row["files"][0]["source_id"]], origin="shared-intake", identity=page_id, expected=revision,
        parent=main if chapter and page_id is None else None, writer="cloud AI" if cloud else "local AI",
        originals=_links(vault, row),
        extra={"book": code, "author": row["author"], "figures": figures}, figures=figures,
    )
    refresh(vault)
    return {"id": saved["id"], "revision": saved["revision"], "characters": len(body)}


def add_figure(vault, cloud, page_id, *, page, caption, box=None):
    """Cut a picture out of a book page and show it on a vault page, with its page number."""
    notes = _pages_by_book(vault, cloud)
    note = notes.get(page_id)
    if note is None:
        raise PKVError("NOT_FOUND", "That book page does not exist.")
    props = note["properties"]
    figures = list(props.get("figures", []))
    if len(figures) >= 12:
        raise PKVError("BUDGET_EXCEEDED", "A page can show up to 12 figures.")
    caption = " ".join(caption.split())
    if not 3 <= len(caption) <= 300 or re.search(r"[<>\[\]`]", caption):
        raise PKVError("INVALID_INPUT", "Give a plain caption of up to 300 characters.")
    data = picture(vault, props["book"], page, box)
    name = f"figures/{props['book']}-p{page:04}-{digest([page, box])[:6]}.png"
    row = [name, page, caption]
    folder = vault.path(note["path"]).parent / "figures"
    ensure_plain_path(folder)
    folder.mkdir(exist_ok=True)
    atomic_bytes(vault.path(note["path"]).parent / name, data)
    figures = [item for item in figures if item[0] != name] + [row]
    paths = {other["path"]: key for key, other in _notes(vault, cloud)[1].items()} | {path: code for code, path in vault.code_paths().items()}
    saved = vault.save_generated(
        "book", title=props["title"], body=to_ids(_body(note), note["path"], paths), sources=props["sources"], origin="shared-intake",
        identity=page_id, writer=props["written_by"], extra={"book": props["book"], "author": props.get("author", ""), "figures": figures},
        originals=_links(vault, _book(vault.config, props["book"])), figures=figures,
    )
    refresh(vault)
    return {"id": page_id, "revision": saved["revision"], "figures": len(figures)}
