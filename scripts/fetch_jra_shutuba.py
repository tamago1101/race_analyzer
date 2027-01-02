#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
JRA公式サイトの出馬表を巡回し、
1. https://www.jra.go.jp/ にアクセス -> 上部「出馬表」リンク（pw01dli00/F3）をクリック
2. 開催日リンク（doAction('/JRADB/accessD.html', 'pw01drl00...') かつ「5回東京7日」等）をクリック
3. 開催日画面内の各レースリンク（<a href="/JRADB/accessD.html?CNAME=pw01dde..."><img alt="1レース"></a>）を1R〜12Rまで巡回
4. 出馬表テーブル（td.horse および td.past.p1〜p4）から出走馬情報・過去最大4走情報・SP用CNAMEを取得しJSON保存
"""

import argparse
import json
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
JRA_SP_BASE_URL = "https://sp.jra.jp"
SCRIPT_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = SCRIPT_DIR / "github" / "input_data"
DEFAULT_OUTPUT_FILENAME = "shutuba.json"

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

VENUE_CODE_MAP = {
    "01": "札幌",
    "02": "函館",
    "03": "福島",
    "04": "新潟",
    "05": "東京",
    "06": "中山",
    "07": "中京",
    "08": "京都",
    "09": "阪神",
    "10": "小倉",
}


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


def sanitize_text(value: Optional[str]) -> str:
    if value is None:
        return ""
    try:
        text = str(value)
        text = text.replace("\u00a0", " ")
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


def clean_space(value: Optional[str]) -> str:
    return re.sub(r"\s+", " ", sanitize_text(value)).strip()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="JRA出馬表を巡回してJSONに保存します。")
    parser.add_argument("--date", default="", help="対象日付（例: 2026-11-28 または 20261128）")
    parser.add_argument("--venue", default="", help="対象開催場（例: 東京）")
    parser.add_argument("--races", default="", help="対象レース番号をカンマ区切りで指定（例: 10,11）")
    parser.add_argument("--out", default=DEFAULT_OUTPUT_FILENAME, help="出力JSONファイル名（github/input_data に保存）")
    parser.add_argument("--headful", action="store_true", help="ブラウザ画面を表示して実行する")
    parser.add_argument("--delay", type=float, default=0.8, help="画面遷移後の待機秒数")
    parser.add_argument("--debug-html", default="", help="取得結果が0件のとき最後のHTMLを保存するパス")
    return parser.parse_args()


def normalize_date_str(raw_date: str) -> str:
    s = sanitize_text(raw_date)
    if not s:
        return ""
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) == 8:
        return digits
    m = re.search(r"(202\d)\s*[/年-]\s*(\d{1,2})\s*[/月-]\s*(\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}{int(m.group(2)):02d}{int(m.group(3)):02d}"
    m2 = re.search(r"(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?", s)
    if m2:
        return f"2026{int(m2.group(1)):02d}{int(m2.group(2)):02d}"
    return digits if len(digits) == 8 else ""


def format_date_iso(yyyymmdd: str) -> str:
    d = "".join(ch for ch in str(yyyymmdd or "") if ch.isdigit())
    if len(d) == 8:
        return f"{d[0:4]}-{d[4:6]}-{d[6:8]}"
    return ""


def decode_drl_cname(cname: str) -> Tuple[str, str]:
    """
    例: 'pw01drl00052026050720261128/9F'
    -> ('東京', '20261128')
    """
    if not cname:
        return "", ""
    m = re.search(
        r"pw01drl\d{2}(\d{2})202\d\d{4}(202\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))",
        cname,
    )
    if m:
        return VENUE_CODE_MAP.get(m.group(1), ""), m.group(2)
    return "", ""


def decode_dde_cname(cname: str) -> Tuple[str, int, str]:
    """
    例: 'pw01dde0105202605070120261128/06'
    -> ('東京', 1, '20261128')
    """
    if not cname:
        return "", 0, ""
    m = re.search(
        r"pw01dde\d{2}(\d{2})202\d\d{4}(0[1-9]|1[0-2])(202\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))",
        cname,
    )
    if m:
        return VENUE_CODE_MAP.get(m.group(1), ""), int(m.group(2)), m.group(3)
    return "", 0, ""


def extract_date_from_code(text: str) -> str:
    if not text:
        return ""
    _, ymd1 = decode_drl_cname(text)
    if ymd1:
        return ymd1
    _, _, ymd2 = decode_dde_cname(text)
    if ymd2:
        return ymd2
    m_ymd_jp = re.search(r"(202\d)\s*年\s*(0?[1-9]|1[0-2])\s*月\s*(0?[1-9]|[12]\d|3[01])\s*日", text)
    if m_ymd_jp:
        return f"{int(m_ymd_jp.group(1)):04d}{int(m_ymd_jp.group(2)):02d}{int(m_ymd_jp.group(3)):02d}"
    m_any = re.search(r"(202\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))", text)
    if m_any:
        return m_any.group(1)
    return ""


def extract_sp_cname_from_html(html_str: str) -> str:
    """
    出馬表HTMLから「スマートフォン用 詳細出馬表」の doActionS 引数（sw01ddd...）を抽出する。
    例: onclick="return doActionS('/JRADB/accessD.html', 'sw01ddd0106202605081120261227/9A');"
    """
    if not html_str:
        return ""
    soup = BeautifulSoup(html_str, "html.parser")

    candidates = soup.select('.sp_link a[onclick*="doActionS"], a[onclick*="doActionS"]')
    for a in candidates:
        onclick = sanitize_text(a.get("onclick", ""))
        label = clean_space(a.get_text(" ", strip=True))
        m = re.search(
            r"doActionS\s*\(\s*['\"][^'\"]+['\"]\s*,\s*['\"](sw01ddd[^'\"]+)['\"]",
            onclick,
            flags=re.IGNORECASE,
        )
        if m and ("スマートフォン" in label or "詳細出馬表" in label or ".sp_link" in str(a.parent)):
            return sanitize_text(m.group(1))
        if m:
            return sanitize_text(m.group(1))

    m_fallback = re.search(
        r"doActionS\s*\(\s*['\"][^'\"]+['\"]\s*,\s*['\"](sw01ddd[^'\"]+)['\"]",
        html_str,
        flags=re.IGNORECASE,
    )
    return sanitize_text(m_fallback.group(1)) if m_fallback else ""


# ==============================================================================
# HTMLパース関数（出馬表DOM構造＋過去最大4レース分）
# ==============================================================================
def parse_sire_from_horse_cell(horse_cell: Any) -> str:
    """<li class="sire"><span>父：</span>シルバーステート</li> -> 'シルバーステート'"""
    if not horse_cell:
        return ""
    sire_li = horse_cell.select_one("ul.family_line li.sire, li.sire")
    if not sire_li:
        return ""
    clone = BeautifulSoup(str(sire_li), "html.parser")
    for sp in clone.find_all("span"):
        sp.decompose()
    txt = clean_space(clone.get_text(" ", strip=True))
    txt = re.sub(r"^父[：:\s]*", "", txt).strip()
    return txt


def parse_bms_from_horse_cell(horse_cell: Any) -> str:
    """<li class="mare"><span>母：</span>ジェラスガール<span class="bloodmare">(母の父：Petionville)</span></li> -> 'Petionville'"""
    if not horse_cell:
        return ""
    bm_el = horse_cell.select_one("ul.family_line li.mare .bloodmare, ul.family_line .bloodmare, .bloodmare")
    if bm_el:
        txt = clean_space(bm_el.get_text(" ", strip=True))
        m = re.search(r"母の父[：:\s]*([^)）]+)", txt)
        if m:
            return clean_space(m.group(1))
        cleaned = re.sub(r"^[\(（]?\s*母の父[：:\s]*", "", txt)
        cleaned = re.sub(r"[\)）]\s*$", "", cleaned)
        return clean_space(cleaned)

    mare_li = horse_cell.select_one("ul.family_line li.mare, li.mare")
    if mare_li:
        txt = clean_space(mare_li.get_text(" ", strip=True))
        m = re.search(r"母の父[：:\s]*([^)）]+)", txt)
        if m:
            return clean_space(m.group(1))
    return ""


def parse_trainer_from_horse_cell(horse_cell: Any) -> str:
    """<p class="trainer"><a ...>高木 登</a><span class="division">(美浦)</span></p> -> '高木 登'"""
    if not horse_cell:
        return ""
    tr_el = horse_cell.select_one("p.trainer")
    if not tr_el:
        return ""
    a_el = tr_el.select_one("a")
    if a_el:
        name = clean_space(a_el.get_text(" ", strip=True))
        if name:
            return name
    clone = BeautifulSoup(str(tr_el), "html.parser")
    for dv in clone.select(".division"):
        dv.decompose()
    return clean_space(clone.get_text(" ", strip=True))


def parse_jockey_from_jockey_cell(jockey_cell: Any) -> str:
    if not jockey_cell:
        return ""
    jk_p = jockey_cell.select_one("p.jockey")
    if jk_p:
        a_el = jk_p.select_one("a")
        if a_el:
            name = clean_space(a_el.get_text(" ", strip=True))
            if name:
                return name
        return clean_space(jk_p.get_text(" ", strip=True))
    a_el = jockey_cell.select_one('a[onclick*="accessK.html"], a[href*="accessK.html"]')
    if a_el:
        return clean_space(a_el.get_text(" ", strip=True))
    return ""


def parse_frame_from_waku_cell(waku_cell: Any) -> int:
    if not waku_cell:
        return 0
    img = waku_cell.select_one("img")
    if img:
        alt = sanitize_text(img.get("alt", ""))
        src = sanitize_text(img.get("src", ""))
        m_alt = re.search(r"枠\s*([1-8])", alt)
        if m_alt:
            return int(m_alt.group(1))
        m_src = re.search(r"/waku/([1-8])\.", src, flags=re.IGNORECASE)
        if m_src:
            return int(m_src.group(1))
    txt = clean_space(waku_cell.get_text())
    if txt.isdigit() and 1 <= int(txt) <= 8:
        return int(txt)
    return 0


def parse_horse_no_from_num_cell(num_cell: Any) -> int:
    if not num_cell:
        return 0
    clone = BeautifulSoup(str(num_cell), "html.parser")
    for sp in clone.select(".horse_icon"):
        sp.decompose()
    txt = clean_space(clone.get_text())
    m = re.search(r"\b(1[0-8]|[1-9])\b", txt)
    if m:
        return int(m.group(1))
    return 0


def parse_corner_list(past_cell: Any) -> List[int]:
    """<div class="corner_list"><ul><li>10</li>...</ul></div> -> [10, 11, 8, 12]"""
    if not past_cell:
        return []
    corner_el = past_cell.select_one(".corner_list")
    if not corner_el:
        return []
    result: List[int] = []
    lis = corner_el.select("ul li")
    if lis:
        for li in lis:
            txt = clean_space(li.get_text(" ", strip=True))
            m = re.search(r"\b(\d{1,2})\b", txt)
            if m:
                result.append(int(m.group(1)))
        return result

    txt_all = clean_space(corner_el.get_text(" ", strip=True))
    if not txt_all:
        return []
    for m in re.finditer(r"\b(\d{1,2})\b", txt_all):
        result.append(int(m.group(1)))
    return result


def parse_max_head_count(past_cell: Any) -> Optional[int]:
    """<span class="max">14<span>頭</span></span> -> 14"""
    if not past_cell:
        return None
    max_el = past_cell.select_one(".max")
    if not max_el:
        return None
    txt = clean_space(max_el.get_text(" ", strip=True))
    m = re.search(r"\b(\d{1,2})\b", txt)
    if m:
        val = int(m.group(1))
        return val if val > 0 else None
    return None


def parse_past_distance(past_cell: Any) -> Optional[int]:
    """<span class="dist">2600芝</span> -> 2600"""
    if not past_cell:
        return None
    dist_el = past_cell.select_one(".dist")
    if not dist_el:
        return None
    txt = clean_space(dist_el.get_text(" ", strip=True))
    m = re.search(r"([1-3]?,?\d{3})", txt)
    if m:
        val = int(m.group(1).replace(",", ""))
        return val if val > 0 else None
    return None


def parse_past_races_from_row(tr: Any, max_races: int = 4) -> List[Dict[str, Any]]:
    """td.past（p1〜p4優先、なければ先頭から最大4つ）から通過順・頭数・距離を取得"""
    if not tr:
        return []

    past_cells: List[Any] = []
    for idx in range(1, max_races + 1):
        cell = tr.select_one(f"td.past.p{idx}")
        if cell:
            past_cells.append((f"p{idx}", cell))

    if not past_cells:
        all_past = tr.select("td.past")[:max_races]
        for idx, cell in enumerate(all_past, start=1):
            past_cells.append((f"p{idx}", cell))

    past_races: List[Dict[str, Any]] = []
    for slot, cell in past_cells[:max_races]:
        past_races.append(
            {
                "slot": slot,
                "corner_list": parse_corner_list(cell),
                "max": parse_max_head_count(cell),
                "dist": parse_past_distance(cell),
            }
        )
    return past_races


def parse_horse_row(tr: Any, fallback_idx: int = 0) -> Optional[Dict[str, Any]]:
    horse_cell = tr.select_one("td.horse")
    if not horse_cell:
        return None

    name_el = (
        horse_cell.select_one(".name_line .name a")
        or horse_cell.select_one(".name_line .name")
        or horse_cell.select_one(".name a")
    )
    horse_name = clean_space(name_el.get_text(" ", strip=True)) if name_el else ""
    if not horse_name:
        return None

    waku_cell = tr.select_one("td.waku")
    num_cell = tr.select_one("td.num")
    jockey_cell = tr.select_one("td.jockey")

    horse_no = parse_horse_no_from_num_cell(num_cell)
    if horse_no < 1 or horse_no > 18:
        horse_no = fallback_idx if (1 <= fallback_idx <= 18) else 0
    if horse_no < 1 or horse_no > 18:
        return None

    frame = parse_frame_from_waku_cell(waku_cell)
    if frame < 1 or frame > 8:
        frame = min(8, max(1, (horse_no + 1) // 2))

    past_races = parse_past_races_from_row(tr, max_races=4)

    return {
        "frame": frame,
        "horse_no": horse_no,
        "horse_name": horse_name,
        "sire": parse_sire_from_horse_cell(horse_cell),
        "bms": parse_bms_from_horse_cell(horse_cell),
        "jockey": parse_jockey_from_jockey_cell(jockey_cell),
        "trainer": parse_trainer_from_horse_cell(horse_cell),
        "past_races": past_races,
        "past_corner_lists": [p["corner_list"] for p in past_races],
        "past_head_counts": [p["max"] for p in past_races],
        "past_distances": [p["dist"] for p in past_races],
    }


def extract_race_meta_jra_html(
    soup: BeautifulSoup,
    fallback_date_yyyymmdd: str,
    fallback_venue: str,
    fallback_race_no: int,
    fallback_text_hint: str = "",
) -> Dict[str, Any]:
    date_line_txt = ""
    date_el = soup.select_one("#syutsuba .race_header .date_line .date, #syutsuba .date_line .date")
    if date_el:
        date_line_txt = clean_space(date_el.get_text(" ", strip=True))
    if not date_line_txt:
        opt_el = soup.select_one(".header_line .opt")
        if opt_el:
            date_line_txt = clean_space(opt_el.get_text(" ", strip=True))

    hint_combined = clean_space(f"{date_line_txt} {fallback_text_hint}")

    date_iso = ""
    m_ymd = re.search(
        r"(202\d)\s*年\s*(0?[1-9]|1[0-2])\s*月\s*(0?[1-9]|[12]\d|3[01])\s*日",
        date_line_txt or hint_combined,
    )
    if m_ymd:
        date_iso = f"{int(m_ymd.group(1)):04d}-{int(m_ymd.group(2)):02d}-{int(m_ymd.group(3)):02d}"
    if not date_iso:
        date_iso = format_date_iso(fallback_date_yyyymmdd)

    venue = sanitize_text(fallback_venue)
    if not venue and date_line_txt:
        m_v = re.search(rf"\d+\s*回\s*({'|'.join(VENUE_NAMES)})\s*\d+\s*日", date_line_txt)
        if m_v:
            venue = m_v.group(1)
        else:
            for vn in VENUE_NAMES:
                if vn in date_line_txt:
                    venue = vn
                    break

    race_no = int(fallback_race_no or 0)
    if race_no <= 0:
        rnum_img = soup.select_one("#syutsuba .race_title .race_number img")
        if rnum_img:
            m_rn = re.search(r"\b(1[0-2]|[1-9])\s*(?:レース|R)?", sanitize_text(rnum_img.get("alt", "")))
            if m_rn:
                race_no = int(m_rn.group(1))
    if race_no <= 0 and date_line_txt:
        m_rn2 = re.search(r"\b(1[0-2]|[1-9])\s*レース\b", date_line_txt)
        if m_rn2:
            race_no = int(m_rn2.group(1))
    if race_no <= 0:
        cur_rnum = soup.select_one("ul.race-num li.current img")
        if cur_rnum:
            m_rn3 = re.search(r"\b(1[0-2]|[1-9])\s*(?:レース|R)?", sanitize_text(cur_rnum.get("alt", "")))
            if m_rn3:
                race_no = int(m_rn3.group(1))

    race_name = ""
    rname_el = soup.select_one("#syutsuba .race_title .race_name, .race_title .race_name, .race_name")
    if rname_el:
        race_name = clean_space(rname_el.get_text(" ", strip=True))
    if not race_name:
        race_name = f"{race_no}R" if race_no > 0 else "レース"

    surface = "芝"
    distance = 0
    course_el = soup.select_one("#syutsuba .race_title .type .cell.course, .cell.course")
    if course_el:
        clone = BeautifulSoup(str(course_el), "html.parser")
        for cap in clone.select(".cap"):
            cap.decompose()
        course_txt = clean_space(clone.get_text(" ", strip=True))
        m_dist = re.search(r"([1-3]?,?\d{3})\s*(?:メートル|m)?", course_txt)
        if m_dist:
            distance = int(m_dist.group(1).replace(",", ""))
        detail_el = course_el.select_one(".detail")
        detail_txt = clean_space(detail_el.get_text(" ", strip=True)) if detail_el else course_txt
        if "ダート" in detail_txt or "ダート" in course_txt:
            surface = "ダート"
        elif "芝" in detail_txt or "芝" in course_txt:
            surface = "芝"

    return {
        "date": date_iso,
        "venue": venue,
        "surface": surface,
        "distance": distance,
        "race_no": race_no,
        "race_name": race_name,
    }


def parse_shutuba_from_html(
    html_str: str,
    fallback_date_yyyymmdd: str = "",
    fallback_venue: str = "",
    fallback_race_no: int = 0,
    fallback_text_hint: str = "",
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    soup = BeautifulSoup(html_str or "", "html.parser")
    meta = extract_race_meta_jra_html(
        soup=soup,
        fallback_date_yyyymmdd=fallback_date_yyyymmdd,
        fallback_venue=fallback_venue,
        fallback_race_no=fallback_race_no,
        fallback_text_hint=fallback_text_hint,
    )

    entries: List[Dict[str, Any]] = []
    seen_horse_nos: Set[int] = set()

    syutsuba_root = soup.select_one("#syutsuba")
    row_candidates = syutsuba_root.select("table tbody tr, table tr") if syutsuba_root else soup.select("table tr")

    row_counter = 0
    for tr in row_candidates:
        if len(entries) >= 18:
            break
        if not tr.select_one("td.horse"):
            continue
        row_counter += 1
        row_obj = parse_horse_row(tr, fallback_idx=row_counter)
        if not row_obj:
            continue
        if row_obj["horse_no"] in seen_horse_nos:
            continue
        seen_horse_nos.add(row_obj["horse_no"])
        entries.append(row_obj)

    entries.sort(key=lambda x: x["horse_no"])
    return meta, entries


def page_has_shutuba_rows(html_str: str) -> bool:
    if not html_str:
        return False
    soup = BeautifulSoup(html_str, "html.parser")
    return len(soup.select("td.horse .name_line .name")) > 0


# ==============================================================================
# Playwright ブラウザ操作（手順①〜③）
# ==============================================================================
def get_active_contexts(page: Page) -> List[Any]:
    contexts: List[Any] = [page]
    try:
        for fr in page.frames:
            if fr not in contexts:
                contexts.append(fr)
    except Exception:
        pass
    return contexts


def get_combined_html_and_text(page: Page) -> Tuple[str, str]:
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
            t = ctx.evaluate("() => (document.body ? (document.body.innerText || document.body.textContent || '') : '')")
            if t:
                text_chunks.append(clean_space(t))
        except Exception:
            pass
    return "\n".join(html_chunks), "\n".join(text_chunks)


def wait_for_jra_content(page: Page, delay: float = 0.8) -> None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=20000)
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass

    deadline = time.time() + max(2.5, delay * 4.0)
    while time.time() < deadline:
        html_part, _ = get_combined_html_and_text(page)
        if (
            page_has_shutuba_rows(html_part)
            or "pw01dde" in html_part
            or "pw01drl00" in html_part
            or "pw01drl10" in html_part
        ):
            break
        time.sleep(0.25)

    time.sleep(max(0.3, delay))


def step1_open_shutuba_top(page: Page, delay: float = 0.8) -> None:
    """JRAトップ -> 上部「出馬表」リンク（pw01dli00/F3）を開く"""
    page.goto(JRA_TOP_URL, wait_until="domcontentloaded", timeout=30000)
    time.sleep(max(0.4, delay))

    clicked = False
    try:
        loc = page.locator('a[data-ga-click="quick_pc-1"], a[onclick*="pw01dli00/F3"]')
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
                    const el = document.querySelector('a[data-ga-click="quick_pc-1"], a[onclick*="pw01dli00/F3"]');
                    if (el) { el.click(); return true; }
                    if (typeof window.doAction === 'function') {
                        window.doAction('/JRADB/accessD.html', 'pw01dli00/F3');
                        return true;
                    }
                    return false;
                }"""
            )
            clicked = True
        except Exception:
            pass

    if not clicked:
        page.goto(urljoin(JRA_TOP_URL, "/JRADB/accessD.html?CNAME=pw01dli00/F3"), wait_until="domcontentloaded", timeout=30000)

    wait_for_jra_content(page, delay=delay)


