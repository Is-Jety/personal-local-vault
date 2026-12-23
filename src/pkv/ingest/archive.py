import os
import re
import shutil
import tempfile
from collections import Counter
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from ..config import Config, ensure_plain_path
from ..encoding import canonical, decode_json, digest, utc_now
from ..errors import PKVError
from ..layout import INTAKE
from ..normalize.record import REVISION_ID, SOURCE_ID, normalize, semantic_hash, stable_id
from . import anyfile, claude_code
from .package import Package
from .probe import ADAPTER_VERSION, DOCUMENTS, READ_ERRORS, SESSIONS, coverage, decode_sidecar, scan
from .storage import append_jsonl, atomic_bytes, atomic_json, check_file, hash_stream, read_json, stage_blob, writer_lock

BATCH_ID = re.compile(r"batch_[0-9a-f]{64}")
SHA256 = re.compile(r"[0-9a-f]{64}")
CAVEATS = [
    "Coverage applies only to supplied bytes. Provider history completeness is unknown.",
    "Unavailable messages, deleted conversations and missing original attachments cannot be inferred.",
]


def _integrity(condition):
    if not condition:
        raise PKVError("CONFLICT", "Stored archive metadata failed integrity checks.")


def _hash_members(package):
    hashes, failed = {}, set()
    for entry in package.entries:
        if entry.is_dir:
            continue
        try:
            with package.open(entry) as handle:
                sha, size = hash_stream(handle, entry.size)
            if size != entry.size:
                failed.add(entry.name)
            else:
                hashes[entry.name] = sha
        except (PKVError, *READ_ERRORS):
            failed.add(entry.name)
    return hashes, failed


def _parse_state(counts, records):
    accepted = counts["parsed"] + counts["duplicate"]
    if accepted:
        return "partial" if (
            counts["quarantined"] or counts["quarantined_members"] or counts["unsupported_members"]
        ) else "parsed"
    failed = any(
        row["disposition"] == "quarantined" and row.get("reason_code") != "UNSUPPORTED_FORMAT"
        for row in records
    )
    if failed or counts["quarantined_members"]:
        return "quarantined"
    if counts["export_manifests"]:
        return "manifest_only"
    return "unsupported"


def _catalog_row(manifest):
    return {
        "schema_version": 1, "batch_id": manifest["batch_id"], "provider": manifest["provider"],
        "account_alias": manifest["account_alias"], "imported_at": manifest["imported_at"],
        "sources": [
            {key: record[key] for key in ("source_id", "revision_id", "locator")}
            for record in manifest["records"] if record["disposition"] in ("parsed", "duplicate")
        ],
    }


