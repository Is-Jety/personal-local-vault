import argparse
import json
import re
import sqlite3
import sys
import uuid
from pathlib import Path

from .config import load_config
from .errors import EXIT_CODES, PKVError
from .ingest.archive import Archive
from .ingest.package import Package
from .ingest.probe import ADAPTER_VERSION, DOCUMENTS, PROVIDERS, coverage, decode_sidecar, scan
from .layout import doctor, initialize
from .source import excerpt, render

NOTE_TYPES = ("project", "idea", "concept", "research", "decision", "question", "requirement")


def parser():
    root = argparse.ArgumentParser(prog="pkv", description="Offline Personal Knowledge Vault")
    root.add_argument("--root", type=Path, help="Private data directory")
    root.add_argument("--config", type=Path, help="TOML configuration file")
    root.add_argument("--json", action="store_true", help="Emit a compact JSON envelope")
    commands = root.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    diagnostics = commands.add_parser("doctor")
    diagnostics.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    imports = commands.add_parser("import")
    actions = imports.add_subparsers(dest="action", required=True)
    probe = actions.add_parser("probe", help="Read-only inventory and export shape check")
    add_input_arguments(probe)
    add_input_arguments(actions.add_parser("add", help="Archive one file from the private inbox"))
    status = actions.add_parser("status", help="Summarize commits or report a specific batch")
    selection = status.add_mutually_exclusive_group()
    selection.add_argument("--batch")
    selection.add_argument("--source", help="Return the latest observation for a source ID")
    status.add_argument("--details", action="store_true")
    add_json_argument(status)
    archive = commands.add_parser("archive")
    archive_actions = archive.add_subparsers(dest="action", required=True)
    add_json_argument(archive_actions.add_parser("verify"))
    delete = archive_actions.add_parser("delete", help="Delete one original that came through Private Intake, by its file name")
    delete.add_argument("name")
    delete.add_argument("--yes", action="store_true", help="Really delete it. Without this, the command only looks")
    add_json_argument(delete)
    source = commands.add_parser("source")
    source_actions = source.add_subparsers(dest="action", required=True)
    get = source_actions.add_parser("get")
    output = source_actions.add_parser("render")
    for command in (get, output):
        command.add_argument("source_id")
        command.add_argument("--revision", required=True)
        command.add_argument("--allow-source", action="store_true", help="Authorize this owner read")
        add_json_argument(command)
    get.add_argument("--message", required=True)
    get.add_argument("--part", type=int, default=0)
    get.add_argument("--start", type=int, default=0)
    get.add_argument("--end", type=int)
    get.add_argument("--max-chars", type=int, default=2000)
    output.add_argument("--output", type=Path, required=True)
    notes = actions.add_parser("keep", help="Archive the Google Keep notes in Shared Intake/Keep")
    notes.add_argument("--account", required=True)
    add_json_argument(notes)
    for name, label in (("claude-code", "Claude Code"), ("codex", "Codex")):
        history = actions.add_parser(name, help=f"Archive the chats {label} keeps on this computer")
        history.add_argument("--account", required=True)
        history.add_argument("--exclude", action="append", default=[], help="End of a project folder name to leave out")
        add_json_argument(history)
    layout = commands.add_parser("vault", help="Change how the vault folder is arranged or shown")
    layout_actions = layout.add_subparsers(dest="action", required=True)
    add_json_argument(layout_actions.add_parser("renumber", help="Move an older vault to the current folder numbers"))
    add_json_argument(layout_actions.add_parser("repair-links", help="Rewrite links between notes so Obsidian can follow them"))
    add_json_argument(layout_actions.add_parser("archive", help="Copy everything shared so far into the vault's archive folder and link the notes to it"))
    add_json_argument(layout_actions.add_parser("colors", help="Color the Obsidian graph by kind of note"))
    books = commands.add_parser("books", help="Look after the book library")
    book_actions = books.add_subparsers(dest="action", required=True)
    add_json_argument(book_actions.add_parser("list", help="List the books and how well their text was read"))
    renamed = book_actions.add_parser("rename", help="Correct a book's title and author")
    renamed.add_argument("book")
    renamed.add_argument("--title", required=True)
    renamed.add_argument("--author", default="")
    add_json_argument(renamed)
    shared = commands.add_parser("share", help="Let any AI read cleaned copies of conversations and file them")
    share_actions = shared.add_subparsers(dest="action", required=True)
    create = share_actions.add_parser("create", help="Write cleaned copies that AIs read through the vault's tools")
    create.add_argument("--provider", required=True, choices=PROVIDERS)
    create.add_argument("--account", required=True)
    create.add_argument("--allow-source", action="store_true", help="Confirm the owner lets cloud models read these")
    for command in (create, share_actions.add_parser("list", help="Show shared copies and which have summaries"),
                    share_actions.add_parser("finish", help="Remove the copies after the owner accepts the result")):
        add_json_argument(command)
    dropped = share_actions.add_parser("remove", help="Take one conversation out of the vault and keep it out")
    dropped.add_argument("code")
    add_json_argument(dropped)
    reindex = commands.add_parser("reindex", help="Build Markdown source cards and local search")
    reindex.add_argument("--source-provider", choices=PROVIDERS)
    reindex.add_argument("--source-account", help="Explicit owner scope for a separate conversation text index")
    add_json_argument(reindex)
    search = commands.add_parser("search", help="Search approved vault documents or the owner source index")
    search.add_argument("query")
    search.add_argument("--type", choices=(*NOTE_TYPES, "source", "topic", "summary", "book"))
    search.add_argument("--scope", choices=("vault", "source"), default="vault")
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("--cursor")
    search.add_argument("--explain", action="store_true")
    add_json_argument(search)
    get_note = commands.add_parser("get", help="Retrieve an approved vault note by exact ID")
    get_note.add_argument("id")
    get_note.add_argument("--max-tokens", type=int, default=2000)
    get_note.add_argument("--cursor")
    add_json_argument(get_note)
    validate = commands.add_parser("validate", help="Verify links, registry and local search equivalence")
    validate.add_argument("--owner-source", action="store_true")
    add_json_argument(validate)
    note = commands.add_parser("note")
    note_actions = note.add_subparsers(dest="action", required=True)
    note_add = note_actions.add_parser("add", help="Create a registered manual note from a vault inbox draft")
    note_add.add_argument("--file", type=Path, required=True)
    note_add.add_argument("--title", required=True)
    for name, description in (("hide", "Keep cloud models from reading a note"), ("show", "Let cloud models read a cleaned note"), ("remove", "Take a note out of the vault and keep a copy in its history")):
        command = note_actions.add_parser(name, help=description)
        command.add_argument("id")
        add_json_argument(command)
    note_add.add_argument("--type", choices=NOTE_TYPES, required=True)
    note_add.add_argument("--status")
    note_add.add_argument("--sensitivity", choices=("private", "restricted", "shareable"), default="private")
    note_add.add_argument("--tag", action="append", default=[])
    note_add.add_argument("--alias", action="append", default=[])
    note_add.add_argument("--source", action="append", default=[])
    add_json_argument(note_add)
    mcp = commands.add_parser("mcp", help="Start the optional read-only local MCP server")
    mcp_commands = mcp.add_subparsers(dest="action", required=True)
    for name, description in (
        ("serve", "Serve MCP over stdin/stdout"), ("config", "Print a client configuration for this local Python environment"),
    ):
        command = mcp_commands.add_parser(name, help=description)
        command.add_argument("--audience", choices=("cloud", "local"), default="cloud",
                             help="Use local only when both the client and its model run on this computer")
        command.add_argument("--organize", action="store_true", help="Also let the client write topic pages")
        command.add_argument("--clean", action="store_true",
                             help="Only the tools that let a model on this computer clean Private Intake. Needs --audience local")
    mcp_search = mcp_commands.add_parser("search", help="Search the vault using the local stdio MCP client")
    mcp_search.add_argument("query")
    mcp_search.add_argument("--type", choices=(*NOTE_TYPES, "source", "topic", "summary", "book"))
    mcp_search.add_argument("--limit", type=int, default=5)
    mcp_search.add_argument("--cursor")
    add_json_argument(mcp_search)
    intake = commands.add_parser("intake", help="Move intake files into the archive and turn them into notes")
    intake_commands = intake.add_subparsers(dest="action", required=True)
    process = intake_commands.add_parser("process", help="Process one file, or every waiting file in a zone")
    process.add_argument("file", type=Path, nargs="?")
    process.add_argument("--zone", choices=("shared", "private"), required=True)
    process.add_argument("--provider", choices=PROVIDERS, default="generic", help="Used for conversation exports")
    process.add_argument("--account", help="Existing account alias for a conversation export in Private Intake")
    process.add_argument("--type", choices=NOTE_TYPES, default="research")
    process.add_argument("--title")
    process.add_argument("--note", type=Path, help="Prepared note beside one Shared Intake file, named *.note.md")
    add_model_arguments(process, context=32768)
    approve = intake_commands.add_parser("approve", help="Add reviewed drafts to the vault")
    approve.add_argument("draft", nargs="+", help="Six-character codes from the draft file names")
    approve.add_argument("--hide", action="store_true", help="Keep cloud models from reading these notes")
    intake_commands.add_parser("discard", help="Drop drafts and keep their archived originals").add_argument("draft", nargs="+")
    intake_commands.add_parser("sort", help="Recognize, archive and share everything dropped into Shared Intake")
    intake_commands.add_parser("status", help="Count waiting files and list drafts by ID")
    intake_commands.add_parser("clear-inbox", help="Remove old inbox files already verified in the archive")
    originals = intake_commands.add_parser("originals", help="Create readable originals that vault notes can link to")
    scope = originals.add_mutually_exclusive_group(required=True)
    scope.add_argument("--source", action="append")
    scope.add_argument("--all", action="store_true")
    for command in intake_commands.choices.values():
        add_json_argument(command)
    summarize = commands.add_parser("summarize", help="Write cleaned, in-depth summaries of archived conversations with a local model")
    summarize.add_argument("--provider", choices=PROVIDERS, required=True)
    summarize.add_argument("--account", required=True)
    summarize.add_argument("--source", action="append", default=[])
    summarize.add_argument("--max-sources", type=int, default=5)
    summarize.add_argument("--local", action="store_true")
    summarize.add_argument("--dry-run", action="store_true")
    add_model_arguments(summarize, context=32768)
    add_json_argument(summarize)
    extract = commands.add_parser("extract", help="Plan or run a bounded local extraction pilot")
    extraction = extract.add_subparsers(dest="action", required=True)
    extract_plan = extraction.add_parser("plan", help="Preview scope without inference")
    extract_run = extraction.add_parser("run", help="Write private proposals for review")
    review = extraction.add_parser("review", help="List a report's proposals by ID")
    accept = extraction.add_parser("accept", help="Record that the owner accepts a proposal")
    reject = extraction.add_parser("reject", help="Record that the owner rejects a proposal")
    apply = extraction.add_parser("apply", help="Add a report's accepted proposals to the vault")
    for command in (review, accept, reject, apply):
        command.add_argument("run_id")
        add_json_argument(command)
    for command in (accept, reject):
        command.add_argument("proposal")
    for command in (extract_plan, extract_run):
        command.add_argument("--provider", choices=PROVIDERS, required=True)
        command.add_argument("--account", required=True)
        command.add_argument("--source", action="append", default=[])
        command.add_argument("--max-sources", type=int, default=2)
        command.add_argument("--max-chunks", type=int, default=6)
        command.add_argument("--dry-run", action="store_true")
        add_json_argument(command)
    extract_run.add_argument("--local", action="store_true")
    add_model_arguments(extract_run, context=4096)
    extract_run.add_argument("--max-input-tokens", type=int, default=16000)
    extract_run.add_argument("--max-output-tokens", type=int, default=5400)
    extract_run.add_argument("--output-per-chunk", type=int, default=900)
    extract_run.add_argument("--max-runtime", type=int, default=300)
    return root


