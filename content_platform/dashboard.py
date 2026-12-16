"""Generate a self-contained Persian dashboard from SQLite only."""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import parse_time, utc_now
from .store import Store, load

STATUS = {"active": "فعال", "waiting": "منتظر تأیید", "rejected": "ردشده", "duplicate": "تکراری",
          "failed": "شکست‌خورده", "published": "منتشرشده", "completed": "تکمیل‌شده", "running": "در حال اجرا",
          "success": "موفق", "partial": "نیمه‌موفق", "open": "باز", "seen": "دیده‌شده", "resolved": "برطرف‌شده"}


def display_time(value: str | None, timezone_name: str = "Asia/Tehran") -> str:
    parsed = parse_time(value)
    if not parsed:
        return "—"
    try:
        parsed = parsed.astimezone(ZoneInfo(timezone_name))
    except (ZoneInfoNotFoundError, ValueError):
        parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime("%Y-%m-%d %H:%M:%S %z")


def age_minutes(value: str | None) -> float:
    parsed = parse_time(value)
    return (datetime.now(timezone.utc) - parsed).total_seconds() / 60 if parsed else 0


def snapshot(store: Store, timezone_name: str = "Asia/Tehran", stuck_after: int = 60) -> dict[str, Any]:
    projects = []
    for row in store.projects():
        config = load(row["config_json"])
        counts = store.summary(row["id"])
        stage_counts = store.stage_counts(row["id"])
        stages = []
        for stage in config.get("stages", []):
            stage_id = stage["id"]
            state = stage_counts.get(stage_id, {})
            stages.append({"id": stage_id, "agent": stage["agent"], "active": state.get("active", 0),
                           "waiting": state.get("waiting", 0), "rejected": state.get("rejected", 0),
                           "duplicate": state.get("duplicate", 0), "failed": state.get("failed", 0),
                           "published": state.get("published", 0), "completed": state.get("completed", 0)})
        projects.append({"id": row["id"], "name": row["name"], "enabled": bool(row["enabled"]),
                         "counts": counts, "stages": stages})
    runs = store.runs(latest=True)
    running = [run for run in store.runs() if run["ended_at"] is None]
    stuck_items = []
    for item in store.items(statuses=("active", "waiting")):
        age = age_minutes(item.stage_entered_at)
        if item.status == "waiting" or age > stuck_after:
            stuck_items.append({"id": item.id, "project": item.project_id, "stage": item.stage,
                                "status": item.status, "since": item.stage_entered_at, "age_minutes": round(age, 1)})
    return {"generated_at": utc_now(), "timezone": timezone_name, "stuck_after_minutes": stuck_after,
            "projects": projects, "agents": store.agents(), "last_runs": runs, "running": running,
            "errors": store.errors(10), "bugs": store.bugs(), "stuck_items": stuck_items,
            "stuck_runs": [{**run, "age_minutes": round(age_minutes(run["started_at"]), 1)} for run in running],
            "approvals": store.approvals()[:10]}


