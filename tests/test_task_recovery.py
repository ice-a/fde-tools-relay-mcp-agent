import tempfile
import time
import unittest

from handoff_mcp.adapters import MockAdapter
from handoff_mcp.engine import HandoffEngine


class TaskRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = HandoffEngine(MockAdapter(), self.tmp.name)
        self.steps = [{"id": "a", "goal": "First", "input": {"goal": "First"}},
                      {"id": "b", "goal": "Second", "input": {"goal": "Second", "depends_on": ["a"]}}]

    def test_pause_resume_keeps_outputs_and_fences_claim(self):
        sid = self.engine.start_session("Resume", self.steps, execution_mode="parallel")["session_id"]
        a = self.engine.claim_next_step(sid, "worker")["step"]
        self.engine.report_primary_result(sid, "a", {"content": "done", "artifacts": ["result.txt"]},
                                          status="success", agent_id="worker", claim_token=a["claim_token"])
        b = self.engine.claim_next_step(sid, "worker")["step"]
        self.engine.pause_session(sid, "Need sample")
        with self.assertRaises(ValueError):
            self.engine.report_primary_result(sid, "b", "old", status="success", agent_id="worker", claim_token=b["claim_token"])
        self.engine.resume_session(sid, inputs={"b": {"sample": "new.json"}})
        with self.assertRaises(ValueError):
            self.engine.report_primary_result(sid, "b", "old", status="success", agent_id="worker", claim_token=b["claim_token"])
        fresh = self.engine.claim_next_step(sid, "worker")["step"]
        self.assertNotEqual(fresh["claim_token"], b["claim_token"])
        self.assertEqual(fresh["input"]["payload"]["sample"], "new.json")
        self.assertEqual(self.engine.get_step(sid, "a")["output"]["artifacts"], ["result.txt"])
        self.assertGreaterEqual(len(fresh["history"]), 4)
        self.engine.report_primary_result(sid, "b", "done", status="success", agent_id="worker", claim_token=fresh["claim_token"])
        self.assertEqual(self.engine.session_status(sid)["state"], "completed")

    def test_template_block_and_sequential_resume(self):
        sid = self.engine.start_session("Template", self.steps, knowledge={"template": "web-analysis"})["session_id"]
        result = self.engine.report_primary_result(sid, "a", "", status="inability", reason="缺少样本")
        self.assertEqual(result["state"], "paused")
        self.assertIsNone(result["terminal_reason"])
        resumed = self.engine.resume_session(sid, inputs={"a": {"sample": "x"}})["next_step"]
        self.engine.report_primary_result(sid, "a", "ok", status="success", claim_token=resumed["claim_token"])
        next_step = self.engine.get_next_step(sid)["step"]
        self.engine.report_primary_result(sid, "b", "ok", status="success", claim_token=next_step["claim_token"])

    def test_paused_time_and_completed_input_validation(self):
        sid = self.engine.start_session("Pause", self.steps)["session_id"]
        self.engine.report_primary_result(sid, "a", "ok", status="success")
        self.engine.pause_session(sid)
        with self.assertRaises(ValueError):
            self.engine.resume_session(sid, inputs={"a": {"oops": True}})
        with self.engine._lock:
            state = self.engine._load(sid)
            state["started_ts"] -= 10000
            state["paused_ts"] -= 10000
            self.engine._save(state)
        self.engine.resume_session(sid)
        self.assertEqual(self.engine.session_status(sid)["state"], "running")