def add_model_arguments(command, context):
    command.add_argument("--port", type=int, default=1234)
    command.add_argument("--model")
    command.add_argument("--model-file", type=Path)
    command.add_argument("--quantization", default="unspecified")
    command.add_argument("--model-license", default="unspecified")
    command.add_argument("--runtime-version", default="unspecified")
    command.add_argument("--context", type=int, default=context)


def local_provider(args):
    from .providers.inference import LocalHTTPProvider

    return LocalHTTPProvider(
        port=args.port, model=args.model, artifact=args.model_file, context=args.context,
        quantization=args.quantization, license_name=args.model_license, runtime=args.runtime_version,
    )


def add_input_arguments(command):
    command.add_argument("file", type=Path)
    command.add_argument("--provider", choices=PROVIDERS, required=True)
    command.add_argument("--account", required=True)
    command.add_argument("--metadata", type=Path, help="Optional UTF-8 sidecar for an individual manual document")
    command.add_argument("--details", action="store_true", help="Include full private inventory and record locators")
    add_json_argument(command)


def add_json_argument(command):
    command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)


def validate_alias(alias):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", alias):
        raise PKVError("INVALID_INPUT", "Use a lowercase pseudonymous account alias (1–64 characters).")


def probe_file(config, args):
    validate_alias(args.account)
    path = args.file.absolute()
    metadata = None
    if args.metadata is not None:
        from .config import ensure_plain_path

        if args.provider not in ("generic", "deepseek") or path.suffix.lower() not in DOCUMENTS:
            raise PKVError("INVALID_INPUT", "Standalone metadata is supported for manual documents.")
        ensure_plain_path(args.metadata.absolute())
        try:
            with args.metadata.open("rb") as handle:
                raw = handle.read(64 * 1024 + 1)
            if len(raw) > 64 * 1024:
                raise ValueError("sidecar too large")
            metadata = decode_sidecar(raw)
        except (OSError, ValueError, RecursionError) as exc:
            raise PKVError("INVALID_INPUT", "Cannot read the supplied metadata sidecar.") from exc
    with Package(path, path.name, config.limits) as package:
        inventory, records = scan(package, args.provider, external_metadata=metadata)
    counts = coverage(inventory, records)
    for field in ("attachments", "branches"):
        del counts[field]
    data = {
        "provider": args.provider,
        "account_alias": args.account,
        "adapter_version": ADAPTER_VERSION,
        "parse_state": "recognized" if counts["recognized"] else "unsupported",
        "coverage": counts,
        "message_count_basis": "entries_in_recognized_shapes",
        "completeness": "unknown",
    }
    if args.details:
        data.update(inventory=inventory, records=records)
    if counts["quarantined_members"] or counts["quarantined"]:
        data["parse_state"] = "partial" if counts["recognized"] else "quarantined"
    if not counts["recognized"]:
        if counts["quarantined_members"]:
            return data, ["Malformed or over-limit input."], "INVALID_INPUT"
        if counts["export_manifests"] and not counts["quarantined"]:
            data["parse_state"] = "manifest_only"
            return data, ["The export manifest lists companion files. Conversation records were not supplied."], "UNSUPPORTED_FORMAT"
        return data, ["No supported records were recognized."], "UNSUPPORTED_FORMAT"
    return data, [], None


