import hashlib
import sqlite3
import time
import unicodedata
import uuid
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from ..config import ensure_plain_path
from ..encoding import digest, utc_now
from ..errors import PKVError
from ..ingest.storage import atomic_json, read_json, writer_lock
from ..providers.inference import ESTIMATOR, GenerationLimits, ProviderError
from ..vault.service import Vault, visible
from .constrain import CONSTRAINT, salient_passages, schema_hash, segment_schema
from .report import write_report
from .segments import SEGMENTER
from .validate import POLICY, PROMPT_VERSION, SCHEMA_SHA256, SCHEMA_VERSION, InvalidExtraction, prompt, validate_output

_JOBS = """
CREATE TABLE IF NOT EXISTS extraction_jobs (
    fingerprint TEXT PRIMARY KEY,
    segment_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_expires TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS extraction_attempts (
    attempt_id INTEGER PRIMARY KEY,
    fingerprint TEXT NOT NULL REFERENCES extraction_jobs(fingerprint),
    recorded_at TEXT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    elapsed_seconds REAL NOT NULL,
    output_sha256 TEXT
);
"""


@dataclass(frozen=True)
class Budget:
    input_tokens: int
    output_tokens: int
    output_per_chunk: int
    runtime: int

    def check(self):
        if (
            not 1024 <= self.input_tokens <= 100_000 or not 256 <= self.output_tokens <= 30_000
            or not 256 <= self.output_per_chunk <= 1200 or not 10 <= self.runtime <= 1800
        ):
            raise PKVError("INVALID_INPUT", "Pilot budgets exceed the allowed local limits.")


def plan_summary(planned):
    chunks, coverage, available = planned
    statuses = Counter(row["status"] for item in coverage for row in item["parts"])
    return {
        "sources_selected": len(coverage), "chunks_selected": len(chunks), "chunks_available": available,
        "parts": dict(statuses), "segmenter": SEGMENTER, "token_estimator": ESTIMATOR,
    }


def _fingerprint(segment, provider, budget):
    return digest([
        segment.id, digest(prompt(segment)), digest(prompt(segment, repair=True)), SCHEMA_SHA256, CONSTRAINT, schema_hash(segment_schema(segment)), PROMPT_VERSION, SCHEMA_VERSION, POLICY,
        provider.capabilities().fingerprint(), budget.output_per_chunk,
    ])


def _job(db, key, segment, state, *, owner=None, ttl=0):
    ends = (datetime.now(timezone.utc) + timedelta(seconds=ttl)).isoformat() if owner is not None else None
    with db:
        db.execute(
            """INSERT INTO extraction_jobs(fingerprint,segment_id,source_id,revision_id,state,lease_owner,lease_expires,updated_at)
               VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(fingerprint)
               DO UPDATE SET state=excluded.state, lease_owner=excluded.lease_owner,
                lease_expires=excluded.lease_expires, updated_at=excluded.updated_at""",
            (key, segment.id, segment.source_id, segment.revision_id, state, owner, ends, utc_now()),
        )


def _attempt(db, key, entry):
    with db:
        now = utc_now()
        db.execute("""UPDATE extraction_jobs SET attempts=attempts+1, state=?, updated_at=?,
                   lease_owner=NULL, lease_expires=NULL WHERE fingerprint=?""", (entry["state"], now, key))
        db.execute("""INSERT INTO extraction_attempts(fingerprint,recorded_at,state,reason,input_tokens,
                   output_tokens,elapsed_seconds,output_sha256) VALUES (?,?,?,?,?,?,?,?)""",
                   (key, now, *(entry[field] for field in (
                       "state", "reason", "input_tokens", "output_tokens", "elapsed_seconds", "output_sha256",
                   ))))


def _title_key(kind, title):
    return kind, " ".join(unicodedata.normalize("NFKC", title).casefold().split())


