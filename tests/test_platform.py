from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from content_platform.config import write_json
from content_platform.dashboard import generate
from content_platform.engine import Engine
from content_platform.selftest import fixture, temp_project


class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = fixture(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_stage_one_idempotent(self):
        with Engine(self.config) as engine:
            engine.run("telegram", "read")
            engine.run("telegram", "read")
            self.assertEqual(engine.store.summary("telegram")["total"], 10)
            self.assertEqual(engine.store.summary("telegram")["rejected"], 2)
            self.assertEqual(len(engine.store.errors()), 2)

    def test_telegram_reference_and_duplicate(self):
        with Engine(self.config) as engine:
            engine.run("telegram")
            summary = engine.store.summary("telegram")
            self.assertEqual((summary["total"], summary["rejected"], summary["duplicate"], summary["waiting"]), (10, 4, 1, 5))
            self.assertEqual(engine.store.item("telegram:1001:102").duplicate_of, "telegram:1002:201")
            self.assertEqual(engine.store.item("telegram:1001:106").status, "waiting")
            self.assertEqual(engine.store.item("telegram:1001:104").failure_code, "UNTRUSTED_SOURCE")

    def test_bug_replay_only_same_bug_and_reopen(self):
        with Engine(self.config) as engine:
            engine.run("telegram")
            bug = next(b for b in engine.store.bugs() if b["code"] == "UNTRUSTED_SOURCE")
            empty = next(b for b in engine.store.bugs() if b["code"] == "EMPTY_TEXT")
            engine.store.set_bug_status(bug["signature"], "resolved", "test")
            replayed = engine.store.replay_bug(bug["signature"])
            self.assertEqual(set(replayed), {"telegram:1001:104", "telegram:1002:204"})
            self.assertEqual(engine.store.item("telegram:1001:103").status, "rejected")
            self.assertEqual(engine.store.item("telegram:1001:104").stage, "normalize")
            engine.run("telegram", "normalize")
            engine.run("telegram", "validate")
            reopened = next(b for b in engine.store.bugs() if b["signature"] == bug["signature"])
            self.assertEqual(reopened["status"], "open")
            self.assertEqual(reopened["occurrences"], 4)
            self.assertEqual(next(b for b in engine.store.bugs() if b["signature"] == empty["signature"])["occurrences"], 2)

    def test_publish_only_approved_and_stable(self):
        with Engine(self.config) as engine:
            engine.run("telegram")
            engine.run("telegram", "publish")
            self.assertFalse(list((engine.settings.output / "telegram").glob("*.txt")))
            engine.approve(project_id="telegram", all_waiting=True, by="test")
            engine.run("telegram", "publish")
            files = sorted(p.name for p in (engine.settings.output / "telegram").glob("*.txt"))
            self.assertEqual(files, ["1001-101.txt", "1001-105.txt", "1001-106.txt", "1002-201.txt", "1002-202.txt"])
            self.assertIn("https://www.medu.ir/fa/news/9102", (engine.settings.output / "telegram" / "1001-106.txt").read_text())
            self.assertNotIn("@tizhushan_news", (engine.settings.output / "telegram" / "1002-201.txt").read_text())
            before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (engine.settings.output / "telegram").glob("*.txt")}
            engine.run("telegram")
            after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (engine.settings.output / "telegram").glob("*.txt")}
            self.assertEqual(before, after)

    def test_sites_snapshot(self):
        with Engine(self.config) as engine:
            engine.run("sites")
            self.assertEqual(engine.store.summary("sites")["total"], 56)
            self.assertEqual(engine.store.summary("sites")["waiting"], 56)
            manifest = json.loads((engine.settings.root / "sources" / "sites" / "manifest.json").read_text())
            for record in manifest:
                path = engine.settings.root / record["file"]
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), record["sha256"])

    def test_empty_dashboard(self):
        for path in (Path(self.tmp.name) / "workspace" / "config" / "projects").glob("*.json"):
            path.unlink()
        write_json(Path(self.tmp.name) / "workspace" / "config" / "agents.json", {"agents": {}})
        with Engine(self.config) as engine:
            path = generate(engine.store, engine.settings.output)
            text = path.read_text(encoding="utf-8")
            self.assertIn('dir="rtl"', text)
            self.assertIn('id="dashboard-data"', text)
            self.assertNotIn('<script src=', text)
            self.assertNotIn('<link rel="stylesheet"', text)
            self.assertIn("هنوز داده‌ای ثبت نشده است", text)

    def test_global_failure_retries_and_continues(self):
        with Engine(self.config) as engine:
            engine.register_agent("global_fail", "plugins.probe", "GlobalFailAgent", 2)
            engine.register_agent("probe", "plugins.probe", "ProbeAgent", 1)
            path = temp_project(Path(self.tmp.name) / "global.json", "global_project", [
                {"id": "fail", "agent": "global_fail"}, {"id": "probe", "agent": "probe"}])
            engine.add_project(path)
            results = engine.run("global_project")
            self.assertEqual(results[0]["result"], "failed")
            self.assertEqual(results[0]["attempts"], 2)
            self.assertEqual(results[1]["result"], "success")
            self.assertTrue(any(b["code"] == "PROBE_GLOBAL" for b in engine.store.bugs()))


if __name__ == "__main__":
    unittest.main()