def _summarize(manifest, details=False):
    if details:
        return manifest
    data = {key: manifest[key] for key in (
        "batch_id", "provider", "account_alias", "parse_state", "coverage", "completeness_caveats",
    )}
    accepted = [item for item in manifest["records"] if "revision_id" in item]
    data["sources"] = [
        {key: record[key] for key in ("source_id", "revision_id", "disposition")}
        for record in accepted[:10]
    ]
    data["source_refs_omitted"] = max(0, len(accepted) - 10)
    return data


def execute(config, args):
    if args.command == "init":
        return initialize(config.root), [], None
    if args.command == "doctor":
        data = doctor(config.root)
        return data, [] if data["fts5"] else ["SQLite FTS5 is unavailable."], None
    if args.command == "import" and args.action == "probe":
        return probe_file(config, args)
    if args.command in ("reindex", "search", "get", "validate", "note"):
        return execute_vault(config, args)
    if args.command == "extract":
        return execute_extract(config, args)
    if args.command == "summarize":
        return execute_summarize(config, args)
    if args.command == "vault":
        if args.action == "repair-links":
            from .vault.service import Vault

            vault = Vault(config)
            result = vault.repair_links()
            from .index.search import refresh

            refresh(vault)
            return result, [], None
        if args.action == "archive":
            from .share import publish_all

            return publish_all(config), [], None
        if args.action == "renumber":
            from .vault.renumber import renumber

            return renumber(config), [], None
        from .vault.graph import color_graph
        from .vault.service import Vault

        return color_graph(Vault(config)), [], None
    if args.command == "books":
        from .books import library
        from .vault.service import Vault

        if args.action == "rename":
            return library.rename(config, args.book, args.title, args.author), [], None
        return library.list_books(Vault(config), False), [], None
    if args.command == "share":
        from . import share
        from .vault.service import Vault

        if args.action == "create":
            if not args.allow_source:
                raise PKVError("FORBIDDEN", "Sharing conversations with cloud models needs the owner's approval: --allow-source.")
            validate_alias(args.account)
            return share.share(config, args.provider, args.account), [], None
        if args.action == "remove":
            return share.remove(config, args.code), [], None
        return share.finish(config) if args.action == "finish" else share.conversations(Vault(config)), [], None
    if args.command == "intake":
        return execute_intake(config, args)
    if args.command == "mcp" and args.action == "search":
        try:
            from .mcp.client import search_vault
        except ModuleNotFoundError as exc:
            if exc.name != "mcp":
                raise
            raise PKVError("BACKEND_UNAVAILABLE", "Install the pinned local MCP dependency before searching.") from exc
        result = search_vault(config, query=args.query, kind=args.type, limit=args.limit, cursor=args.cursor)
        cursor = result["next_cursor"]
        return {"results": result["results"], "transport": "stdio"}, result["warnings"], None, {
            "next_cursor": cursor, "index_revision": result["index_revision"], "truncated": cursor is not None,
        }
    if args.command == "source" and not (config.allow_source or args.allow_source):
        raise PKVError("FORBIDDEN", "Source access requires explicit owner scope.")
    archive = Archive(config)
    if args.command == "archive" and args.action == "delete":
        from .forget import forget

        return forget(config, args.name, confirmed=args.yes), [], None
    if args.command == "archive":
        data = archive.verify()
        return data, [], None if data["intact"] else "CONFLICT"
    if args.command == "source":
        record = archive.source(args.source_id, args.revision)
        if args.action == "render":
            return render(record, config.root, args.output), [], None
        return excerpt(record, args.message, args.part, args.start, args.end, args.max_chars), [], None
    if args.action == "status":
        if args.batch:
            data = _summarize(archive.manifest(args.batch), args.details)
        elif args.source:
            data = archive.latest_source(args.source)
        else:
            data = archive.status()
        return data, [], None
    validate_alias(args.account)
    if args.account in ("shared-intake", "private-intake"):
        raise PKVError("FORBIDDEN", "Those account aliases are reserved. Use the intake command for intake files.")
    if args.action == "keep":
        from .ingest.keep import import_notes

        return import_notes(archive, args.account), [], None
    if args.action in ("claude-code", "codex"):
        from .ingest.probe import SESSIONS

        return SESSIONS[args.action].import_history(archive, args.account, args.exclude), [], None
    manifest, duplicate = archive.add(args.file, args.provider, args.account, args.metadata)
    data = _summarize(manifest, args.details)
    data = {**data, "duplicate_batch": duplicate, "extraction": "not_run"}
    error = {
        "unsupported": "UNSUPPORTED_FORMAT", "manifest_only": "UNSUPPORTED_FORMAT", "quarantined": "INVALID_INPUT",
    }.get(manifest["parse_state"])
    return data, manifest["warnings"], error


