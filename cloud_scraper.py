"""Cloud scraper for GitHub Actions: reads MAPLE_COOKIE secret and updates high_price_data.json."""

from __future__ import annotations

import json
import os
import statistics
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BASE_URL = "https://play.szg08.com"
DATA_PATH = Path(__file__).resolve().parent / "high_price_data.json"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)
HIGH_PRICE_DEFAULT_QUERIES = [
    "殘暴炎魔", "日之鏢", "臉飾", "技能書", "祝福卷軸", "項鍊", "詛咒卷軸", "腰帶",
    "拉圖斯的祕寶", "古老思念之戒", "椎茸", "異界靈魂", "狗鼻", "貓頭鷹", "蝴蝶領結", "發條鐘",
]


def classify_item(name: str) -> tuple[str, str]:
    if "殘暴炎魔" in name:
        return "BOSS系列", "炎魔"
    if "拉圖斯" in name:
        return "BOSS系列", "拉圖斯"
    if "椎茸" in name:
        return "BOSS系列", "椎茸"
    if "古老思念之戒" in name:
        return "BOSS系列", "思念之戒"
    if "異界靈魂" in name or "狗鼻" in name:
        return "稀有飾品", "臉飾"
    if "貓頭鷹" in name:
        return "稀有飾品", "眼飾"
    if "蝴蝶領結" in name:
        return "稀有飾品", "墜飾"
    if "發條鐘" in name:
        return "稀有飾品", "肩章"
    if "祝福卷軸" in name or "詛咒卷軸" in name:
        return "特殊卷軸", "祝福/詛咒"
    if "臉飾" in name:
        return "臉飾卷軸", "臉飾"
    if "項鍊" in name:
        return "項鍊卷軸", "項鍊"
    if "腰帶" in name:
        return "腰帶卷軸", "腰帶"
    if "日之鏢" in name:
        return "高價飛鏢", "飛鏢"
    if "技能書" in name:
        job_tag = "其他職業"
        if name.startswith("[") and "]" in name:
            job_tag = name[1:name.index("]")]
        return "職業技能書", job_tag
    return "其他高價", "其他"


def parse_cookie_secret(raw: str) -> tuple[str, str]:
    raw = raw.strip()
    if not raw:
        raise RuntimeError("MAPLE_COOKIE secret 未設定。")
    if raw.startswith("{"):
        data = json.loads(raw)
        cookie = str(data.get("cookie") or "").strip()
        cid = str(data.get("characterId") or "").strip()
        if not cookie:
            raise RuntimeError("MAPLE_COOKIE JSON 中缺少 cookie 欄位。")
        return cookie, cid
    return raw, ""


