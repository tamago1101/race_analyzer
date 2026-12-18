#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
JRA公式サイトの「特別レース登録馬」画面を巡回し、
shutuba_today.json 互換のJSONへ出力する専用スクリプト。

アクセス手順:
  ① https://www.jra.go.jp/
  ② 「特別レース登録馬」リンク（doAction('/JRADB/accessT.html','pw03trl00/29')）をクリック
  ③ 対象レースリンク（doAction('/JRADB/accessT.html', 'pw03tde00...') 等）を巡回し、
     レース名・馬場・距離・開催日・開催場を取得
  ④ 各登録馬リンク（/JRADB/accessU.html?CNAME=... 等）へ遷移
  ⑤ 馬詳細ページの <dl><dt>...</dt><dd>...</dd></dl> 群から
     「父」「母の父」「調教師名」を取得（騎手は "未定"、horse_no は連番、frame は連番）

使い方例:
  python fetch_jra_tokubetsu.py
  python fetch_jra_tokubetsu.py --race-name セレブレイション賞 --out tokubetsu_shutuba.json
  python fetch_jra_tokubetsu.py --date 2026-11-28 --venue 東京 --headful
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from playwright.sync_api import (
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

JRA_TOP_URL = "https://www.jra.go.jp/"
SCRIPT_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = SCRIPT_DIR / "github" / "input_data"
# DEFAULT_OUTPUT_FILENAME = "tokubetsu_shutuba.json"
DEFAULT_OUTPUT_FILENAME = "shutuba.json"
DEFAULT_TARGET_DATE = ""
DEFAULT_TARGET_RACES = ""

VENUE_NAMES = (
    "札幌",
    "函館",
    "福島",
    "新潟",
    "東京",
    "中山",
    "中京",
    "京都",
    "阪神",
    "小倉",
)


def sanitize_text(value: Optional[str]) -> str:
    """サロゲートや制御文字を安全に取り除き、前後空白を正規化する。"""
    if value is None:
        return ""
    try:
        text = str(value)
        text = text.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore")
        chars: List[str] = []
        for ch in text:
            code = ord(ch)
            if code < 32 and ch not in ("\n", "\r", "\t"):
                continue
            if code == 127:
                continue
            chars.append(ch)
        return "".join(chars).strip()
    except Exception:
        return ""


def resolve_output_path(out_arg: str) -> Path:
    """スクリプト配置ディレクトリと同階層の github/input_data 配下へ出力パスを解決する。"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    raw = sanitize_text(out_arg)
    if not raw:
        filename = DEFAULT_OUTPUT_FILENAME
    else:
        p = Path(raw)
        filename = p.name if p.name else DEFAULT_OUTPUT_FILENAME
    return OUTPUT_DIR / filename


def clean_space(value: Optional[str]) -> str:
    """連続する空白・改行を単一スペースにまとめる。"""
    return re.sub(r"\s+", " ", sanitize_text(value)).strip()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="JRAの特別レース登録馬から出馬表互換JSONを生成します。"
    )
    parser.add_argument("--date", default=DEFAULT_TARGET_DATE, help="対象日付フィルタ（例: 2026-11-29 または 20261129）")
    parser.add_argument("--venue", default="", help="対象開催場フィルタ（例: 東京, 京都）")
    parser.add_argument(
        "--race-name",
        default=DEFAULT_TARGET_RACES,
        help="対象レース名フィルタ（カンマ区切り・部分一致、例: ジャパンカップ,ウェルカムステークス）",
    )
    parser.add_argument("--out", default=DEFAULT_OUTPUT_FILENAME, help="出力JSONファイル名（github/input_data に保存）")
    parser.add_argument("--headful", action="store_true", help="ブラウザ画面を表示して実行する")
    parser.add_argument("--delay", type=float, default=0.7, help="画面遷移後の待機秒数")
    parser.add_argument("--debug-html", default="", help="取得結果が0件のとき最後のHTMLを保存するパス")
    return parser.parse_args()


def normalize_date_str(raw_date: str) -> str:
    """日付文字列を YYYYMMDD へ変換する。"""
    s = sanitize_text(raw_date)
    if not s:
        return ""
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) == 8:
        return digits
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日", s)
    if m:
        return f"2026{int(m.group(1)):02d}{int(m.group(2)):02d}"
    return digits


def format_date_iso(yyyymmdd: str) -> str:
    """YYYYMMDD を YYYY-MM-DD へ変換する。"""
    d = "".join(ch for ch in str(yyyymmdd or "") if ch.isdigit())
    if len(d) == 8:
        return f"{d[0:4]}-{d[4:6]}-{d[6:8]}"
    return ""


def get_active_contexts(page: Page) -> List[Any]:
    """メインページと配下フレームをリストで返す。"""
    contexts: List[Any] = [page]
    try:
        for fr in page.frames:
            if fr not in contexts:
                contexts.append(fr)
    except Exception:
        pass
    return contexts


def get_combined_html_and_text(page: Page) -> Tuple[str, str]:
    """現在表示中の全コンテキストからHTMLとテキストを取得する。"""
    html_chunks: List[str] = []
    text_chunks: List[str] = []
    for ctx in get_active_contexts(page):
        try:
            h = ctx.content()
            if h:
                html_chunks.append(h)
        except Exception:
            pass
        try:
            t = ctx.evaluate(
                "() => (document.body ? (document.body.innerText || document.body.textContent || '') : '')"
            )
            if t:
                text_chunks.append(clean_space(t))
        except Exception:
            pass
    return "\n".join(html_chunks), "\n".join(text_chunks)


def wait_for_jra_content(page: Page, delay: float = 0.7, expect_horse_links: bool = False) -> None:
    """画面遷移後のDOM／ネットワーク落ち着きおよび対象要素の出現を待つ。"""
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except Exception:
        pass

    deadline = time.monotonic() + max(3.0, delay * 4.0)
    while time.monotonic() < deadline:
        html_part, _ = get_combined_html_and_text(page)
        if expect_horse_links:
            if "accessU.html" in html_part:
                time.sleep(max(0.25, delay * 0.5))
                return
        else:
            if "pw03tde" in html_part or "accessU.html" in html_part or "<dl" in html_part:
                break
        time.sleep(0.3)

    time.sleep(max(0.35, delay))


def navigate_to_tokubetsu_menu(page: Page, delay: float = 0.7) -> None:
    """
    ① https://www.jra.go.jp/ へアクセスし、
    ② 「特別レース登録馬」リンク（pw03trl00/29）をクリックする。
    """
    page.goto(JRA_TOP_URL, wait_until="domcontentloaded", timeout=30000)
    time.sleep(delay)

    selector = 'a[onclick*="pw03trl00/29"], a[data-ga-click*="quick_pc-7"]'
    clicked = False
    try:
        loc = page.locator(selector)
        cnt = loc.count()
        for i in range(cnt):
            item = loc.nth(i)
            try:
                if item.is_visible(timeout=1500):
                    item.click(timeout=8000)
                    clicked = True
                    break
            except Exception:
                continue
    except Exception:
        pass

    if not clicked:
        try:
            page.evaluate(
                """() => {
                    const el = document.querySelector('a[onclick*="pw03trl00/29"], a[data-ga-click*="quick_pc-7"]');
                    if (el) {
                        el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
                        return true;
                    }
                    if (typeof window.doAction === 'function') {
                        window.doAction('/JRADB/accessT.html', 'pw03trl00/29');
                        return true;
                    }
                    return false;
                }"""
            )
        except Exception:
            page.goto(urljoin(JRA_TOP_URL, "/JRADB/accessT.html?CNAME=pw03trl00/29"), wait_until="domcontentloaded", timeout=30000)

    wait_for_jra_content(page, delay=delay, expect_horse_links=False)


def parse_race_info_from_label(
    label_text: str,
    cname: str = "",
    onclick: str = "",
    href: str = "",
    page_text: str = "",
) -> Dict[str, Any]:
    """
    ③のリンク要素（例: セレブレイション賞 ... 2100メートルダート ... pw03tde000505070920261128/D4）
    および周辺表示情報からレース名・馬場・距離・開催日・開催場・レース番号を抽出する。
    """
    combined = " ".join(x for x in (cname, onclick, href, label_text, page_text) if x)

    race_name = ""
    raw_label = sanitize_text(label_text)
    if raw_label:
        m_name = re.match(
            r"^(.+?)(?:\s*(?:3歳以上|2歳|3歳|4歳以上|障害|定量|別定|ハンデ|馬齢|\d{3,4}\s*メートル|芝|ダート))",
            raw_label,
        )
        race_name = clean_space(m_name.group(1)) if m_name else clean_space(raw_label)
    if not race_name:
        race_name = "特別レース"

    surface = "芝"
    distance = 0
    m_dist = re.search(r"([1-4]?,?\d{3})\s*(?:メートル|m)", combined)
    if m_dist:
        distance = int(m_dist.group(1).replace(",", ""))
    if "ダート" in combined:
        surface = "ダート"
    elif "芝" in combined:
        surface = "芝"

    date_iso = ""
    m_ymd8 = re.search(r"(202\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))", combined)
    if m_ymd8:
        date_iso = format_date_iso(m_ymd8.group(1))
    if not date_iso:
        m_jp = re.search(
            r"(202\d)\s*年\s*(0?[1-9]|1[0-2])\s*月\s*(0?[1-9]|[12]\d|3[01])\s*日",
            combined,
        )
        if m_jp:
            date_iso = f"{int(m_jp.group(1)):04d}-{int(m_jp.group(2)):02d}-{int(m_jp.group(3)):02d}"

    venue = ""
    m_kaisai = re.search(rf"\d+\s*回\s*({'|'.join(VENUE_NAMES)})\s*\d+\s*日", combined)
    if m_kaisai:
        venue = m_kaisai.group(1)
    else:
        for vn in VENUE_NAMES:
            if re.search(rf"(?<![一-龥]){vn}(?![一-龥])", combined):
                venue = vn
                break

    race_no = 0
    m_rno = re.search(r"\b(1[0-2]|[1-9])\s*(?:レース|R)\b", combined)
    if m_rno:
        race_no = int(m_rno.group(1))

    return {
        "date": date_iso,
        "venue": venue,
        "surface": surface,
        "distance": distance,
        "race_no": race_no,
        "race_name": race_name,
    }


def collect_tokubetsu_race_links(page: Page) -> List[Dict[str, Any]]:
    """
    ②の画面から、③の特別レース詳細へ遷移するリンク（pw03tde00... 等）を収集する。
    """
    _, page_text = get_combined_html_and_text(page)
    race_links: List[Dict[str, Any]] = []
    seen: Set[str] = set()

    for ctx in get_active_contexts(page):
        try:
            raw_items = ctx.evaluate(
                """() => {
                    const VENUES = ["札幌","函館","福島","新潟","東京","中山","中京","京都","阪神","小倉"];
                    const out = [];
                    const els = Array.from(document.querySelectorAll('a, button, area, input[type="button"], input[type="submit"], [onclick]'));

                    function findNearestHeaderText(el) {
                        let cur = el;
                        const parts = [];
                        for (let step = 0; step < 6 && cur; step++) {
                            const h = cur.querySelector('h1, h2, h3, h4, caption, .title, .kaisai, .date_line, .heading');
                            if (h) {
                                const ht = (h.innerText || h.textContent || '').replace(/\\s+/g, ' ').trim();
                                if (ht) parts.push(ht);
                            }
                            const cls = ((cur.id || '') + ' ' + (cur.className || '')).toString();
                            for (const v of VENUES) {
                                if (cls.includes(v)) parts.push(v);
                            }
                            cur = cur.parentElement;
                        }
                        return parts.join(' ');
                    }

                    for (const el of els) {
                        const href = el.getAttribute('href') || '';
                        const onclick = el.getAttribute('onclick') || '';
                        const val = el.getAttribute('value') || '';
                        const combined = href + ' ' + onclick + ' ' + val;

                        const isTokubetsuRace = /pw03tde|pw03t/i.test(combined) && !/pw03trl00/i.test(combined);
                        if (!isTokubetsuRace) continue;

                        const nameEl = el.childNodes && el.childNodes.length > 0
                            ? Array.from(el.childNodes)
                                .filter(n => n.nodeType === 3 || (n.tagName && !/span/i.test(n.tagName) || (n.className && !/opt/i.test(n.className))))
                                .map(n => (n.textContent || '').trim())
                                .join(' ')
                            : '';

                        const fullText = ((el.innerText || el.textContent || '') + ' ' + val).replace(/\\s+/g, ' ').trim();
                        const mCname = combined.match(/(pw03[a-zA-Z0-9_\\/\\-]+)/);
                        const ctxText = findNearestHeaderText(el);

                        out.push({
                            race_name_hint: (nameEl || fullText).trim(),
                            full_text: fullText,
                            href: href,
                            onclick: onclick,
                            cname: mCname ? mCname[1] : '',
                            context_text: ctxText
                        });
                    }
                    return out;
                }"""
            )
        except Exception:
            raw_items = []

        for item in raw_items or []:
            cname = sanitize_text(item.get("cname", ""))
            onclick = sanitize_text(item.get("onclick", ""))
            href = sanitize_text(item.get("href", ""))
            full_text = clean_space(item.get("full_text", ""))
            name_hint = clean_space(item.get("race_name_hint", ""))
            ctx_text = clean_space(item.get("context_text", ""))

            key = f"{cname}|{onclick}|{href}|{full_text}"
            if key in seen:
                continue
            seen.add(key)

            parsed_meta = parse_race_info_from_label(
                label_text=name_hint or full_text,
                cname=cname,
                onclick=onclick,
                href=href,
                page_text=f"{ctx_text} {full_text} {page_text[:1500]}",
            )
            race_links.append(
                {
                    "cname": cname,
                    "onclick": onclick,
                    "href": href,
                    "label": full_text or name_hint or cname,
                    "meta": parsed_meta,
                }
            )

    return race_links


def filter_tokubetsu_race_links(
    race_links: List[Dict[str, Any]],
    norm_date: str,
    clean_venue: str,
    clean_race_name: str,
) -> List[Dict[str, Any]]:
    """指定された日付・開催場・レース名フィルタ（カンマ区切り複数指定可）で対象レースを絞り込む。"""
    filtered = list(race_links)
    if norm_date:
        target_iso = format_date_iso(norm_date)
        filtered = [r for r in filtered if r.get("meta", {}).get("date") == target_iso]

    if clean_venue:
        filtered = [
            r for r in filtered
            if r.get("meta", {}).get("venue") == clean_venue or clean_venue in r.get("label", "")
        ]

    if clean_race_name:
        keywords = [kw.strip() for kw in clean_race_name.split(",") if kw.strip()]
        if keywords:
            filtered = [
                r for r in filtered
                if any(
                    kw in r.get("meta", {}).get("race_name", "") or kw in r.get("label", "")
                    for kw in keywords
                )
            ]

    return filtered


def click_action_in_page(
    page: Page,
    cname: str,
    onclick: str,
    href: str,
    label: str,
    delay: float = 0.7,
    expect_horse_links: bool = False,
) -> bool:
    """ページ上のリンク／doAction／hrefをクリックして遷移する。"""
    clicked = False
    for ctx in get_active_contexts(page):
        try:
            ok = ctx.evaluate(
                """({ cname, onclick, href, label }) => {
                    const candidates = Array.from(document.querySelectorAll('a, button, area, input[type="button"], input[type="submit"], [onclick]'));
                    let target = null;
                    if (onclick) {
                        target = candidates.find(el => (el.getAttribute('onclick') || '') === onclick);
                    }
                    if (!target && cname) {
                        target = candidates.find(el => (((el.getAttribute('href') || '') + ' ' + (el.getAttribute('onclick') || ''))).includes(cname));
                    }
                    if (!target && href) {
                        target = candidates.find(el => (el.getAttribute('href') || '') === href);
                    }
                    if (!target && label) {
                        target = candidates.find(el => (((el.innerText || el.textContent || '') + ' ' + (el.getAttribute('value') || '')).replace(/\\s+/g, ' ').trim() === label));
                    }
                    if (!target) return false;
                    const oc = target.getAttribute('onclick') || '';
                    const m = oc.match(/doAction\\s*\\(\\s*['"]([^'"]+)['"]\\s*,\\s*['"]([^'"]+)['"]\\s*\\)/);
                    if (m && typeof window.doAction === 'function') {
                        window.doAction(m[1], m[2]);
                        return true;
                    }
                    target.click();
                    return true;
                }""",
                {"cname": cname, "onclick": onclick, "href": href, "label": label},
            )
            if ok:
                clicked = True
                break
        except Exception:
            continue

    if not clicked and href and not href.startswith("#"):
        try:
            page.goto(urljoin(page.url, href), wait_until="domcontentloaded", timeout=20000)
            clicked = True
        except Exception:
            pass

    if clicked:
        wait_for_jra_content(page, delay=delay, expect_horse_links=expect_horse_links)
    return clicked


def enrich_race_meta_on_race_page(page: Page, base_meta: Dict[str, Any]) -> Dict[str, Any]:
    """③で遷移した特別レースページ上の表示情報から、不足している日付・開催場・馬場・距離・レース名を補完する。"""
    html_str, text_str = get_combined_html_and_text(page)
    soup = BeautifulSoup(html_str or "", "html.parser")
    meta = dict(base_meta)

    if not meta.get("race_name") or meta.get("race_name") == "特別レース":
        r_el = soup.select_one(".race_name, .race_title, h1, h2, h3")
        if r_el:
            txt = clean_space(r_el.get_text(" ", strip=True))
            if txt:
                meta["race_name"] = txt

    supplement = parse_race_info_from_label(
        label_text=meta.get("race_name", ""),
        page_text=text_str,
    )
    if not meta.get("date") and supplement.get("date"):
        meta["date"] = supplement["date"]
    if not meta.get("venue") and supplement.get("venue"):
        meta["venue"] = supplement["venue"]
    if not meta.get("distance") and supplement.get("distance"):
        meta["distance"] = supplement["distance"]
    if supplement.get("surface") in ("芝", "ダート") and ("ダート" in text_str or "芝" in text_str):
        meta["surface"] = supplement["surface"]
    if not meta.get("race_no") and supplement.get("race_no"):
        meta["race_no"] = supplement["race_no"]

    return meta


def collect_horse_links_in_race(page: Page) -> List[Dict[str, str]]:
    """
    ④ 特別レースページから各馬のページへ遷移するリンク（例: /JRADB/accessU.html?CNAME=... 等）を
    馬の数だけ収集する。父・母父・母などの別リンクや「産駒」リンクは除外する。
    """
    horse_links: List[Dict[str, str]] = []
    seen_targets: Set[str] = set()

    for ctx in get_active_contexts(page):
        try:
            items = ctx.evaluate(
                """() => {
                    const out = [];
                    const anchors = Array.from(document.querySelectorAll('a[href*="accessU.html"], a[onclick*="accessU.html"]'));
                    for (const a of anchors) {
                        if (a.closest('dl') || a.closest('.sanku')) continue;

                        const href = a.getAttribute('href') || '';
                        const onclick = a.getAttribute('onclick') || '';
                        const text = (a.innerText || a.textContent || '').replace(/\\s+/g, ' ').trim();
                        if (!text || text === '産駒' || text === '父' || text === '母' || text === '母の父') continue;

                        const mCname = (href + ' ' + onclick).match(/CNAME=([^&'"]+)/i) || (href + ' ' + onclick).match(/['"](pw01[a-zA-Z0-9_\\/\\-]+)['"]/);
                        const cname = mCname ? mCname[1] : '';

                        out.push({
                            horse_name: text,
                            href: href,
                            onclick: onclick,
                            cname: cname
                        });
                    }
                    return out;
                }"""
            )
        except Exception:
            items = []

        for it in items or []:
            h_name = clean_space(it.get("horse_name", ""))
            href = sanitize_text(it.get("href", ""))
            onclick = sanitize_text(it.get("onclick", ""))
            cname = sanitize_text(it.get("cname", ""))
            if not h_name:
                continue

            uniq = cname or href or onclick or h_name
            if uniq in seen_targets:
                continue
            seen_targets.add(uniq)

            horse_links.append(
                {
                    "horse_name": h_name,
                    "href": href,
                    "onclick": onclick,
                    "cname": cname,
                }
            )

    return horse_links


def parse_horse_detail_from_html(html_str: str, fallback_horse_name: str = "") -> Dict[str, str]:
    """
    ⑤ 馬詳細ページのHTMLから、<dl><dt>...</dt><dd>...</dd></dl> 構造を解析し、
    「父」「母の父」「調教師名」および馬名（取得できれば）を抽出する。
    """
    soup = BeautifulSoup(html_str or "", "html.parser")
    fields: Dict[str, str] = {}

    for dl in soup.select("dl"):
        dt = dl.find("dt")
        dd = dl.find("dd")
        if not dt or not dd:
            continue
        key = clean_space(dt.get_text(" ", strip=True))
        if not key:
            continue

        dd_clone = BeautifulSoup(str(dd), "html.parser")
        for sanku in dd_clone.select(".sanku"):
            sanku.decompose()
        val = clean_space(dd_clone.get_text(" ", strip=True))
        if key not in fields or not fields[key]:
            fields[key] = val

    sire = clean_space(fields.get("父", ""))
    bms = clean_space(fields.get("母の父", "") or fields.get("母父", ""))

    raw_trainer = clean_space(fields.get("調教師名", "") or fields.get("調教師", ""))
    trainer = re.sub(r"[\(（][^\)）]*[\)）]\s*$", "", raw_trainer).strip()

    horse_name = clean_space(fallback_horse_name)
    if not horse_name:
        h_el = soup.select_one(".horse_name, .name_line .name, h1, h2")
        if h_el:
            horse_name = clean_space(h_el.get_text(" ", strip=True))

    return {
        "horse_name": horse_name,
        "sire": sire,
        "bms": bms,
        "jockey": "未定",
        "trainer": trainer,
    }


def open_horse_detail_and_parse(
    page: Page,
    horse_link: Dict[str, str],
    delay: float = 0.7,
) -> Dict[str, str]:
    """
    ④で得た馬リンクへ遷移し、⑤の情報を抽出して元のレース画面へ戻る。
    """
    h_name = horse_link.get("horse_name", "")
    href = horse_link.get("href", "")
    onclick = horse_link.get("onclick", "")
    cname = horse_link.get("cname", "")

    navigated = False
    if href and "/JRADB/accessU.html" in href and not href.startswith("#"):
        try:
            page.goto(urljoin(page.url, href), wait_until="domcontentloaded", timeout=20000)
            wait_for_jra_content(page, delay=delay, expect_horse_links=False)
            navigated = True
        except Exception:
            navigated = False

    if not navigated:
        navigated = click_action_in_page(
            page,
            cname=cname,
            onclick=onclick,
            href=href,
            label=h_name,
            delay=delay,
            expect_horse_links=False,
        )

    detail: Dict[str, str] = {
        "horse_name": h_name,
        "sire": "",
        "bms": "",
        "jockey": "未定",
        "trainer": "",
    }
    if navigated:
        h_html, _ = get_combined_html_and_text(page)
        detail = parse_horse_detail_from_html(h_html, fallback_horse_name=h_name)
        try:
            page.go_back(wait_until="domcontentloaded", timeout=15000)
            wait_for_jra_content(page, delay=max(0.25, delay * 0.6), expect_horse_links=True)
        except Exception:
            pass

    return detail


def build_shutuba_race_object(
    meta: Dict[str, Any],
    horse_details: List[Dict[str, str]],
    index_in_batch: int = 1,
) -> Dict[str, Any]:
    """
    shutuba_today.json と同じスキーマのレースオブジェクトを組み立てる。
    horse_no は④の順に連番（1, 2, 3...）、frame も連番（1, 2, 3...）を付与する。
    """
    date_str = sanitize_text(meta.get("date", ""))
    venue = sanitize_text(meta.get("venue", ""))
    race_no = int(meta.get("race_no") or index_in_batch)
    race_name = sanitize_text(meta.get("race_name", "")) or f"{race_no}R"
    surface = sanitize_text(meta.get("surface", "芝")) or "芝"
    distance = int(meta.get("distance") or 0)

    digits = "".join(ch for ch in date_str if ch.isdigit()) or "00000000"
    shutuba_id = f"{digits}_{venue or '特別'}_{race_no}"

    entries: List[Dict[str, Any]] = []
    for idx, hd in enumerate(horse_details, start=1):
        entries.append(
            {
                "frame": idx,
                "horse_no": idx,
                "horse_name": hd.get("horse_name", ""),
                "sire": hd.get("sire", ""),
                "bms": hd.get("bms", ""),
                "jockey": "未定",
                "trainer": hd.get("trainer", ""),
            }
        )

    return {
        "shutuba_id": shutuba_id,
        "date": date_str,
        "venue": venue,
        "surface": surface,
        "distance": distance,
        "race_no": race_no,
        "race_name": race_name,
        "entries": entries,
    }


def crawl_tokubetsu_shutuba(
    target_date: str = "",
    target_venue: str = "",
    target_race_name: str = "",
    headless: bool = True,
    delay: float = 0.7,
    debug_html_path: str = "",
) -> List[Dict[str, Any]]:
    """特別レース登録馬ページを巡回し、出馬表互換のレースリストを返す。"""
    norm_date = normalize_date_str(target_date)
    clean_venue = sanitize_text(target_venue)
    clean_race_name = sanitize_text(target_race_name)

    collected_races: List[Dict[str, Any]] = []
    seen_shutuba_ids: Set[str] = set()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()

        try:
            navigate_to_tokubetsu_menu(page, delay=delay)

            all_race_links = collect_tokubetsu_race_links(page)
            target_race_links = filter_tokubetsu_race_links(
                all_race_links,
                norm_date=norm_date,
                clean_venue=clean_venue,
                clean_race_name=clean_race_name,
            )

            for r_idx, r_link in enumerate(target_race_links, start=1):
                if r_idx > 1:
                    navigate_to_tokubetsu_menu(page, delay=delay)
                    refreshed_links = filter_tokubetsu_race_links(
                        collect_tokubetsu_race_links(page),
                        norm_date=norm_date,
                        clean_venue=clean_venue,
                        clean_race_name=clean_race_name,
                    )
                    if r_idx - 1 < len(refreshed_links):
                        r_link = refreshed_links[r_idx - 1]

                print(f"特別レースへ遷移中: {r_link.get('label', '')}")
                moved = click_action_in_page(
                    page,
                    cname=r_link.get("cname", ""),
                    onclick=r_link.get("onclick", ""),
                    href=r_link.get("href", ""),
                    label=r_link.get("label", ""),
                    delay=delay,
                    expect_horse_links=True,
                )
                if not moved:
                    continue

                meta = enrich_race_meta_on_race_page(page, r_link.get("meta", {}))
                horse_links = collect_horse_links_in_race(page)

                # 描画遅延対策：0件のときは待機して再取得、それでも0件ならメニュー経由で1回再遷移
                if not horse_links:
                    time.sleep(max(1.8, delay * 1.5))
                    horse_links = collect_horse_links_in_race(page)

                if not horse_links:
                    print(f"  登録馬0件のため再試行中: {meta.get('race_name', '')}")
                    navigate_to_tokubetsu_menu(page, delay=delay)
                    refreshed_links = filter_tokubetsu_race_links(
                        collect_tokubetsu_race_links(page),
                        norm_date=norm_date,
                        clean_venue=clean_venue,
                        clean_race_name=clean_race_name,
                    )
                    retry_target = refreshed_links[r_idx - 1] if (r_idx - 1 < len(refreshed_links)) else r_link
                    if click_action_in_page(
                        page,
                        cname=retry_target.get("cname", ""),
                        onclick=retry_target.get("onclick", ""),
                        href=retry_target.get("href", ""),
                        label=retry_target.get("label", ""),
                        delay=max(1.2, delay * 1.2),
                        expect_horse_links=True,
                    ):
                        meta = enrich_race_meta_on_race_page(page, retry_target.get("meta", {}))
                        horse_links = collect_horse_links_in_race(page)
                      
                if not horse_links:
                  html_dbg, text_dbg = get_combined_html_and_text(page)
                  print(
                      f"  [DEBUG] url={page.url} frames={len(page.frames)} "
                      f"has_accessU={'accessU.html' in html_dbg} "
                      f"text_head={clean_space(text_dbg)[:160]}"
                  )
                print(f"  登録馬数: {len(horse_links)}頭 ({meta.get('race_name', '')})")

                horse_details: List[Dict[str, str]] = []
                for h_idx, h_link in enumerate(horse_links, start=1):
                    detail = open_horse_detail_and_parse(page, h_link, delay=delay)
                    horse_details.append(detail)
                    print(
                        f"    [{h_idx}/{len(horse_links)}] {detail.get('horse_name')} "
                        f"| 父:{detail.get('sire') or '-'} | 母父:{detail.get('bms') or '-'} | 調教師:{detail.get('trainer') or '-'}"
                    )

                if horse_details:
                    race_obj = build_shutuba_race_object(meta, horse_details, index_in_batch=r_idx)
                    if race_obj["shutuba_id"] not in seen_shutuba_ids:
                        seen_shutuba_ids.add(race_obj["shutuba_id"])
                        collected_races.append(race_obj)

            if not collected_races and debug_html_path:
                last_html, _ = get_combined_html_and_text(page)
                debug_out = Path(debug_html_path)
                if not debug_out.is_absolute():
                    debug_out = OUTPUT_DIR / debug_out.name
                debug_out.parent.mkdir(parents=True, exist_ok=True)
                with open(debug_out, "w", encoding="utf-8") as df:
                    df.write(last_html)
                print(f"デバッグ用HTMLを保存しました: {debug_out}")
        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

    return collected_races


def main() -> None:
    args = parse_args()
    try:
        races = crawl_tokubetsu_shutuba(
            target_date=args.date,
            target_venue=args.venue,
            target_race_name=args.race_name,
            headless=not args.headful,
            delay=args.delay,
            debug_html_path=args.debug_html,
        )

        out_payload = {"shutuba_races": races}
        out_path = resolve_output_path(args.out)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out_payload, f, ensure_ascii=False, indent=2)

        print(f"\n完了しました！取得レース数: {len(races)} 件 / 出力先: {out_path}")
        if not races:
            print("※条件に一致するレースまたは登録馬が0件でした。--headful と --debug-html debug.html を付けて実行して画面をご確認ください。")
    except KeyboardInterrupt:
        print("\n中断されました。")
        sys.exit(1)
    except Exception as e:
        print(f"\n[エラー] 処理中に問題が発生しました: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
