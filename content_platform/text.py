"""Deterministic text and URL normalization; no network or model calls."""
from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class PlainHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip += 1
        if tag in {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "blockquote"} and not self.skip:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "blockquote"} and not self.skip:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u200f", "").replace("\u200e", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def html_to_text(value: Any) -> str:
    if not value:
        return ""
    parser = PlainHTML()
    parser.feed(html.unescape(str(value)))
    return clean_text("".join(parser.parts))


def _entity_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_entity_text(part) for part in value)
    if not isinstance(value, dict):
        return ""
    text = str(value.get("text", ""))
    href = value.get("href")
    if value.get("type") == "text_link" and href and text != href:
        return f"{text} ({href})"
    return text


def telegram_text(raw: dict[str, Any]) -> str:
    value = raw.get("text")
    text = _entity_text(value)
    if not text.strip() and raw.get("text_entities"):
        text = _entity_text(raw["text_entities"])
    return clean_text(text)


def strip_footer(text: str) -> str:
    lines = text.splitlines()
    if not lines:
        return text
    last = lines[-1].strip()
    if re.fullmatch(r"(?:🆔\s*)?(?:ID\s*:?\s*|آیدی\s*:?\s*)?@[\w.]+", last, re.IGNORECASE):
        return clean_text("\n".join(lines[:-1]))
    return text


def normalize_for_dedupe(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    value = value.replace("ي", "ی").replace("ك", "ک").replace("ۀ", "هٔ")
    value = value.replace("\u200c", " ").replace("\u200d", " ")
    value = re.sub(r"\s+", " ", value).strip().casefold()
    return value


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_url(value: str) -> str:
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return ""
    host = parts.hostname.lower().removeprefix("www.")
    if parts.port:
        host += f":{parts.port}"
    query = [(key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid"}]
    return urlunsplit((parts.scheme.lower(), host, parts.path.rstrip("/") or "/", urlencode(sorted(query)), ""))


def event_time(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def source_item_id(guid: str, link: str) -> str:
    candidate = guid or link
    if not candidate:
        return ""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", candidate):
        return candidate
    match = re.search(r"/(?:news|story|article)/(\d+)", candidate)
    if match:
        return match.group(1)
    return digest(canonical_url(candidate) or candidate)[:20]


def filename_component(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
        return value
    return digest(value)[:20]
