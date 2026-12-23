import importlib.util
import json
import socket
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from pkv.config import load_config
from pkv.ingest.archive import Archive
from pkv.layout import initialize
from pkv.providers.inference import Capabilities, ExtractionResult, LocalHTTPProvider, estimate_tokens

DEPENDENCIES = importlib.util.find_spec("jsonschema") and importlib.util.find_spec("yaml")
FIXTURES = Path(__file__).parent / "fixtures"


class FakeProvider:
    def __init__(self, first_quote_bad=False):
        self.calls = 0
        self.ready_checks = 0
        self.first_quote_bad = first_quote_bad

    def capabilities(self):
        return Capabilities("fake", "synthetic", "f" * 64, 1, "none", "test", 4096, "fake-1")

    def count_tokens(self, messages):
        return estimate_tokens(messages)

    def check_ready(self):
        self.ready_checks += 1

    def extract(self, messages, schema, limits):
        self.calls += 1
        spans = json.loads(messages[-1]["content"])["primary"]
        slot = next(item["slot"] for item in spans if item["speaker"] == "user")
        quote = "Invented quotation" if self.first_quote_bad and self.calls == 1 else "Use three blue tiles."
        result = {
            "candidates": [{
                "type": "requirement", "title": "Three blue tiles", "summary": "The user specifies the quantity and color.",
                "claims": [{"text": "Use three blue tiles.", "kind": "user_intent", "confidence": "high",
                            "evidence": [{"slot": slot, "quote": quote}]}],
                "uncertainties": [],
            }],
            "no_relevant_knowledge_reason": None,
        }
        return ExtractionResult(json.dumps(result), 350, 108, .01)


