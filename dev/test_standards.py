import unittest
from types import SimpleNamespace
from sloop import standards, record, collection, config


class ResearchStandards(unittest.TestCase):
    def setUp(self):
        self.goal = "# Objective\nFind a mechanism.\n## Success criteria\n- Separate both arms\n- Explain the failures"
        self.caps = "## C1: Compare methods\n- Success bar: [confirmation] Must beat chance."
        self.review = dict(status="supported", role="science", by="independent", t=5)
        self.claim = dict(status="supported", history=[dict(by="proposer"), self.review],
                          evidence=[dict(ref="run", kind="result", mode="confirmation", t=3)])
        self.snap = SimpleNamespace(decisions=[], duplicates=set(), results={"run":dict(mode="confirmation")},
            reviews={"run":"reviewed"}, owners={"run":dict(capabilities=["C1"])},
            registered=lambda r: True, status=lambda r: "current", signature=lambda r:"pin")
        self.audit = standards.Assessment(self.snap, {"claim": self.claim}, self.goal, self.caps)
        key = next(iter(self.audit.criteria["C1"]))
        self.line = f"STANDARD_MET: C1: {key}: claim: run: Better on unseen examples"
        changes, problems = record.parse_record_lines(self.line)
        self.assertFalse(problems)
        self.row = dict(changes[0], by="science", role="science", t=6)

    def test_exact_support(self):
        self.assertEqual(config.RECORD_CAN["STANDARD_MET"], ("science",))
        self.assertTrue(self.audit.outstanding("C1"))
        self.assertEqual(len(self.audit.criteria["objective"]), 2)
        self.snap.decisions = [self.audit.accept(self.row)]
        self.assertFalse(self.audit.outstanding("C1"))
        self.assertTrue(self.audit.outstanding("objective"))
        revised = standards.Assessment(self.snap, {"claim":self.claim}, self.goal, self.caps.replace("chance","both baselines"))
        self.assertTrue(revised.outstanding("C1"))
        self.snap.signature = lambda r:"changed"
        self.assertTrue(self.audit.outstanding("C1"))

    def test_scope_keeps_related_definitions_and_preserves_old_checks_only_on_exact_match(self):
        decision = self.audit.accept(self.row)
        self.snap.decisions = [decision]
        def issue(text):
            return standards.Assessment(self.snap, {"claim":self.claim}, text, self.caps).outstanding("C1")
        extra = self.goal + "\n## Glossary\n- Unused: extra wording.\n## Running example\nExample only."
        self.assertFalse(issue(extra))
        self.assertTrue(issue(extra + "\n## Limits\nNo new data."))
        related = self.goal + "\n## Terms\n- **chance**: uniform choice."
        self.assertTrue(issue(related))
        self.assertTrue(issue(self.goal.replace("Find a mechanism", "Test another method")))
        old = dict(decision, criterion=next(iter(standards.criteria(extra, self.caps, legacy=True)["C1"])))
        del old["scope_version"]
        self.snap.decisions = [old]
        self.assertFalse(issue(extra))
        self.assertTrue(issue(extra + " Altered."))

    def test_missing_attestation_never_verifies(self):
        decision = self.audit.accept(self.row)
        del decision["source"]
        self.assertIn("missing", self.audit.outstanding("C1"))

    def test_invalidations(self):
        self.audit.accept(self.row)
        for obj, key, value in [(self.claim,"status","contested"), (self.review,"by","proposer"),
                                 (self.review,"t",2), (self.snap.reviews,"run","disputed"),
                                 (self.snap.results["run"], "mode","exploration"),
                                 (self.snap.owners["run"], "capabilities",["C2"])]:
            old, obj[key] = obj[key], value
            self.assertTrue(self.audit.outstanding("C1"))
            obj[key] = old
        self.snap.registered = lambda r: False
        self.assertTrue(self.audit.outstanding("C1"))

    def test_preview_signoffs(self):
        self.audit.accept(self.row)
        self.assertEqual(self.audit.invalidated(self.goal+"\n## Running example\nExample.", self.caps), [])
        lost, = self.audit.invalidated(self.goal, self.caps.replace("chance", "a stronger baseline"))
        self.assertEqual(lost["text"], "[confirmation] Must beat chance.")
        self.assertEqual(lost["previous"], self.row["why"])
        self.assertNotIn(lost["before"], lost["after"])

    def test_links_survive_disqualification(self):
        self.audit.accept(self.row)
        self.assertFalse(self.audit.details()["C1"][0]["issue"])
        self.claim["status"] = "contested"
        row = self.audit.details()["C1"][0]
        self.assertTrue(row["issue"])
        self.assertEqual(row["result"], "run")

    def test_project_skill_needs_independent_applications(self):
        from sloop import skills
        skill = dict(type="strategy", scope="project", sources=["first", "second"])
        a = dict(status="STEP_DONE", workstream="names", verdicts=dict(science="OK", bugs="OK"),
                 directive="D1", application={"dataset":["a"]},
                 capabilities=["C1"], assignment={"excerpt":"Swap names"}, current_results=["r1"])
        b = dict(a, workstream="renamed", capabilities=["C2"], current_results=["r2"])
        cases = {"first": a, "second": b}
        self.assertFalse(skills._valid(skill, cases))
        b["assignment"] = {"excerpt":"Swap positions"}
        b["directive"] = "D2"
        self.assertFalse(skills._valid(skill, cases))
        b["application"] = {"dataset":["b"]}
        self.assertTrue(skills._valid(skill, cases))
        b["current_results"] = ["r1"]
        self.assertFalse(skills._valid(skill, cases))

    def test_assignment(self):
        body = "### Capabilities\nC1, C2\n### Objective\nInspect the signal"
        self.assertEqual(record.plan_capabilities(body), ["C1","C2"])
        with self.assertRaises(ValueError):
            record.plan_capabilities(body, {"C1"})
        self.assertEqual(record.plan_capabilities("### Objective\nNothing"), [])
        t = dict(step_capabilities=["C1"], step_mode="exploration")
        row = dict(id="r1", capabilities=["C2"])
        collection._stamp(SimpleNamespace(team=lambda tid:t, st={"run_id":"r"}), "t1", row, True, [])
        self.assertEqual(row["capabilities"], ["C1"])
