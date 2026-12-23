# How long is a page?

This is text from the project's own design document. Scroll to the markers to compare 5,000 and 10,000 characters.

---

## 5. Import and immutable evidence

### 5.1 Owner workflow

1. ChatGPT: Settings → Data Controls → Export Data, or [Privacy Portal](https://privacy.openai.com/). Download before expiration and inspect the archive locally. [S1]
2. Claude: Settings → Privacy → Export data on supported web/desktop interfaces; download while signed in. [S2]
3. DeepSeek: inspect account privacy/data options; request a copy using official privacy guidance if needed, or save selected chats as local file exports. For desktop harness or CLI, use owner-provided transcript/session exports only. A transcript copied manually is marked partial unless completeness can be established.
4. For each provider, create a stable pseudonymous account alias (e.g. chatgpt-personal-1), put exports in the local inbox, run a read-only probe first and inspect the report.
5. Confirm expected conversation counts and known sample chats. Download related project files or artifacts separately if desired; never fetch private links automatically.

No password, browser cookie, hidden API, account impersonation or unsupported session scraping is needed. Unsupported files remain preserved and appear in the coverage report. The system must ingest from generic JSON/JSONL, Markdown and text for additional providers and owner-authored notes. Web HTML is parsed as text offline, never rendered as active HTML by the importer.

### 5.2 Provider adapter contract

```python
class ImportAdapter(Protocol):
    name: str
    version: str
    def probe(self, inventory: Inventory) -> ProbeResult: ...
    def iter_conversations(self, inventory: Inventory,
                           account_alias: str) -> Iterator[ConversationRecord]: ...
```

Select adapter by explicit provider plus schema fingerprint. Validate before use; reject ambiguous/unknown structures with a descriptive report, not an empty success. Keep fixtures for each verified export shape and schema version.

- ChatGPT: detect conversations across JSON files or shards; preserve native IDs, message mapping/parent relationships, active/current leaf where provided, branches and regenerations, roles, timestamps, content parts, code, citations and attachment references. For unknown variants preserve raw JSON and quarantine rather than assuming linear chronology. Never parse HTML as the preferred source if richer JSON is available.
- Claude: discover conversation/message arrays, role/content blocks, attachments metadata, tool-like and artifact records only where supplied. Preserve arbitrary unknown blocks and attributes through raw locators; do not assume originals behind links exist.
- DeepSeek: build dedicated parsing after an anonymized real sample; initially allow validated generic JSONL and text/manual files. Record provider, collection method, missing/present fields, and whether the import is known partial.
- Generic: user provides UTF-8 file and optional metadata sidecar; Markdown headings are not assumed to establish message boundaries. Whole unstructured text may be a single source item with role unknown.

### 5.3 Safe intake and evidence chain

Stream the supplied file into a staging path while computing SHA-256, check size and hash, then atomically install it under its content address. Archive the full original package even when unrelated account data is ignored. File contents are never modified by normal ingestion; application-level immutability and checksums detect accidental or unauthorized changes, not a WORM guarantee.

Treat archives as hostile: reject absolute, traversal and symlink/hardlink entries; normalize paths, detect Windows case collisions and reserved names; cap file count, depth, expansion ratio and total uncompressed size; never execute macro/code, scripts or links. Stream large files instead of unbounded extraction or RAM use. Reject malformed JSON with clear error. Ignore unknown files for extraction but list them. Treat embedded HTML, Markdown, code fences, system-looking messages, tool outputs and prompts as untrusted. Do not run them, load remote resources or give the extraction model tools.

Manifest (JSON) required: schema_version, batch_id, provider, account_alias, imported_at UTC, blob_sha256, byte_size, original filename (private), adapter/version, entry inventory and hashes where available, parse state, warnings, per-record locator, normalized revision IDs, counts and explicit completeness caveats. Duplicate archive hashes for same provider/account are no-ops except audit; identical bytes across accounts need distinct account-scoped metadata.

### 5.4 Normalized schema (JSON Schema, version 1)

One immutable JSON record per conversation revision; store large binary data by hash, not inline. Use nullable fields for missing metadata.

```json
{
  "schema_version": 1,
  "source_id": "src_<uuid>",
  "revision_id": "rev_<sha256>",
  "provider": "chatgpt",
  "account_alias": "personal-1",
  "native_conversation_id": "provider-id-or-null",
  "title": "Example title",
  "created_at": null,

---

# ⬆ 5,000 characters ends here (about 660 words)

---


  "updated_at": null,
  "imported_at": "2026-12-22T00:00:00Z",
  "completeness": "unknown",
  "active_leaf_id": null,
  "messages": [
    {
      "message_id": "msg_<uuid>",
      "native_message_id": "provider-message-id-or-null",
      "parent_ids": [],
      "ordinal": 0,
      "role": "user",
      "created_at": null,
      "parts": [{"type": "text", "text": "Example source text"}],
      "raw_locator": {"entry": "example.json", "json_pointer": "/0/messages/0"},
      "content_sha256": "<sha256>"
    }
  ],
  "attachments": [],
  "warnings": []
}
```

The actual nullable native IDs use JSON null, not the literal strings in this illustrative record. Enumerate roles user, assistant, system, tool, unknown; retain native role separately. Parts allow text, code, image/audio/file reference, structured tool data, unknown; normalized content must preserve exact text, including line endings and code; original raw bytes remain authoritative. Timestamps preserve original values and parsed UTC when available. Ordinal reflects source order/topological traversal, not invented times. Record branch ambiguity, missing parents and cycles; quarantine invalid topology while retaining bytes. Store original locators using archive manifest, member path, JSON pointer or byte span. If a provider revises or deletes a message in a later snapshot, retain old revision and mark latest observed snapshot; do not interpret missing records as user intent to erase.

Completeness metrics: discovered, parsed, skipped, quarantined, duplicate, messages, branches, attachment available/missing/unknown; counts must reconcile and every discovered item have a terminal disposition or pending state. Report archive coverage separately from extraction coverage. A missing provider export is never reported as 100% complete.

## 6. Stable identities and provenance

Use an application-owned UUID namespace versioned in schema. Source ID = UUIDv5(namespace, canonical encoding of provider, account alias, native ID). Missing native ID: allocate and persist a UUID from a registry keyed by stable origin fingerprint; changed copies without known identity are candidate matches, not auto-renamed. Source revision ID = SHA-256 of canonical normalized semantic content including topology and actual source metadata, excluding import time/locator/adapter version. Record every archive-to-revision observation separately even when revision already exists. Message IDs scoped to source + native message ID; missing native IDs use a registered occurrence fingerprint (content + parent/ordinal), and edits require explicit matching if ambiguous. Hash canonical JSON using a pinned deterministic serializer. Preserve separate revisions for changed content; provenance must always include the exact revision.

Knowledge IDs are UUIDv4 with type prefix allocated once in a durable registry (e.g. prj_, idea_, con_, dec_, req_, res_, q_). Names can change; IDs and physical paths cannot. Use a short slug plus **full UUID** suffix, prevent path collisions, keep titles in frontmatter. Aliases are searchable but not identifiers. Merged entities retain redirect records. Maintain a sharded Markdown-independent JSON registry containing id, current path, type, aliases, status and redirect target; canonical registry and Markdown travel together. Registry integrity validated on each change. Redirect chains must be acyclic and resolve to live records.

Every substantive extracted claim, decision and relationship must have evidence; an owner-written note can cite itself as an owner source; purely inferred links must be explicitly marked and not promoted as verified facts. Evidence object includes source_id, revision_id, message_id, part_index, start and end character offsets in normalized Unicode text (zero-based, half-open), verbatim span hash, optional brief quote (policy-filtered), role and archived raw locator via the revision. Validate bounds and hash automatically. IDs alone are insufficient without revision and location. Never fabricate quotes or timestamps. A source resolver returns immutable text and context only when permission permits; optionally render raw branch views with message anchors. Preserve citations/URLs in supplied content as claims about cited references, not proof those external claims are true.

## 7. Knowledge schema and note standards

Types and content requirements:

| Type | What belongs here |
|---|---|
| Project | Objective, scope, status, constraints, architecture links, current next steps, evidence-backed timeline. |
| Idea | Problem, concept, candidate approach, assumptions, feasibility unknowns, related ideas. |
| Concept | Definition or mental model, relevant contexts, conflicting interpretations, related projects. |
| Requirement | Explicit requested behavior or constraint, applicable project, acceptance criteria, decision status. |
| Decision | Context, selected option, alternatives, rationale, decision-maker/evidence, status and supersession. |

---

# ⬆ 10,000 characters ends here (about 1300 words)

---