@unittest.skipUnless(DEPENDENCIES, "Extraction tests require the pinned local JSON Schema and YAML packages")
class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected network")))
        initialize(self.root)
        self.config = load_config(None, self.root)
        self.archive = Archive(self.config)

    def example(self):
        target = self.root / "inbox" / "claude.json"
        target.write_bytes((FIXTURES / "claude-blocks.json").read_bytes())
        self.archive.add(target, "claude", "sample")
        from pkv.extract.segments import plan

        return plan(self.archive, provider="claude", account="sample", source_ids=[], max_sources=1, max_chunks=4)

    def test_pilot_retry_checks_evidence_resumes_from_cache_and_preserves_vault(self):
        from pkv.extract.pilot import Budget, run

        planned = self.example()
        vault = self.root / "vault" / "INDEX.md"
        original_vault = vault.read_bytes()
        original_catalog = self.archive.catalog.read_bytes()
        adapter = FakeProvider(first_quote_bad=True)
        settings = Budget(10000, 3000, 900, 30)
        report = run(self.config, planned, adapter, settings)
        self.assertEqual((report["fresh_model_calls"], report["validated_chunks"], report["validation_failures"]), (2, 1, 1))
        self.assertEqual(report["vault_changes"], 0)
        report_path = self.root / "operations" / "reports" / report["report"]["json"]
        raw = json.loads(report_path.read_bytes())
        job, = raw["jobs"]
        evidence, = job["candidates"][0]["claims"][0]["evidence"]
        self.assertEqual(evidence["quote"], "Use three blue tiles.")
        record = self.archive.source(evidence["source_id"], evidence["revision_id"])
        message = next(msg for msg in record["messages"] if msg["message_id"] == evidence["message_id"])
        self.assertEqual(message["parts"][evidence["part_index"]]["text"][evidence["start"]:evidence["end"]], evidence["quote"])
        self.assertEqual(job["candidates"][0]["status"], "proposed")
        replay = FakeProvider()
        follow_up = run(self.config, planned, replay, settings)
        self.assertEqual((follow_up["cache_hits"], replay.calls, replay.ready_checks), (1, 0, 0))
        self.assertEqual(vault.read_bytes(), original_vault)
        self.assertEqual(self.archive.catalog.read_bytes(), original_catalog)
        with closing(sqlite3.connect(self.root / "operations" / "jobs.sqlite")) as db:
            self.assertEqual(db.execute("SELECT state,attempts,lease_owner FROM extraction_jobs").fetchall(),
                             [("review_required", 2, None)])

    def test_only_accepted_proposals_reach_the_vault_with_checked_quotes(self):
        from pkv.errors import PKVError
        from pkv.extract import apply
        from pkv.extract.pilot import Budget, run
        from pkv.index.search import get_note, refresh, search
        from pkv.vault.service import Vault

        result = run(self.config, self.example(), FakeProvider(), Budget(10000, 3000, 900, 30))
        run_id = result["report"]["json"].removesuffix(".json")
        refresh(Vault(self.config))
        listing, = apply.proposals(self.config, run_id)["proposals"]
        self.assertEqual((listing["decision"], listing["in_vault"]), ("waiting", False))
        human = (self.root / "operations" / "reports" / result["report"]["markdown"]).read_text(encoding="utf-8")
        self.assertIn(f"## {listing['number']}. Three blue tiles", human)
        self.assertEqual(apply.apply(self.config, run_id)["added"], 0)
        apply.decide(self.config, run_id, listing["id"], False)
        self.assertEqual(apply.apply(self.config, run_id)["added"], 0)

        apply.decide(self.config, run_id, listing["id"], True)
        with patch("pkv.extract.apply._check_evidence", side_effect=PKVError("CONFLICT", "changed")):
            with self.assertRaises(PKVError):
                apply.apply(self.config, run_id)
        self.assertEqual({note["properties"]["type"] for note in Vault(self.config).read_registered()}, {"source"})
        # Stop after the note is written but before the decision file is updated.
        with patch("pkv.extract.apply.atomic_json", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                apply.apply(self.config, run_id)
        retried = apply.apply(self.config, run_id)
        self.assertEqual((retried["added"], len(retried["notes"])), (0, 1))
        self.assertEqual(apply.apply(self.config, run_id)["notes"], [])
        with self.assertRaisesRegex(PKVError, "already in the vault"):
            apply.decide(self.config, run_id, listing["id"], False)

        vault = Vault(self.config)
        self.assertTrue(vault.validate()["valid"])
        note, = [item for item in vault.read_registered() if item["properties"]["type"] == "requirement"]
        self.assertIn("“Use three blue tiles.”", note["body"])
        self.assertIn("[View original](file:///", note["body"])
        body = get_note(vault, retried["notes"][0], 8000, None, verify_live=True)[0]["body"]
        self.assertNotIn("file:", body)
        hits = search(vault, query="blue tiles", kind="requirement", scope="vault", limit=5, cursor=None, explain=False,
                      verify_live=True, cloud=True)[0]["results"]
        self.assertEqual(len(hits), 1)

    def test_changed_reports_cannot_be_applied(self):
        from pkv.errors import PKVError
        from pkv.extract import apply
        from pkv.extract.pilot import Budget, run

        result = run(self.config, self.example(), FakeProvider(), Budget(10000, 3000, 900, 30))
        run_id = result["report"]["json"].removesuffix(".json")
        listing, = apply.proposals(self.config, run_id)["proposals"]
        apply.decide(self.config, run_id, listing["id"], True)
        path = self.root / "operations" / "reports" / result["report"]["json"]
        path.write_text(path.read_text(encoding="utf-8").replace("Three blue tiles", "Nine red tiles"), encoding="utf-8")
        with self.assertRaisesRegex(PKVError, "changed after it was reviewed"):
            apply.apply(self.config, run_id)

    def test_exact_role_and_schema_gates_reject_invented_evidence(self):
        from pkv.extract.validate import InvalidExtraction, validate_output
        from pkv.providers.inference import GenerationLimits
        from pkv.extract.validate import SCHEMA, prompt

        chunk = self.example()[0][0]
        provider = FakeProvider()
        raw = provider.extract(prompt(chunk), SCHEMA, GenerationLimits(900, 3)).content
        modified = json.loads(raw)
        modified["candidates"][0]["claims"][0]["kind"] = "assistant_claim"
        with self.assertRaisesRegex(InvalidExtraction, "speaker_role_mismatch"):
            validate_output(json.dumps(modified), chunk)
        modified["candidates"][0]["claims"][0]["evidence"][0]["slot"] = 100
        with self.assertRaisesRegex(InvalidExtraction, "unknown_primary_slot"):
            validate_output(json.dumps(modified), chunk)
        self.assertEqual(validate_output('{"candidates":[],"no_relevant_knowledge_reason":"nothing durable"}',
                                         chunk)["candidates"], [])
        with self.assertRaisesRegex(InvalidExtraction, "missing_or_conflicting_empty_reason"):
            validate_output('{"candidates":[],"no_relevant_knowledge_reason":null}', chunk)

    def test_decision_candidate_requires_an_owner_decision(self):
        from pkv.extract.validate import SCHEMA, InvalidExtraction, prompt, validate_output
        from pkv.providers.inference import GenerationLimits

        chunk = self.example()[0][0]
        value = json.loads(FakeProvider().extract(prompt(chunk), SCHEMA, GenerationLimits(900, 3)).content)
        value["candidates"][0]["type"] = "decision"
        with self.assertRaisesRegex(InvalidExtraction, "decision_without_owner_choice"):
            validate_output(json.dumps(value), chunk)
        value["candidates"][0]["claims"][0]["kind"] = "user_decision"
        with self.assertRaisesRegex(InvalidExtraction, "decision_without_explicit_choice"):
            validate_output(json.dumps(value), chunk)

        from pkv.extract.segments import Segment, Span

        text = "I've chosen three blue tiles. I haven't decided on grout."
        chosen = Segment("seg", "src", "rev", "b", (Span("m", "user", 0, 0, text),), None)
        value["candidates"][0]["claims"][0]["evidence"] = [{"slot": 0, "quote": "I've chosen three blue tiles."}]
        self.assertEqual(validate_output(json.dumps(value), chosen)["candidates"][0]["type"], "decision")
        value["candidates"][0]["claims"][0]["evidence"][0]["quote"] = "I haven't decided on grout."
        with self.assertRaisesRegex(InvalidExtraction, "decision_without_explicit_choice"):
            validate_output(json.dumps(value), chosen)

    def test_wording_rules_separate_choices_from_open_or_quoted_text(self):
        from pkv.extract.cues import explicit_choice, someone_else

        for text in ("I decided to use the ESP32.", "We'll use polycarbonate.", "Folding arms are out, they flex.",
                     "I’ve switched to PEX.", "After weighing both, I chose walnut.", "I'm not going with acrylic at all.", "Let's go with Tern."):
            self.assertTrue(explicit_choice(text), text)
        for text in ("I haven't decided.", "Once I've picked one I will order it.", "It has to fit in a hatchback.",
                     "Shall we go with the 6 inch?", "If I choose diesel, I'll need a vent.", "I'm leaning towards oak.",
                     "No final decision on the kiln.", "I still need to decide.", "Never use more than 400 words."):
            self.assertFalse(explicit_choice(text), text)
        for text, expected in (
            ('Mum said "We have chosen the red one."', True), ('I said "We have chosen the red one."', False),
            ('Mum said "Take the red one", but I have chosen the blue one instead.', False),
        ):
            self.assertEqual(someone_else(text, 0, len(text)), expected, text)

    def test_wording_rules_reject_other_peoples_words_as_owner_views(self):
        from pkv.extract.segments import Segment, Span
        from pkv.extract.validate import InvalidExtraction, validate_output

        text = 'My neighbor said: "We have decided to remove the fence."'
        chunk = Segment("seg", "src", "rev", "b", (Span("m", "user", 0, 0, text),), None)

        def raw(kind):
            return json.dumps({"no_relevant_knowledge_reason": None, "candidates": [{
                "type": "idea", "title": "t", "summary": "s", "uncertainties": [],
                "claims": [{"evidence": [{"slot": 0, "quote": text}], "kind": kind, "text": "x", "confidence": "low"}],
            }]})

        for kind in ("user_decision", "user_intent", "user_observation"):
            with self.assertRaisesRegex(InvalidExtraction, "quoted_speech_as_owner_view"):
                validate_output(raw(kind), chunk)
        self.assertTrue(validate_output(raw("external_reference"), chunk)["candidates"])

    def test_offered_passages_are_verbatim_unique_and_bounded(self):
        from pkv.extract.constrain import passages

        samples = {
            "1. **Mini-split** – quiet.\n2. **Boiler** – loud and old.": "2. **Boiler** – loud and old.",
            "Back up. Back up. Back up every night at 2 am.": "Back up every night at 2 am.",
            "I don’t want it… it’s too chatty — I’ve chosen the dial.": "I don’t want it… it’s too chatty — I’ve chosen the dial.",
            "水箱容量八百升，高于厨房四米。水箱很大，需要保温层。": None,
            "first clause here, " * 3 + "and a long tail " * 20: None,
            'print("done")\n\tprint("done")\npath = C:\\logs': None,
        }
        for text, expected in samples.items():
            offered = passages(text)
            self.assertTrue(offered, text)
            for quote in offered:
                self.assertEqual(text.count(quote), 1)
                self.assertTrue(8 <= len(quote) <= 180)
            if expected:
                self.assertIn(expected, offered)
        self.assertEqual(passages("ok"), [])
        self.assertEqual(passages("My key is sk-ant-syntheticsecretwithletters123"), [])

    def test_decoding_schema_ties_claim_kinds_to_the_speaker_of_each_passage(self):
        from jsonschema import Draft202012Validator
        from pkv.extract.constrain import schema_hash, segment_schema
        from pkv.extract.segments import Segment, Span

        chunk = Segment("seg", "src", "rev", "b", (
            Span("m1", "user", 0, 0, "I've chosen the plain dial model."),
            Span("m2", "assistant", 0, 0, "You could add a second sensor."),
        ), None)
        schema = segment_schema(chunk)
        Draft202012Validator.check_schema(schema)

        def valid(kind, slot, quote):
            return Draft202012Validator(schema).is_valid({"no_relevant_knowledge_reason": None, "candidates": [{
                "type": "idea", "title": "t", "summary": "s", "uncertainties": [],
                "claims": 2 * [{"evidence": [{"slot": slot, "quote": quote}], "kind": kind, "text": "x", "confidence": "low"}],
            }]})

        user, assistant = (span.text for span in chunk.spans)
        self.assertTrue(valid("user_decision", 0, user))
        self.assertTrue(valid("assistant_suggestion", 1, assistant))
        self.assertFalse(valid("user_decision", 1, assistant))
        self.assertFalse(valid("assistant_suggestion", 0, user))
        self.assertFalse(valid("user_decision", 0, assistant))
        self.assertFalse(valid("user_decision", 0, user[:-1]))
        self.assertFalse(valid("user_intent", 0, user))
        empty = Segment("seg", "src", "rev", "b", (Span("m1", "user", 0, 0, "ok"),), None)
        self.assertEqual(segment_schema(empty)["properties"]["candidates"]["maxItems"], 0)
        self.assertNotEqual(schema_hash(schema), schema_hash(segment_schema(empty)))

    def test_schema_offers_candidates_before_the_empty_reason(self):
        from pkv.extract.validate import SCHEMA

        # Constrained decoding follows this order. Reason-first makes the model decline every chunk.
        self.assertEqual(list(SCHEMA["properties"]), ["candidates", "no_relevant_knowledge_reason"])

    def test_reasoning_output_is_rejected_and_never_used_as_content(self):
        from pkv.providers.inference import GenerationLimits, ProviderError

        file = self.root / "test.gguf"
        file.write_bytes(b"synthetic model digest only")
        runtime = LocalHTTPProvider(port=1234, model="fake", artifact=file, context=4096, quantization="test",
                                    license_name="test", runtime="test")
        final = '{"candidates":[],"no_relevant_knowledge_reason":"none"}'
        replies = [
            ("length", {"content": "", "reasoning_content": "thinking"}, 900),
            ("stop", {"content": "", "reasoning_content": final}, 0),
            ("stop", {"content": final, "reasoning_content": ""}, 12),
        ]
        for finish, message, reasoning in replies:
            reply = {
                "model": "fake", "choices": [{"finish_reason": finish, "message": message}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 900,
                          "completion_tokens_details": {"reasoning_tokens": reasoning}},
            }
            with patch.object(runtime, "_request", return_value=reply):
                with self.assertRaisesRegex(ProviderError, "reasoning_not_disabled") as caught:
                    runtime.extract([{"role": "user", "content": "test"}], {"type": "object"}, GenerationLimits(900, 10))
            self.assertEqual((caught.exception.transient, caught.exception.reasoning_tokens), (False, reasoning))
            self.assertNotIn("thinking", str(caught.exception))

    def test_segmentation_keeps_branch_prefix_once_and_tracks_skipped_parts(self):
        from pkv.extract.segments import segment

        def message(i, parents, parts):
            return {"message_id": i, "parent_ids": parents, "role": "user", "parts": parts}

        text = "Unicode 😀 sentence. " * 230
        record = {"source_id": "source", "revision_id": "revision", "topology_known": True, "messages": [
            message("prefix", [], [{"type": "text", "text": text}]),
            message("left", ["prefix"], [{"type": "text", "text": "Left branch."}]),
            message("right", ["prefix"], [{"type": "text", "text": "Right branch."},
                                         {"type": "text", "text": "sk-ant-syntheticsecretwithletters123"},
                                         {"type": "image_reference"}]),
        ]}
        chunks, coverage = segment(record)
        prefix = [span for chunk in chunks for span in chunk.spans if span.message_id == "prefix"]
        self.assertEqual("".join(span.text for span in prefix), text)
        self.assertEqual([status["status"] for status in coverage],
                         ["segmented", "segmented", "segmented", "restricted_pattern", "nontext"])
        self.assertTrue(all(len({span.message_id for span in chunk.spans}) == 1 for chunk in chunks))
        self.assertEqual([item.id for item in chunks], [item.id for item in segment(record)[0]])

    def test_local_provider_address_is_literal_loopback_and_has_no_tools(self):
        from pkv.providers.inference import GenerationLimits

        file = self.root / "test.gguf"
        file.write_bytes(b"synthetic model digest only")
        runtime = LocalHTTPProvider(port=1234, model="fake", artifact=file, context=4096, quantization="test",
                                    license_name="test", runtime="test")
        with patch.object(runtime, "_request", return_value={
            "model": "fake", "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
        }) as request:
            runtime.extract([{"role": "user", "content": "test"}], {"type": "object"}, GenerationLimits(900, 10))
        self.assertNotIn("tools", request.call_args.args[1])
        self.assertEqual(request.call_args.args[1]["reasoning_effort"], "none")
        self.assertEqual(request.call_args.args[1]["presence_penalty"], 0)
        self.assertEqual(request.call_args.args[0], "/v1/chat/completions")
        with patch("pkv.providers.inference.http.client.HTTPConnection") as connection:
            connection.return_value.getresponse.return_value.status = 301
            from pkv.providers.inference import ProviderError

            with self.assertRaisesRegex(ProviderError, "runtime_http_301"):
                runtime._request("/v1/models")
            connection.assert_called_once_with("127.0.0.1", 1234, timeout=8)
