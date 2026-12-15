"""
HKPRO Training (hkpro-training.com) Phoenix course watcher.

HKPRO sells its operator courses as products in a Squarespace store at
https://www.hkpro-training.com/courses. This module reads that store and
reports Phoenix/Arizona courses that are either:

  * newly listed (a listing we have never seen before), or
  * re-opened (previously marked sold out, now available).

State lives in ``hkpro_seen.json`` next to this file. Standard library only.
"""

from __future__ import annotations

import html as ihtml
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://www.hkpro-training.com"
URL = f"{BASE}/courses"
JSON_URL = f"{URL}?format=json"
STATE_FILE = Path(__file__).resolve().parent / "hkpro_seen.json"
FETCH_ATTEMPTS = 3

# What counts as a "Phoenix" course. Matched against title and URL slug.
LOCATION_RE = re.compile(r"phoenix|arizona|\baz\b|scottsdale|mesa\b", re.I)

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/124.0 Safari/537.36"),
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=45) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _clean_title(title: str) -> str:
    title = ihtml.unescape(re.sub(r"<[^>]+>", " ", title or ""))
    title = re.sub(r"\s+", " ", title).strip()
    return title.rstrip("!").strip()


def _is_sold_out_item(item: dict) -> bool:
    """Squarespace product JSON: sold out when no variant has stock."""
    sc = item.get("structuredContent") or {}
    variants = sc.get("variants") or item.get("variants") or []
    if not variants:
        return False
    for v in variants:
        if v.get("unlimited"):
            return False
        stock = v.get("qtyInStock")
        if stock is None:
            stock = (v.get("stock") or {}).get("quantity")
        if stock is None or stock > 0:
            return False
    return True


def parse_json(text: str) -> list[dict]:
    data = json.loads(text)
    items = data.get("items") or []
    courses = []
    for item in items:
        title = _clean_title(item.get("title", ""))
        url = item.get("fullUrl") or ""
        if url.startswith("/"):
            url = BASE + url
        if title:
            courses.append({"title": title, "url": url,
                            "sold_out": _is_sold_out_item(item)})
    return courses


def parse_html(text: str) -> list[dict]:
    """Fallback: scrape product links from the store grid HTML."""
    courses: dict[str, dict] = {}
    links = list(re.finditer(r'href="(/courses/p/[^"#?]+)"', text))
    for i, m in enumerate(links):
        slug_path = m.group(1)
        end = links[i + 1].start() if i + 1 < len(links) else m.end() + 4000
        chunk = text[m.start():end]
        t = re.search(r'class="[^"]*(?:grid-title|product-title)[^"]*"[^>]*>'
                      r'(.*?)</', chunk, re.S)
        if t:
            title = _clean_title(t.group(1))
        else:
            title = slug_path.rsplit("/", 1)[-1].replace("-", " ").upper()
        sold_out = bool(re.search(r"sold[\s-]*out", chunk, re.I))
        entry = courses.setdefault(slug_path, {"title": title,
                                               "url": BASE + slug_path,
                                               "sold_out": False})
        entry["sold_out"] = entry["sold_out"] or sold_out
        if t:
            entry["title"] = title
    return list(courses.values())


def fetch_courses() -> list[dict] | None:
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        courses: list[dict] = []
        try:
            try:
                courses = parse_json(_get(JSON_URL))
            except (ValueError, KeyError):
                courses = []
            if not courses:
                courses = parse_html(_get(URL))
        except Exception as exc:  # noqa: BLE001
            print(f"HKPRO fetch attempt {attempt}/{FETCH_ATTEMPTS} failed: "
                  f"{exc}", file=sys.stderr)
        if courses:
            return courses
        if attempt < FETCH_ATTEMPTS:
            time.sleep(2 ** attempt)
    return None


def _key(course: dict) -> str:
    return course["url"] or course["title"]


def is_target(course: dict) -> bool:
    return bool(LOCATION_RE.search(course["title"] + " " + course["url"]))


def diff(previous: dict, current: list[dict]) -> list[dict]:
    """Return alert entries for new or re-opened target courses."""
    alerts = []
    for c in current:
        if not is_target(c):
            continue
        old = previous.get(_key(c))
        if old is None:
            alerts.append({**c, "reason": "new listing"})
        elif old.get("sold_out") and not c["sold_out"]:
            alerts.append({**c, "reason": "spots opened up"})
    return alerts


def load_state() -> dict | None:
    if not STATE_FILE.exists():
        return None
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data.get("courses", {})
    except (json.JSONDecodeError, OSError, AttributeError):
        return {}


def save_state(current: list[dict]) -> None:
    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": URL,
        "courses": {_key(c): {"title": c["title"], "sold_out": c["sold_out"]}
                    for c in current},
    }
    STATE_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False)
                          + "\n", encoding="utf-8")


def build_email(alerts: list[dict]) -> tuple[str, str, str]:
    n = len(alerts)
    subject = f"[HKPRO Training] Phoenix course alert ({n})"
    def line(a):
        status = "SOLD OUT" if a["sold_out"] else "available"
        return f"{a['title']} — {a['reason']}, {status}"
    text = ("HKPRO Training has a Phoenix-area course update:\n\n"
            + "\n".join(f"  • {line(a)}\n    {a['url']}" for a in alerts)
            + f"\n\nAll courses: {URL}\n\n— Automated monitor")
    items = "".join(
        f'<li><a href="{ihtml.escape(a["url"])}">{ihtml.escape(a["title"])}'
        f"</a> — {ihtml.escape(a['reason'])}, "
        f"<strong>{'SOLD OUT' if a['sold_out'] else 'available'}</strong></li>"
        for a in alerts)
    html_body = (f"<p><strong>HKPRO Training</strong> has a Phoenix-area "
                 f"course update:</p><ul>{items}</ul>"
                 f'<p><a href="{URL}">All courses &rarr;</a></p>'
                 f'<p style="color:#888">— Automated monitor</p>')
    return subject, text, html_body


def check(send) -> int:
    """Run one HKPRO check. ``send(subject, text, html)`` sends mail."""
    current = fetch_courses()
    if not current:
        print(f"WARNING: no HKPRO courses parsed from {URL}; leaving state "
              f"untouched.", file=sys.stderr)
        return 0
    previous = load_state()
    targets = [c for c in current if is_target(c)]
    print(f"HKPRO: parsed {len(current)} listing(s), "
          f"{len(targets)} Phoenix-area.")
    if previous is None:
        print("HKPRO: first run — seeding state without emailing.")
        save_state(current)
        return 0
    alerts = diff(previous, current)
    if alerts:
        try:
            send(*build_email(alerts))
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR: failed to send HKPRO email: {exc}", file=sys.stderr)
            return 1  # keep old state so the alert is retried next run
        print(f"HKPRO: sent alert for {len(alerts)} course(s).")
    else:
        print("HKPRO: no new or re-opened Phoenix courses.")
    save_state(current)
    return 0