def step2_collect_day_links(page: Page) -> List[Dict[str, str]]:
    """
    手順①の開催日リンクのみを抽出（WIN5等は完全除外）:
    <a href="#" onclick="return doAction('/JRADB/accessD.html', 'pw01drl00052026050720261128/9F');">
      <i class="fa fa-chevron-circle-right" aria-hidden="true"></i>5回東京7日
    </a>
    """
    actions: List[Dict[str, str]] = []
    seen = set()
    kaisai_pattern = re.compile(rf"(\d+\s*回\s*({'|'.join(VENUE_NAMES)})\s*\d+\s*日)")

    for ctx in get_active_contexts(page):
        try:
            items = ctx.evaluate(
                """() => {
                    const out = [];
                    const anchors = Array.from(document.querySelectorAll('a[onclick], a[href]'));
                    for (const el of anchors) {
                        const onclick = el.getAttribute('onclick') || '';
                        const href = el.getAttribute('href') || '';
                        const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                        if (/win5/i.test(text + ' ' + onclick + ' ' + href)) continue;

                        let cname = '';
                        const mArg = onclick.match(/doAction\\s*\\(\\s*['"][^'"]+['"]\\s*,\\s*['"](pw01drl[^'"]+)['"]/i);
                        if (mArg) cname = mArg[1];
                        if (!cname) {
                            const mHref = href.match(/[?&]CNAME=(pw01drl[^&#"']+)/i);
                            if (mHref) cname = decodeURIComponent(mHref[1]);
                        }
                        if (!cname) continue;

                        out.push({ text, onclick, href, cname });
                    }
                    return out;
                }"""
            )
        except Exception:
            items = []

        for it in items or []:
            txt = clean_space(it.get("text", ""))
            onclick = sanitize_text(it.get("onclick", ""))
            href = sanitize_text(it.get("href", ""))
            cname = sanitize_text(it.get("cname", ""))

            m_kaisai = kaisai_pattern.search(txt)
            venue_from_code, ymd_from_code = decode_drl_cname(cname)
            venue = (m_kaisai.group(2) if m_kaisai else "") or venue_from_code
            yyyymmdd = ymd_from_code or extract_date_from_code(cname)
            label = (m_kaisai.group(1) if m_kaisai else txt) or f"{venue}_{yyyymmdd}"

            if not venue and not m_kaisai:
                continue

            key = cname
            if key in seen:
                continue
            seen.add(key)

            actions.append(
                {
                    "label": label,
                    "cname": cname,
                    "onclick": onclick,
                    "href": href,
                    "date_yyyymmdd": yyyymmdd,
                    "venue": venue,
                }
            )

    return actions


