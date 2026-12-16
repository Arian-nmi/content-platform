"""Explicit online snapshot refresh; never called by normal execution."""
from __future__ import annotations

import hashlib
import json
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import resolve
from .models import Project, Settings, utc_now


def _download(url: str, gateway: bool = False) -> bytes:
    target = "https://r.jina.ai/" + url if gateway else url
    headers = {"User-Agent": "ContentPlatform/1.0", "Accept": "application/xml,text/xml,*/*"}
    if gateway:
        headers["X-Respond-With"] = "html"
    request = urllib.request.Request(target, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        return response.read()


def refresh(settings: Settings, projects: dict[str, Project], source_filter: str | None = None) -> list[dict]:
    manifest_path = settings.root / "sources" / "sites" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else []
    records = {entry["id"]: entry for entry in manifest}
    results = []
    for project in projects.values():
        for source in project.sources:
            if source.get("type") not in {"rss", "atom"} or not source.get("url"):
                continue
            if source_filter and source["id"] != source_filter:
                continue
            url = source["url"]
            data = None
            method = "direct"
            errors = []
            for gateway in (False, True):
                try:
                    data = _download(url, gateway=gateway)
                    root = ET.fromstring(data)
                    channel = root.find("channel")
                    count = len(channel.findall("item")) if channel is not None else len([x for x in root if x.tag.endswith("entry")])
                    if not count:
                        raise ValueError("feed contains no items")
                    method = "Jina Reader raw HTML/XML mode; original RSS XML bytes saved without modification" if gateway else "direct"
                    break
                except Exception as exc:
                    errors.append(str(exc))
            if data is None or not method or (errors and method == "direct"):
                raise RuntimeError(f"Could not refresh {source['id']}: {'; '.join(errors)}")
            path = resolve(settings.root, source["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_bytes(data)
            temporary.replace(path)
            channel = ET.fromstring(data).find("channel")
            record = {"id": source["id"], "url": url, "gateway": "https://r.jina.ai/" + url if method.startswith("Jina") else None,
                      "retrieval": method, "retrieved_at_utc": utc_now(), "file": str(path.relative_to(settings.root)),
                      "sha256": hashlib.sha256(data).hexdigest(), "items": count,
                      "title": channel.findtext("title") if channel is not None else "", 
                      "last_build_date": channel.findtext("lastBuildDate") if channel is not None else ""}
            records[source["id"]] = record
            results.append(record)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(list(records.values()), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return results
