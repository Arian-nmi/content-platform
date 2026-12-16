"""Six isolated acceptance checks; never modifies the delivered state/output."""
from __future__ import annotations

import hashlib
import json
import shutil
import socket
import sys
import tempfile
import urllib.request
from pathlib import Path
from unittest.mock import patch

from .config import ROOT, write_json
from .dashboard import generate
from .engine import Engine


def fixture(parent: Path) -> Path:
    root = parent / "workspace"
    (root / "config" / "projects").mkdir(parents=True)
    shutil.copy2(ROOT / "config" / "platform.json", root / "config" / "platform.json")
    shutil.copy2(ROOT / "config" / "agents.json", root / "config" / "agents.json")
    for path in (ROOT / "config" / "projects").glob("*.json"):
        shutil.copy2(path, root / "config" / "projects" / path.name)
    shutil.copytree(ROOT / "sources", root / "sources")
    return root / "config" / "platform.json"


def temp_project(path: Path, project_id: str, stages: list[dict], source: str = "sources/telegram/source-1.json") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {"id": project_id, "name": project_id, "order": 99, "enabled": True,
                      "sources": [{"id": "1001", "name": "کنکور ۱۴۰۵ رسمی", "type": "telegram_export", "path": source}],
                      "stages": stages, "options": {"source_kind": "telegram"}})
    return path


def check_repeat() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = fixture(Path(tmp))
        with Engine(config) as engine:
            engine.run("telegram", "read")
            engine.run("telegram", "read")
            assert engine.store.summary("telegram")["total"] == 10
            assert engine.store.summary("telegram")["rejected"] == 2
            engine.run()
            engine.approve(project_id="telegram", all_waiting=True, by="self-test")
            engine.approve(["sites:yjc:9157887", "sites:irib:5901461"], by="self-test")
            engine.run(stage_id="publish")
            before = {project: engine.store.summary(project) for project in ("telegram", "sites")}
            files = {str(p.relative_to(engine.settings.output)): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in engine.settings.output.glob("*/*.txt")}
            assert len(files) == 7
            engine.run()
            after = {project: engine.store.summary(project) for project in ("telegram", "sites")}
            files_after = {str(p.relative_to(engine.settings.output)): hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in engine.settings.output.glob("*/*.txt")}
            assert before == after and files == files_after


def check_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = fixture(Path(tmp))
        with Engine(config) as engine:
            engine.run("telegram")
            assert engine.store.summary("telegram")["waiting"] == 5
            engine.run("telegram", "publish")
            assert not list((engine.settings.output / "telegram").glob("*.txt"))
            engine.approve(["1001-101"], project_id="telegram", by="self-test")
            engine.run("telegram", "publish")
            files = list((engine.settings.output / "telegram").glob("*.txt"))
            assert [p.name for p in files] == ["1001-101.txt"]
            assert engine.store.summary("telegram")["waiting"] == 4


def check_errors() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = fixture(Path(tmp))
        with Engine(config) as engine:
            engine.run("telegram")
            rejected = engine.store.items("telegram", statuses=("rejected", "failed"))
            assert len(rejected) == 4
            for item in rejected:
                assert item.last_error_signature
                rows = engine.store.rows("SELECT COUNT(*) AS n FROM bug_items WHERE item_id=? AND signature=?",
                                         (item.id, item.last_error_signature))
                assert rows[0]["n"] == 1
                occurrences = engine.store.rows("SELECT COUNT(*) AS n FROM errors WHERE item_id=?", (item.id,))
                assert occurrences[0]["n"] == 1
            bugs = engine.store.bugs()
            assert sum(len(bug["items"]) >= 2 for bug in bugs) >= 2
            assert any(bug["code"] == "EMPTY_TEXT" and len(bug["items"]) == 2 for bug in bugs)
            assert any(bug["code"] == "UNTRUSTED_SOURCE" and len(bug["items"]) == 2 for bug in bugs)
            assert engine.store.summary("telegram")["duplicate"] == 1


def check_agent() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = fixture(Path(tmp))
        with Engine(config) as engine:
            engine.register_agent("probe_temp", "plugins.probe", "ProbeAgent", 2)
            path = temp_project(Path(tmp) / "new-project.json", "probe_project", [
                {"id": "read", "agent": "ingest"}, {"id": "probe", "agent": "probe_temp"}])
            engine.add_project(path)
            results = engine.run("probe_project")
            assert any(r["agent"] == "probe_temp" and r["successful"] == 5 for r in results)
            assert any(r["agent_id"] == "probe_temp" for r in engine.store.runs())
            html = generate(engine.store, engine.settings.output).read_text(encoding="utf-8")
            assert "probe_temp" in html and "probe_project" in html


def check_project() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = fixture(Path(tmp))
        with Engine(config) as engine:
            path = temp_project(Path(tmp) / "new-project.json", "temporary_project", [{"id": "read", "agent": "ingest"}])
            engine.add_project(path)
            engine.run("temporary_project")
            assert engine.store.summary("temporary_project")["total"] == 6
            assert any(r["project_id"] == "temporary_project" for r in engine.store.runs())
            html = generate(engine.store, engine.settings.output).read_text(encoding="utf-8")
            assert "temporary_project" in html


def check_offline() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = fixture(Path(tmp))
        def blocked(*args, **kwargs):
            raise AssertionError("network access attempted")
        with patch.object(socket.socket, "connect", blocked), patch.object(socket, "create_connection", blocked), \
             patch.object(urllib.request, "urlopen", blocked):
            with Engine(config) as engine:
                results = engine.run()
                assert engine.store.summary("telegram")["total"] == 10
                assert engine.store.summary("sites")["total"] == 56
                assert not any(result["result"] == "failed" for result in results)
                generate(engine.store, engine.settings.output)


def run_selftest() -> int:
    checks = [("اجرای دوباره", check_repeat), ("دروازهٔ انسانی", check_gate), ("خطای بی‌صدا", check_errors),
              ("ایجنت تازه", check_agent), ("پروژهٔ تازه", check_project), ("بدون شبکه", check_offline)]
    failed = 0
    for label, check in checks:
        try:
            check()
            print(f"قبول — {label}")
        except Exception as exc:
            failed += 1
            print(f"رد — {label}")
            print(f"  {type(exc).__name__}: {exc}", file=sys.stderr)
    return 1 if failed else 0
