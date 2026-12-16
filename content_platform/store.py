"""SQLite is the single source of truth for state, runs, errors and approvals."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .models import Item, Project, utc_now

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS projects (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, config_path TEXT NOT NULL, config_json TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1, registered_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
 id TEXT PRIMARY KEY, module TEXT NOT NULL, class_name TEXT NOT NULL, max_attempts INTEGER NOT NULL,
 registered_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), source_id TEXT NOT NULL,
 source_item_id TEXT NOT NULL, source_name TEXT NOT NULL, raw_json TEXT NOT NULL, data_json TEXT NOT NULL,
 stage TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 stage_entered_at TEXT NOT NULL, event_at TEXT, approved_at TEXT, approved_by TEXT, output_path TEXT,
 duplicate_of TEXT, last_error_signature TEXT, last_error_stage TEXT, previous_stage TEXT, failure_code TEXT,
 UNIQUE(project_id, source_id, source_item_id)
);
CREATE INDEX IF NOT EXISTS items_project_stage ON items(project_id, stage, status);
CREATE TABLE IF NOT EXISTS runs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL REFERENCES projects(id),
 stage_id TEXT NOT NULL, agent_id TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
 last_heartbeat TEXT NOT NULL, duration_ms INTEGER, processed INTEGER NOT NULL DEFAULT 0,
 successful INTEGER NOT NULL DEFAULT 0, rejected INTEGER NOT NULL DEFAULT 0, failed_items INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0, result TEXT NOT NULL DEFAULT 'running', error TEXT
);
CREATE INDEX IF NOT EXISTS runs_project_stage ON runs(project_id, stage_id, agent_id, id DESC);
CREATE TABLE IF NOT EXISTS bugs (
 signature TEXT PRIMARY KEY, agent_id TEXT NOT NULL, code TEXT NOT NULL, message TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'open', first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
 occurrences INTEGER NOT NULL DEFAULT 1, status_at TEXT NOT NULL, status_by TEXT NOT NULL DEFAULT 'system'
);
CREATE TABLE IF NOT EXISTS errors (
 id INTEGER PRIMARY KEY AUTOINCREMENT, signature TEXT NOT NULL REFERENCES bugs(signature), run_id INTEGER REFERENCES runs(id),
 project_id TEXT NOT NULL REFERENCES projects(id), agent_id TEXT NOT NULL, stage_id TEXT NOT NULL,
 item_id TEXT REFERENCES items(id), code TEXT NOT NULL, message TEXT NOT NULL, details_json TEXT NOT NULL,
 occurred_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS errors_latest ON errors(id DESC);
CREATE TABLE IF NOT EXISTS bug_items (
 signature TEXT NOT NULL REFERENCES bugs(signature), item_id TEXT NOT NULL REFERENCES items(id),
 first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, occurrences INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(signature, item_id)
);
CREATE TABLE IF NOT EXISTS bug_status_history (
 id INTEGER PRIMARY KEY AUTOINCREMENT, signature TEXT NOT NULL REFERENCES bugs(signature),
 old_status TEXT, new_status TEXT NOT NULL, changed_at TEXT NOT NULL, changed_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fingerprints (
 project_id TEXT NOT NULL REFERENCES projects(id), kind TEXT NOT NULL, value TEXT NOT NULL,
 item_id TEXT NOT NULL REFERENCES items(id), PRIMARY KEY(project_id, kind, value)
);
CREATE TABLE IF NOT EXISTS approvals (
 id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL UNIQUE REFERENCES items(id),
 project_id TEXT NOT NULL REFERENCES projects(id), approved_at TEXT NOT NULL, approved_by TEXT NOT NULL
);
"""


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def load(value: str | None, default: Any = None) -> Any:
    return json.loads(value) if value else (default if default is not None else {})


def item_id(project_id: str, source_id: str, source_item_id: str) -> str:
    return f"{project_id}:{source_id}:{source_item_id}"