def open_day_link(page: Page, action: Dict[str, str], delay: float = 0.8) -> None:
    cname = action.get("cname", "")
    onclick = action.get("onclick", "")
    href = action.get("href", "")
    label = action.get("label", "")

    clicked = False
    for ctx in get_active_contexts(page):
        try:
            ok = ctx.evaluate(
                """(cfg) => {
                    const anchors = Array.from(document.querySelectorAll('a[onclick], a[href]'));
                    let target = null;
                    if (cfg.cname) {
                        target = anchors.find(el => ((el.getAttribute('onclick') || '') + ' ' + (el.getAttribute('href') || '')).includes(cfg.cname));
                    }
                    if (!target && cfg.label) {
                        target = anchors.find(el => (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().includes(cfg.label));
                    }
                    if (!target) return false;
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

    if not clicked and href and href != "#" and "pw01drl" in href:
        try:
            page.goto(urljoin(JRA_TOP_URL, href), wait_until="domcontentloaded", timeout=25000)
            clicked = True
        except Exception:
            pass

    if not clicked and cname:
        try:
            page.evaluate(
                """(c) => {
                    if (typeof window.doAction === 'function') {
                        window.doAction('/JRADB/accessD.html', c);
                    } else {
                        window.location.href = '/JRADB/accessD.html?CNAME=' + encodeURIComponent(c);
                    }
                }""",
                cname,
            )
            clicked = True
        except Exception:
            pass

    if clicked:
        wait_for_jra_content(page, delay=delay)


def step3_collect_race_links(page: Page, target_venue: str = "") -> List[Dict[str, Any]]:
    """
    開催日画面内の各レースリンク（1R〜12R）をHTML/DOMから抽出:
    <a href="/JRADB/accessD.html?CNAME=pw01dde0105202605070120261128/06">
      <img src="/JRADB/img/race_select/btn_race_num_g_s1.png" alt="1レース">
    </a>
    """
    race_links: List[Dict[str, Any]] = []
    seen_cnames: Set[str] = set()

    html_all, _ = get_combined_html_and_text(page)
    soup = BeautifulSoup(html_all or "", "html.parser")

    for a in soup.select("a[href]"):
        href = sanitize_text(a.get("href", ""))
        if not href or "pw01dde" not in href:
            continue

        m_cname = re.search(r"[?&]CNAME=(pw01dde[^&#\"']+)", href, flags=re.IGNORECASE)
        cname = m_cname.group(1) if m_cname else ""
        if not cname or cname in seen_cnames:
            continue

        v_from_code, r_no_from_code, ymd_from_code = decode_dde_cname(cname)

        img = a.select_one("img")
        alt = sanitize_text(img.get("alt", "")) if img else ""
        txt = clean_space(a.get_text(" ", strip=True))
        label = alt or txt or (f"{r_no_from_code}レース" if r_no_from_code else "レース")

        r_no = r_no_from_code
        if r_no <= 0:
            m_rn = re.search(r"(1[0-2]|[1-9])\s*(?:レース|R)", label)
            if m_rn:
                r_no = int(m_rn.group(1))

        if target_venue and v_from_code and v_from_code != target_venue:
            continue

        seen_cnames.add(cname)
        race_links.append(
            {
                "race_no": r_no,
                "venue": v_from_code,
                "date_yyyymmdd": ymd_from_code,
                "cname": cname,
                "href": href,
                "label": label,
            }
        )

    race_links.sort(key=lambda x: (x["race_no"] if x["race_no"] > 0 else 999, x["cname"]))
    return race_links


def open_race_page_by_href(page: Page, race_item: Dict[str, Any], delay: float = 0.8) -> None:
    href = race_item.get("href", "")
    cname = race_item.get("cname", "")
    target_url = urljoin(JRA_TOP_URL, href) if href else urljoin(JRA_TOP_URL, f"/JRADB/accessD.html?CNAME={cname}")
    page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
    wait_for_jra_content(page, delay=delay)


def should_keep_race(
    meta: Dict[str, Any],
    norm_date: str,
    clean_venue: str,
    race_filter_set: Set[int],
) -> bool:
    if norm_date:
        race_digits = "".join(ch for ch in str(meta.get("date", "")) if ch.isdigit())
        if race_digits and race_digits != norm_date:
            return False

    if clean_venue:
        venue = sanitize_text(meta.get("venue", ""))
        if venue and clean_venue not in venue:
            return False

    if race_filter_set:
        race_no = int(meta.get("race_no") or 0)
        if race_no > 0 and race_no not in race_filter_set:
            return False

    return True


def build_race_url(race_item: Dict[str, Any]) -> str:
    href = sanitize_text(race_item.get("href", ""))
    cname = sanitize_text(race_item.get("cname", ""))
    if href:
        return urljoin(JRA_TOP_URL, href)
    if cname:
        return urljoin(JRA_TOP_URL, f"/JRADB/accessD.html?CNAME={cname}")
    return ""


def build_sp_race_url(sp_cname: str) -> str:
    clean_cname = sanitize_text(sp_cname)
    if not clean_cname:
        return ""
    return urljoin(JRA_SP_BASE_URL, f"/JRADB/accessD.html?CNAME={clean_cname}")


def _normalize_class_text(text: str) -> str:
    s = clean_space(text)
    if not s:
        return ""
    trans = str.maketrans({
        "０": "0", "１": "1", "２": "2", "３": "3", "４": "4",
        "５": "5", "６": "6", "７": "7", "８": "8", "９": "9",
        "（": "(", "）": ")",
        "Ｉ": "I", "Ｖ": "V", "Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III",
    })
    s = s.translate(trans)
    s = s.replace("一勝", "1勝").replace("二勝", "2勝").replace("三勝", "3勝")
    return s


def _classify_text_to_class(text: str) -> str:
    import re
    norm = _normalize_class_text(text)
    if not norm:
        return ""
    if "新馬" in norm:
        return "新馬"
    if "未勝利" in norm:
        return "未勝利"
    if (
        "オープン" in norm
        or "リステッド" in norm
        or re.search(r"(?:^|[\s(/[(])(?:OP|L|G[123]|G(?:I|II|III))(?:$|[\s)/\]])", norm, flags=re.IGNORECASE)
    ):
        return "オープン"
    m_cls = re.search(r"([123])\s*勝(?:\s*クラス)?", norm)
    if m_cls:
        return f"{m_cls.group(1)}勝クラス"
    return ""


def extract_race_class_from_html(
    html_str: str,
    race_name: str = "",
    fallback_text_hint: str = "",
) -> str:
    """
    出馬表HTML・レース名・補足テキストからクラス表記を抽出する。
    タイトル/見出し領域を優先し、ページ全文の誤検出を避ける。
    取得できない場合は空文字 "" を返す。
    """
    cls_from_name = _classify_text_to_class(race_name)
    if cls_from_name:
        return cls_from_name

    if html_str:
        soup = BeautifulSoup(html_str, "html.parser")
        for sel in (
            "#syutsuba .race_title .type",
            "#syutsuba .race_title .race_info",
            "#syutsuba .race_header .race_info",
            "#syutsuba .race_title",
            ".race_title .type",
            ".race_title",
        ):
            el = soup.select_one(sel)
            if not el:
                continue
            txt = clean_space(el.get_text(" ", strip=True))
            cls_hit = _classify_text_to_class(txt)
            if cls_hit:
                return cls_hit

    if fallback_text_hint and len(fallback_text_hint) <= 400:
        return _classify_text_to_class(fallback_text_hint)
    return ""


def build_race_object(
    meta: Dict[str, Any],
    entries: List[Dict[str, Any]],
    fallback_venue: str = "",
    shutuba_lnk: str = "",
    sp_cname: str = "",
    race_class: str = "",
) -> Dict[str, Any]:
    date_str = sanitize_text(meta.get("date", ""))
    venue = sanitize_text(meta.get("venue", "")) or sanitize_text(fallback_venue)
    race_no = int(meta.get("race_no") or 0)
    digits = "".join(ch for ch in date_str if ch.isdigit()) or "00000000"
    shutuba_id = f"{digits}_{venue or '不明'}_{race_no}"
    clean_sp_cname = sanitize_text(sp_cname)
    return {
        "shutuba_id": shutuba_id,
        "shutuba_lnk": sanitize_text(shutuba_lnk),
        "sp_cname": clean_sp_cname,
        "shutuba_sp_lnk": build_sp_race_url(clean_sp_cname),
        "date": date_str,
        "venue": venue,
        "surface": sanitize_text(meta.get("surface", "芝")) or "芝",
        "distance": int(meta.get("distance") or 0),
        "race_no": race_no,
        "race_name": sanitize_text(meta.get("race_name", "")) or (f"{race_no}R" if race_no > 0 else "レース"),
        "race_class": sanitize_text(race_class),
        "entries": entries,
    }


def _open_race_page_with_retry(page: Page, race_item: Dict[str, Any], delay: float = 0.8, retries: int = 2) -> None:
    """レースページ遷移をリトライ付きで実行し、失敗時は直接URLへフォールバックする。"""
    last_err: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            open_race_page_by_href(page, race_item, delay=delay)
            html_part, _ = get_combined_html_and_text(page)
            if page_has_shutuba_rows(html_part):
                return
        except Exception as exc:
            last_err = exc
        if attempt < retries:
            time.sleep(max(0.5, delay))
    if last_err is not None:
        raise last_err


def crawl_shutuba(
    target_date: str = "",
    target_venue: str = "",
    target_races: str = "",
    headless: bool = True,
    delay: float = 0.8,
    debug_html_path: str = "",
) -> List[Dict[str, Any]]:
    norm_date = normalize_date_str(target_date)
    clean_venue = sanitize_text(target_venue)
    race_filter_set: Set[int] = set()
    for part in str(target_races or "").split(","):
        p = part.strip()
        if p.isdigit():
            race_filter_set.add(int(p))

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
            step1_open_shutuba_top(page, delay=delay)
            day_links = step2_collect_day_links(page)
            print(f"検出された開催日リンク数: {len(day_links)} 件 -> {[d['label'] for d in day_links]}")

            for d_idx, day_act in enumerate(day_links):
                day_label = day_act.get("label", "")
                day_yyyymmdd = day_act.get("date_yyyymmdd", "")
                day_venue = day_act.get("venue", "") or clean_venue

                if norm_date and day_yyyymmdd and day_yyyymmdd != norm_date:
                    print(f"開催日スキップ（指定日 {format_date_iso(norm_date)} 以外）: {day_label}")
                    continue

                if clean_venue and day_act.get("venue") and day_act.get("venue") != clean_venue:
                    print(f"開催日スキップ（他場）: {day_label}")
                    continue

                if d_idx > 0:
                    step1_open_shutuba_top(page, delay=delay)

                eff_day_date = day_yyyymmdd or norm_date
                print(f"① 開催日へ遷移中: {day_label} (日付: {format_date_iso(eff_day_date) or '不明'})")
                open_day_link(page, day_act, delay=delay)

                race_links = step3_collect_race_links(page, target_venue=day_venue)
                print(f"  -> 検出されたレースリンク数: {len(race_links)} 件")

                for r_item in race_links:
                    r_no = int(r_item.get("race_no") or 0)
                    if race_filter_set and r_no > 0 and r_no not in race_filter_set:
                        continue

                    open_race_page_by_href(page, r_item, delay=delay)
                    r_html, r_text = get_combined_html_and_text(page)
                    eff_venue = r_item.get("venue") or day_venue
                    r_date = r_item.get("date_yyyymmdd") or eff_day_date

                    meta, entries = parse_shutuba_from_html(
                        r_html,
                        fallback_date_yyyymmdd=r_date,
                        fallback_venue=eff_venue,
                        fallback_race_no=r_no,
                        fallback_text_hint=r_text,
                    )

                    if entries and should_keep_race(meta, norm_date, clean_venue, race_filter_set):
                        shutuba_lnk = build_race_url(r_item)
                        sp_cname = extract_sp_cname_from_html(r_html)
                        race_class = extract_race_class_from_html(
                            r_html,
                            race_name=meta.get("race_name", ""),
                            fallback_text_hint=r_text,
                        )
                        race_obj = build_race_object(
                            meta,
                            entries,
                            fallback_venue=eff_venue,
                            shutuba_lnk=shutuba_lnk,
                            sp_cname=sp_cname,
                            race_class=race_class,
                        )
                        if race_obj["shutuba_id"] not in seen_shutuba_ids:
                            seen_shutuba_ids.add(race_obj["shutuba_id"])
                            collected_races.append(race_obj)
                            cls_disp = race_obj.get("race_class") or "未分類"
                            print(
                                f"  ② 取得完了: {race_obj['date']} {race_obj['venue']} "
                                f"{race_obj['race_no']}R {race_obj['race_name']} "
                                f"[{cls_disp}] ({race_obj['surface']}{race_obj['distance']}m・{len(entries)}頭)"
                            )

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
        races = crawl_shutuba(
            target_date=args.date,
            target_venue=args.venue,
            target_races=args.races,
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
            print("※条件に一致するレースが0件でした。--headful と --debug-html debug.html を付けて実行すると画面状況を確認できます。")
    except KeyboardInterrupt:
        print("\n中断されました。")
        sys.exit(1)
    except Exception as e:
        print(f"\n[エラー] 処理中に問題が発生しました: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()