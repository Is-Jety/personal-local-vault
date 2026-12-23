from ..encoding import digest
from ..ingest.storage import atomic_bytes, atomic_json
from ..vault.markdown import escaped


def write_report(root, report):
    run = report["run_id"]
    folder = root / "operations" / "reports"
    machine = folder / f"{run}.json"
    human = folder / f"{run}.md"
    counts = report["summary"]
    lines = [
        "# Extraction pilot review", "",
        f"Model \x60{report['model']['model']}\x60 · {counts['sources_selected']} conversations · "
        f"{counts['chunks_selected']} selected chunks.", "",
        f"{counts['validated_chunks']} validated chunks, {counts['validation_failures']} validation failures, "
        f"{counts['candidates']} proposed candidates and {counts['claims']} evidence-linked claims.", "",
        "Review each proposal against its evidence. Check speaker attribution, omitted constraints, and whether "
        "the claim is an idea, proposal, or decision. The archive and vault are unchanged.", "",
    ]
    # The review command numbers proposals in this same order.
    numbers = {}
    for batch in report["jobs"]:
        for candidate in batch.get("candidates", []):
            number = numbers.setdefault(digest(candidate), len(numbers) + 1)
            lines += [
                f"## {number}. {escaped(candidate['title'])}", "",
                f"{escaped(candidate['type'].title())} · owner review required", "",
                escaped(candidate["summary"]), "",
            ]
            for claim in candidate["claims"]:
                lines.append(f"- **{escaped(claim['kind'].replace('_', ' '))}** · {escaped(claim['text'])}")
                for span in claim["evidence"]:
                    lines.append(
                        f"  - {escaped(span['role'])} evidence · “{escaped(span['quote'])}” "
                        f"· \x60{span['message_id']}\x60 part {span['part_index']}, [{span['start']}, {span['end']})"
                    )
            lines += ["", f"Source \x60{batch['source_id']}\x60 · revision \x60{batch['revision_id']}\x60", ""]
            for uncertainty in candidate["uncertainties"]:
                lines.append(f"- Uncertainty · {escaped(uncertainty)}")
            if candidate["matching_note_ids"]:
                lines.append("- Possible existing IDs · " + ", ".join(f"\x60{x}\x60" for x in candidate["matching_note_ids"]))
            lines.append("")
    missed = [(job, row) for job in report["jobs"] for row in job.get("uncited_passages", [])]
    if missed:
        lines.extend(["## Possibly missed", "", "No proposal cites these passages. Check whether any of them matter.", ""])
        lines.extend(f"- {escaped(row['role'])} · “{escaped(row['quote'])}” · \x60{job['source_id']}\x60" for job, row in missed)
        lines.append("")
    empty = [job for job in report["jobs"] if job.get("no_relevant_knowledge_reason")]
    if empty:
        lines.extend(["## Chunks with no candidate", ""])
        for job in empty:
            lines.append(f"- \x60{job['source_id']}\x60 · {escaped(job['no_relevant_knowledge_reason'])}")
        lines.append("")
    failed = [job for job in report["jobs"] if job["state"] in ("failed", "quarantined", "budget_stop")]
    if failed:
        lines.extend(["## Chunks still pending", ""])
        lines.extend(f"- \x60{row['segment_id']}\x60 · {escaped(row['state'])}" for row in failed)
    atomic_json(machine, report)
    atomic_bytes(human, "\n".join(lines).encode("utf-8") + b"\n")
    return {"markdown": human.name, "json": machine.name, "manifest_sha256": digest(report)}
