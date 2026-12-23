import json
from datetime import datetime, timezone
import re
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pkv import drafts, organize, share
from pkv.config import load_config
from pkv.errors import PKVError
from pkv.index.search import get_note, refresh, search
from pkv.ingest.archive import Archive
from pkv.layout import initialize
from pkv.summaries.grounding import Passage, credit, guesses, passages, problems
from pkv.summaries.write import Model, read_conversation, run, select
from pkv.vault.service import Vault

from test_intake import FakeModel


def passage(text, role="user", choice=False):
    return Passage("m", 1, 0, 0, len(text), role, text, choice)


def conversation(name, *turns):
    return {"uuid": name, "name": name, "created_at": "2026-01-02T00:00:00Z", "updated_at": "2026-01-03T00:00:00Z", "chat_messages": [
        {"uuid": f"{name}-{index}", "sender": sender, "created_at": "2026-01-02T00:00:00Z", "text": text,
         "content": [{"type": "text", "text": text}]} for index, (sender, text) in enumerate(turns)
    ]}


class DateTests(unittest.TestCase):
    def test_days_follow_the_owners_clock(self):
        local = datetime(2026, 1, 2, 23, 30).astimezone()
        self.assertEqual(share.local_day(local.astimezone(timezone.utc).isoformat()), "2026-01-02")
        self.assertEqual(share.local_day(None), "")


class GroundingTests(unittest.TestCase):
    def test_unsupported_numbers_and_decisions_are_caught(self):
        fact = passage("The tank holds 1,200 liters.")
        self.assertEqual(problems("The tank holds 1200 liters.", [fact]), [])
        self.assertEqual(problems("The tank holds 1500 liters.", [fact]), ["unsupported_number"])
        self.assertEqual(problems("You decided on the tank.", [fact]), ["unsupported_decision"])
        self.assertEqual(problems("You decided on the tank.", [passage("I decided on the tank.", choice=True)]), [])
        self.assertEqual(problems("Anything.", []), ["no_source"])

    def test_an_ai_idea_is_not_credited_to_the_reader(self):
        idea = passage("Add a flow meter after the tank. Cut the pump relay.", role="assistant")
        question = passage("What happens if a valve sticks open? The tank only holds 200 liters.")
        self.assertEqual(credit("You added a flow meter after the tank.", [question, idea]), idea)
        self.assertIsNone(credit("The AI suggested a flow meter.", [question, idea]))
        self.assertIsNone(credit("You added a flow meter.", [idea, passage("Good, I'll add the flow meter.")]))
        self.assertIsNone(credit("You reported that the tank holds 200 liters.", [question, idea]))
        self.assertTrue(guesses("You planned this, likely to save money.", [question]))
        self.assertFalse(guesses("The AI said it is likely asleep.", [passage("It is probably asleep.", role="assistant")]))

    def test_passages_are_exact_spans_and_cleaned(self):
        text = "First line about pumps.\n" * 40 + "Mail pat@example.com about it. " + "Long sentence here. " * 60
        record = {"messages": [{"message_id": "m", "role": "user", "parts": [{"type": "text", "text": text}]}]}
        found = passages(record)
        self.assertGreater(len(found), 3)
        self.assertEqual("".join(text[item.start:item.end] for item in found), text)
        self.assertNotIn("pat@", "".join(item.text for item in found))


class OrganizeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        initialize(self.root)
        self.config = load_config(None, self.root)
        source = self.root / "inbox" / "export.json"
        source.write_text(json.dumps([
            conversation("Shed pump", ("human", "The shed pump moves 40 liters a minute."), ("assistant", "Add a filter.")),
            conversation("Shed roof", ("human", "The shed roof slopes 12 degrees."), ("assistant", "Use steel.")),
            conversation("Violin", ("human", "The violin needs a new bridge."), ("assistant", "Try maple.")),
        ]), encoding="utf-8")
        Archive(self.config).add(source, "claude", "sample")
        self.vault = Vault(self.config)
        refresh(self.vault)

    def summaries(self):
        chosen = select(self.vault, provider="claude", account="sample", source_ids=[], max_sources=5)
        result = run(self.config, chosen, FakeModel())
        self.assertEqual(result["draft_waiting_for_review"], 3, result)
        self.assertEqual(organize.unorganized(self.vault, True)["total"], 0)
        drafts.approve(self.config, [row["draft"] for row in drafts.waiting(self.config)])
        self.assertEqual(select(self.vault, provider="claude", account="sample", source_ids=[], max_sources=5), [])
        found = {}
        for row in organize.unorganized(self.vault, True)["notes"]:
            body = get_note(self.vault, row["id"], 8000, None, verify_live=True, cloud=True)[0]["body"]
            found[re.search(r"pump|roof|violin", body)[0]] = row["id"]
        return found

    def save(self, **values):
        return organize.save_topic(self.vault, True, **values)

    def fails(self, code, **values):
        with self.assertRaises(PKVError) as caught:
            self.save(**values)
        self.assertEqual(caught.exception.code, code, caught.exception)

    def test_conversations_combine_into_topics_and_subtopics(self):
        notes = self.summaries()
        shed = self.save(title="Garden Shed", body="A shed with a pump and a roof.\n\n## Pump\n\nIt moves 40 liters.",
                         sources=[notes["pump"], notes["roof"]])
        page = self.root / "vault/00-Topics/Garden Shed/Garden Shed.md"
        self.assertTrue(page.is_file())
        self.assertEqual([row["id"] for row in organize.unorganized(self.vault, True)["notes"]], [notes["violin"]])

        roof = self.save(title="Roof", body=f"Slopes 12 degrees. Part of [the shed]({shed['id']}).", sources=[notes["roof"]], parent_id=shed["id"])
        self.assertTrue((self.root / "vault/00-Topics/Garden Shed/Roof/Roof.md").is_file())
        listed = {row["title"]: row for row in organize.topics(self.vault, True)["topics"]}
        self.assertEqual((listed["Roof"]["parent_id"], listed["Garden Shed"]["parent_id"]), (shed["id"], None))

        current = organize.read_topic(self.vault, True, shed["id"])
        page.write_text(page.read_text(encoding="utf-8") + "Paint it green.\n", encoding="utf-8")
        updated = self.save(title="Garden Shed", body=current["body"] + f"\n\n## Roof\n\nSee [Roof]({roof['id']}).",
                            sources=current["sources"], topic_id=shed["id"], revision=current["revision"])
        text = page.read_text(encoding="utf-8")
        self.assertIn("[Roof](Roof/Roof.md)", text)
        self.assertIn("Paint it green.", text)
        self.assertEqual(updated["revision"], 2)
        self.assertEqual(len(list((self.root / "operations/history" / shed["id"]).glob("1-*.md"))), 1)
        self.assertIn(f"[Roof]({roof['id']})", organize.read_topic(self.vault, True, shed["id"])["body"])
        body = get_note(self.vault, shed["id"], 8000, None, verify_live=True, cloud=True)[0]["body"]
        self.assertIn(f"[Roof]({roof['id']})", body)
        self.assertTrue(self.vault.validate()["valid"])
        # Rebuilding everything keeps the pages and lists them by folder.
        refresh(self.vault)
        self.assertIn("  - [Roof]", (self.root / "vault/09-Indexes/Topics.md").read_text(encoding="utf-8"))

    def test_bad_pages_are_refused(self):
        notes = self.summaries()
        good = {"title": "Garden Shed", "body": "A shed.", "sources": [notes["pump"], notes["roof"]]}
        self.fails("BUDGET_EXCEEDED", **{**good, "body": "x" * 10_001})
        self.fails("FORBIDDEN", **{**good, "body": "<img src=x>"})
        self.fails("FORBIDDEN", **{**good, "body": "[a](file:///c:/x)"})
        self.fails("INVALID_INPUT", **{**good, "body": "[a](https://example.com)"})
        self.fails("INVALID_INPUT", **{**good, "body": "# Title"})
        self.fails("NOT_FOUND", **{**good, "sources": ["sum_00000000-0000-0000-0000-000000000000"]})
        saved = self.save(**good)
        self.fails("CONFLICT", **good)
        self.fails("CONFLICT", **good, topic_id=saved["id"], revision=7)
        self.fails("CONFLICT", **{**good, "sources": [notes["pump"]]}, topic_id=saved["id"], revision=1)
        self.save(**{**good, "body": "Mail pat@example.com about 3 < 4."}, topic_id=saved["id"], revision=1)
        self.assertIn("[email removed]", organize.read_topic(self.vault, True, saved["id"])["body"])

    def test_merging_repoints_links_and_keeps_history(self):
        notes = self.summaries()
        pump = self.save(title="Pump", body="Moves water.", sources=[notes["pump"]])
        shed = self.save(title="Shed", body="A shed.", sources=[notes["roof"]])
        other = self.save(title="Violin", body=f"Unlike [the pump]({pump['id']}).", sources=[notes["violin"]])
        with self.assertRaises(PKVError):
            organize.merge_topic(self.vault, True, pump["id"], shed["id"])
        self.save(title="Shed", body="A shed with a pump.", sources=[notes["roof"], notes["pump"]], topic_id=shed["id"], revision=1)
        organize.merge_topic(self.vault, True, pump["id"], shed["id"])
        self.assertIn(f"[the pump]({shed['id']})", organize.read_topic(self.vault, True, other["id"])["body"])
        self.assertFalse((self.root / "vault/00-Topics/Pump").exists())
        self.assertTrue(list((self.root / "operations/history" / pump["id"]).glob("*.md")))
        self.assertTrue(self.vault.validate()["valid"])

    def test_moving_and_renaming_keeps_links_working(self):
        notes = self.summaries()
        shed = self.save(title="Shed", body="A shed.", sources=[notes["roof"]])
        pump = self.save(title="Pump", body=f"Moves water in [the shed]({shed['id']}).", sources=[notes["pump"]])
        valve = self.save(title="Valve", body=f"Part of [the pump]({pump['id']}). Run `pump <name>`.", sources=[notes["pump"]], parent_id=pump["id"])
        other = self.save(title="Violin", body=f"Unlike [the valve]({valve['id']}).", sources=[notes["violin"]])
        for parent in (pump["id"], valve["id"]):
            with self.assertRaises(PKVError):
                organize.move_topic(self.vault, True, pump["id"], parent)
        self.save(title="Water Pump", body=f"Moves water in [the shed]({shed['id']}).", sources=[notes["pump"]], topic_id=pump["id"], revision=1)
        organize.move_topic(self.vault, True, pump["id"], shed["id"])
        moved = self.root / "vault/00-Topics/Shed/Water Pump"
        self.assertTrue((moved / "Water Pump.md").is_file())
        self.assertTrue((moved / "Valve/Valve.md").is_file())
        self.assertFalse((self.root / "vault/00-Topics/Pump").exists())
        listed = {row["id"]: row["parent_id"] for row in organize.topics(self.vault, True)["topics"]}
        self.assertEqual((listed[pump["id"]], listed[valve["id"]]), (shed["id"], pump["id"]))
        self.assertIn(f"[the valve]({valve['id']})", organize.read_topic(self.vault, True, other["id"])["body"])
        self.assertIn(f"[the shed]({shed['id']})", organize.read_topic(self.vault, True, pump["id"])["body"])
        self.assertTrue(self.vault.validate()["valid"])
        organize.move_topic(self.vault, True, valve["id"])
        self.assertTrue((self.root / "vault/00-Topics/Valve/Valve.md").is_file())
        self.assertTrue(self.vault.validate()["valid"])

    def test_notes_are_drawn_out_of_summaries(self):
        notes = self.summaries()
        shed = self.save(title="Shed", body="A shed.", sources=[notes["pump"], notes["roof"]])
        good = {"kind": "decision", "title": "Steel roof", "status": "accepted", "sources": [notes["roof"]],
                "body": f"You chose steel for [the shed]({shed['id']})."}

        def note(**values):
            return organize.save_note(self.vault, True, **{**good, **values})

        for bad in ({"status": "open"}, {"kind": "topic"}, {"body": "No link."}, {"sources": [shed["id"]]},
                    {"body": f"[x]({shed['id']}) ![y](z)"}):
            with self.assertRaises(PKVError):
                note(**bad)
        saved = note()
        page = self.root / "vault/06-Decisions/Steel roof.md"
        self.assertIn("[the shed](../00-Topics/Shed/Shed.md)", page.read_text(encoding="utf-8"))
        with self.assertRaises(PKVError):
            note()
        self.assertEqual(note(note_id=saved["id"], revision=1, status="superseded")["revision"], 2)
        read = organize.read_note(self.vault, True, saved["id"])
        self.assertEqual((read["status"], read["sources"]), ("superseded", [notes["roof"]]))
        self.assertNotIn("file:", str(organize.read_note(self.vault, True, notes["roof"])))
        self.assertEqual([row["id"] for row in organize.list_notes(self.vault, True, "decision")["notes"]], [saved["id"]])
        for used in (shed["id"], notes["roof"]):
            with self.assertRaises(PKVError):
                self.vault.remove_note(used)
        copy = note(title="Steel roof again", body=f"Same as [the shed]({shed['id']}).")
        linker = note(kind="question", title="Which steel?", status="open", body=f"See [it]({copy['id']}) for [the shed]({shed['id']}).")
        organize.merge_topic(self.vault, True, copy["id"], saved["id"])
        self.assertIn(f"[it]({saved['id']})", organize.read_note(self.vault, True, linker["id"])["body"])
        self.assertFalse((self.root / "vault/06-Decisions/Steel roof again.md").exists())
        loose = note(title="Loose note")
        self.vault.remove_note(loose["id"])
        self.assertEqual(len(list((self.root / "operations/history" / loose["id"]).glob("*.md"))), 1)
        refresh(self.vault)
        with self.assertRaises(PKVError):
            organize.merge_topic(self.vault, True, linker["id"], saved["id"])
        proposed = note(kind="idea", title="Green roof", status="proposed")
        self.assertEqual(organize.read_note(self.vault, True, proposed["id"])["status"], "proposed")
        self.assertIn("Green roof", (self.root / "vault/09-Indexes/Ideas.md").read_text(encoding="utf-8"))
        # Drawn-out notes are not new material, and cannot be sources themselves.
        self.assertNotIn(saved["id"], str(organize.unorganized(self.vault, True)))
        with self.assertRaises(PKVError):
            note(title="Other", sources=[saved["id"]])
        self.assertIn("Steel roof", (self.root / "vault/09-Indexes/Decisions.md").read_text(encoding="utf-8"))
        self.vault.set_hidden(notes["roof"], True)
        refresh(self.vault)
        self.assertEqual(organize.list_notes(self.vault, True)["notes"], [])

    def test_a_page_whose_properties_were_edited_in_obsidian_still_saves(self):
        notes = self.summaries()
        shed = self.save(title="Shed", body="A shed.", sources=[notes["roof"]])
        page = self.root / "vault/00-Topics/Shed/Shed.md"
        text = re.sub(r'(?m)^(created_at|updated_at): "(.*)"$', r"\1: \2", page.read_text(encoding="utf-8"))
        page.write_text(text.replace("tags: []", "tags:\n  - mine\nrating: 5\nvisited: 2026-03-04"), encoding="utf-8")
        refresh(self.vault)
        saved = self.save(title="Shed", body="A green shed.", sources=[notes["roof"]], topic_id=shed["id"], revision=1)
        self.assertEqual(saved["revision"], 2)
        text = page.read_text(encoding="utf-8")
        for kept in ('tags: ["mine"]', "rating: 5", 'visited: "2026-03-04"', "A green shed."):
            self.assertIn(kept, text)

    def test_links_work_in_obsidian_for_names_with_punctuation(self):
        notes = self.summaries()
        shed = self.save(title="Shed, pump; roof & door (old)", body="A shed.", sources=[notes["roof"]])
        page = self.save(title="Violin", body=f"Near [it]({shed['id']}).", sources=[notes["violin"]])
        path = self.root / "vault/00-Topics/Violin/Violin.md"
        good = path.read_text(encoding="utf-8")
        self.assertIn("../Shed,%20pump;%20roof%20&%20door%20%28old%29/Shed,%20pump;", good)
        path.write_text(good.replace(",", "%2C").replace(";%20", "%3B%20"), encoding="utf-8", newline="\n")
        self.assertEqual(self.vault.repair_links(), {"notes_fixed": 1})
        self.assertEqual(path.read_text(encoding="utf-8"), good)
        self.assertIn(f"[it]({shed['id']})", organize.read_topic(self.vault, True, page["id"])["body"])

    def test_hiding_a_summary_hides_topics_built_from_it(self):
        notes = self.summaries()
        self.save(title="Shed", body="A shed with a pump.", sources=[notes["pump"], notes["roof"]])

        def found(cloud):
            return len(search(self.vault, query="shed with a pump", kind="topic", scope="vault", limit=5, cursor=None,
                              explain=False, verify_live=True, cloud=cloud)[0]["results"])

        self.assertEqual((found(True), found(False)), (1, 1))
        self.vault.set_hidden(notes["pump"], True)
        refresh(self.vault)
        self.assertEqual((found(True), found(False)), (0, 1))
        self.assertEqual(organize.topics(self.vault, True)["topics"], [])
        with self.assertRaises(PKVError):
            organize.save_topic(self.vault, False, title="Violin", sources=[notes["violin"]],
                                body=f"See [secret]({notes['pump']}).")

    def test_shared_conversations_are_cleaned_filed_and_removed(self):
        source = self.root / "inbox" / "more.json"
        source.write_text(json.dumps([conversation("Kite", ("human", "My kite spar is carbon. Mail pat@example.com."), ("assistant", "Add a tail."))]),
                          encoding="utf-8")
        Archive(self.config).add(source, "claude", "kites")
        refresh(self.vault)
        self.assertEqual(share.share(self.config, "claude", "kites")["sensitive_details_removed"], {"email": 1})
        share.share(self.config, "claude", "sample")
        rows = {row["title"]: row for row in share.conversations(self.vault)["conversations"]}
        self.assertEqual(len(rows), 4)
        text = share.read_conversation(self.vault, True, rows["Kite"]["code"])
        self.assertIn("===== OWNER", text["text"])
        self.assertNotIn("pat@", text["text"])
        self.assertIsNone(text["next_start"])
        code = rows["Kite"]["code"]
        for body in ("<script>x</script>", "[a](file:///c:/x)", "## Sources"):
            with self.assertRaises(PKVError):
                share.save_summary(self.vault, True, code, title="Kite", body=body)
        first = share.save_summary(self.vault, True, code, title="Kite spar", body="You have a carbon spar. Your profile: keen.")
        again = share.save_summary(self.vault, True, code, title="Kite spar", body="You have a carbon spar. The AI suggested a tail.")
        self.assertEqual((first["id"], again["revision"]), (again["id"], 2))
        shown = get_note(self.vault, first["id"], 2000, None, verify_live=True, cloud=True)[0]["body"]
        self.assertNotIn("file:", shown)
        self.assertNotRegex(shown, r"(?m)^-\s*$")
        with self.assertRaises(PKVError):
            share.skip(self.vault, True, code, "nothing")
        share.skip(self.vault, True, rows["Violin"]["code"], "nothing lasting")
        topic = self.save(title="Kite", body="Carbon spar.", sources=[first["id"]], category="project")
        self.assertEqual(organize.topics(self.vault, True)["topics"][0]["category"], "project")
        self.save(title="Kite", body="Carbon.", sources=[first["id"]], category="idea", topic_id=topic["id"], revision=1)
        self.assertEqual(organize.read_topic(self.vault, True, topic["id"])["category"], "idea")
        self.fails("INVALID_INPUT", title="Other", body="x", sources=[first["id"]], category="misc")
        # Sharing again keeps codes and skip marks.
        share.share(self.config, "claude", "sample")
        self.assertEqual({row["title"]: row["skipped"] for row in share.conversations(self.vault)["conversations"]}["Violin"], "nothing lasting")
        self.assertEqual(share.finish(self.config)["shared_copies_removed"], 4)
        self.assertEqual(share.conversations(self.vault)["total"], 0)
        self.assertTrue(self.vault.archive.verify()["intact"])
        self.assertTrue(self.vault.validate()["valid"])

    def test_failed_paragraphs_become_quotes(self):
        class Inventor(FakeModel):
            def extract(self, messages, schema, limits):
                reply = super().extract(messages, schema, limits)
                return type(reply)(reply.content.replace("The source says this:", "You decided on 99 pumps:"), 1, 1, 0.1)

        source, revision = select(self.vault, provider="claude", account="sample", source_ids=[], max_sources=1)[0]
        topics, _ = read_conversation(Model(self.config, Inventor()), self.vault.archive.source(source, revision))
        text = json.dumps(topics)
        self.assertNotIn("99 pumps", text)
        self.assertIn("You wrote:", text)


if __name__ == "__main__":
    unittest.main()