def esc(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    if isinstance(value, list):
        return html.escape("، ".join(str(item) for item in value)) if value else "—"
    return html.escape(str(value))


def status(value: str) -> str:
    return STATUS.get(value, value)


def table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{esc(header)}</th>" for header in headers)
    body = "".join("<tr>" + "".join(f"<td>{esc(value)}</td>" for value in row) + "</tr>" for row in rows)
    if not body:
        body = f'<tr><td colspan="{len(headers)}" class="empty">هنوز داده‌ای ثبت نشده است.</td></tr>'
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def render(data: dict[str, Any]) -> str:
    tz = data["timezone"]
    t = lambda value: display_time(value, tz)
    projects = table(["پروژه", "کل", "فعال", "منتظر تأیید", "منتشرشده", "ردشده", "تکراری", "شکست قلم"],
                     [[p["name"], p["counts"]["total"], p["counts"]["active"], p["counts"]["waiting"],
                       p["counts"]["published"], p["counts"]["rejected"], p["counts"]["duplicate"], p["counts"]["failed"]]
                      for p in data["projects"]])
    stage_tables = "".join(f'<h3>{esc(p["name"])}</h3>' + table(
        ["مرحله", "ایجنت", "فعال", "منتظر", "منتشرشده", "ردشده", "تکراری", "شکست"],
        [[s["id"], s["agent"], s["active"], s["waiting"], s["published"], s["rejected"], s["duplicate"], s["failed"]]
         for s in p["stages"]]) for p in data["projects"])
    if not stage_tables:
        stage_tables = '<p class="empty">هنوز پروژه‌ای ثبت نشده است.</p>'
    agents = table(["ایجنت", "ماژول", "کلاس", "سقف تلاش"],
                   [[a["id"], a["module"], a["class_name"], a["max_attempts"]] for a in data["agents"]])
    running = table(["پروژه", "ایجنت", "مرحله", "شروع", "عمر (دقیقه)", "تلاش"],
                    [[r["project_id"], r["agent_id"], r["stage_id"], t(r["started_at"]), r["age_minutes"], r["attempts"]]
                     for r in data["stuck_runs"]])
    runs = table(["پروژه", "ایجنت", "مرحله", "شروع", "پایان", "مدت (ms)", "اقلام", "موفق", "رد", "شکست قلم", "تلاش", "نتیجه"],
                 [[r["project_id"], r["agent_id"], r["stage_id"], t(r["started_at"]), t(r["ended_at"]), r["duration_ms"],
                   r["processed"], r["successful"], r["rejected"], r["failed_items"], r["attempts"], status(r["result"])]
                  for r in data["last_runs"]])
    errors = table(["زمان", "ایجنت", "پروژه", "مرحله", "قلم", "کد", "پیام"],
                   [[t(e["occurred_at"]), e["agent_id"], e["project_id"], e["stage_id"], e["item_id"], e["code"], e["message"]]
                    for e in data["errors"]])
    bugs = table(["امضا", "ایجنت", "پروژه‌ها", "تکرار", "اقلام درگیر", "آخرین وقوع", "وضعیت"],
                 [[b["signature"], b["agent_id"], b["projects"], b["occurrences"], b["items"], t(b["last_seen"]), status(b["status"])]
                  for b in data["bugs"]])
    stuck = table(["قلم", "پروژه", "مرحله", "وضعیت", "از", "عمر (دقیقه)"],
                  [[i["id"], i["project"], i["stage"], status(i["status"]), t(i["since"]), i["age_minutes"]]
                   for i in data["stuck_items"]])
    approvals = table(["قلم", "پروژه", "زمان", "تأییدکننده"],
                      [[a["item_id"], a["project_id"], t(a["approved_at"]), a["approved_by"]] for a in data["approvals"]])
    data_json = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f'''<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>داشبورد سکوی محتوا</title><style>
:root{{color-scheme:light;--ink:#17212b;--muted:#526476;--line:#dce3ea;--bg:#f4f7fa;--accent:#0f766e;--card:#fff}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.75 Tahoma,Arial,sans-serif}}main{{max-width:1280px;margin:auto;padding:28px 18px 60px}}
header{{background:#102a43;color:white;padding:24px;border-radius:14px}}h1{{margin:0;font-size:27px}}h2{{margin:0 0 12px;font-size:19px}}h3{{margin:18px 0 8px;font-size:16px}}p{{margin:6px 0}}.muted{{color:var(--muted)}}header .muted{{color:#dce8f3}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:18px 0}}.metric{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:13px}}.metric strong{{display:block;font-size:25px;color:var(--accent)}}section{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin:15px 0}}.table-wrap{{overflow:auto}}table{{width:100%;border-collapse:collapse;min-width:620px}}th,td{{padding:9px 8px;text-align:right;border-bottom:1px solid var(--line);vertical-align:top}}th{{background:#eef4f8;white-space:nowrap}}td{{font-size:13px}}.empty{{color:var(--muted);text-align:center}}code{{direction:ltr;unicode-bidi:isolate}}footer{{color:var(--muted);margin-top:20px}}@media print{{body{{background:white}}section{{break-inside:avoid}}}}
</style></head><body><main>
<header><h1>داشبورد سکوی محتوا</h1><p class="muted">گزارش محلی و خودبسنده؛ داده فقط از انبار SQLite خوانده می‌شود.</p><p class="muted">تولید: <span dir="ltr">{esc(t(data['generated_at']))}</span> · آستانهٔ گیرکردن قلم: {data['stuck_after_minutes']} دقیقه</p></header>
<div class="grid"><div class="metric">پروژه‌ها<strong>{len(data['projects'])}</strong></div><div class="metric">ایجنت‌ها<strong>{len(data['agents'])}</strong></div><div class="metric">اجراهای ناتمام<strong>{len(data['running'])}</strong></div><div class="metric">باگ‌های باز<strong>{sum(b['status']=='open' for b in data['bugs'])}</strong></div></div>
<section><h2>۱. در این لحظه چه چیزی در حال اجراست؟</h2>{running}</section>
<section><h2>۲. آخرین اجرای هر ترکیب پروژه، مرحله و ایجنت</h2>{runs}</section>
<section><h2>۳. شمار قلم‌ها و مراحل هر پروژه</h2>{projects}{stage_tables}</section>
<section><h2>۴. ده خطای آخر</h2>{errors}</section>
<section><h2>۵. چه چیزی گیر کرده؟</h2><p class="muted">قلم‌های منتظر تأیید همیشه نشان داده می‌شوند؛ قلم‌های فعال قدیمی‌تر از آستانه و اجراهای ناتمام هم در این بخش‌اند.</p>{stuck}</section>
<section><h2>۶. دفتر باگ</h2>{bugs}</section>
<section><h2>ایجنت‌های ثبت‌شده</h2>{agents}</section>
<section><h2>تأییدهای انسانی اخیر</h2>{approvals}</section>
<footer>این فایل بدون سرور و بدون منابع بیرونی باز می‌شود. برای تازه‌کردن گزارش، دستور داشبورد را دوباره اجرا کنید.</footer>
<script type="application/json" id="dashboard-data">{data_json}</script>
</main></body></html>'''


def generate(store: Store, output: Path, timezone_name: str = "Asia/Tehran", stuck_after: int = 60) -> Path:
    data = snapshot(store, timezone_name, stuck_after)
    output.mkdir(parents=True, exist_ok=True)
    path = output / "dashboard.html"
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(render(data), encoding="utf-8")
    temporary.replace(path)
    return path