def http_json(path: str, cookie: str, method: str = "GET", payload: dict[str, Any] | None = None, extra_headers: dict[str, str] | None = None) -> dict[str, Any]:
    headers = {
        "Cookie": cookie,
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        "Origin": BASE_URL,
        "Referer": f"{BASE_URL}/game/",
    }
    if extra_headers:
        headers.update(extra_headers)
    data_bytes = None
    if payload is not None:
        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    for attempt in range(3):
        req = urllib.request.Request(f"{BASE_URL}{path}", data=data_bytes, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            if exc.code in (401, 403):
                raise RuntimeError(f"Cookie 已過期，請更新 GitHub Secret MAPLE_COOKIE (HTTP {exc.code})") from exc
            if exc.code == 429 and attempt < 2:
                time.sleep(62)
                continue
            raise RuntimeError(f"HTTP {exc.code} on {path}: {body}") from exc
        except (TimeoutError, urllib.error.URLError, ConnectionError, OSError):
            if attempt < 2:
                time.sleep(2.0)
                continue
            raise
    raise RuntimeError(f"Request failed on {path}")


def main() -> int:
    cookie, cid = parse_cookie_secret(os.environ.get("MAPLE_COOKIE", ""))
    v_json = http_json("/api/version", cookie)
    version = str(v_json.get("version") or v_json.get("gameVersion") or v_json.get("hash") or "")
    if not cid:
        acc = http_json("/api/account", cookie)
        cid = str(
            acc.get("activeCharacterId")
            or acc.get("characterId")
            or (acc.get("character") or {}).get("id")
            or ((acc.get("characters") or [{}])[0] or {}).get("id")
            or ""
        )
    headers = {"x-game-api": "1"}
    if version:
        headers["x-game-version"] = version

    def search_page(q: str, page_idx: int, price_desc: bool = False) -> dict[str, Any]:
        return http_json(
            "/api/game",
            cookie,
            method="POST",
            payload={
                "type": "sync",
                "marketOnly": True,
                "includeMarket": True,
                "marketLight": True,
                "marketQuery": q,
                "marketPage": page_idx,
                "marketStall": "",
                "marketCategory": "all",
                "marketFilters": {"priceDesc": True} if price_desc else None,
                "marketMode": "search",
                "characterId": cid,
            },
            extra_headers=headers,
        )

    all_by_name: dict[str, list[dict[str, Any]]] = {}
    more_by_name: dict[str, bool] = {}

    for q in HIGH_PRICE_DEFAULT_QUERIES:
        if q == "技能書":
            book_names: list[str] = []
            seen_books: set[str] = set()
            for page_idx in range(25):
                mr = search_page(q, page_idx, price_desc=True)
                m = mr.get("market") or {}
                prods = m.get("products") or []
                if not prods:
                    break
                for p in prods:
                    pname = str(p.get("name") or "").strip()
                    if pname and pname not in seen_books:
                        seen_books.add(pname)
                        book_names.append(pname)
                if int(prods[-1].get("price") or 0) < 500_000 or not m.get("productsHasMore"):
                    break
                time.sleep(0.25)

            def fetch_book(bname: str) -> tuple[str, list[dict[str, Any]], bool]:
                mr_b = search_page(bname, 0, price_desc=False)
                time.sleep(0.25)
                mb = mr_b.get("market") or {}
                pb = [x for x in (mb.get("products") or []) if x.get("name") == bname]
                return bname, pb, bool(mb.get("productsHasMore"))

            with ThreadPoolExecutor(max_workers=2) as pool:
                for fut in as_completed([pool.submit(fetch_book, bn) for bn in book_names]):
                    bn, pb, has_m = fut.result()
                    if pb:
                        all_by_name[bn] = pb
                        if has_m:
                            more_by_name[bn] = True
        else:
            seen_ids: set[str] = set()
            for page_idx in range(20):
                mr = search_page(q, page_idx, price_desc=False)
                m = mr.get("market") or {}
                prods = m.get("products") or []
                if not prods:
                    break
                added = 0
                for p in prods:
                    pid = str(p.get("id") or "")
                    if pid and pid in seen_ids:
                        continue
                    if pid:
                        seen_ids.add(pid)
                    pname = str(p.get("name") or "").strip()
                    if not pname:
                        continue
                    all_by_name.setdefault(pname, []).append(p)
                    added += 1
                if not m.get("productsHasMore") or added == 0:
                    break
                if page_idx == 19:
                    for p in prods:
                        pname = str(p.get("name") or "").strip()
                        if pname:
                            more_by_name[pname] = True
                time.sleep(0.25)

    tz_tw = timezone(timedelta(hours=8))
    now_iso = datetime.now(tz_tw).isoformat(timespec="seconds")
    scan_day = now_iso[:10]

    existing = {"daily": [], "listings": {}}
    if DATA_PATH.exists():
        try:
            existing = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except Exception:
            existing = {"daily": [], "listings": {}}

    daily_map: dict[tuple[str, str], dict[str, Any]] = {}
    for row in existing.get("daily") or []:
        daily_map[(row["scan_day"], row["item_name"])] = row
    listings_map: dict[str, Any] = dict(existing.get("listings") or {})

    for pname, plist in all_by_name.items():
        uniq: list[dict[str, Any]] = []
        seen_p: set[str] = set()
        for p in plist:
            pid = str(p.get("id") or "")
            if pid and pid in seen_p:
                continue
            if pid:
                seen_p.add(pid)
            uniq.append(p)
        uniq.sort(key=lambda x: int(x.get("price") or 0))
        prices = [int(x.get("price") or 0) for x in uniq if int(x.get("price") or 0) > 0]
        if not prices:
            continue

        group_name, sub_group = classify_item(pname)
        daily_map[(scan_day, pname)] = {
            "scan_day": scan_day,
            "item_name": pname,
            "group_name": group_name,
            "sub_group": sub_group,
            "min_price": prices[0],
            "avg_price": int(round(sum(prices) / len(prices))),
            "median_price": int(statistics.median(prices)),
            "listing_count": len(prices),
            "has_more": 1 if more_by_name.get(pname) else 0,
            "updated_at": now_iso,
        }
        listings_map[pname] = {
            "updated_at": now_iso,
            "listings": [
                {
                    "price": int(x.get("price") or 0),
                    "qty": int(x.get("qty") or 1),
                    "seller": str(x.get("sellerName") or ""),
                    "slots": (x.get("gear") or {}).get("slots"),
                    "max_slots": (x.get("gear") or {}).get("maxSlots"),
                    "successes": (x.get("gear") or {}).get("successes"),
                }
                for x in uniq[:15]
            ],
        }

    merged_daily = sorted(daily_map.values(), key=lambda r: (r["scan_day"], r["item_name"]))
    out = {
        "updated_at": now_iso,
        "scan_day": scan_day,
        "daily": merged_daily,
        "listings": listings_map,
    }
    DATA_PATH.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"Updated {scan_day}: {len(all_by_name)} items, {len(merged_daily)} total daily rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
