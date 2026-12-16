"""Orchestrator: retries, state transitions, error recording and the human gate."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from .config import load_projects, load_settings, read_json, validate_project
from .models import (Agent, ConfigurationError, Context, Item, ItemDuplicate, ItemFailure, ItemRejected,
                     Project, StageFailure)
from .registry import AgentRegistry
from .store import Store


class Engine:
    def __init__(self, config_path: Path | str | None = None):
        self.settings = load_settings(config_path) if config_path else load_settings()
        self.settings.output.mkdir(parents=True, exist_ok=True)
        self.registry = AgentRegistry(self.settings.agents_file)
        self.projects = load_projects(self.settings)
        self.store = Store(self.settings.state)
        for project in self.projects.values():
            self.store.register_project(project)
        for entry in self.registry.list():
            self.store.register_agent(entry["id"], entry)

    def close(self) -> None:
        self.store.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def project(self, project_id: str) -> Project:
        if project_id not in self.projects:
            raise ConfigurationError(f"Unknown project: {project_id}")
        return self.projects[project_id]

    def add_project(self, path: Path) -> Project:
        path = Path(path).resolve()
        project = validate_project(read_json(path), path)
        self.settings.projects_dir.mkdir(parents=True, exist_ok=True)
        target = self.settings.projects_dir / f"{project.id}.json"
        if target.exists() and target.resolve() != path:
            existing = validate_project(read_json(target), target)
            if existing.id != project.id or read_json(target) != read_json(path):
                raise ConfigurationError(f"Project config already exists and differs: {target}")
        if target.resolve() != path:
            shutil.copy2(path, target)
        project = validate_project(read_json(target), target)
        self.projects[project.id] = project
        self.store.register_project(project)
        return project

    def register_agent(self, name: str, module: str, class_name: str, max_attempts: int = 1) -> None:
        self.registry.register(name, module, class_name, max_attempts)
        self.store.register_agent(name, self.registry.entries[name])

    def _error(self, project: Project, stage_id: str, agent_id: str, run_id: int, exc: Exception,
               item: Item | None = None) -> str:
        if isinstance(exc, (ItemRejected, ItemFailure, StageFailure)):
            code = exc.code
            details = exc.details
            exception_type = type(exc).__name__
        else:
            code = "ITEM_FAILURE" if item else "STAGE_FAILURE"
            details = {}
            exception_type = type(exc).__name__
        return self.store.record_error(project.id, agent_id, stage_id, run_id, code, str(exc), item,
                                       exception_type, details)

    def _handle_item(self, project: Project, stage_id: str, agent_id: str, run_id: int,
                     item: Item, agent: Agent, context: Context) -> str:
        try:
            outcome = agent.process(item, context)
            if outcome == "waiting":
                if agent_id == "publish":
                    previous = project.previous_stage(stage_id)
                    if previous and previous.agent == "gate":
                        self.store.update_item(item, stage=previous.id, status="waiting")
                    else:
                        self.store.mark_waiting(item)
                else:
                    self.store.mark_waiting(item)
                return "waiting"
            if agent_id == "publish":
                output = item.data.get("output_relative")
                if not output:
                    raise ItemFailure("MISSING_OUTPUT", "ایجنت انتشار مسیر خروجی را برنگرداند")
                self.store.mark_published(item, output)
                return "success"
            next_stage = project.next_stage(stage_id)
            if next_stage:
                self.store.update_item(item, stage=next_stage.id, status="active")
            else:
                self.store.update_item(item, status="completed")
            return "success"
        except ItemDuplicate as exc:
            self.store.mark_duplicate(item, exc.canonical_id, exc.reason)
            return "duplicate"
        except (ItemRejected, ItemFailure) as exc:
            sig = self._error(project, stage_id, agent_id, run_id, exc, item)
            previous = project.previous_stage(stage_id)
            self.store.update_item(item, status="rejected" if isinstance(exc, ItemRejected) else "failed",
                                   failure_code=exc.code, error_signature=sig, error_stage=stage_id,
                                   previous_stage=previous.id if previous else None)
            return "rejected" if isinstance(exc, ItemRejected) else "failed"
        except Exception as exc:
            sig = self._error(project, stage_id, agent_id, run_id, exc, item)
            previous = project.previous_stage(stage_id)
            self.store.update_item(item, status="failed", failure_code="ITEM_FAILURE", error_signature=sig,
                                   error_stage=stage_id, previous_stage=previous.id if previous else None)
            return "failed"

    def run_stage(self, project_id: str, stage_id: str) -> dict[str, Any]:
        project = self.project(project_id)
        stage = project.stage(stage_id)
        if not stage:
            raise ConfigurationError(f"Project {project_id} has no stage {stage_id}")
        if not project.enabled:
            raise ConfigurationError(f"Project {project_id} is disabled")
        max_attempts = stage.max_attempts or self.registry.max_attempts(stage.agent)
        run_id = self.store.start_run(project_id, stage_id, stage.agent)
        processed: set[str] = set()
        successful: set[str] = set()
        rejected: set[str] = set()
        failed: set[str] = set()
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            self.store.attempt(run_id, attempt)
            context = Context(self.settings, project, stage, run_id, self.store.claim_fingerprints)
            try:
                agent = self.registry.get(stage.agent)
                candidates: list[Item] = []
                if stage.id == project.stages[0].id:
                    for discovered in agent.discover(context):
                        item = self.store.upsert_item(project, discovered.source_id, discovered.source_item_id,
                                                      discovered.raw, discovered.source_name, discovered.event_at)
                        if item.stage == stage_id and item.status == "active":
                            candidates.append(item)
                statuses = ("active", "waiting") if stage.agent == "gate" else ("active",)
                candidates.extend(self.store.items(project_id, stage_id, statuses))
                unique: dict[str, Item] = {}
                for item in candidates:
                    unique[item.id] = item
                for item in sorted(unique.values(), key=lambda value: (value.event_at or value.created_at, value.id)):
                    if item.id in processed:
                        continue
                    processed.add(item.id)
                    outcome = self._handle_item(project, stage_id, stage.agent, run_id, item, agent, context)
                    if outcome in {"success", "duplicate"}:
                        successful.add(item.id)
                    elif outcome == "rejected":
                        rejected.add(item.id)
                    elif outcome == "failed":
                        failed.add(item.id)
                if context.source_errors:
                    raise StageFailure("SOURCE_READ_ERROR", "یک یا چند منبع خوانده نشدند", {"sources": context.source_errors})
                result = "partial" if rejected or failed else "success"
                self.store.finish_run(run_id, processed=len(processed), successful=len(successful),
                                      rejected=len(rejected), failed_items=len(failed), attempts=attempt,
                                      result=result)
                return {"run_id": run_id, "project": project_id, "stage": stage_id, "agent": stage.agent,
                        "processed": len(processed), "successful": len(successful), "rejected": len(rejected),
                        "failed_items": len(failed), "attempts": attempt, "result": result}
            except Exception as exc:
                last_error = exc
                if attempt >= max_attempts:
                    break
        assert last_error is not None
        self._error(project, stage_id, stage.agent, run_id, last_error)
        self.store.finish_run(run_id, processed=len(processed), successful=len(successful), rejected=len(rejected),
                              failed_items=len(failed), attempts=max_attempts, result="failed", error=str(last_error))
        return {"run_id": run_id, "project": project_id, "stage": stage_id, "agent": stage.agent,
                "processed": len(processed), "successful": len(successful), "rejected": len(rejected),
                "failed_items": len(failed), "attempts": max_attempts, "result": "failed", "error": str(last_error)}

    def run(self, project_id: str | None = None, stage_id: str | None = None) -> list[dict[str, Any]]:
        projects = [self.project(project_id)] if project_id else sorted(self.projects.values(), key=lambda p: (p.order, p.id))
        results: list[dict[str, Any]] = []
        for project in projects:
            if not project.enabled:
                continue
            if stage_id and not project.stage(stage_id):
                if project_id:
                    raise ConfigurationError(f"Project {project_id} has no stage {stage_id}")
                continue
            stages = [project.stage(stage_id)] if stage_id else project.stages
            for stage in stages:
                if stage:
                    results.append(self.run_stage(project.id, stage.id))
        return results

    def approve(self, keys: list[str] | None = None, project_id: str | None = None,
                all_waiting: bool = False, limit: int | None = None, by: str = "human") -> list[str]:
        if keys and all_waiting:
            raise ConfigurationError("Use explicit item keys or --all, not both")
        if not keys and not all_waiting:
            raise ConfigurationError("Provide item keys or --all")
        if limit is not None and limit < 1:
            raise ConfigurationError("limit must be positive")
        if all_waiting:
            items = self.store.items(project_id, statuses=("waiting", "active"))
            items = [item for item in items if self.project(item.project_id).stage(item.stage) and
                     self.project(item.project_id).stage(item.stage).agent == "gate"]
            if limit:
                items = items[:limit]
        else:
            items = []
            for key in keys or []:
                item = self.store.resolve_item(key, project_id)
                if not item:
                    raise ConfigurationError(f"Unknown item: {key}")
                items.append(item)
        approved: list[str] = []
        for item in items:
            if self.store.approve(item, self.project(item.project_id), by):
                approved.append(item.id)
        return approved
