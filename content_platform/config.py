"""Configuration loading and validation; paths are relative to the project root."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .models import ConfigurationError, Project, Settings, Stage

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "platform.json"
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigurationError(f"Cannot read JSON {path}: {exc}") from exc


def resolve(root: Path, value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def load_settings(config_path: Path | str = DEFAULT_CONFIG) -> Settings:
    path = Path(config_path).resolve()
    config = read_json(path)
    if not isinstance(config, dict):
        raise ConfigurationError("Platform configuration must be an object")
    root = path.parent.parent if path.parent.name == "config" else path.parent
    for key in ("state", "output", "projects_dir", "agents_file"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise ConfigurationError(f"Missing configuration key: {key}")
    stuck = int(config.get("stuck_after_minutes", 60))
    if stuck <= 0:
        raise ConfigurationError("stuck_after_minutes must be positive")
    return Settings(root, resolve(root, config["state"]), resolve(root, config["output"]),
                    resolve(root, config["projects_dir"]), resolve(root, config["agents_file"]),
                    stuck, str(config.get("timezone", "Asia/Tehran")))


def validate_project(data: dict[str, Any], path: Path) -> Project:
    if not isinstance(data, dict):
        raise ConfigurationError(f"Project configuration must be an object: {path}")
    project_id = str(data.get("id", ""))
    if not SAFE_ID.fullmatch(project_id):
        raise ConfigurationError(f"Invalid project id in {path}; use letters, digits, _ or -")
    name = str(data.get("name", "")).strip()
    if not name:
        raise ConfigurationError(f"Project {project_id} needs a name")
    if not isinstance(data.get("stages"), list) or not data["stages"]:
        raise ConfigurationError(f"Project {project_id} needs at least one stage")
    stages: list[Stage] = []
    for raw in data["stages"]:
        if not isinstance(raw, dict) or not SAFE_ID.fullmatch(str(raw.get("id", ""))) or not str(raw.get("agent", "")).strip():
            raise ConfigurationError(f"Invalid stage in project {project_id}: {raw}")
        max_attempts = raw.get("max_attempts")
        if max_attempts is not None and (not isinstance(max_attempts, int) or max_attempts < 1):
            raise ConfigurationError(f"Invalid max_attempts in {project_id}/{raw['id']}")
        if any(stage.id == raw["id"] for stage in stages):
            raise ConfigurationError(f"Duplicate stage id {raw['id']} in {project_id}")
        stages.append(Stage(str(raw["id"]), str(raw["agent"]), max_attempts))
    sources = data.get("sources", [])
    if not isinstance(sources, list):
        raise ConfigurationError(f"Sources must be a list in {project_id}")
    seen_sources: set[str] = set()
    for source in sources:
        if not isinstance(source, dict) or not str(source.get("type", "")).strip():
            raise ConfigurationError(f"Invalid source in {project_id}: {source}")
        source_id = str(source.get("id", ""))
        if not source_id:
            raise ConfigurationError(f"Source in {project_id} needs an explicit id")
        if source_id and not SAFE_ID.fullmatch(source_id):
            raise ConfigurationError(f"Invalid source id in {project_id}: {source_id}")
        if source_id and source_id in seen_sources:
            raise ConfigurationError(f"Duplicate source id {source_id} in {project_id}")
        if source_id:
            seen_sources.add(source_id)
        if not source.get("path"):
            raise ConfigurationError(f"Source in {project_id} needs a local path")
    if any(stage.agent == "ingest" for stage in stages) and not sources:
        raise ConfigurationError(f"Project {project_id} uses ingest but has no sources")
    if any(stage.agent == "ingest" for stage in stages) and stages[0].agent != "ingest":
        raise ConfigurationError(f"Ingest must be the first stage in {project_id}")
    publish_indices = [i for i, stage in enumerate(stages) if stage.agent == "publish"]
    if len(publish_indices) > 1:
        raise ConfigurationError(f"Project {project_id} has more than one publish stage")
    gate_before = data.get("gate_before")
    if publish_indices:
        publish_index = publish_indices[0]
        if publish_index != len(stages) - 1:
            raise ConfigurationError(f"Publish must be the last stage in {project_id}")
        if gate_before != stages[publish_index].id:
            raise ConfigurationError(f"Project {project_id}: gate_before must name the publish stage")
        if publish_index == 0 or stages[publish_index - 1].agent != "gate":
            raise ConfigurationError(f"Project {project_id}: a gate agent must immediately precede publish")
    if any(stage.agent == "gate" for stage in stages) and not publish_indices:
        raise ConfigurationError(f"Project {project_id}: gate has no publish stage")
    return Project(project_id, name, stages, sources, data.get("options", {}), gate_before,
                   int(data.get("order", 100)), bool(data.get("enabled", True)), str(path))


def load_projects(settings: Settings) -> dict[str, Project]:
    if not settings.projects_dir.exists():
        return {}
    projects: dict[str, Project] = {}
    for path in sorted(settings.projects_dir.glob("*.json")):
        project = validate_project(read_json(path), path)
        if project.id in projects:
            raise ConfigurationError(f"Duplicate project id: {project.id}")
        projects[project.id] = project
    return projects


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
