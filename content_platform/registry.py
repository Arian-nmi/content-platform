"""Agent registry: built-ins plus config-registered external Python classes."""
from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from .config import read_json, write_json
from .models import Agent, ConfigurationError


class AgentRegistry:
    def __init__(self, path: Path):
        self.path = path
        self.entries: dict[str, dict[str, Any]] = {}
        if path.exists():
            raw = read_json(path)
            if not isinstance(raw, dict) or not isinstance(raw.get("agents"), dict):
                raise ConfigurationError(f"Invalid agents registry: {path}")
            self.entries = raw["agents"]
        self._instances: dict[str, Agent] = {}

    def get(self, name: str) -> Agent:
        if name in self._instances:
            return self._instances[name]
        entry = self.entries.get(name)
        if not entry:
            raise ConfigurationError(f"Agent is not registered: {name}")
        try:
            module = importlib.import_module(entry["module"])
            cls = getattr(module, entry["class"])
            instance = cls()
        except (ImportError, AttributeError, KeyError, TypeError) as exc:
            raise ConfigurationError(f"Cannot load agent {name}: {exc}") from exc
        if not isinstance(instance, Agent):
            raise ConfigurationError(f"Agent {name} must subclass content_platform.models.Agent")
        self._instances[name] = instance
        return instance

    def max_attempts(self, name: str) -> int:
        value = self.entries.get(name, {}).get("max_attempts", 1)
        if not isinstance(value, int) or value < 1:
            raise ConfigurationError(f"Invalid max_attempts for agent {name}")
        return value

    def register(self, name: str, module: str, class_name: str, max_attempts: int = 1) -> None:
        if not name or not module or not class_name or max_attempts < 1:
            raise ConfigurationError("Agent registration needs name, module, class and positive max_attempts")
        entry = {"module": module, "class": class_name, "max_attempts": max_attempts}
        if name in self.entries and self.entries[name] != entry:
            raise ConfigurationError(f"Agent {name} already registered differently")
        old = self.entries.get(name)
        self.entries[name] = entry
        self._instances.pop(name, None)
        try:
            self.get(name)
        except Exception:
            if old is None:
                self.entries.pop(name, None)
            else:
                self.entries[name] = old
            raise
        write_json(self.path, {"agents": self.entries})

    def list(self) -> list[dict[str, Any]]:
        return [{"id": name, **entry} for name, entry in sorted(self.entries.items())]
