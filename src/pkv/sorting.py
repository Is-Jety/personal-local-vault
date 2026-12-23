"""Sort whatever the owner drops into Shared Intake.

Each file is recognized, copied into the archive and checked there. Text and
conversations are then shared for filing and leave the folder at once. A file
that has to be looked at, such as a picture, stays until an AI describes it.
"""
import zipfile

from . import share
from .books import library
from .books.pages import open_pdf, read_pdf
from .errors import PKVError
from .index.search import refresh
from .ingest import anyfile, keep
from .ingest.package import Package
from .ingest.probe import DOCUMENTS, READ_ERRORS, scan
from .ingest.storage import check_file, hash_stream
from .layout import INTAKE, INTAKE_RULES
from .vault.service import Vault

BOOK_PAGES = 80
EXPORTS = ("chatgpt", "claude", keep.PROVIDER)
_IGNORED = {"desktop.ini", "thumbs.db", ".ds_store"}


def waiting(config):
    folder = config.root / "intake" / INTAKE["shared"]
    if not folder.is_dir():
        raise PKVError("NOT_FOUND", "Run init to create the intake folders.")
    return sorted(
        path for path in folder.rglob("*")
        if path.is_file() and path.name != INTAKE_RULES and not path.name.startswith((".", "~$")) and path.name.lower() not in _IGNORED
    )


def _export_provider(config, path):
    """Name the service whose export this is, if any part of it is recognized."""
    if path.suffix.lower() not in (".json", ".jsonl", ".zip"):
        return None
    for provider in EXPORTS:
        try:
            with Package(path, path.name, config.limits) as package:
                _, records = scan(package, provider)
        except (PKVError, *READ_ERRORS):
            continue
        if any(record["disposition"] == "recognized" for record in records):
            return provider
    return None


def _account(archive, provider):
    """Use the account this service already has, so a newer export updates the same conversations."""
    known = {row["account_alias"] for row in archive.latest_sources().values() if row["provider"] == provider}
    return known.pop() if len(known) == 1 else provider + "-1"


def _is_archived(path, manifest, archive):
    sha, size = manifest["blob_sha256"], manifest["byte_size"]
    with path.open("rb") as handle:
        same = hash_stream(handle, archive.config.limits.max_archive_bytes) == (sha, size)
    return same and check_file(archive.blobs / sha[:2] / sha, sha, size)


def _is_book(path, folder):
    """A long PDF, an EPUB, or anything readable the owner put in a folder called Books."""
    suffix = path.suffix.lower()
    if suffix == ".epub":
        return True
    if suffix != ".pdf":
        return False
    if any(part.casefold() == "books" for part in path.relative_to(folder).parts[:-1]):
        return True
    pdf = open_pdf(path)
    try:
        return len(pdf) >= BOOK_PAGES
    finally:
        pdf.close()


