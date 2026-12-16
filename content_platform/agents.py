"""Built-in agents. Each agent only does its own work; the engine handles logging."""
from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import resolve
from .models import Agent, Context, DiscoveredItem, Item, ItemDuplicate, ItemFailure, ItemRejected, StageFailure
from .text import (canonical_url, clean_text, digest, event_time, filename_component, html_to_text,
                   normalize_for_dedupe, source_item_id, strip_footer, telegram_text)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(element: ET.Element, name: str) -> str:
    for child in element:
        if _local(child.tag) == name:
            return "".join(child.itertext()).strip()
    return ""


def _telegram(source: dict[str, Any], path: Path) -> list[DiscoveredItem]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise ValueError("Telegram export must contain a messages array")
    channel_id = str(data.get("id", source.get("id", "")))
    if not channel_id:
        raise ValueError("Telegram export has no channel id")
    if source.get("id") and str(source["id"]) != channel_id:
        raise ValueError(f"Configured source id {source['id']} does not match channel id {channel_id}")
    channel_name = str(data.get("name", source.get("name", "")))
    items: list[DiscoveredItem] = []
    for message in data["messages"]:
        if not isinstance(message, dict) or message.get("id") is None:
            raise ValueError("Telegram message is missing a valid id")
        items.append(DiscoveredItem(channel_id, str(message["id"]), message, channel_name,
                                    event_time(message.get("date"))))
    return items


def _rss(source: dict[str, Any], path: Path) -> list[DiscoveredItem]:
    root = ET.parse(path).getroot()
    if _local(root.tag) == "rss":
        channel = next((child for child in root if _local(child.tag) == "channel"), None)
        if channel is None:
            raise ValueError("RSS has no channel")
        elements = [child for child in channel if _local(child.tag) == "item"]
        feed_title = _child(channel, "title")
    elif _local(root.tag) == "feed":
        elements = [child for child in root if _local(child.tag) == "entry"]
        feed_title = _child(root, "title")
    else:
        raise ValueError("Not an RSS or Atom feed")
    items: list[DiscoveredItem] = []
    for element in elements:
        raw = { _local(child.tag): "".join(child.itertext()).strip() for child in element if len(child) == 0 }
        for child in element:
            if _local(child.tag) == "link" and child.get("href"):
                raw["link"] = child.get("href")
        link = raw.get("link", "")
        guid = raw.get("guid", raw.get("id", ""))
        key = source_item_id(guid, link)
        if not key:
            key = digest(str(raw))[:20]
        source_id = str(source.get("id", ""))
        if not source_id:
            raise ValueError("RSS source needs an explicit id")
        items.append(DiscoveredItem(source_id, key, raw, str(source.get("name", feed_title)),
                                    event_time(raw.get("pubDate", raw.get("published", raw.get("updated", ""))))))
    return items


class IngestAgent(Agent):
    def discover(self, context: Context) -> list[DiscoveredItem]:
        discovered: list[DiscoveredItem] = []
        for source in context.project.sources:
            path = resolve(context.settings.root, source["path"])
            try:
                if source["type"] == "telegram_export":
                    discovered.extend(_telegram(source, path))
                elif source["type"] in {"rss", "atom"}:
                    discovered.extend(_rss(source, path))
                else:
                    raise ValueError(f"Unsupported source type: {source['type']}")
            except (OSError, ValueError, ET.ParseError) as exc:
                context.source_errors.append({"source": source.get("id", ""), "path": str(path), "error": str(exc)})
        return discovered

    def process(self, item: Item, context: Context) -> str:
        source = context.project.source(item.source_id)
        if source.get("type") == "telegram_export":
            if not telegram_text(item.raw):
                raise ItemRejected("EMPTY_TEXT", "پیام متن ندارد", {"media": bool(item.raw.get("photo") or item.raw.get("file")),
                    "type": item.raw.get("media_type", item.raw.get("type", "message"))})
        elif source.get("type") in {"rss", "atom"}:
            if not any(item.raw.get(key) for key in ("title", "link", "description", "summary", "content")):
                raise ItemRejected("EMPTY_RSS_ITEM", "قلم RSS هیچ عنوان، لینک یا متنی ندارد")
        return "success"


class NormalizeAgent(Agent):
    def process(self, item: Item, context: Context) -> str:
        source = context.project.source(item.source_id)
        if source.get("type") == "telegram_export":
            text = telegram_text(item.raw)
            if context.project.options.get("strip_channel_footer", False):
                text = strip_footer(text)
            item.data["text"] = text
            item.data["channel_name"] = item.source_name
            return "success"
        if source.get("type") in {"rss", "atom"}:
            title = html_to_text(item.raw.get("title", ""))
            body = html_to_text(item.raw.get("description", item.raw.get("summary", item.raw.get("content", ""))))
            item.data.update({"title": title, "body": body, "url": str(item.raw.get("link", "")).strip(),
                              "source_date": item.raw.get("pubDate", item.raw.get("published", item.raw.get("updated", "")))})
            return "success"
        raise ItemFailure("UNSUPPORTED_SOURCE", f"Unsupported source type: {source.get('type')}")


