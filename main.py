#!/usr/bin/env python3
"""Command-line entry point for the offline content platform."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from content_platform.config import DEFAULT_CONFIG
from content_platform.dashboard import generate
from content_platform.engine import Engine
from content_platform.fetch import refresh
from content_platform.models import ConfigurationError
from content_platform.selftest import run_selftest


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="سکوی آفلاین اجرای پروژه‌های محتوا")
    p.add_argument("--config", default=str(DEFAULT_CONFIG), help="platform config path")
    sub = p.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run all projects, one project, or one stage")
    run.add_argument("--project")
    run.add_argument("--stage")
    run.add_argument("--json", action="store_true")
    run.add_argument("--no-dashboard", action="store_true")
    read = sub.add_parser("read", help="stage-one shortcut: ingest only")
    read.add_argument("--project", help="defaults to the first configured project")
    dash = sub.add_parser("dashboard", help="generate output/dashboard.html")
    items = sub.add_parser("items", help="list items")
    items.add_argument("--project")
    items.add_argument("--status")
    items.add_argument("--stage")
    items.add_argument("--json", action="store_true")
    approve = sub.add_parser("approve", help="explicit human approval")
    approve.add_argument("keys", nargs="*")
    approve.add_argument("--project")
    approve.add_argument("--all", action="store_true")
    approve.add_argument("--limit", type=int)
    approve.add_argument("--by", default="human")
    bugs = sub.add_parser("bugs", help="bug ledger")
    bug_sub = bugs.add_subparsers(dest="bug_command", required=True)
    bug_list = bug_sub.add_parser("list")
    bug_list.add_argument("--status", choices=["open", "seen", "resolved"])
    bug_list.add_argument("--json", action="store_true")
    bug_status = bug_sub.add_parser("status")
    bug_status.add_argument("signature")
    bug_status.add_argument("status", choices=["open", "seen", "resolved"])
    bug_status.add_argument("--by", default="human")
    bug_replay = bug_sub.add_parser("replay")
    bug_replay.add_argument("signature")
    projects = sub.add_parser("projects", help="project registry")
    project_sub = projects.add_subparsers(dest="project_command", required=True)
    project_sub.add_parser("list")
    project_add = project_sub.add_parser("add")
    project_add.add_argument("path")
    agents = sub.add_parser("agents", help="agent registry")
    agent_sub = agents.add_subparsers(dest="agent_command", required=True)
    agent_sub.add_parser("list")
    agent_register = agent_sub.add_parser("register")
    agent_register.add_argument("name")
    agent_register.add_argument("target", help="module:Class")
    agent_register.add_argument("--max-attempts", type=int, default=1)
    fetch = sub.add_parser("fetch", help="explicit online RSS refresh; normal run is offline")
    fetch.add_argument("--source")
    sub.add_parser("self-test", help="six required checks, isolated from production state")
    return p


def emit_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    command = args.command or "run"
    if command == "self-test":
        return run_selftest()
    try:
        with Engine(args.config) as engine:
            if command == "read":
                project_id = args.project
                if not project_id:
                    projects = sorted(engine.projects.values(), key=lambda p: (p.order, p.id))
                    if not projects:
                        raise ConfigurationError("No projects configured")
                    project_id = projects[0].id
                results = engine.run(project_id, "read")
                generate(engine.store, engine.settings.output, engine.settings.timezone, engine.settings.stuck_after_minutes)
                summary = engine.store.summary(project_id)
                read_rejected = engine.store.stage_counts(project_id).get("read", {}).get("rejected", 0)
                print(f"کل اقلام انبار: {summary['total']}")
                print(f"اقلام ردشده: {read_rejected}")
                return 1 if any(result["result"] == "failed" for result in results) else 0
            if command == "run":
                results = engine.run(getattr(args, "project", None), getattr(args, "stage", None))
                if not getattr(args, "no_dashboard", False):
                    generate(engine.store, engine.settings.output, engine.settings.timezone, engine.settings.stuck_after_minutes)
                if getattr(args, "json", False):
                    emit_json(results)
                else:
                    for result in results:
                        print(f"{result['project']} / {result['stage']} / {result['agent']}: {result['result']} | "
                              f"processed={result['processed']} successful={result['successful']} rejected={result['rejected']} "
                              f"failed_items={result['failed_items']} attempts={result['attempts']}")
                        if result.get("error"):
                            print(f"  خطا: {result['error']}")
                    for project in (engine.projects.values() if not getattr(args, "project", None) else [engine.project(args.project)]):
                        summary = engine.store.summary(project.id)
                        rejected = (engine.store.stage_counts(project.id).get("read", {}).get("rejected", 0)
                                    if getattr(args, "stage", None) == "read" else summary["rejected"])
                        print(f"{project.id}: total={summary['total']} rejected={rejected} duplicate={summary['duplicate']} "
                              f"waiting={summary['waiting']} published={summary['published']}")
                return 1 if any(result["result"] == "failed" for result in results) else 0
            if command == "dashboard":
                path = generate(engine.store, engine.settings.output, engine.settings.timezone, engine.settings.stuck_after_minutes)
                print(path)
                return 0
            if command == "items":
                items = engine.store.items(args.project, args.stage, (args.status,) if args.status else None)
                data = [{"id": i.id, "project": i.project_id, "source": i.source_id, "source_item": i.source_item_id,
                         "stage": i.stage, "status": i.status, "approved": bool(i.approved_at), "duplicate_of": i.duplicate_of,
                         "output": i.output_path} for i in items]
                if args.json:
                    emit_json(data)
                else:
                    for item in data:
                        print(f"{item['id']} | {item['stage']} | {item['status']} | approved={item['approved']}" +
                              (f" | duplicate_of={item['duplicate_of']}" if item['duplicate_of'] else ""))
                return 0
            if command == "approve":
                keys = engine.approve(args.keys, args.project, args.all, args.limit, args.by)
                generate(engine.store, engine.settings.output, engine.settings.timezone, engine.settings.stuck_after_minutes)
                print(f"تأیید شد: {len(keys)}")
                for key in keys:
                    print(key)
                return 0
            if command == "bugs":
                if args.bug_command == "list":
                    bugs = engine.store.bugs(args.status)
                    if args.json:
                        emit_json(bugs)
                    else:
                        for bug in bugs:
                            print(f"{bug['signature']} | {bug['status']} | {bug['agent_id']} | projects={','.join(bug['projects'])} | "
                                  f"occurrences={bug['occurrences']} | items={','.join(bug['items'])} | last={bug['last_seen']}")
                    return 0
                if args.bug_command == "status":
                    if not engine.store.set_bug_status(args.signature, args.status, args.by):
                        raise ConfigurationError(f"Unknown bug: {args.signature}")
                    generate(engine.store, engine.settings.output, engine.settings.timezone, engine.settings.stuck_after_minutes)
                    print(f"{args.signature}: {args.status}")
                    return 0
                keys = engine.store.replay_bug(args.signature)
                generate(engine.store, engine.settings.output, engine.settings.timezone, engine.settings.stuck_after_minutes)
                print(f"بازگردانده شد: {len(keys)}")
                for key in keys:
                    print(key)
                return 0
            if command == "projects":
                if args.project_command == "list":
                    for project in engine.projects.values():
                        print(f"{project.id} | {project.name} | stages={','.join(s.id for s in project.stages)}")
                else:
                    project = engine.add_project(Path(args.path))
                    generate(engine.store, engine.settings.output, engine.settings.timezone, engine.settings.stuck_after_minutes)
                    print(f"ثبت شد: {project.id}")
                return 0
            if command == "agents":
                if args.agent_command == "list":
                    for agent in engine.registry.list():
                        print(f"{agent['id']} | {agent['module']}:{agent['class']} | max_attempts={agent['max_attempts']}")
                else:
                    if ":" not in args.target:
                        raise ConfigurationError("Agent target must be module:Class")
                    module, class_name = args.target.rsplit(":", 1)
                    engine.register_agent(args.name, module, class_name, args.max_attempts)
                    generate(engine.store, engine.settings.output, engine.settings.timezone, engine.settings.stuck_after_minutes)
                    print(f"ثبت شد: {args.name}")
                return 0
            if command == "fetch":
                for record in refresh(engine.settings, engine.projects, args.source):
                    print(f"{record['id']}: {record['items']} items | {record['sha256']}")
                return 0
    except (ConfigurationError, ValueError, OSError) as exc:
        print(f"خطا: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
