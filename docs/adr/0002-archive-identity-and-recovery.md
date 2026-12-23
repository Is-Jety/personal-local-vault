# 0002. Archive identity and recovery

Commit each batch under a single-writer filesystem lock. Install the verified
blob and immutable normalized revisions before atomically publishing the batch
manifest. The manifest is the visibility boundary. Append observations to the
catalog after publication. A later writer can reconstruct missing observations
from committed manifests and repair an incomplete final catalog line. Source
reads require a committed manifest and validate both the semantic revision and
the stored normalized record hash.

Source and message UUIDs with native IDs use the versioned namespace and scoped
keys. Anonymous source IDs use durable registry entries keyed by provider,
account, entry label, exact decoded content and occurrence of that content
within the entry. Anonymous messages use a registered occurrence keyed by source,
parent references, ordinal and content. A changed or relocated anonymous record
requires manual identity reconciliation. All archive observations are distinct
from the semantic revision so repackaging a native-ID record preserves its
existing revision and records the additional raw locator.

Supported top-level JSON arrays and JSONL are read incrementally. Wrapper
objects, individual JSON rows and manual documents have a configurable record
limit. ZIP members are read through the archive with no filesystem extraction.
Coverage distinguishes package members, candidate records, immutable revisions
and observed attachments.