def execute_vault(config, args):
    try:
        from .index import search as indexing
        from .vault.service import Vault
    except ModuleNotFoundError as exc:
        if exc.name != "yaml":
            raise
        raise PKVError("BACKEND_UNAVAILABLE", "Vault commands require the local PyYAML dependency.") from exc
    vault = Vault(config)
    if args.command == "note" and args.action == "remove":
        result = vault.remove_note(args.id)
        indexing.refresh(vault)
        return result, [], None
    if args.command == "note" and args.action in ("hide", "show"):
        result = vault.set_hidden(args.id, args.action == "hide")
        indexing.refresh(vault)
        return result, [], None
    if args.command == "reindex":
        if args.source_account is not None:
            validate_alias(args.source_account)
        return indexing.build(vault, args.source_provider, args.source_account), [], None
    if args.command == "validate":
        result = {**vault.validate(), **vault.graph_check()}
        indexes = [indexing.verify_index(vault, "vault")]
        if args.owner_source:
            indexes.append(indexing.verify_index(vault, "source"))
        result["indexes"] = indexes
        result["valid"] = result["valid"] and all(item["equivalent"] for item in indexes)
        return result, [], None if result["valid"] else "CONFLICT"
    if args.command == "get":
        data, cursor, revision = indexing.get_note(vault, args.id, args.max_tokens, args.cursor)
        return data, [], None, {"next_cursor": cursor, "index_revision": revision, "truncated": cursor is not None}
    if args.command == "search":
        data, warnings, cursor, revision = indexing.search(
            vault, query=args.query, kind=args.type, scope=args.scope, limit=args.limit,
            cursor=args.cursor, explain=args.explain,
        )
        return data, warnings, None, {"next_cursor": cursor, "index_revision": revision, "truncated": cursor is not None}
    status = args.status or {"project": "unknown", "question": "open"}.get(args.type, "accepted")
    data = vault.add_note(
        args.file, kind=args.type, title=args.title, status=status, sensitivity=args.sensitivity,
        tags=args.tag, aliases=args.alias, sources=args.source,
    )
    return data, [], None