def signature(agent_id: str, code: str, exception_type: str = "", message: str = "") -> str:
    # Business error codes are stable and intentionally exclude message text, item IDs and project names.
    if code in {"STAGE_FAILURE", "ITEM_FAILURE"}:
        normalized = re.sub(r"https?://\S+", "<url>", message.lower())
        normalized = re.sub(r"(?:/|\\)[^\s:]+", "<path>", normalized)
        normalized = re.sub(r"\b[0-9a-f]{8,}\b|\b\d+\b", "<n>", normalized)
        normalized = " ".join(normalized.split())[:160]
        parts = [agent_id, code, exception_type, normalized]
    else:
        parts = [agent_id, code]
    digest = hashlib.sha256(dump(parts).encode("utf-8")).hexdigest()[:12]
    return f"{agent_id}:{code}:{digest}"


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def rows(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(query, params).fetchall()]

    def register_project(self, project: Project) -> None:
        now = utc_now()
        config = {"id": project.id, "name": project.name, "order": project.order, "enabled": project.enabled,
                  "sources": project.sources, "stages": [vars(stage) for stage in project.stages],
                  "gate_before": project.gate_before, "options": project.options}
        with self.db:
            self.db.execute("""INSERT INTO projects(id,name,config_path,config_json,enabled,registered_at,updated_at)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                config_path=excluded.config_path, config_json=excluded.config_json, enabled=excluded.enabled,
                updated_at=excluded.updated_at""", (project.id, project.name, project.config_path, dump(config),
                    int(project.enabled), now, now))

    def register_agent(self, name: str, entry: dict[str, Any]) -> None:
        now = utc_now()
        with self.db:
            self.db.execute("""INSERT INTO agents(id,module,class_name,max_attempts,registered_at,updated_at)
                VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET module=excluded.module,
                class_name=excluded.class_name,max_attempts=excluded.max_attempts,updated_at=excluded.updated_at""",
                (name, entry["module"], entry["class"], entry.get("max_attempts", 1), now, now))

    def projects(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM projects ORDER BY json_extract(config_json,'$.order'), id")

    def agents(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM agents ORDER BY id")

    def upsert_item(self, project: Project, source_id: str, source_item_id: str, raw: dict[str, Any],
                    source_name: str = "", event_at: str | None = None) -> Item:
        key = item_id(project.id, source_id, source_item_id)
        now = utc_now()
        with self.db:
            self.db.execute("""INSERT INTO items(id,project_id,source_id,source_item_id,source_name,raw_json,data_json,
                stage,status,created_at,updated_at,stage_entered_at,event_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO NOTHING""", (key, project.id, source_id, source_item_id, source_name, dump(raw),
                "{}", project.stages[0].id, "active", now, now, now, event_at))
        item = self.item(key)
        if item is None:
            raise RuntimeError(f"Could not persist item {key}")
        return item

    def item(self, key: str) -> Item | None:
        rows = self.rows("SELECT * FROM items WHERE id=?", (key,))
        return self._item(rows[0]) if rows else None

    def resolve_item(self, key: str, project_id: str | None = None) -> Item | None:
        direct = self.item(key)
        if direct:
            return direct
        candidates = self.rows("SELECT * FROM items WHERE (source_id || '-' || source_item_id=? OR source_item_id=?)" +
                              (" AND project_id=?" if project_id else ""),
                              (key, key, project_id) if project_id else (key, key))
        if len(candidates) == 1:
            return self._item(candidates[0])
        if len(candidates) > 1:
            raise ValueError(f"Ambiguous item {key}; use project:source:item")
        return None

    def _item(self, row: dict[str, Any]) -> Item:
        row = dict(row)
        row["raw"] = load(row.pop("raw_json"))
        row["data"] = load(row.pop("data_json"))
        return Item(**row)

    def items(self, project_id: str | None = None, stage: str | None = None,
              statuses: tuple[str, ...] | None = None) -> list[Item]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id:
            clauses.append("project_id=?")
            params.append(project_id)
        if stage:
            clauses.append("stage=?")
            params.append(stage)
        if statuses:
            clauses.append("status IN (" + ",".join("?" for _ in statuses) + ")")
            params.extend(statuses)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.rows("SELECT * FROM items" + where + " ORDER BY COALESCE(event_at,created_at),id", tuple(params))
        return [self._item(row) for row in rows]

    def update_item(self, item: Item, *, stage: str | None = None, status: str | None = None,
                    duplicate_of: str | None = None, output_path: str | None = None,
                    failure_code: str | None = None, error_signature: str | None = None,
                    error_stage: str | None = None, previous_stage: str | None = None) -> None:
        now = utc_now()
        current = self.item(item.id)
        if current is None:
            raise RuntimeError(f"Item disappeared: {item.id}")
        new_stage = stage if stage is not None else current.stage
        new_status = status if status is not None else current.status
        entered = now if new_stage != current.stage else current.stage_entered_at
        with self.db:
            self.db.execute("""UPDATE items SET data_json=?,stage=?,status=?,updated_at=?,stage_entered_at=?,
                output_path=COALESCE(?,output_path),duplicate_of=COALESCE(?,duplicate_of),
                failure_code=COALESCE(?,failure_code),last_error_signature=COALESCE(?,last_error_signature),
                last_error_stage=COALESCE(?,last_error_stage),previous_stage=COALESCE(?,previous_stage)
                WHERE id=?""", (dump(item.data), new_stage, new_status, now, entered, output_path, duplicate_of,
                failure_code, error_signature, error_stage, previous_stage, item.id))

    def mark_waiting(self, item: Item) -> None:
        self.update_item(item, status="waiting")

    def mark_duplicate(self, item: Item, canonical_id: str, reason: str) -> None:
        item.data["duplicate_reason"] = reason
        self.update_item(item, status="duplicate", duplicate_of=canonical_id)

    def mark_published(self, item: Item, output_path: str) -> None:
        self.update_item(item, status="published", output_path=output_path)

    def claim_fingerprints(self, item: Item, fingerprints: dict[str, str]) -> str | None:
        with self.db:
            for kind, value in fingerprints.items():
                if not value:
                    continue
                row = self.db.execute("SELECT item_id FROM fingerprints WHERE project_id=? AND kind=? AND value=?",
                                      (item.project_id, kind, value)).fetchone()
                if row and row["item_id"] != item.id:
                    return row["item_id"]
            for kind, value in fingerprints.items():
                if value:
                    self.db.execute("INSERT OR IGNORE INTO fingerprints(project_id,kind,value,item_id) VALUES(?,?,?,?)",
                                    (item.project_id, kind, value, item.id))
        return None

    def start_run(self, project_id: str, stage_id: str, agent_id: str) -> int:
        now = utc_now()
        with self.db:
            cursor = self.db.execute("""INSERT INTO runs(project_id,stage_id,agent_id,started_at,last_heartbeat)
                VALUES(?,?,?,?,?)""", (project_id, stage_id, agent_id, now, now))
        return int(cursor.lastrowid)

    def attempt(self, run_id: int, attempt: int) -> None:
        with self.db:
            self.db.execute("UPDATE runs SET attempts=?,last_heartbeat=? WHERE id=?", (attempt, utc_now(), run_id))

    def finish_run(self, run_id: int, *, processed: int, successful: int, rejected: int, failed_items: int,
                   attempts: int, result: str, error: str | None = None) -> None:
        now = utc_now()
        with self.db:
            self.db.execute("""UPDATE runs SET ended_at=?,last_heartbeat=?,duration_ms=CAST(ROUND(
                (julianday(?) - julianday(started_at))*86400000) AS INTEGER),processed=?,successful=?,rejected=?,
                failed_items=?,attempts=?,result=?,error=? WHERE id=?""", (now, now, now, processed, successful,
                rejected, failed_items, attempts, result, error, run_id))

    def runs(self, latest: bool = False) -> list[dict[str, Any]]:
        if latest:
            return self.rows("""SELECT r.* FROM runs r WHERE r.id IN
                (SELECT MAX(id) FROM runs GROUP BY project_id,stage_id,agent_id) ORDER BY project_id,stage_id""")
        return self.rows("SELECT * FROM runs ORDER BY id DESC")

    def record_error(self, project_id: str, agent_id: str, stage_id: str, run_id: int, code: str,
                     message: str, item: Item | None = None, exception_type: str = "",
                     details: dict[str, Any] | None = None) -> str:
        sig = signature(agent_id, code, exception_type, message)
        now = utc_now()
        with self.db:
            if item and item.last_error_signature == sig and item.status in {"rejected", "failed"}:
                return sig
            existing = self.db.execute("SELECT status FROM bugs WHERE signature=?", (sig,)).fetchone()
            if existing:
                reopened = existing["status"] == "resolved"
                self.db.execute("""UPDATE bugs SET occurrences=occurrences+1,last_seen=?,
                    status=CASE WHEN ? THEN 'open' ELSE status END,
                    status_at=CASE WHEN ? THEN ? ELSE status_at END,
                    status_by=CASE WHEN ? THEN 'system' ELSE status_by END WHERE signature=?""",
                    (now, reopened, reopened, now, reopened, sig))
                if reopened:
                    self.db.execute("INSERT INTO bug_status_history(signature,old_status,new_status,changed_at,changed_by) VALUES(?,?,?,?,?)",
                                    (sig, "resolved", "open", now, "system"))
            else:
                self.db.execute("INSERT INTO bugs(signature,agent_id,code,message,status,first_seen,last_seen,occurrences,status_at,status_by) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (sig, agent_id, code, message, "open", now, now, 1, now, "system"))
            self.db.execute("""INSERT INTO errors(signature,run_id,project_id,agent_id,stage_id,item_id,code,message,details_json,occurred_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""", (sig, run_id, project_id, agent_id, stage_id, item.id if item else None,
                code, message, dump(details or {}), now))
            if item:
                self.db.execute("""INSERT INTO bug_items(signature,item_id,first_seen,last_seen,occurrences)
                    VALUES(?,?,?,?,1) ON CONFLICT(signature,item_id) DO UPDATE SET last_seen=excluded.last_seen,
                    occurrences=bug_items.occurrences+1""", (sig, item.id, now, now))
        return sig

    def errors(self, limit: int = 10) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM errors ORDER BY id DESC LIMIT ?", (limit,))

    def bugs(self, status: str | None = None) -> list[dict[str, Any]]:
        rows = self.rows("SELECT * FROM bugs" + (" WHERE status=?" if status else "") + " ORDER BY last_seen DESC,signature",
                         (status,) if status else ())
        for bug in rows:
            sig = bug["signature"]
            bug["projects"] = [row["project_id"] for row in self.rows(
                "SELECT DISTINCT project_id FROM errors WHERE signature=? ORDER BY project_id", (sig,))]
            bug["items"] = [row["item_id"] for row in self.rows(
                "SELECT item_id FROM bug_items WHERE signature=? ORDER BY item_id", (sig,))]
        return rows

    def set_bug_status(self, sig: str, status: str, by: str) -> bool:
        if status not in {"open", "seen", "resolved"}:
            raise ValueError("Bug status must be open, seen or resolved")
        row = self.db.execute("SELECT status FROM bugs WHERE signature=?", (sig,)).fetchone()
        if not row:
            return False
        if row["status"] == status:
            return True
        now = utc_now()
        with self.db:
            self.db.execute("UPDATE bugs SET status=?,status_at=?,status_by=? WHERE signature=?", (status, now, by, sig))
            self.db.execute("INSERT INTO bug_status_history(signature,old_status,new_status,changed_at,changed_by) VALUES(?,?,?,?,?)",
                            (sig, row["status"], status, now, by))
        return True

    def replay_bug(self, sig: str) -> list[str]:
        rows = self.rows("""SELECT i.id,i.stage,i.status,i.last_error_signature,i.last_error_stage,i.previous_stage
            FROM bug_items b JOIN items i ON i.id=b.item_id WHERE b.signature=? ORDER BY i.id""", (sig,))
        replayed: list[str] = []
        now = utc_now()
        with self.db:
            for row in rows:
                if row["status"] not in {"rejected", "failed"} or row["last_error_signature"] != sig:
                    continue
                target = row["previous_stage"] or row["last_error_stage"] or row["stage"]
                self.db.execute("""UPDATE items SET stage=?,status='active',stage_entered_at=?,updated_at=?,
                    failure_code=NULL,last_error_signature=NULL,last_error_stage=NULL,previous_stage=NULL WHERE id=?""",
                    (target, now, now, row["id"]))
                replayed.append(row["id"])
        return replayed

    def approve(self, item: Item, project: Project, by: str) -> bool:
        if item.approved_at:
            return False
        stage = project.stage(item.stage)
        if not stage or stage.agent != "gate" or item.status not in {"active", "waiting"}:
            raise ValueError(f"Item is not at the human gate: {item.id} ({item.stage}/{item.status})")
        next_stage = project.next_stage(item.stage)
        if not next_stage or next_stage.id != project.gate_before:
            raise ValueError(f"Human gate is not configured correctly for {project.id}")
        now = utc_now()
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO approvals(item_id,project_id,approved_at,approved_by) VALUES(?,?,?,?)",
                            (item.id, project.id, now, by))
            self.db.execute("""UPDATE items SET approved_at=?,approved_by=?,stage=?,status='active',
                stage_entered_at=?,updated_at=? WHERE id=?""", (now, by, next_stage.id, now, now, item.id))
        return True

    def summary(self, project_id: str | None = None) -> dict[str, int]:
        where = " WHERE project_id=?" if project_id else ""
        params = (project_id,) if project_id else ()
        result = {key: 0 for key in ("total", "active", "waiting", "rejected", "duplicate", "failed", "published", "completed")}
        for row in self.rows("SELECT status,COUNT(*) AS n FROM items" + where + " GROUP BY status", params):
            result[row["status"]] = row["n"]
            result["total"] += row["n"]
        return result

    def stage_counts(self, project_id: str) -> dict[str, dict[str, int]]:
        result: dict[str, dict[str, int]] = {}
        for row in self.rows("SELECT stage,status,COUNT(*) AS n FROM items WHERE project_id=? GROUP BY stage,status", (project_id,)):
            result.setdefault(row["stage"], {})[row["status"]] = row["n"]
        return result

    def approvals(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM approvals ORDER BY id DESC")
