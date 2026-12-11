"""Recipient cooldown, IST send window and simple JSON send queue."""
import json
import os
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def _parse_ts(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(timezone.utc)


def recipient_log(history: dict) -> dict:
    log: dict = {}
    for d in (history or {}).get("contacted_details", []) or []:
        if not isinstance(d, dict):
            continue
        email = d.get("email")
        if not isinstance(email, str) or not email.strip():
            continue
        ts = _parse_ts(d.get("timestamp"))
        if ts is None:
            continue
        log.setdefault(email.strip().lower(), []).append({
            "ts": ts, "thread_id": d.get("thread_id"),
            "message_id": d.get("message_id"), "kind": d.get("kind") or "new"})
    for entries in log.values():
        entries.sort(key=lambda e: e["ts"])
    return log


def decide_recipient(email, log, now, cooldown_days):
    entries = log.get((email or "").strip().lower())
    if not entries:
        return "new", None
    window = timedelta(days=cooldown_days)
    if now - entries[-1]["ts"] >= window:
        return "new", None
    if any(e["kind"] == "reengage" and now - e["ts"] < window for e in entries):
        return "skip", None
    with_thread = [e for e in entries if e.get("thread_id")]
    if not with_thread:
        return "skip", None
    return "reengage", with_thread[-1]


def in_send_window(now_utc, window=(9, 20)) -> bool:
    return window[0] <= now_utc.astimezone(IST).hour < window[1]


def queue_load(path) -> list:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def queue_save(path, items) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