class Archive:
    def __init__(self, config: Config):
        self.config = config
        self.root = config.root / "archive"
        self.inbox = config.root / "inbox"
        self.operations = config.root / "operations"
        self.blobs = self.root / "blobs" / "sha256"
        self.manifests = self.root / "manifests"
        self.normalized = self.root / "normalized"
        self.catalog = self.normalized / "catalog.jsonl"
        self.lock = self.operations / "journal" / "archive.lock"
        for path in (self.blobs, self.manifests, self.normalized, self.lock.parent):
            ensure_plain_path(path)
            if not path.is_dir():
                raise PKVError("NOT_FOUND", "Initialize the private root before using the archive.")

    def _input(self, path, provider=None):
        path = path if path.is_absolute() else Path.cwd() / path
        path = Path(os.path.abspath(path))
        intake = self.config.root / "intake"
        allowed = (self.inbox, *(intake / name for name in INTAKE.values()))
        if provider in SESSIONS:
            allowed = (*allowed, SESSIONS[provider].history_folder())
        if not any(path.is_relative_to(folder) and path != folder for folder in allowed):
            raise PKVError("FORBIDDEN", "Import add accepts files inside the private inbox or an intake folder.")
        ensure_plain_path(path)
        return path

    def _manifest_path(self, batch_id):
        if not isinstance(batch_id, str) or not BATCH_ID.fullmatch(batch_id):
            raise PKVError("INVALID_INPUT", "Supply a valid batch ID.")
        return self.manifests / (batch_id + ".json")

    def manifest(self, batch_id):
        path = self._manifest_path(batch_id)
        ensure_plain_path(path)
        if not path.is_file():
            raise PKVError("NOT_FOUND", "Archive batch not found.")
        manifest = read_json(path)
        self._validate_manifest(manifest, batch_id)
        return manifest

    @staticmethod
    def _validate_manifest(manifest, batch_id):
        try:
            _integrity(isinstance(manifest, dict) and manifest["schema_version"] == 1)
            _integrity(manifest["batch_id"] == batch_id)
            sha = manifest["blob_sha256"]
            _integrity(bool(SHA256.fullmatch(sha)))
            sidecar = manifest.get("sidecar")
            if sidecar is not None:
                _integrity(bool(SHA256.fullmatch(sidecar["blob_sha256"])))
                _integrity(type(sidecar["byte_size"]) is int and sidecar["byte_size"] >= 0)
            scope = [manifest["provider"], manifest["account_alias"], sha]
            if "reader" in manifest:
                scope.append(["reader", manifest["reader"]])
            if sidecar is not None:
                scope.append(sidecar["blob_sha256"])
            _integrity("batch_" + digest(scope) == batch_id)
            _integrity(type(manifest["byte_size"]) is int and manifest["byte_size"] >= 0)
            observed_coverage = {
                "export_manifests": 0, "declared_files": 0, "listed_files": 0, **manifest["coverage"],
            }
            _integrity(observed_coverage == coverage(manifest["inventory"], manifest["records"]))
            _integrity(manifest["parse_state"] in ("parsed", "partial", "quarantined", "unsupported", "manifest_only"))
            for record in manifest["records"]:
                if record["disposition"] in ("parsed", "duplicate"):
                    _integrity(bool(SOURCE_ID.fullmatch(record["source_id"])))
                    _integrity(bool(REVISION_ID.fullmatch(record["revision_id"])))
                    _integrity(bool(SHA256.fullmatch(record["normalized_sha256"])))
                    _integrity(isinstance(record["locator"]["entry"], str))
        except (TypeError, KeyError, AttributeError, ValueError) as exc:
            raise PKVError("CONFLICT", "Malformed archive manifest.") from exc

    def _batches(self):
        return sorted(path.stem for path in self.manifests.glob("batch_*.json"))

    def _catalog_rows(self, repair=False):
        ensure_plain_path(self.catalog)
        if not self.catalog.exists():
            return
        with self.catalog.open("r+b" if repair else "rb") as handle:
            while True:
                position = handle.tell()
                line = handle.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):
                    if not repair:
                        raise PKVError("CONFLICT", "The catalog has an incomplete final observation.")
                    handle.truncate(position)
                    handle.flush()
                    os.fsync(handle.fileno())
                    break
                try:
                    value = decode_json(line)
                    _integrity(isinstance(value, dict) and value["schema_version"] == 1)
                    _integrity(bool(BATCH_ID.fullmatch(value["batch_id"])))
                except (ValueError, TypeError, KeyError, RecursionError) as exc:
                    raise PKVError("CONFLICT", "The catalog contains a malformed observation.") from exc
                yield value

    def _recover_catalog(self):
        seen = set()
        for row in self._catalog_rows(repair=True):
            batch = row["batch_id"]
            _integrity(batch not in seen and self._manifest_path(batch).is_file())
            seen.add(batch)
        pending = [self.manifest(batch) for batch in self._batches() if batch not in seen]
        for manifest in sorted(pending, key=lambda item: (item["imported_at"], item["batch_id"])):
            append_jsonl(self.catalog, _catalog_row(manifest))

    def _registry(self, prefix, origin):
        fingerprint = digest([prefix, origin])
        path = self.normalized / "identity" / fingerprint[:2] / (fingerprint + ".json")
        ensure_plain_path(path)
        identity = stable_id(prefix, "registered-v1", fingerprint)
        entry = {"schema_version": 1, "origin_sha256": fingerprint, "id": identity}
        if path.is_file():
            _integrity(read_json(path) == entry)
        else:
            atomic_json(path, entry)
        return identity

    def _revision_path(self, source_id, revision_id):
        if not SOURCE_ID.fullmatch(source_id) or not REVISION_ID.fullmatch(revision_id):
            raise PKVError("INVALID_INPUT", "Supply valid source and revision IDs.")
        return self.normalized / source_id / (revision_id + ".json")

    def _read_revision(self, source_id, revision_id):
        path = self._revision_path(source_id, revision_id)
        ensure_plain_path(path)
        if not path.is_file():
            raise PKVError("NOT_FOUND", "Source revision not found.")
        record = read_json(path)
        try:
            _integrity(record["schema_version"] == 1 and record["source_id"] == source_id)
            _integrity(record["revision_id"] == revision_id and semantic_hash(record) == revision_id)
            _integrity(bool(BATCH_ID.fullmatch(record["raw_locator"]["batch_id"])))
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise PKVError("CONFLICT", "Malformed normalized revision.") from exc
        return record

    def _record_observed(self, record):
        locator = record["raw_locator"]
        batch = locator["batch_id"]
        if not self._manifest_path(batch).is_file():
            return False
        key = record["source_id"], record["revision_id"], digest(locator)
        _integrity(self._observation_hashes(batch).get(key) == digest(record))
        return True

    @lru_cache(maxsize=8)
    def _observation_hashes(self, batch):
        return {
            (item["source_id"], item["revision_id"], digest(item["locator"])): item["normalized_sha256"]
            for item in self.manifest(batch)["records"] if "revision_id" in item
        }

    def source(self, source_id, revision_id):
        record = self._read_revision(source_id, revision_id)
        if not self._record_observed(record):
            raise PKVError("NOT_FOUND", "Source revision has no committed observation.")
        return record

    def _store_revision(self, record):
        source, revision = record["source_id"], record["revision_id"]
        path = self._revision_path(source, revision)
        ensure_plain_path(path)
        if path.is_file():
            existing = self._read_revision(source, revision)
            if self._record_observed(existing):
                return True, digest(existing)
        atomic_json(path, record)
        return False, digest(record)

    def _scan(self, package, manifest, temporary, external_metadata):
        hashes, failed = _hash_members(package)
        occurrences, seen = Counter(), {}
        serial = 0

        def visit(candidate):
            nonlocal serial
            if "sidecar" in manifest:
                candidate = replace(candidate, locator={
                    **candidate.locator, "metadata_blob_sha256": manifest["sidecar"]["blob_sha256"],
                })
            # Attach path and occurrence to an anonymous candidate without making
            # input order or package name part of identities that have native IDs.
            scope = [candidate.locator["entry"], digest([candidate.value, candidate.metadata])]
            key = tuple(scope)
            origin = [*scope, occurrences[key]]
            occurrences[key] += 1
            try:
                record, stats = normalize(
                    candidate, provider=manifest["provider"], account=manifest["account_alias"],
                    batch_id=manifest["batch_id"], imported_at=manifest["imported_at"], origin=origin,
                    registry=self._registry, available=hashes, metadata=candidate.metadata,
                )
            except PKVError as exc:
                if exc.code != "INVALID_INPUT":
                    raise
                return {"locator": candidate.locator, "disposition": "quarantined", "warning": str(exc)}
            except (OSError, RecursionError) as exc:
                raise PKVError("INTERNAL", "Cannot prepare the normalized revision.") from exc
            serial += 1
            draft = temporary / f"{serial}.json"
            try:
                atomic_json(draft, record)
            except OSError as exc:
                raise PKVError("INTERNAL", "Cannot stage the normalized revision.") from exc
            return {
                "locator": record["raw_locator"], "adapter": candidate.kind,
                "source_id": record["source_id"], "revision_id": record["revision_id"],
                "warnings": record["warnings"], "_draft": draft, **stats,
            }

        def commit(record):
            if "_draft" not in record:
                return record
            draft = record.pop("_draft")
            normalized = read_json(draft)
            draft.unlink()
            source, revision = record["source_id"], record["revision_id"]
            if source in seen and seen[source][0] != revision:
                return {
                    "locator": record["locator"], "disposition": "quarantined",
                    "warning": "Conflicting snapshots for one native source in the same package.",
                }
            if source in seen:
                duplicate, fingerprint = True, seen[source][1]
            else:
                duplicate, fingerprint = self._store_revision(normalized)
            record["disposition"] = "duplicate" if duplicate else "parsed"
            record["normalized_sha256"] = fingerprint
            seen[source] = revision, fingerprint
            return record

        return scan(
            package, manifest["provider"], visit, hashes=hashes, failed=failed,
            external_metadata=external_metadata, commit_entry=commit,
        )

    def add(self, file, provider, account, sidecar=None):
        file = self._input(file, provider)
        if sidecar is not None:
            sidecar = self._input(sidecar)
            if provider not in ("generic", "deepseek") or file.suffix.lower() not in DOCUMENTS or sidecar == file:
                raise PKVError("INVALID_INPUT", "Standalone metadata is supported for manual documents.")
        with writer_lock(self.lock):
            self._recover_catalog()
            blob, sha, size, warnings = stage_blob(file, self.blobs, self.config.limits.max_archive_bytes)
            keys = [provider, account, sha]
            if provider == claude_code.PROVIDER:
                keys.append(["reader", claude_code.READER])
            side_info, metadata, metadata_bad = None, None, False
            if sidecar is not None:
                meta_blob, meta_sha, meta_size, meta_warnings = stage_blob(sidecar, self.blobs, 64 * 1024)
                keys.append(meta_sha)
                side_info = {
                    "blob_sha256": meta_sha, "byte_size": meta_size, "original_filename": sidecar.name,
                }
                warnings.extend(meta_warnings)
                try:
                    metadata = decode_sidecar(meta_blob.read_bytes())
                except (ValueError, RecursionError):
                    metadata_bad = True
            batch = "batch_" + digest(keys)
            path = self._manifest_path(batch)
            if path.exists():
                manifest = self.manifest(batch)
                append_jsonl(self.operations / "reports" / "duplicate-imports.jsonl", {
                    "batch_id": batch, "observed_at": utc_now(),
                })
                return manifest, True
            manifest = {
                "schema_version": 1, "batch_id": batch, "provider": provider, "account_alias": account,
                "imported_at": utc_now(), "blob_sha256": sha, "byte_size": size,
                "original_filename": file.name, "adapter": {"name": provider, "version": ADAPTER_VERSION},
                "completeness_caveats": CAVEATS, "warnings": warnings,
            }
            if provider == claude_code.PROVIDER:
                manifest["reader"] = claude_code.READER
            if side_info is not None:
                manifest["sidecar"] = side_info
            if metadata_bad:
                manifest["warnings"].append("Standalone metadata sidecar is malformed.")
                inventory, records = self._quarantined_input(file, size, manifest["warnings"][-1])
            else:
                try:
                    with Package(blob, file.name, self.config.limits, whole=provider == anyfile.PROVIDER) as package:
                        parseable = {".json", ".jsonl"}
                        if provider in ("generic", "deepseek"):
                            parseable |= DOCUMENTS
                        projection = sum(entry.size for entry in package.entries if entry.suffix in parseable)
                        if 2 * projection > shutil.disk_usage(self.root).free * 0.7:
                            warnings.append("Estimated staging and normalized storage exceeds 70% of available space.")
                        with tempfile.TemporaryDirectory(dir=self.lock.parent, prefix="stage-") as temporary:
                            inventory, records = self._scan(package, manifest, Path(temporary), metadata)
                except PKVError as exc:
                    if exc.code not in ("INVALID_INPUT", "BUDGET_EXCEEDED", "UNSUPPORTED_FORMAT"):
                        raise
                    manifest["warnings"].append(str(exc))
                    inventory, records = self._quarantined_input(file, size, str(exc))
            if side_info is not None:
                inventory.append({
                    "entry": side_info["original_filename"], "byte_size": side_info["byte_size"],
                    "sha256": side_info["blob_sha256"],
                    "disposition": "quarantined" if metadata_bad else "metadata",
                })
                for record in records:
                    if "source_id" in record:
                        _integrity(record["locator"].get("metadata_blob_sha256") == side_info["blob_sha256"])
            counts = coverage(inventory, records)
            manifest.update(
                inventory=inventory, records=records, coverage=counts, parse_state=_parse_state(counts, records),
            )
            self._validate_manifest(manifest, batch)
            atomic_json(path, manifest)
            append_jsonl(self.catalog, _catalog_row(manifest))
            return manifest, False

    @staticmethod
    def _quarantined_input(file, size, warning):
        return [{
            "entry": file.name, "byte_size": size, "warning": warning, "disposition": "quarantined",
        }], []

    def named(self, filename, account):
        """Batches of one account that came from a file with this name."""
        return [manifest for manifest in map(self.manifest, self._batches())
                if manifest["account_alias"] == account and manifest["original_filename"].casefold() == filename.casefold()]

    def delete(self, batch):
        """Remove one import for good. Bytes and revisions that another import also uses stay."""
        with writer_lock(self.lock):
            self._recover_catalog()
            manifest = self.manifest(batch)
            others = [self.manifest(other) for other in self._batches() if other != batch]
            used = {item["blob_sha256"] for other in others for item in (other, other.get("sidecar")) if item}
            seen = {(row["source_id"], row["revision_id"]) for other in others for row in other["records"] if "revision_id" in row}
            rows = [row for row in self._catalog_rows() if row["batch_id"] != batch]
            # The catalog goes first. If this stops halfway, the manifest that is left puts its row back.
            atomic_bytes(self.catalog, b"".join(canonical(row) + b"\n" for row in rows))
            self._manifest_path(batch).unlink()
            self._observation_hashes.cache_clear()
            for row in manifest["records"]:
                if "revision_id" in row and (row["source_id"], row["revision_id"]) not in seen:
                    self._revision_path(row["source_id"], row["revision_id"]).unlink(missing_ok=True)
            for item in (manifest, manifest.get("sidecar")):
                if item and item["blob_sha256"] not in used:
                    (self.blobs / item["blob_sha256"][:2] / item["blob_sha256"]).unlink(missing_ok=True)

    def status(self):
        batches = self._batches()
        providers, states = Counter(), Counter()
        for batch in batches:
            manifest = self.manifest(batch)
            providers[manifest["provider"]] += 1
            states[manifest["parse_state"]] += 1
        return {
            "batches": len(batches), "providers": dict(providers), "parse_states": dict(states),
            "coverage_scope": "supplied_bytes", "extraction": "not_run",
        }

    def latest_source(self, source_id):
        if not SOURCE_ID.fullmatch(source_id):
            raise PKVError("INVALID_INPUT", "Supply a valid source ID.")
        latest = None
        for row in self._catalog_rows():
            for observation in row["sources"]:
                if observation.get("source_id") == source_id:
                    latest = {
                        "batch_id": row["batch_id"], "imported_at": row["imported_at"],
                        "source_id": source_id, "revision_id": observation["revision_id"],
                    }
        if latest is None:
            raise PKVError("NOT_FOUND", "No observed revisions for this source ID.")
        return latest

    def latest_sources(self):
        latest = {}
        for row in self._catalog_rows():
            for observation in row["sources"]:
                latest[observation["source_id"]] = {
                    **observation, "batch_id": row["batch_id"], "provider": row["provider"],
                    "account_alias": row["account_alias"], "imported_at": row["imported_at"],
                }
        return latest

    def verify(self):
        verified, failures, revisions, blobs = set(), set(), {}, {}
        with writer_lock(self.lock):
            try:
                for row in self._catalog_rows():
                    batch = row["batch_id"]
                    if batch in verified or row != _catalog_row(self.manifest(batch)):
                        failures.add("catalog")
                    verified.add(batch)
            except PKVError:
                failures.add("catalog")
            batches = self._batches()
            if verified != set(batches):
                failures.add("catalog")
            for batch in batches:
                try:
                    manifest = self.manifest(batch)
                    for item in (manifest, manifest.get("sidecar")):
                        if item is None:
                            continue
                        sha, size = item["blob_sha256"], item["byte_size"]
                        _integrity(blobs.setdefault(sha, size) == size)
                    for observation in manifest["records"]:
                        if "revision_id" not in observation:
                            continue
                        key = observation["source_id"], observation["revision_id"]
                        if key not in revisions:
                            revisions[key] = digest(self.source(*key))
                        _integrity(revisions[key] == observation["normalized_sha256"])
                except (PKVError, OSError):
                    failures.add(batch)
            for sha, size in blobs.items():
                if not check_file(self.blobs / sha[:2] / sha, sha, size):
                    failures.add(sha)
        return {
            "batches": len(batches), "blobs": len(blobs), "revisions": len(revisions),
            "intact": not failures, "failure_count": len(failures), "failures": sorted(failures)[:10],
        }