def _parts(path):
    """Find the other files of a book that came as one PDF for each chapter, listed in order in a list.txt above them."""
    listing = path.parent.parent / "list.txt"
    if not listing.is_file() or listing.stat().st_size > 64 * 1024:
        return [path], None
    names = [line.strip().replace("\\", "/") for line in listing.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    files = [listing.parent / name for name in names]
    if path in files and all(item.is_file() and item.parent == path.parent and item.suffix.lower() == ".pdf" for item in files):
        return files, listing
    return [path], None


def _add_book(vault, path):
    """Archive a book, read its text, and remove it from Shared Intake once both are done."""
    files, listing = _parts(path)
    sources = []
    for item in files:
        manifest, _ = vault.archive.add(item, anyfile.PROVIDER, "shared-intake")
        if manifest["parse_state"] not in ("parsed", "partial") or not _is_archived(item, manifest, vault.archive):
            raise PKVError("UNSUPPORTED_FORMAT", "The archive could not store this file.")
        pages = 0
        if item.suffix.lower() == ".pdf":
            pdf = open_pdf(item)
            pages = len(pdf)
            pdf.close()
        sources.append({"sha256": manifest["blob_sha256"], "name": item.name, "pages": pages or 10**6, "source_id": manifest["records"][0]["source_id"]})
    library.add(vault, files, sources, name=listing.parent.name if listing else None)
    for item in files:
        item.unlink()
    if listing:
        listing.unlink()


def _keep_twin(path):
    """Google Takeout gives every Keep note twice: as JSON and as a web page."""
    return path.suffix.lower() == ".html" and (path.with_suffix(".json").is_file())


def sort(config):
    vault = Vault(config)
    archive, counts, problems, records = vault.archive, {}, [], []
    folder = config.root / "intake" / INTAKE["shared"]

    def count(name, amount=1):
        counts[name] = counts.get(name, 0) + amount

    done = share.summarized_sources(vault)
    # A list of book parts comes last, after its book has used it. Web pages come first, while the JSON file that identifies a Keep note is still there.
    files = sorted(waiting(config), key=lambda path: (path.name.lower() == "list.txt", not _keep_twin(path), path))
    for number, path in enumerate(files, 1):
        if not path.exists():
            continue  # It was taken in together with another file.
        try:
            if _is_book(path, folder):
                _add_book(vault, path)
                count("books")
                continue
            if _keep_twin(path) and _export_provider(config, path.with_suffix(".json")) == keep.PROVIDER:
                manifest, _ = archive.add(path, keep.PROVIDER, _account(archive, keep.PROVIDER))
                if _is_archived(path, manifest, archive):
                    path.unlink()
                    count("web_copies_of_keep_notes")
                continue
            provider = _export_provider(config, path) or (
                "generic" if path.suffix.lower() in DOCUMENTS and path.stat().st_size <= anyfile.MAX_TEXT else anyfile.PROVIDER)
            account = "shared-intake" if provider in ("generic", anyfile.PROVIDER) else _account(archive, provider)
            manifest, _ = archive.add(path, provider, account)
            if manifest["parse_state"] not in ("parsed", "partial"):
                provider, account = anyfile.PROVIDER, "shared-intake"
                manifest, _ = archive.add(path, provider, account)
            if manifest["parse_state"] not in ("parsed", "partial") or not _is_archived(path, manifest, archive):
                raise PKVError("UNSUPPORTED_FORMAT", "The archive could not store this file.")
            found = [archive.source(row["source_id"], row["revision_id"]) for row in manifest["records"] if "revision_id" in row]
            look = provider == anyfile.PROVIDER and found[0]["collection_method"] == "file_to_look_at"
            words = None
            if look and path.suffix.lower() == ".pdf":
                words = "\n\n".join(f"--- page {number} ---\n{text}" for number, text in enumerate(read_pdf(path)["pages"], 1) if text)
                look = not words
            day = share.local_day(share.file_time(path)) if provider in ("generic", anyfile.PROVIDER) else None
            records += [
                {"record": record, "date": day, "look_at": path.relative_to(folder).as_posix() if look else None,
                 "text": f"===== DOCUMENT =====\n\n{words}\n" if words else None, "title": path.stem if provider == "generic" else None}
                for record in found
            ]
            if look and found[0]["source_id"] in done:
                path.unlink()
                count("already_described")
            elif look:
                count("files_to_describe")
            else:
                path.unlink()
                count({"generic": "documents", anyfile.PROVIDER: "documents"}.get(provider, provider + "_conversations"),
                      1 if provider in ("generic", anyfile.PROVIDER) else len(found))
        except PKVError as exc:
            problems.append({"file": number, "code": exc.code, "reason": str(exc)})
        except (OSError, zipfile.BadZipFile) as exc:
            # Most often a file that is still being copied or is open in another program.
            problems.append({"file": number, "code": "INTERNAL", "reason": type(exc).__name__})
    refresh(vault)
    result = share.add(vault, records)
    for path in sorted((item for item in folder.rglob("*") if item.is_dir()), reverse=True):
        if not any(path.iterdir()):
            path.rmdir()
    return {"sorted": counts, "left_in_shared_intake": problems, "sensitive_details_removed": result["sensitive_details_removed"],
            "next": "Ask an AI connected to the vault to file what is waiting."}
