"""Owner review of extraction proposals, and adding accepted ones to the vault.

A decision is bound to the exact report and proposal by hash. Each quote is checked
against the archive again before the note is written.
"""
import hashlib
import re

from ..config import ensure_plain_path
from ..encoding import digest, utc_now
from ..errors import PKVError
from ..index.search import refresh
from ..ingest.storage import atomic_json, read_json, writer_lock
from ..vault.markdown import escaped
from ..vault.service import Vault, visible

RUN_ID = re.compile(r"pilot-[0-9a-f]{32}")
_STATUS = {"project": "unknown", "question": "open"}
_LABELS = {
    "user_intent": "You wanted", "user_decision": "You decided", "user_observation": "You reported",
    "assistant_suggestion": "AI suggestion", "assistant_claim": "AI claim, unverified",
    "external_reference": "From someone else", "inference": "Inferred",
}


def _paths(config, run_id):
    if not RUN_ID.fullmatch(run_id):
        raise PKVError("INVALID_INPUT", "Supply the run ID from an extraction report.")
    folder = config.root / "operations" / "reports"
    report, review = folder / f"{run_id}.json", folder / f"{run_id}.review.json"
    ensure_plain_path(report)
    ensure_plain_path(review)
    if not report.is_file():
        raise PKVError("NOT_FOUND", "That extraction report does not exist.")
    return report, review


def _load(config, run_id):
    path, review_path = _paths(config, run_id)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    report = read_json(path)
    candidates = {}
    for job in report["jobs"]:
        for candidate in job.get("candidates", []):
            candidates.setdefault(digest(candidate), (job, candidate))
    if review_path.is_file():
        review = read_json(review_path)
        if review["run_id"] != run_id or review["report_sha256"] not in (sha, digest(report)):
            raise PKVError("CONFLICT", "The report changed after it was reviewed. Review it again.")
    else:
        review = {
            "schema_version": 1, "run_id": run_id, "report_sha256": sha, "reviewer": "owner", "decisions": [],
        }
    if any(row["candidate_sha256"] not in candidates for row in review["decisions"]):
        raise PKVError("CONFLICT", "A reviewed proposal no longer matches its report.")
    return candidates, review, review_path


def proposals(config, run_id):
    """List proposal IDs in report order, without private titles or text."""
    candidates, review, _ = _load(config, run_id)
    known = {row["candidate_sha256"]: row for row in review["decisions"]}
    return {"proposals": [
        {"number": number, "id": identity, "type": candidate["type"],
         "decision": known.get(identity, {}).get("decision", "waiting"),
         "in_vault": known.get(identity, {}).get("applied_to_vault", False)}
        for number, (identity, (_, candidate)) in enumerate(candidates.items(), 1)
    ]}


def decide(config, run_id, identity, accepted):
    with writer_lock(config.root / "operations" / "journal" / "review.lock"):
        candidates, review, path = _load(config, run_id)
        if identity not in candidates:
            raise PKVError("NOT_FOUND", "That proposal is not in this report.")
        previous = next((row for row in review["decisions"] if row["candidate_sha256"] == identity), None)
        if previous is not None and previous["applied_to_vault"]:
            raise PKVError("CONFLICT", "That proposal is already in the vault.")
        job, _ = candidates[identity]
        review["decisions"] = [row for row in review["decisions"] if row["candidate_sha256"] != identity] + [{
            "segment_id": job["segment_id"], "fingerprint": job["fingerprint"], "candidate_sha256": identity,
            "decision": "accepted" if accepted else "rejected", "applied_to_vault": False,
        }]
        review["recorded_at"] = utc_now()
        atomic_json(path, review)
    return {"id": identity, "decision": "accepted" if accepted else "rejected"}


def _check_evidence(record, span):
    text = next((
        part.get("text") for message in record["messages"]
        if message["message_id"] == span["message_id"] and message["role"] == span["role"]
        for index, part in enumerate(message["parts"]) if index == span["part_index"]
    ), None)
    found = text[span["start"]:span["end"]] if isinstance(text, str) else None
    if found != span["quote"] or hashlib.sha256(found.encode("utf-8")).hexdigest() != span["span_sha256"]:
        raise PKVError("CONFLICT", "A quote no longer matches the archived original, so nothing was added.")


def _body(candidate):
    lines = [escaped(candidate["summary"]), "", "## Claims", ""]
    for claim in candidate["claims"]:
        lines.append(f"- **{_LABELS[claim['kind']]}:** {escaped(claim['text'])}")
        lines += [f"  - “{escaped(span['quote'])}”" for span in claim["evidence"]]
    if candidate["uncertainties"]:
        lines += ["", "## Uncertain", "", *(f"- {escaped(item)}" for item in candidate["uncertainties"])]
    return "\n".join(lines) + "\n"


def _add(vault, identity, job, candidate):
    for note in vault.read_registered():
        if note["properties"].get("proposal") == identity:  # An interrupted run already added it.
            return note["properties"]["id"], False
    spans = [span for claim in candidate["claims"] for span in claim["evidence"]]
    if any((span["source_id"], span["revision_id"]) != (job["source_id"], job["revision_id"]) for span in spans):
        raise PKVError("CONFLICT", "A quote belongs to a different original.")
    record = vault.archive.source(job["source_id"], job["revision_id"])
    for span in spans:
        _check_evidence(record, span)
    account = record["account_alias"]
    messages = list(dict.fromkeys(span["message_id"] for span in spans))
    originals = [
        ("View original" if len(messages) == 1 else f"View original, message {number}", vault.originals.ensure(record, message))
        for number, message in enumerate(messages, 1)
    ]
    result = vault.register(
        _body(candidate), kind=candidate["type"], title=candidate["title"], status=_STATUS.get(candidate["type"], "accepted"),
        sources=[job["source_id"]], origin=account if account in ("shared-intake", "private-intake") else "archive",
        originals=originals, proposal=identity,
    )
    return result["id"], True


def apply(config, run_id):
    vault = Vault(config)
    added = 0
    notes = []
    with writer_lock(config.root / "operations" / "journal" / "review.lock"):
        candidates, review, path = _load(config, run_id)
        waiting = [row for row in review["decisions"] if row["decision"] == "accepted" and not row["applied_to_vault"]]
        existing = {note["properties"]["id"] for note in vault.read_registered() if visible(note)}
        for row in waiting:
            job, candidate = candidates[row["candidate_sha256"]]
            if existing.intersection(candidate["matching_note_ids"]):
                raise PKVError("CONFLICT", "An accepted proposal may duplicate an existing note. Merge or reject it first.")
        for row in waiting:
            identity, new = _add(vault, row["candidate_sha256"], *candidates[row["candidate_sha256"]])
            row.update(applied_to_vault=True, note_id=identity, applied_at=utc_now())
            atomic_json(path, review)
            notes.append(identity)
            added += new
    refresh(vault)
    return {"added": added, "notes": notes}