def execute_intake(config, args):
    try:
        from . import drafts, intake
    except ModuleNotFoundError as exc:
        if exc.name not in ("jsonschema", "yaml"):
            raise
        raise PKVError("BACKEND_UNAVAILABLE", "Intake commands require the pinned local dependencies.") from exc
    if args.action == "status":
        return intake.status(config), [], None
    if args.action == "sort":
        from .sorting import sort

        data = sort(config)
        return data, [], None
    if args.action == "clear-inbox":
        return intake.clear_inbox(config), [], None
    if args.action == "originals":
        return intake.build_originals(config, args.source or ()), [], None
    if args.action == "discard":
        return drafts.discard(config, args.draft), [], None
    if args.action == "approve":
        return drafts.approve(config, args.draft, hidden=args.hide), [], None
    if args.account is not None:
        validate_alias(args.account)
        if args.account in ("shared-intake", "private-intake") and args.account != args.zone + "-intake":
            raise PKVError("FORBIDDEN", "That account alias belongs to the other intake folder.")
    model = local_provider(args) if args.zone == "private" and args.model and args.model_file else None
    data = intake.process(
        config, args.zone, path=args.file, provider=args.provider, account=args.account, kind=args.type,
        title=args.title, body_file=args.note, model=model,
    )
    failed = [row["code"] for row in data["results"] if row["state"] == "kept_in_intake"]
    return data, [], failed[0] if failed else None


