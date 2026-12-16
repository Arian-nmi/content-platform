"""Small shared value objects; no framework dependencies."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


@dataclass
class DiscoveredItem:
    source_id: str
    source_item_id: str
    raw: dict[str, Any]
    source_name: str = ""
    event_at: str | None = None


@dataclass
class Item:
    id: str
    project_id: str
    source_id: str
    source_item_id: str
    source_name: str
    raw: dict[str, Any]
    data: dict[str, Any]
    stage: str
    status: str
    created_at: str
    updated_at: str
    stage_entered_at: str
    event_at: str | None = None
    approved_at: str | None = None
    approved_by: str | None = None
    output_path: str | None = None
    duplicate_of: str | None = None
    last_error_signature: str | None = None
    last_error_stage: str | None = None
    previous_stage: str | None = None
    failure_code: str | None = None


@dataclass
class Stage:
    id: str
    agent: str
    max_attempts: int | None = None


@dataclass
class Project:
    id: str
    name: str
    stages: list[Stage]
    sources: list[dict[str, Any]]
    options: dict[str, Any] = field(default_factory=dict)
    gate_before: str | None = None
    order: int = 100
    enabled: bool = True
    config_path: str = ""

    def stage(self, stage_id: str) -> Stage | None:
        return next((stage for stage in self.stages if stage.id == stage_id), None)

    def next_stage(self, stage_id: str) -> Stage | None:
        for index, stage in enumerate(self.stages):
            if stage.id == stage_id and index + 1 < len(self.stages):
                return self.stages[index + 1]
        return None

    def previous_stage(self, stage_id: str) -> Stage | None:
        for index, stage in enumerate(self.stages):
            if stage.id == stage_id and index > 0:
                return self.stages[index - 1]
        return None

    def source(self, source_id: str) -> dict[str, Any]:
        return next((source for source in self.sources if str(source.get("id", "")) == source_id), {})


@dataclass
class Settings:
    root: Path
    state: Path
    output: Path
    projects_dir: Path
    agents_file: Path
    stuck_after_minutes: int = 60
    timezone: str = "Asia/Tehran"


@dataclass
class Context:
    settings: Settings
    project: Project
    stage: Stage
    run_id: int
    claim_fingerprints: Callable[[Item, dict[str, str]], str | None]
    source_errors: list[dict[str, Any]] = field(default_factory=list)


class ItemRejected(Exception):
    """A specific item is not eligible; other items must continue."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class ItemFailure(Exception):
    """An unexpected failure for one item; it can be replayed later."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class StageFailure(Exception):
    """A stage-level failure; the orchestrator retries it."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class ItemDuplicate(Exception):
    """Not an error: another item is the canonical copy."""

    def __init__(self, canonical_id: str, reason: str):
        super().__init__(reason)
        self.canonical_id = canonical_id
        self.reason = reason


class ConfigurationError(ValueError):
    pass


class Agent:
    """Agents do work only. The orchestrator owns retries, state and logging."""

    def discover(self, context: Context) -> list[DiscoveredItem]:
        return []

    def process(self, item: Item, context: Context) -> str:
        return "success"