def _match_titles(config):
    titles = {}
    for note in Vault(config).read_registered():
        props = note["properties"]
        if props["type"] != "source" and visible(note):
            for title in [props["title"], *props.get("aliases", [])]:
                titles.setdefault(_title_key(props["type"], title), set()).add(props["id"])
    return titles


def _resolve(value, titles):
    output = []
    for candidate in value["candidates"]:
        matches = sorted(titles.get(_title_key(candidate["type"], candidate["title"]), ()))
        output.append({
            **candidate, "matching_note_ids": matches[:5],
            "resolution": "review_possible_match" if matches else "review_new_candidate",
        })
    return output


def _uncited(value, segment):
    """Likely important passages that no claim cites, so the owner can spot omissions."""
    cited = [span["quote"] for candidate in value["candidates"] for claim in candidate["claims"] for span in claim["evidence"]]
    return [
        {"message_id": segment.spans[slot].message_id, "role": segment.spans[slot].role, "quote": quote}
        for slot, quote in salient_passages(segment) if not any(quote in other or other in quote for other in cited)
    ]


def _hash(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cached(path, fingerprint, segment):
    entry = read_json(path)
    try:
        raw = entry["validated_json"]
        if entry["fingerprint"] != fingerprint or _hash(raw) != entry["output_sha256"]:
            raise InvalidExtraction("cache_hash_mismatch")
        return validate_output(raw, segment)
    except (KeyError, AttributeError, TypeError, InvalidExtraction) as exc:
        raise PKVError("CONFLICT", "A cached extraction could not be revalidated.") from exc


def _generate(provider, segment, messages, charge_input, output_limit, timeout):
    clock = time.monotonic()
    raw = None
    value = None
    reason = None
    actual_input = actual_output = reasoning = None
    repair = retry = False
    try:
        response = provider.extract(messages, segment_schema(segment), GenerationLimits(output_limit, timeout))
        actual_input, actual_output = response.input_tokens, response.output_tokens
        reasoning = response.reasoning_tokens
        raw = response.content
        if actual_input > charge_input or actual_output > output_limit:
            raise InvalidExtraction("runtime_budget_exceeded")
        value = validate_output(raw, segment)
    except InvalidExtraction as exc:
        reason = str(exc)
        repair = True
        retry = reason != "runtime_budget_exceeded"
    except ProviderError as exc:
        reason = exc.reason
        actual_input, actual_output = exc.input_tokens, exc.output_tokens
        reasoning = exc.reasoning_tokens
        repair = exc.reason == "output_truncated"
        retry = exc.transient or repair
    except OSError:
        reason = "runtime_connection"
        retry = True
    row = {
        "state": "review_required" if reason is None else "quarantined" if repair else "failed",
        "reason": reason, "input_tokens": actual_input, "output_tokens": actual_output,
        "reasoning_tokens": reasoning, "elapsed_seconds": round(time.monotonic() - clock, 3), "output_sha256": _hash(raw) if raw is not None else None,
    }
    return row, raw, value, repair, retry


def run(config, planned, provider, budget):
    budget.check()
    chunks, coverage, _ = planned
    if not chunks:
        raise PKVError("NOT_FOUND", "The selected conversations contain no eligible pilot text.")
    operational = config.root / "operations"
    lock = operational / "journal" / "extraction.lock"
    cache = operational / "extraction-cache"
    database = operational / "jobs.sqlite"
    for path in (lock, cache, database):
        ensure_plain_path(path)
    titles = _match_titles(config)
    used = Counter()
    jobs = []
    started = time.monotonic()
    ready = False
    run_id = "pilot-" + uuid.uuid4().hex
    cache.mkdir(exist_ok=True)
    with writer_lock(lock), closing(sqlite3.connect(database, timeout=3)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(_JOBS)
        for item in chunks:
            fingerprint = _fingerprint(item, provider, budget)
            path = cache / (fingerprint + ".json")
            ensure_plain_path(path)
            job = {
                "segment_id": item.id, "fingerprint": fingerprint, "source_id": item.source_id,
                "revision_id": item.revision_id, "state": "queued", "attempts": [],
                "primary_ranges": [
                    {"message_id": span.message_id, "part_index": span.part_index, "start": span.start,
                     "end": span.start + len(span.text)} for span in item.spans
                ],
            }
            jobs.append(job)
            if path.is_file():
                value = _cached(path, fingerprint, item)
                used["cache_hits"] += 1
                job.update(state="review_required", cached=True, candidates=_resolve(value, titles),
                           no_relevant_knowledge_reason=value["no_relevant_knowledge_reason"],
                           uncited_passages=_uncited(value, item))
                _job(db, fingerprint, item, job["state"])
                continue
            repair = False
            for attempt_index in range(2):
                remaining = budget.runtime - (time.monotonic() - started)
                messages = prompt(item, repair)
                charge_input = provider.count_tokens(messages)
                output_limit = budget.output_per_chunk
                if (
                    remaining <= 1 or used["budget_input_charged"] + charge_input > budget.input_tokens
                    or used["budget_output_charged"] + output_limit > budget.output_tokens
                    or charge_input + output_limit > provider.capabilities().context_tokens
                ):
                    job["state"] = "budget_stop"
                    _job(db, fingerprint, item, "queued")
                    break
                timeout = min(120, remaining)
                if not ready:
                    provider.check_ready()
                    ready = True
                _job(db, fingerprint, item, "running", owner=run_id, ttl=timeout)
                used["fresh_model_calls"] += 1
                row, raw, value, repair, retry = _generate(provider, item, messages, charge_input, output_limit, timeout)
                actual_input, actual_output = row["input_tokens"], row["output_tokens"]
                used["input_tokens"] += actual_input or 0
                used["output_tokens"] += actual_output or 0
                used["budget_input_charged"] += charge_input if actual_input is None else actual_input
                used["budget_output_charged"] += output_limit if actual_output is None else actual_output
                used["validation_failures"] += row["state"] == "quarantined"
                job["attempts"].append(row)
                job["state"] = row["state"]
                if value is not None:
                    atomic_json(path, {
                        "fingerprint": fingerprint, "output_sha256": row["output_sha256"], "validated_json": raw,
                    })
                    used["first_pass_validated"] += attempt_index == 0
                    job.update(candidates=_resolve(value, titles), no_relevant_knowledge_reason=value["no_relevant_knowledge_reason"],
                               uncited_passages=_uncited(value, item))
                _attempt(db, fingerprint, row)
                if value is not None or not retry:
                    break
                if attempt_index == 0:
                    time.sleep(min(0.2, max(0, budget.runtime - (time.monotonic() - started))))
    states = Counter(job["state"] for job in jobs)
    timings = sorted(row["elapsed_seconds"] for job in jobs for row in job["attempts"])
    summary = {
        **plan_summary(planned),
        **{field: used[field] for field in (
            "fresh_model_calls", "cache_hits", "first_pass_validated", "validation_failures",
            "input_tokens", "output_tokens", "budget_input_charged", "budget_output_charged",
        )},
        "validated_chunks": states["review_required"],
        "candidates": sum(len(job.get("candidates", [])) for job in jobs),
        "claims": sum(len(candidate["claims"]) for job in jobs for candidate in job.get("candidates", [])),
        "uncited_passages": sum(len(job.get("uncited_passages", [])) for job in jobs),
        "states": dict(states), "duration_seconds": round(time.monotonic() - started, 3),
    }
    if timings:
        summary["latency_seconds"] = {"min": timings[0], "max": timings[-1]}
    report = {
        "schema_version": 1, "run_id": run_id, "recorded_at": utc_now(),
        "model": provider.capabilities().fingerprint(), "policy": POLICY, "prompt_version": PROMPT_VERSION,
        "schema_sha256": SCHEMA_SHA256, "constraint": CONSTRAINT, "budget": asdict(budget), "summary": summary,
        "source_coverage": coverage, "jobs": jobs,
    }
    return {**summary, "report": write_report(config.root, report), "vault_changes": 0}
