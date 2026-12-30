"""Targeted deck editing against a temporary project. No live agents or model calls."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import herdr_app
from sloop import browser, slides, slides_update as update
from sloop.util import Paths, jsonl_dicts, load_json

MODEL = {"kind": "codex", "ok": True, "name": "Test writer"}
COVER = '<section class="slide cover" data-slide-id="intro" data-section="main"><h1>What works?</h1></section>'
METHOD = """<section class='slide' data-slide-id='method' data-section='method'>
  <h2>How we test it</h2><p>Exact  spacing &amp; punctuation!</p>
</section>"""
RESULT = '<section class="slide" data-slide-id="result" data-section="progress"><h2>Findings</h2><p>Pending</p></section>'
NEW = RESULT.replace("Pending", "The baseline wins")
EXTRA = RESULT.replace("result", "extra").replace("Findings", "Next question")
DECK = "\n\n".join([COVER, METHOD, RESULT]) + "\n"


def reply(edits=(), bodies=(), remove=()):
    plan = {"edits": edits, "remove": remove, "note": "The comparison is complete."}
    out = "```json\n" + json.dumps(plan) + "\n```"
    return out + ("\n```html\n" + "\n".join(bodies) + "\n```" if bodies else "")


PATCH = reply([{"id": "result", "evidence": ["result:one"]}], [NEW])


class SlideUpdates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = Paths(self.root)
        self.p.record.mkdir()
        self.p.slides.mkdir(parents=True)
        self.p.milestones.write_text("# Milestones\n\n## M1: Try it\n\n### Status\nactive\n")
        self.p.deck.write_text(DECK)
        self.p.deck_versions.write_text('{"v":1,"t":100}\n')
        self.p.feed.write_text('{"kind":"checkpoint","t":120,"id":1,"digest":"New comparison"}\n')
        self.p.results.write_text('{"id":"one","metrics":{"baseline":0.9}}\n')
        slides.save_storyline(self.root, {"slides": [{"id": "stale"}, {"id": "method", "beat": "protocol"}]})
        for m in (patch.object(slides, "resolve_reporter_model", return_value=(MODEL, "", "", None)),
                  patch.object(slides, "slides_reviewer_model", return_value=(None, "", None)),
                  patch.object(slides.cfg, "SLIDES_STORY", True),
                  patch.object(browser, "chrome_binary", return_value=None)):
            m.start()
            self.addCleanup(m.stop)

    def generate(self, writer, **kw):
        return slides.generate_slides(self.root, rebuild=False, call=writer, **kw)

    def test_research_links_follow_explicit_ids_across_reordering(self):
        p = self.p
        p.capabilities.write_text("## C4: Compare models\n")
        p.knowledge.write_text('{"id":"swap","question":"Does this work?","order":1}\n')
        story = {"slides":[{"id":"method","beat":"piece:c4"},
                          {"id":"result","question":"swap","evidence":["result:one","claim:missing"]}]}
        links = {"method":["part:C4"], "result":["q:swap", "result:one"]}
        self.assertEqual(slides.research_links(p, DECK, story), links)
        self.assertEqual(slides.research_links(p, RESULT + COVER + METHOD, story), links)
        self.assertEqual(slides.research_links(p, COVER, story), {})
        self.assertNotIn("method", slides.research_links(p, DECK + METHOD, story))
        p.capabilities.write_text("")
        self.assertNotIn("method", slides.research_links(p, DECK, story))
        p.capabilities.write_text("## C4: Renamed part\n")
        self.assertEqual(slides.research_links(p, DECK, {}, saved=links), links)
        p.knowledge_state.write_text('{"suspended":["swap"]}')
        self.assertEqual(slides.research_links(p, DECK, story, saved=links)["result"], ["result:one"])

    def test_claim_only_story_tracks_sources_and_major_reversals(self):
        from sloop import slides_story as story
        p = self.p
        row = dict(id="test", statement="Wins", milestone="M1", status="supported", history=[],
                   evidence=[dict(kind="result", ref="one")])
        p.claims.write_text(json.dumps(row) + "\n")
        content = "## Key findings\n- `claim:test` against `result:one`\n"
        story.write_story(self.root, content)
        self.assertFalse(story.story_needs_revision(self.root)[0])
        with p.claims.open("a") as f:
            f.write(json.dumps(dict(row, id="other", status="proposed")) + "\n")
        p.milestones.write_text(p.milestones.read_text() + "- Where it stands: Routine update.\n")
        self.assertFalse(story.story_needs_revision(self.root)[0])
        p.results.write_text('{"id":"one","metrics":{"baseline":0.8}}\n')
        self.assertTrue(story.story_needs_revision(self.root)[0])
        story.write_story(self.root, content)
        p.claims.write_text(json.dumps(dict(row, status="refuted")) + "\n")
        self.assertTrue(story.story_needs_revision(self.root)[0])
        story.write_story(self.root, content, human_edited=True)
        p.claims.write_text(json.dumps(row) + "\n")
        self.assertFalse(story.story_needs_revision(self.root)[0])
        outline = {"slides": [dict(id="result", headline="Comparison", evidence=["claim:test"])]}
        rv = dict(on=True, claims={"test": row})
        errors = story.check_storyline(outline, rv, [{"id":"one"}], content)["errors"]
        self.assertTrue(any("result:one" in msg for msg in errors))
        outline["slides"][0]["evidence"].append("result:one")
        errors = story.check_storyline(outline, rv, [{"id":"one"}], content)["errors"]
        self.assertFalse(any("Key source" in msg for msg in errors))

    def test_old_deck_update_and_skip(self):
        def write(model, prompt, *args):
            self.assertIn("# Incremental slide update", prompt)
            self.assertIn("New comparison", (self.p.slides / "changes.md").read_text())
            self.assertIn("result: Findings", prompt)
            return PATCH, ""
        self.assertFalse(update.current(self.root))
        res = self.generate(write)
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.p.deck.read_text(), DECK.replace(RESULT, NEW))
        story = slides.load_storyline(self.root, 2)
        self.assertEqual([s["id"] for s in story["slides"]], ["intro", "method", "result"])
        self.assertEqual(story["slides"][1]["beat"], "protocol")
        self.assertEqual(story["slides"][2]["evidence"], ["result:one"])
        self.assertTrue(update.current(self.root))
        with patch.object(herdr_app, "live_info", side_effect=AssertionError):
            self.assertTrue(herdr_app.slides_post(self.root, {"op": "update"})["unchanged"])
        self.assertTrue(self.generate(self.fail)["unchanged"])
        self.assertEqual(len(jsonl_dicts(self.p.deck_versions)), 2)

    def test_no_op_and_relevant_changes(self):
        self.assertTrue(self.generate(lambda *_: (reply(), ""))["unchanged"])
        self.assertTrue(update.current(self.root))
        self.assertEqual(len(jsonl_dicts(self.p.deck_versions)), 1)
        with self.p.feed.open("a") as f:
            f.write('{"kind":"slides","t":123}\n')
        (self.p.root / "briefing-status.json").write_text('{"text":"New status"}')
        self.assertTrue(update.current(self.root))
        with self.p.feed.open("a") as f:
            f.write('{"kind":"step","milestone":"M1","team":"t1","t":1999999999}\n')
        self.assertFalse(update.current(self.root))
        self.p.results.write_text('{"id":"one","metrics":{"baseline":0.8}}\n')
        self.p.findings.write_text('{"id":"f1","milestone":"M1","summary":"New result"}\n')
        def check(model, prompt, *args):
            changes = (self.p.slides / "changes.md").read_text()
            self.assertIn("result:one", changes)
            self.assertIn("finding:f1", changes)
            self.assertIn("M1: 1 step", changes)
            return PATCH, ""
        self.assertTrue(self.generate(check)["ok"])

    def test_first_publication_creating_feed_is_current(self):
        self.p.feed.unlink()
        res = self.generate(lambda *_: (PATCH, ""))
        self.assertTrue(res["ok"], res)
        self.assertTrue(update.current(self.root))
        self.assertTrue(self.generate(self.fail)["unchanged"])

    def test_insert_and_remove(self):
        text = reply([{"id": "extra", "after": "intro"}], [EXTRA], ["result"])
        html, story, _ = update.patch(text, DECK, {})
        self.assertEqual(html, "\n\n".join([COVER, EXTRA, METHOD]))
        self.assertEqual([s["id"] for s in story["slides"]], ["intro", "extra", "method"])
        self.assertEqual(update.scope(DECK, html), ({"extra"}, ["result"], [2, 3]))

    def test_legacy_sections_are_addressable_without_rewriting_the_rest(self):
        old = DECK.replace(' data-slide-id="intro"', '').replace(' data-slide-id="result"', '')
        keys = list(update.sections(old))
        body = NEW.replace('data-slide-id="result"', f'data-slide-id="{keys[-1]}"')
        html, _, _ = update.patch(reply([{"id": keys[-1]}], [body]), old, {})
        self.assertEqual(list(update.sections(html)), keys)
        self.assertTrue(html.startswith(old.split(METHOD)[0] + METHOD))
        self.assertIn(body, html)

    def test_invalid_edit_does_not_publish(self):
        before = slides.load_storyline(self.root)
        for text in (DECK, reply([{"id": "result"}], [EXTRA]), reply([], [], ["intro"]),
                     reply([{"id": "extra", "after": "absent"}], [EXTRA]),
                     reply([{"id": "result"}], [NEW, NEW]), reply([], [], ["absent"]),
                     reply([{"id": "result"}], [NEW[:-5]]), reply() + "\n" + NEW,
                     reply([{"id": "result"}], [NEW.replace("wins", "<script>bad()</script>")])):
            with self.subTest(text=text):
                res = self.generate(lambda *_: (text, ""))
                self.assertFalse(res["ok"])
                self.assertEqual(self.p.deck.read_text(), DECK)
                self.assertEqual(slides.load_storyline(self.root), before)
                self.assertFalse(update.current(self.root))
        with self.assertRaises(ValueError):
            update.patch(PATCH, DECK, {}, allowed={"method"})

    def test_changes_arriving_during_generation(self):
        def write(*args):
            self.p.notebook.write_text("Another result arrived.")
            return PATCH, ""
        self.assertTrue(self.generate(write)["ok"])
        self.assertFalse(update.current(self.root))
        self.assertTrue(self.generate(lambda *_: (reply(), ""))["unchanged"])
        self.assertTrue(update.current(self.root))

    def test_newer_deck_wins(self):
        def write(*args):
            self.p.deck.write_text(DECK.replace("Pending", "Updated by someone else"))
            return PATCH, ""
        self.assertFalse(self.generate(write)["ok"])
        self.assertIn("Updated by someone else", self.p.deck.read_text())
        self.assertEqual(len(jsonl_dicts(self.p.deck_versions)), 1)

    def test_reviewer_sees_changes_and_outline(self):
        prompts = []
        def call(model, prompt, *args):
            prompts.append(prompt)
            return {"pass": True, "clarity": 5, "narrative": 5}, ""
        draft = DECK.replace(RESULT, NEW)
        rev, err = slides.review_slides_deck(self.root, draft, MODEL, call=call, run_cold_read=False,
                                             update_scope=update.scope(DECK, draft))
        self.assertFalse(err)
        self.assertEqual(rev["update_pages"], [3])
        self.assertIn("The baseline wins", prompts[0])
        self.assertIn("How we test it", prompts[0])
        self.assertNotIn("punctuation!", prompts[0])

    def test_reviewer_can_identify_another_stale_slide(self):
        revised = METHOD.replace("Exact  spacing", "New comparison")
        def write(model, prompt, *args):
            if "Revision only." in prompt:
                self.assertIn("Replace only these IDs, no additions or removals: method, result", prompt)
                return reply([{"id": "method"}], [revised]), ""
            return PATCH, ""
        reviews = [({"pass": False, "issues": [{"slide": "method", "problem": "Stale comparison"}]}, ""),
                   ({"pass": True}, "")]
        with patch.object(slides, "slides_reviewer_model", return_value=(MODEL, "", None)), \
             patch.object(slides.cfg, "SLIDES_COLD_READ", False), \
             patch.object(slides, "review_slides_deck", side_effect=reviews):
            res = self.generate(write)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["sent_back"], 1)
        self.assertEqual(self.p.deck.read_text(), DECK.replace(METHOD, revised).replace(RESULT, NEW))

    def test_quit_and_resume_uses_pending_outline(self):
        stopped = False
        def review(*args, **kwargs):
            nonlocal stopped
            stopped = True
            return None, ""
        with patch.object(slides, "slides_reviewer_model", return_value=(MODEL, "", None)), \
             patch.object(slides, "cold_read_slides_deck", side_effect=review), \
             patch.object(slides.cfg, "SLIDES_COLD_READ", True):
            res = self.generate(lambda *_: (PATCH, ""), is_stopped=lambda: stopped, keep_job_on_stop=lambda: True)
        self.assertTrue(res.get("resumable"), res)
        self.assertEqual(self.p.deck.read_text(), DECK)
        self.assertEqual(slides.load_storyline(self.root)["slides"][0]["id"], "stale")
        self.assertEqual(load_json(slides.slides_job_file(self.root), {})["stage_done"], "lint_done")
        self.assertTrue(self.generate(self.fail, resume=True)["ok"])
        self.assertIn(NEW, self.p.deck.read_text())
        self.assertEqual(slides.load_storyline(self.root)["slides"][-1]["evidence"], ["result:one"])
        self.assertTrue(update.current(self.root))


if __name__ == "__main__":
    unittest.main()
