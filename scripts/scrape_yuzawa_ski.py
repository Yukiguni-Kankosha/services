#!/usr/bin/env python3
"""
Fetches https://www.e-yuzawa.gr.jp/ski-print/ and writes ski/yuzawa_snow.json
using only Python standard library modules (no pip install, no Google OAuth).

The frontend (ski/index.html) treats yuzawa_snow.json as a read-only fallback
behind the manual Google Sheet Alerts tab, so any front-desk override always wins.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from pathlib import Path

URL = "https://www.e-yuzawa.gr.jp/ski-print/"
OUT_PATH = Path("ski/yuzawa_snow.json")
JST = timezone(timedelta(hours=9))

# Map Japanese resort names on e-yuzawa.gr.jp/ski-print/ to Resort_Code keys
RESORT_MAP = [
    ("湯沢高原", "YUZAWA_KOGEN"),
    ("GALA湯沢", "GALA"),
    ("苗場", "NAEBA"),
    ("かぐら", "KAGURA"),
    ("神立", "KANDATSU"),
    ("NASPA", "NASPA"),
    ("岩原", "IWAPPARA"),
    ("湯沢中里", "NAKAZATO"),
    ("湯沢パーク", "YUZAWA_PARK"),
    ("中里スノーウッド", "SNOWWOOD"),
    ("一本杉", "IPPONSUGI"),
]


class TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_tr = False
        self.in_cell = False
        self.rows: list[list[str]] = []
        self.current_row: list[str] = []
        self.current_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "tr":
            self.in_tr = True
            self.current_row = []
        elif tag in ("td", "th") and self.in_tr:
            self.in_cell = True
            self.current_cell = []
        elif tag == "br" and self.in_cell:
            self.current_cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self.in_cell:
            text = re.sub(r"\s+", " ", "".join(self.current_cell)).strip()
            self.current_row.append(text)
            self.in_cell = False
        elif tag == "tr" and self.in_tr:
            if self.current_row:
                self.rows.append(self.current_row)
            self.in_tr = False

    def handle_data(self, data: str) -> None:
        if self.in_cell:
            self.current_cell.append(data)


def parse_jst_timestamp(text: str) -> str:
    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2})時(\d{1,2})分", text)
    if not m:
        return ""
    y, mo, d, hh, mi = (int(x) for x in m.groups())
    return f"{y:04d}-{mo:02d}-{d:02d} {hh:02d}:{mi:02d}"


def infer_status(raw_status: str, note: str) -> str:
    s = raw_status or ""
    n = note or ""
    # Sudden inspection / all-day suspension takes highest priority
    if any(k in n for k in ("本日営業休止", "終日休止", "設備点検作業")):
        return "closed"
    if ("滑走可" in s or "一部滑走" in s or "全面滑走" in s
            or "一部可能" in s or "全面可能" in s
            or ("可能" in s and "不可能" not in s)):
        return "open"
    if "観光営業" in n and "オープン前" in s:
        return "sight"
    if any(k in s for k in ("延期", "見合わせ", "営業休止", "休止")) or any(k in n for k in ("延期", "見合わせ", "営業休止", "雪不足")):
        return "delayed"
    if "オープン前" in s:
        if any(k in n for k in ("積雪状況次第", "オープン予定", "営業予定")):
            return "delayed"
        return ""
    return ""


def trim_note(text: str, limit: int = 400) -> str:
    """Trim long notices cleanly at the last sentence boundary before limit."""
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    last_period = cut.rfind("。")
    if last_period >= limit // 2:
        return cut[:last_period + 1]
    last_space = cut.rfind(" ")
    if last_space >= limit // 2:
        return cut[:last_space].rstrip() + "…"
    return cut.rstrip() + "…"

def main() -> int:
    req = urllib.request.Request(
        URL,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Safari/537.36"
            )
        },
    )
    html = ""
    last_err = None
    for attempt in range(1, 3):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="replace")
            break
        except Exception as err:
            last_err = err
            print(f"Fetch attempt {attempt}/3 failed: {err}", file=sys.stderr)
            if attempt < 3:
                time.sleep(attempt * 5)
    if not html:
        print(f"ERROR: Could not fetch {URL} after 3 attempts: {last_err}", file=sys.stderr)
        return 1

    parser = TableParser()
    parser.feed(html)

    resorts: dict[str, dict] = {}
    for row in parser.rows:
        if len(row) < 6:
            continue
        first_col = row[0]
        code = next((c for kw, c in RESORT_MAP if kw in first_col), None)
        if not code:
            continue

        updated = parse_jst_timestamp(first_col)
        snow_raw = row[2].strip() if len(row) > 2 else ""
        snow = f"{snow_raw}cm" if snow_raw.isdigit() else ""
        temp_raw = row[3].strip() if len(row) > 3 else ""
        raw_status = row[4].strip() if len(row) > 4 else ""
        note_jp = row[5].strip() if len(row) > 5 else ""
        status = infer_status(raw_status, note_jp)

        entry = {
            "status": status,
            "raw_status": raw_status,
            "snow": snow,
            "temp_c": temp_raw,
            "updated": updated,
            "note_jp": trim_note(note_jp, 400),
        }

        # Kagura has two rows (Mitsumata & Tashiro): prefer whichever has snow depth or newer timestamp
        if code in resorts:
            existing = resorts[code]
            if not existing["snow"] and entry["snow"]:
                resorts[code] = entry
            elif entry["updated"] > existing["updated"] and not existing["snow"]:
                resorts[code] = entry
        else:
            resorts[code] = entry

    if not resorts:
        print("ERROR: No resort rows parsed from e-yuzawa.gr.jp/ski-print/ — keeping existing JSON.", file=sys.stderr)
        return 1

    payload = {
        "source": URL,
        "fetched_at": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "resorts": resorts,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(resorts)} resorts to {OUT_PATH}")
    for c, e in resorts.items():
        print(f"  {c}: status={e['status']!r} raw={e['raw_status']!r} snow={e['snow']!r} updated={e['updated']!r}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