def _forward_origin(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("name", value.get("title", value.get("id", "")))).strip()
    return ""


class ValidateAgent(Agent):
    def process(self, item: Item, context: Context) -> str:
        source = context.project.source(item.source_id)
        if source.get("type") == "telegram_export":
            forwarded = _forward_origin(item.raw.get("forwarded_from"))
            origin = forwarded or item.source_name
            allowed = {normalize_for_dedupe(str(x)) for x in context.project.options.get("allowed_references", [])}
            allowed_ids = {str(x) for x in context.project.options.get("allowed_source_ids", [])}
            valid = normalize_for_dedupe(origin) in allowed
            if not forwarded and item.source_id in allowed_ids:
                valid = True
            item.data["origin"] = origin
            item.data["forwarded"] = bool(forwarded)
            if not valid:
                raise ItemRejected("UNTRUSTED_SOURCE", "مرجع پیام معتبر نیست", {"origin": origin, "forwarded": bool(forwarded)})
            return "success"
        if source.get("type") in {"rss", "atom"}:
            title = item.data.get("title", "")
            url = item.data.get("url", "")
            if len(title) < int(context.project.options.get("min_title_length", 5)):
                raise ItemRejected("SHORT_TITLE", "عنوان خبر کوتاه یا خالی است")
            if not canonical_url(url):
                raise ItemRejected("INVALID_URL", "لینک خبر معتبر نیست", {"url": url})
            allowed_domains = source.get("allowed_domains", [])
            if allowed_domains:
                host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
                if not any(host == domain.lower().removeprefix("www.") or host.endswith("." + domain.lower().removeprefix("www."))
                           for domain in allowed_domains):
                    raise ItemRejected("UNTRUSTED_DOMAIN", "دامنهٔ لینک خبر با منبع تنظیم‌شده سازگار نیست", {"host": host})
            return "success"
        raise ItemFailure("UNSUPPORTED_SOURCE", f"Unsupported source type: {source.get('type')}")


class DedupeAgent(Agent):
    def process(self, item: Item, context: Context) -> str:
        source = context.project.source(item.source_id)
        keys = context.project.options.get("dedupe_keys", [])
        fingerprints: dict[str, str] = {}
        if "text" in keys:
            text = normalize_for_dedupe(strip_footer(item.data.get("text", "")))
            if text:
                fingerprints["text"] = digest(text)
        if "url" in keys:
            url = canonical_url(item.data.get("url", ""))
            if url:
                fingerprints["url"] = digest(url)
        if "title_body" in keys:
            title = normalize_for_dedupe(item.data.get("title", ""))
            body = normalize_for_dedupe(item.data.get("body", ""))
            if len(title) >= 12:
                fingerprints["title_body"] = digest(title + "\n" + body[:160])
        if not fingerprints:
            return "success"
        item.data["fingerprints"] = fingerprints
        canonical = context.claim_fingerprints(item, fingerprints)
        if canonical:
            raise ItemDuplicate(canonical, "same " + ", ".join(fingerprints.keys()))
        return "success"


class ComposeAgent(Agent):
    def process(self, item: Item, context: Context) -> str:
        style = context.project.options.get("compose_style", "telegram")
        if style == "telegram":
            final = clean_text(item.data.get("text", ""))
        elif style == "site":
            title = clean_text(item.data.get("title", ""))
            body = clean_text(item.data.get("body", ""))
            url = clean_text(item.data.get("url", ""))
            parts = [title]
            if body and normalize_for_dedupe(body) != normalize_for_dedupe(title):
                parts.append(body)
            if url and context.project.options.get("include_source_link", True) and url not in body:
                parts.append(url)
            final = "\n\n".join(part for part in parts if part)
        else:
            raise ItemFailure("UNKNOWN_COMPOSE_STYLE", f"Unknown compose style: {style}")
        if not final:
            raise ItemFailure("EMPTY_FINAL_TEXT", "متن نهایی خالی است")
        item.data["final_text"] = final
        return "success"


class GateAgent(Agent):
    def process(self, item: Item, context: Context) -> str:
        return "success" if item.approved_at else "waiting"


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    if path.exists():
        if path.read_bytes() == data:
            return
        raise ItemFailure("OUTPUT_CONFLICT", "فایل خروجی با همین شناسه محتوای متفاوت دارد", {"path": str(path)})
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


class PublishAgent(Agent):
    def process(self, item: Item, context: Context) -> str:
        if not item.approved_at:
            return "waiting"
        final = item.data.get("final_text", "")
        if not final:
            raise ItemFailure("EMPTY_FINAL_TEXT", "متن نهایی خالی است")
        name = f"{filename_component(item.source_id)}-{filename_component(item.source_item_id)}.txt"
        relative = Path(context.project.id) / name
        _atomic_write(context.settings.output / relative, final)
        item.data["output_relative"] = relative.as_posix()
        return "success"