def execute_summarize(config, args):
    try:
        from .summaries.write import run, select
        from .vault.service import Vault
    except ModuleNotFoundError as exc:
        if exc.name not in ("jsonschema", "yaml"):
            raise
        raise PKVError("BACKEND_UNAVAILABLE", "Summaries require the pinned local dependencies.") from exc
    validate_alias(args.account)
    selected = select(
        Vault(config), provider=args.provider, account=args.account, source_ids=args.source, max_sources=args.max_sources,
    )
    if args.dry_run:
        return {"conversations_selected": len(selected)}, [], None
    if not args.local or not args.model or args.model_file is None:
        raise PKVError("INVALID_INPUT", "Summaries require --local, a model identifier and the exact local GGUF file.")
    return run(config, selected, local_provider(args)), [], None


def execute_extract(config, args):
    try:
        from .extract.pilot import Budget, plan_summary, run
        from .extract.segments import plan
    except ModuleNotFoundError as exc:
        if exc.name not in ("jsonschema", "yaml"):
            raise
        raise PKVError("BACKEND_UNAVAILABLE", "Install the pinned local extraction dependencies before planning.") from exc
    if args.action in ("review", "accept", "reject", "apply"):
        from .extract import apply

        if args.action == "review":
            return apply.proposals(config, args.run_id), [], None
        if args.action == "apply":
            return apply.apply(config, args.run_id), [], None
        return apply.decide(config, args.run_id, args.proposal, args.action == "accept"), [], None
    validate_alias(args.account)
    planned = plan(
        Archive(config), provider=args.provider, account=args.account, source_ids=args.source,
        max_sources=args.max_sources, max_chunks=args.max_chunks,
    )
    if args.action == "plan" or args.dry_run:
        return plan_summary(planned), [], None
    if not args.local or not args.model or args.model_file is None:
        raise PKVError("INVALID_INPUT", "A pilot run requires --local, a model identifier and the exact local GGUF file.")
    budget = Budget(args.max_input_tokens, args.max_output_tokens, args.output_per_chunk, args.max_runtime)
    budget.check()
    adapter = local_provider(args)
    # A cache-only replay can run after the runtime has shut down.
    return run(config, planned, adapter, budget), [], None


