"""Synthetic local lexical search gate on 10,000 documents."""

import json
import math
import socket
import tempfile
import uuid
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from pkv.index.search import _fts_search, _open, _write_index

DOMAINS = ("garden", "mosaic", "battery", "robotics", "library", "weather", "optics", "radio", "mapping", "music")
CONCEPTS = ("budget", "calibration", "protocol", "design", "revision")


def row(index):
    identity = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pkv-synthetic-search/{index}"))
    domain = DOMAINS[index % len(DOMAINS)]
    concept = CONCEPTS[index // len(DOMAINS) % len(CONCEPTS)]
    if index < 50:
        title = f"{domain.title()} {concept} approval"
        body = f"Review the fictional {domain} {concept} acceptance criteria."
    else:
        title = f"Synthetic work note {index} on {domain}"
        body = f"Review a fictional work item in the {domain} catalog with an independent {concept} reference."
    return ("con_" + identity, "concept", title, "", domain, body, "accepted", f"{index}.md",
            None, None, None, None, None, 0)


def p95(timings):
    return round(sorted(timings)[math.ceil(len(timings) * .95) - 1], 3)


def main():
    queries = [
        (f"{domain} {concept} approval", row(concept_index * len(DOMAINS) + domain_index)[0])
        for concept_index, concept in enumerate(CONCEPTS)
        for domain_index, domain in enumerate(DOMAINS)
    ]
    with tempfile.TemporaryDirectory() as temporary, patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")):
        path = Path(temporary) / "synthetic-search.sqlite"
        started = perf_counter()
        settings = _write_index(path, (row(index) for index in range(10000)), {"scope": "vault"})
        build_seconds = round(perf_counter() - started, 3)
        if settings["backend"] != "fts5":
            raise SystemExit("FTS5 is required to measure this benchmark.")
        reopened, warm, hits, exact = [], [], 0, 0
        for query, _ in queries:
            started = perf_counter()
            with _open(path) as (db, _):
                _fts_search(db, query, query.split(), None, 0, 5)
            reopened.append(1000 * (perf_counter() - started))
        with _open(path) as (db, _):
            for query, expected in queries:
                started = perf_counter()
                actual = _fts_search(db, query, query.split(), None, 0, 5)
                warm.append(1000 * (perf_counter() - started))
                hits += any(item["id"] == expected for item in actual[:5])
            for index in range(10000):
                identity = row(index)[0]
                actual = _fts_search(db, identity, [identity], None, 0, 1)
                exact += bool(actual and actual[0]["id"] == identity)
    print(json.dumps({
        "documents": 10000, "queries": len(queries), "top_five_hits": hits, "exact_id_hits": exact,
        "build_seconds": build_seconds, "reopened_connection_p95_ms": p95(reopened), "warm_p95_ms": p95(warm),
    }))
    return 0 if hits >= 45 and exact == 10000 and p95(warm) <= 500 and p95(reopened) <= 500 else 1


if __name__ == "__main__":
    raise SystemExit(main())
