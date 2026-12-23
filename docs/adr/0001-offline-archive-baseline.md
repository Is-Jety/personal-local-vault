# 0001. Offline archive baseline

Use the master specification as the authoritative design. Keep code, private evidence, operational artifacts and the Obsidian vault in distinct locations. Treat the raw archive as the canonical evidence store and reserve Markdown plus its registry for canonical knowledge.

Run Phase 0–1 from source with the Python standard library. The development lock fixes the verified interpreter and the runtime dependency set is empty. Package installation is optional. Later schema-validation and YAML dependencies will be pinned when the features that use them are implemented.

Use versioned, deterministic file adapters and JSON serialization. Reserve AI for later semantic work. Keep the CLI as the local interface and treat FTS5 and eventual semantic indexes as derived data. Use offline, explicit owner scope for source access.