def main(argv=None):
    args = parser().parse_args(argv)
    meta = {}
    try:
        config = load_config(args.config, args.root)
        if args.command == "mcp" and args.action != "search":
            if args.action == "config":
                from .mcp.configuration import client_configuration

                print(json.dumps(client_configuration(config, args.audience, args.organize, args.clean), indent=2))
                return 0
            try:
                from .mcp.server import serve
            except ModuleNotFoundError as exc:
                if exc.name not in ("mcp", "yaml"):
                    raise
                raise PKVError("BACKEND_UNAVAILABLE", "Install the pinned local MCP dependencies before starting the server.") from exc
            serve(config, args.audience, args.organize, args.clean)
            return 0
        data, warnings, error, *metadata = execute(config, args)
        if metadata:
            meta = metadata[0]
    except PKVError as exc:
        data, warnings, error = None, [str(exc)], exc.code
    except (OSError, sqlite3.Error) as exc:
        data, warnings, error = None, [f"Local operation failed ({type(exc).__name__})."], "INTERNAL"
    if args.command == "mcp" and args.action == "serve":
        for warning in warnings:
            print(warning, file=sys.stderr)
        return EXIT_CODES[error]
    estimated = len(json.dumps(data, ensure_ascii=True, separators=(",", ":")))
    envelope = {
        "schema_version": 1, "request_id": uuid.uuid4().hex,
        "status": "error" if error else "ok", "error": error, "data": data,
        "next_cursor": None, "warnings": warnings, "index_revision": None,
        "truncated": bool(isinstance(data, dict) and (
            data.get("next_start") is not None or data.get("source_refs_omitted", 0)
        )),
        "estimated_tokens": estimated,
        **meta,
    }
    if args.json:
        print(json.dumps(envelope, separators=(",", ":")))
    else:
        if data is not None:
            print(json.dumps(data, indent=2))
        for warning in warnings:
            print(warning, file=sys.stderr)
    return EXIT_CODES[error] if error else 0
