# 0004. Evidence-grounded extraction pilot

Sample conversations using archived message counts before opening normalized
text. Segment the selected revisions in source order. Preserve known branch
separation, share linear prefixes and bound adjacent context. Keep unsupported
parts and screened secrets out of model input and record their dispositions.

Pass literal slot references and eligible text to a local structured-output
adapter. The model proposes short verbatim quotes. The validator matches each
quote exactly and uniquely inside the primary slot, derives Unicode character
offsets and computes the span hash. Speaker checks prevent assistant evidence
from being assigned to owner intent or decisions.

Keep candidates in the private review queue. A schema-valid extraction is a
proposal awaiting owner judgment. Candidate records neither create nor edit
canonical notes. An exact title or alias match can be surfaced as a review
hint for an existing approved note, with no automatic merge.

Record token and retry budgets, adapter version, prompt/schema fingerprints,
model artifact checksum and attempt outcomes. Validated results can be replayed
from the private cache without inference. The pilot uses a literal loopback
connection with no model tools or external fallback.

Disable model reasoning explicitly and reject replies that still contain it.
Accept only final content. List candidates before the empty reason in the
schema, because constrained decoding follows property order. Require an owner
decision claim for every decision candidate.

Offer the model only verbatim source passages, grouped by speaker, through a
per-segment decoding schema. Treat this as generation guidance. The validator
remains the acceptance boundary and does not rely on the runtime enforcing it.
