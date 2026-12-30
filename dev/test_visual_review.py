"""Run with python3 -m unittest dev.test_visual_review. Synthetic drafts, no model calls."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sloop import briefing, browser, slides_feed as slides, visual_review as visual, viz

REVIEWER = {"name": "tester", "kind": "codex", "ok": True}
PASS = {"pass": True, "accurate": True, "clarity": 5, "narrative": 5, "summary": "OK"}
SLIDE = '<section class="slide"><h2>A test</h2><p>Two terms $x^2$ and $y^2$</p></section>'


class ReviewTests(unittest.TestCase):
    def test_cli(self):
        paths = [Path("/folder/a.jpg"), Path("/folder/b.jpg")]
        for session in ("", "thread"):
            cmd = briefing._cli_command("codex", [], "review", Path.cwd(), session=session, images=paths)
            self.assertEqual(cmd.count("--image"), 2)
            self.assertEqual(cmd[-1], "review")
            self.assertIn("read-only", " ".join(cmd))
            self.assertEqual(cmd, viz._cli_command("codex", [], "review", session, Path.cwd(), paths))
            for kind in ("claude", "agy"):
                cmd = briefing._cli_command(kind, [], "review", Path.cwd(), session=session, images=paths)
                self.assertEqual(cmd[cmd.index("--add-dir") + 1], "/folder")
        cmd = briefing._cli_command("claude", [], "blind", Path.cwd(), no_tools=True, images=paths)
        self.assertNotIn("--add-dir", cmd)

    def test_chrome_error_names_the_command(self):
        import os
        import types
        out_r, out_w = os.pipe()
        in_r, in_w = os.pipe()
        proc = types.SimpleNamespace(stdin=os.fdopen(in_w, "wb"), stdout=os.fdopen(out_r, "rb"))
        try:
            os.write(out_w, json.dumps({"id": 1, "error": {"code": -32000, "message": "No target"}}).encode() + b"\0")
            with self.assertRaisesRegex(RuntimeError, "Page.navigate failed: No target"):
                browser._Tab(proc, None).send("Page.navigate", url="about:blank")
        finally:
            for f in (proc.stdin, proc.stdout):
                f.close()
            os.close(in_r)
            os.close(out_w)

    def test_no_browser_and_unconfirmed_images(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(browser, "chrome_binary", return_value=None):
            rev, err = slides.review_slides_deck(Path(tmp), SLIDE, REVIEWER, lint={}, run_cold_read=False,
                                                 call=lambda *args: (PASS, ""))
            self.assertFalse(err)
            self.assertTrue(rev["pass"])
            self.assertEqual(rev["visual"]["status"], "unavailable")
            v = visual.VisualReview(Path(tmp), True)
            v.images, v.codes, v.labels = [Path("one.jpg")], ["7364"], ["Slides 1–4"]
            self.assertNotIn("7364", v.prompt("codex"))
            v.apply(rev, {"visual_codes": ["9999"]})
            self.assertEqual(rev["visual"]["status"], "unconfirmed")
            v.apply(rev, {"visual_codes": [7364], "visual_summary": "Labels fit."})
            self.assertEqual(rev["visual"]["summary"], "Labels fit.")
            self.assertEqual(rev["visual"]["status"], "reviewed")


@unittest.skipUnless(browser.chrome_binary(), "requires Chrome or Chromium")
class ChromeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.shots = []

    def check_images(self, paths):
        self.assertTrue(paths)
        for image in paths:
            self.assertTrue(image.read_bytes().startswith(b"\xff\xd8"))
            self.assertNotIn(image, self.shots)
            self.shots.append(image)

    def tearDown(self):
        self.assertFalse(any(path.exists() for path in self.shots))

    def test_slides_rewrite_and_resume(self):
        def writer(ctx):
            if not ctx["round"]:
                return SLIDE * 4 + '<section><h2>Last</h2><img src="missing.png"></section>', "", ""
            self.assertIn("Slide 5", slides.format_slides_review_feedback(ctx["review"]))
            return SLIDE, "", ""

        def reviewer(model, prompt, root, **opts):
            self.assertIn("visual_codes", prompt)
            self.assertIn("visual_codes", opts["fresh_prompt"])
            self.assertEqual(opts["session"], "r" if self.shots else "")
            self.assertEqual(len(opts["images"]), 1 if self.shots else 2)
            self.check_images(opts["images"])
            return json.dumps(PASS), "r", ""

        with patch.object(slides.cfg, "SLIDES_STORY", False), patch.object(slides.cfg, "SLIDES_COLD_READ", False), \
                patch.object(slides, "lint_repo_deck", return_value={}), \
                patch.object(briefing, "run_readonly_turn", side_effect=reviewer):
            result = slides.run_slides_pipeline(self.repo, rebuild=True, requests=[], reasons=[], writer_name="writer",
                                                reviewer=REVIEWER, story_step=None, html_step=writer)
        self.assertEqual(result["sent_back"], 1)
        self.assertTrue(result["review"]["pass"])
        self.assertEqual(result["entry"]["review"]["visual"]["images"], 1)
        self.assertEqual(len(self.shots), 3)

    def test_incremental_review_keeps_original_page_numbers(self):
        with visual.visual_review(self.repo, deck=SLIDE * 10, pages=[6]) as review:
            self.assertFalse(review.error)
            self.assertEqual(review.labels, ["Slides 5–8 of 10"])
            self.check_images(review.images)

    def test_hybrid_figure_scroll_control_and_script(self):
        raw = """<div style="width:900px;height:3300px">Top<input type="range"
                 oninput="throw Error('test')"></div>Bottom
                 <script>
                 if (window.VIZ_DATA.x !== 43 || window.origin !== 'null') document.body.innerHTML = '';
                 setInterval(() => scrollTo(0,0), 80);
                 </script>"""

        def reviewer(repo, model, prompt, session, env, on_proc, stopped, paths):
            self.assertIn("visual_codes", prompt)
            self.check_images(paths)
            return json.dumps(PASS), "sid", ""

        with patch.object(viz, "_run_model", side_effect=reviewer):
            rev, err = viz.review_viz(self.repo, {}, data_obj={"x": 43}, html_str=raw, reviewer=REVIEWER)
        self.assertFalse(err)
        self.assertFalse(rev["pass"])
        self.assertEqual({x["area"] for x in rev["issues"]}, {"Narrow", "After interaction", "Script", "Scrolling"})
        self.assertEqual(len(self.shots), 4)
        self.assertIn("returned to the top", viz.format_viz_review_feedback(rev))

    def test_viz_revision_replaces_images_and_verdict(self):
        writer = {"name": "writer", "kind": "claude", "ok": True}
        calls = []

        def model(repo, chosen, prompt, session, env, on_proc, stopped, images=()):
            calls.append((chosen["name"], session))
            if chosen == REVIEWER:
                self.check_images(images)
                return json.dumps(dict(PASS, visual_codes=[4444] * len(images))), "r", ""
            if session:
                self.assertIn("overflows horizontally", prompt)
            width = "100%" if session else "850px"
            meta = {"kind": "explainer", "title": "Change over time", "caption": "One value rises.",
                    "how_to_read": "Read the values left to right.", "caveats": "Example only."}
            return ("```viz-meta\n" + json.dumps(meta) + "\n```\n```viz-html\n"
                    f'<p style="width:{width}">A worked example</p>\n```'), "w", ""

        with patch.object(viz, "state_dir", return_value=self.repo / "state"), \
                patch.object(viz, "viz_reviewer_model", return_value=(REVIEWER, "", "")), \
                patch.object(viz, "_run_model", side_effect=model), \
                patch.object(visual.secrets, "randbelow", return_value=3444):
            viz._save_index(self.repo, {"items": [{"id": "demo"}]})
            result = viz.run_viz_job(self.repo, "demo", "Explain the change", writer)
            self.assertTrue(result["ok"], result)
            review = viz._load_index(self.repo)["items"][0]["review"]
            self.assertTrue(review["pass"])
            self.assertEqual(review["visual"]["status"], "reviewed")
            self.assertEqual(review["rounds"], 2)
            self.assertEqual(calls, [("writer", ""), ("tester", ""), ("writer", "w"), ("tester", "r")])
            self.assertEqual(len(self.shots), 4)

    def test_plotly(self):
        spec = {"data": [{"type": "bar", "x": ["one", "two"], "y": [2, 4]}]}
        _, doc = viz._viz_frame_document(self.repo, "preview", 0, {}, {}, spec, None, "", inline_plotly=True)
        with visual.visual_review(self.repo, frame=doc) as review:
            self.assertFalse(review.error)
            self.assertEqual(review.findings, [])
            self.assertEqual(len(review.images), 2)
            self.check_images(review.images)


if __name__ == "__main__":
    unittest.main()
