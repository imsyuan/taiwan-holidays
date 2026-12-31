#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""從 data/ 產生靜態 SEO／AEO 落地頁與 sitemap.xml。

首頁是 JavaScript 渲染的互動行事曆，搜尋引擎與 AI 答題引擎抓不到內容；
本腳本改用純靜態 HTML 把「某年國定假日、連假、補班日、請假攻略」寫成可直接被引用的頁面。

只使用標準函式庫。產出（以 data/years.json 中「今年（含）以後」的年度為準）：

    <year>/index.html           年度總覽：連假、假期表、補班日、請假攻略、FAQ、API 連結
    <year>/<slug>/index.html    每個 3 天以上的連假一頁：日期、請假方案、逐日表、前後連假、FAQ
    calendar/index.html         日曆訂閱說明頁（.ics 本身由 scripts/generate_ics.py 產生）
    sitemap.xml                 重新產生（保留 / 與 /api、加入 /calendar/）
    index.html                  只重寫 <!-- pages:begin/end --> 內鏈區塊（頁尾與 <noscript>），其餘手寫內容不動

請假方案的演算法移植自 mcp/src/engine/index.ts 的 optimizeLeave（bridgePlans），
頁面上的方案與 MCP 工具回傳完全一致；parity 測試見 scripts/test_generate_pages.py。

用法：
    python3 scripts/generate_pages.py            # 產生／更新頁面與 sitemap.xml
    python3 scripts/generate_pages.py --check    # 只檢查是否過期，過期則以非零碼結束
"""

import html
import json
import re
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import en_pages
import poster

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SCRIPTS_DIR = ROOT / "scripts"
# 這些腳本決定頁面內容；sitemap 的 lastmod 會一併參考它們的最後變動日。
PAGE_SCRIPTS = ("generate_pages.py", "en_pages.py", "poster.py")

SITE = "https://tw-holidays.gooliya.com"
SITE_NAME = "Taiwan Holidays"
CDN = "https://cdn.jsdelivr.net/gh/imsyuan/taiwan-holidays/data"
GITHUB = "https://github.com/imsyuan/taiwan-holidays"
MCP_ENDPOINT = "https://mcp.tw-holidays.gooliya.com/mcp"
MCP_DOCS = f"{GITHUB}/blob/main/mcp/README.md"
DATA_SOURCE_URL = "https://data.gov.tw/dataset/14718"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
OG_IMAGE = f"{SITE}/img/og-image-v2.png"
GA_ID = "G-XRPQC1GM0S"
STATIC_CSS = "/static.css?v=2"
GENERATED_MARK = "<!-- generated-by: scripts/generate_pages.py -->"

# 首頁 index.html 內由本腳本維護的區塊（標記之間的內容會被整段重寫，標記本身保留）。
PAGES_BLOCK = ("<!-- pages:begin -->", "<!-- pages:end -->")
PAGES_NOSCRIPT_BLOCK = ("<!-- pages-noscript:begin -->", "<!-- pages-noscript:end -->")
HOME_FAQ_BLOCK = ("<!-- home-faq:begin -->", "<!-- home-faq:end -->")
HOME_FAQ_HTML_BLOCK = ("<!-- home-faq-html:begin -->", "<!-- home-faq-html:end -->")
TODAY_ANSWER_BLOCK = ("<!-- today-answer:begin -->", "<!-- today-answer:end -->")
# 首頁「今天台灣放假嗎？」靜態清單列幾個接下來的假日（全部寫在 HTML 裡；已過去的由 today-answer.js 收起來）。
UPCOMING_LIMIT = 5
TODAY_JS = "/today-answer.js?v=1"

# 線上 /api.html 會 307 轉到 /api（Cloudflare 靜態資源預設去掉 .html），所以 canonical／sitemap 用 /api。
API_PATH = "/api"
ICS_PATH = "/calendar/tw-holidays.ics"
ICS_URL = f"{SITE}{ICS_PATH}"
WEBCAL_URL = "webcal://tw-holidays.gooliya.com" + ICS_PATH

# 年度規則：只產生「今年（含）以後」的年度。
#   MIN_YEAR_OFFSET = 0  → 今年起；改成 -1 就會連去年一起產生。
MIN_YEAR_OFFSET = 0

# 連假定義：連續放假（isHoliday=true，含週末）>= MIN_RUN_DAYS 天，不跨年度計算。
MIN_RUN_DAYS = 3

# 請假方案：等同呼叫 MCP optimize_leave(year, annualLeaveDays=LEAVE_BUDGET)。
LEAVE_BUDGET = 5
PLANS_PER_RUN = 3
HUB_EXTRA_PLANS = 5

# 與 mcp/src/engine/index.ts 相同的補班關鍵字；下列描述不能拿來當連假名稱。
MAKEUP_KEYWORDS = ("調整上班", "補行上班", "補班")
NON_NAME_KEYWORDS = ("補假", "調整放假", "彈性放假")

# 連假命名優先序（由高到低）：春節＞清明＞端午＞中秋＞國慶＞元旦＞其他。
# (slug, 顯示名稱, 別名（可為 None，會出現在標題補充搜尋詞）, 資料中會出現的關鍵字)
HOLIDAY_GROUPS = [
    ("lunar-new-year", "春節", "農曆新年", ("春節", "農曆除夕", "小年夜")),
    ("tomb-sweeping", "清明", "清明節、兒童節", ("清明節", "民族掃墓節", "兒童節")),
    ("dragon-boat", "端午", "端午節", ("端午節",)),
    ("mid-autumn", "中秋", "中秋節", ("中秋節",)),
    ("national-day", "國慶", "雙十節", ("國慶日",)),
    ("new-year", "元旦", "開國紀念日", ("開國紀念日", "元旦")),
    ("peace-memorial-day", "二二八和平紀念日", "228 連假", ("和平紀念日",)),
    ("labor-day", "勞動節", "五一勞動節", ("勞動節",)),
    ("teachers-day", "教師節", "孔子誕辰紀念日", ("教師節", "孔子誕辰紀念日")),
    ("taiwan-retrocession-day", "光復節", "臺灣光復節", ("光復",)),
    ("constitution-day", "行憲紀念日", "聖誕節", ("行憲紀念日",)),
]

WEEK_CHARS = "一二三四五六日"  # date.weekday(): 0=一 … 6=日


# ---------------------------------------------------------------------------
# 基本工具
# ---------------------------------------------------------------------------

def esc(text):
    return html.escape(str(text), quote=True)


def parse_compact(compact):
    return date(int(compact[:4]), int(compact[4:6]), int(compact[6:8]))


def compact_to_iso(compact):
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def iso_to_date(iso):
    return date(int(iso[:4]), int(iso[5:7]), int(iso[8:10]))


def wk(d):
    return WEEK_CHARS[d.weekday()]


def md(d):
    return f"{d.month}/{d.day}"


def mdw(d, year=None):
    """6/9（三）；給 year 且日期不在該年時加年份（2028/1/2（日）），其餘輸出不變。"""
    if year is not None and d.year != year:
        return f"{d.year}/{d.month}/{d.day}（{wk(d)}）"
    return f"{d.month}/{d.day}（{wk(d)}）"


def long_date(d):
    return f"{d.month} 月 {d.day} 日（週{wk(d)}）"


def time_tag(d, text=None):
    return f'<time datetime="{d.isoformat()}">{esc(text if text is not None else mdw(d))}</time>'


def date_span(start, end):
    return f"{md(start)}–{md(end)}"


def join_dates(dates, year=None):
    return "、".join(mdw(d, year) for d in dates)


def json_ld(obj):
    """以 <script type=application/ld+json> 輸出；把 </ 轉義避免提早關閉 script。"""
    text = json.dumps(obj, ensure_ascii=False, indent=2).replace("</", "<\\/")
    return f'<script type="application/ld+json">\n{text}\n</script>'


# ---------------------------------------------------------------------------
# 資料讀取
# ---------------------------------------------------------------------------

def load_years():
    with open(DATA_DIR / "years.json", encoding="utf-8") as f:
        return sorted(int(y) for y in json.load(f)["years"])


def load_year(year):
    with open(DATA_DIR / f"{year}.json", encoding="utf-8") as f:
        calendar = json.load(f)
    with open(DATA_DIR / str(year) / "holidays.json", encoding="utf-8") as f:
        holidays = json.load(f)
    with open(DATA_DIR / str(year) / "makeup-workdays.json", encoding="utf-8") as f:
        makeup = json.load(f)
    calendar.sort(key=lambda e: e["date"])
    return calendar, holidays, makeup


def select_years(all_years, today):
    """年度規則：回傳 >= (今年 + MIN_YEAR_OFFSET) 的年度，升冪。"""
    min_year = today.year + MIN_YEAR_OFFSET
    return [y for y in sorted(all_years) if y >= min_year]


# ---------------------------------------------------------------------------
# 請假引擎（移植自 mcp/src/engine/index.ts；輸出必須與 TS 版逐字相同）
# ---------------------------------------------------------------------------

def is_makeup_workday(day):
    return (not day["isHoliday"]) and any(k in day["description"] for k in MAKEUP_KEYWORDS)


def off_runs(days):
    """連續放假（isHoliday=true）的最大區段，回傳 (start_idx, end_idx) 列表。"""
    runs = []
    i = 0
    n = len(days)
    while i < n:
        if days[i]["isHoliday"]:
            start = i
            while i < n and days[i]["isHoliday"]:
                i += 1
            runs.append((start, i - 1))
        else:
            i += 1
    return runs


def bridge_plans(days, annual_leave_days):
    """相鄰兩段放假之間的上班日若 <= 預算，全請掉就能把兩段接成一段。"""
    runs = off_runs(days)
    plans = []
    for r in range(len(runs) - 1):
        left_start, left_end = runs[r]
        right_start, right_end = runs[r + 1]
        gap = right_start - left_end - 1
        if gap < 1 or gap > annual_leave_days:
            continue
        leave_dates = [compact_to_iso(days[i]["date"]) for i in range(left_end + 1, right_start)]
        total = right_end - left_start + 1
        plans.append({
            "leaveDates": leave_dates,
            "offRange": {
                "start": compact_to_iso(days[left_start]["date"]),
                "end": compact_to_iso(days[right_end]["date"]),
            },
            "totalDaysOff": total,
            "leaveSpent": gap,
            "efficiency": total / gap,
        })
    # TS: b.efficiency - a.efficiency || b.totalDaysOff - a.totalDaysOff || a.start.localeCompare(b.start)
    plans.sort(key=lambda p: (-p["efficiency"], -p["totalDaysOff"], p["offRange"]["start"]))
    return plans


def optimize_leave(calendar, annual_leave_days):
    """等同 MCP optimize_leave（不帶 range）：整年所有可「橋接」的請假方案，依效率排序。"""
    if not isinstance(annual_leave_days, int) or annual_leave_days < 1:
        raise ValueError("annual_leave_days must be a positive integer")
    days = sorted(calendar, key=lambda d: d["date"])
    return bridge_plans(days, annual_leave_days)


# ---------------------------------------------------------------------------
# 連假（run）與命名
# ---------------------------------------------------------------------------

def is_nameable(description):
    return bool(description) and not any(k in description for k in NON_NAME_KEYWORDS)


def classify_run(entries):
    """依優先序決定連假的 slug 與名稱；找不到具名假日時回傳 fallback。"""
    names = [e["description"] for e in entries if is_nameable(e["description"])]
    for slug, label, alias, keywords in HOLIDAY_GROUPS:
        if any(k in n for n in names for k in keywords):
            return slug, label, alias
    start = parse_compact(entries[0]["date"])
    return f"holiday-{start.month:02d}{start.day:02d}", f"{start.month}/{start.day} 起", None


def unique_slugs(slugs):
    """同一年內 slug 重複時加 -2、-3 …。"""
    seen = {}
    out = []
    for s in slugs:
        seen[s] = seen.get(s, 0) + 1
        out.append(s if seen[s] == 1 else f"{s}-{seen[s]}")
    return out


def find_runs(calendar, min_days=MIN_RUN_DAYS):
    """年度內 >= min_days 的連續放假區段，附 slug／名稱（slug 在年內唯一）。"""
    days = sorted(calendar, key=lambda d: d["date"])
    runs = []
    for s, e in off_runs(days):
        if e - s + 1 < min_days:
            continue
        entries = days[s:e + 1]
        slug, label, alias = classify_run(entries)
        holiday_names = []
        for en in entries:
            if en["description"] and en["description"] not in holiday_names:
                holiday_names.append(en["description"])
        runs.append({
            "start": parse_compact(entries[0]["date"]),
            "end": parse_compact(entries[-1]["date"]),
            "length": len(entries),
            "entries": entries,
            "slug": slug,
            "label": label,
            "alias": alias,
            "name": f"{label}連假",
            "holiday_names": holiday_names,
            "weekend_days": sum(1 for en in entries if parse_compact(en["date"]).weekday() >= 5),
            "buja_days": sum(1 for en in entries if en["description"] == "補假"),
        })
    for run, slug in zip(runs, unique_slugs([r["slug"] for r in runs])):
        run["slug"] = slug
    return runs


def plans_for_run(run, year_plans):
    """包含整段連假的引擎方案（最多左右各一），維持引擎排序。"""
    s, e = run["start"].isoformat(), run["end"].isoformat()
    return [p for p in year_plans if p["offRange"]["start"] <= s and p["offRange"]["end"] >= e][:PLANS_PER_RUN]


def combined_plan(run, plans):
    """方案一＋方案二（連假前後都請）合併後的結果；兩側方案都存在時才有。"""
    s, e = run["start"].isoformat(), run["end"].isoformat()
    left = next((p for p in plans if p["offRange"]["start"] < s and p["offRange"]["end"] == e), None)
    right = next((p for p in plans if p["offRange"]["start"] == s and p["offRange"]["end"] > e), None)
    if not left or not right:
        return None
    leave = left["leaveDates"] + right["leaveDates"]
    start, end = left["offRange"]["start"], right["offRange"]["end"]
    total = (iso_to_date(end) - iso_to_date(start)).days + 1
    return {
        "leaveDates": leave,
        "offRange": {"start": start, "end": end},
        "totalDaysOff": total,
        "leaveSpent": len(leave),
        "efficiency": total / len(leave),
        "combined": True,
    }


# ---------------------------------------------------------------------------
# 年度模型
# ---------------------------------------------------------------------------

def build_year(year, all_years_loaded):
    calendar, holidays, makeup = all_years_loaded[year]
    runs = find_runs(calendar)
    plans = optimize_leave(calendar, LEAVE_BUDGET)
    run_lookup = {}
    for run in runs:
        d = run["start"]
        while d <= run["end"]:
            run_lookup[d] = run
            d += timedelta(days=1)
        run["plans"] = plans_for_run(run, plans)
        run["combo"] = combined_plan(run, run["plans"])
    # 沒有接在 3 天以上連假的方案（例如週三的單日假期）
    covered = set()
    for run in runs:
        for p in run["plans"]:
            covered.add((p["offRange"]["start"], p["offRange"]["end"]))
    extra_plans = [p for p in plans if (p["offRange"]["start"], p["offRange"]["end"]) not in covered
                   and p["efficiency"] >= 2][:HUB_EXTRA_PLANS]

    off_days = sum(1 for e in calendar if e["isHoliday"])
    by_date = {parse_compact(e["date"]): e for e in calendar}
    off_len = {}
    for s, e in off_runs(calendar):
        for i in range(s, e + 1):
            off_len[parse_compact(calendar[i]["date"])] = e - s + 1
    longest = max(runs, key=lambda r: (r["length"], -r["start"].toordinal())) if runs else None
    return {
        "year": year,
        "calendar": calendar,
        "prev_calendar": all_years_loaded[year - 1][0] if (year - 1) in all_years_loaded else None,
        "next_calendar": all_years_loaded[year + 1][0] if (year + 1) in all_years_loaded else None,
        "by_date": by_date,
        "holidays": holidays,
        "makeup": makeup,
        "makeup_dates": [parse_compact(e["date"]) for e in makeup],
        "runs": runs,
        "run_lookup": run_lookup,
        "off_len": off_len,
        "plans": plans,
        "extra_plans": extra_plans,
        "longest": longest,
        "total_days": len(calendar),
        "off_days": off_days,
        "work_days": len(calendar) - off_days,
        "buja_count": sum(1 for h in holidays if h["description"] == "補假"),
        "weekend_holiday_count": sum(1 for h in holidays if parse_compact(h["date"]).weekday() >= 5
                                     and h["description"] != "補假"),
        "leads_into_next_year": bool(calendar) and calendar[-1]["isHoliday"]
                                and parse_compact(calendar[-1]["date"]).weekday() < 5,
        "flex_holiday_count": sum(1 for e in calendar if "彈性放假" in e["description"]),
    }


def no_makeup_since(all_years_loaded):
    """資料中「從哪一年起之後每年補班日都是 0」；沒有這種年度時回傳 None。"""
    years = sorted(all_years_loaded)
    since = None
    for y in reversed(years):
        if all_years_loaded[y][2]:
            break
        since = y
    return since


# ---------------------------------------------------------------------------
# HTML 片段
# ---------------------------------------------------------------------------

def page_head(title, description, canonical, og_type, extra_ld, extra_head="", lang="zh-TW", locale="zh_TW"):
    ga = f"""    <!-- Google tag (gtag.js) -->
    <script async src="https://www.googletagmanager.com/gtag/js?id={GA_ID}"></script>
    <script>
        window.dataLayer = window.dataLayer || [];
        function gtag() {{ dataLayer.push(arguments); }}
        gtag('js', new Date());
        gtag('config', '{GA_ID}');
    </script>"""
    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    {GENERATED_MARK}
{ga}
    <title>{esc(title)}</title>
    <meta name="description" content="{esc(description)}">
    <link rel="icon" type="image/png" href="/img/favicon.png">
    <link rel="canonical" href="{esc(canonical)}">
    <meta property="og:type" content="{og_type}">
    <meta property="og:site_name" content="{SITE_NAME}">
    <meta property="og:locale" content="{locale}">
    <meta property="og:url" content="{esc(canonical)}">
    <meta property="og:title" content="{esc(title)}">
    <meta property="og:description" content="{esc(description)}">
    <meta property="og:image" content="{OG_IMAGE}">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:url" content="{esc(canonical)}">
    <meta name="twitter:title" content="{esc(title)}">
    <meta name="twitter:description" content="{esc(description)}">
    <meta name="twitter:image" content="{OG_IMAGE}">
    <meta name="theme-color" content="#F8FAFC" media="(prefers-color-scheme: light)">
    <meta name="theme-color" content="#0B1220" media="(prefers-color-scheme: dark)">
    <link rel="stylesheet" href="{STATIC_CSS}">
{extra_head}{extra_ld}
</head>
"""


def site_header(years, current_year=None, en_href="/en/"):
    links = ['<a href="/">互動行事曆</a>']
    for y in years:
        cur = ' aria-current="page"' if y == current_year else ""
        links.append(f'<a href="/{y}/"{cur}>{y} 年</a>')
    links.append('<a href="/api.html">JSON API</a>')
    links.append(f'<a href="{en_href}" hreflang="en">EN</a>')
    return f"""<body>
    <a class="skip-link" href="#main">跳到主要內容</a>
    <header class="site-header">
        <div class="container">
            <a class="brand" href="/">{SITE_NAME}<span>台灣國定假日行事曆</span></a>
            <nav class="site-nav" aria-label="網站導覽">{''.join(links)}</nav>
        </div>
    </header>
    <main id="main" class="container">
"""


def site_footer():
    return f"""    </main>
    <footer class="site-footer container">
        <p>資料來源：<a href="{DATA_SOURCE_URL}" rel="noopener noreferrer">政府資料開放平台／行政院人事行政總處「中華民國政府行政機關辦公日曆表」</a>（資料集 14718），每週自動同步；以政府最終公告為準。</p>
        <p>資料以 <a href="{LICENSE_URL}" rel="noopener noreferrer">CC BY 4.0</a> 釋出、程式碼採 MIT License。原始碼與資料產生腳本：<a href="{GITHUB}" rel="noopener noreferrer">GitHub imsyuan/taiwan-holidays</a>。本頁由 <code>scripts/generate_pages.py</code> 從 <code>data/</code> 自動產生，不含人工維護的數字。</p>
    </footer>
</body>
</html>
"""


def breadcrumb_html(items):
    lis = []
    for i, (name, href) in enumerate(items):
        if i == len(items) - 1 or not href:
            lis.append(f'<li aria-current="page">{esc(name)}</li>')
        else:
            lis.append(f'<li><a href="{esc(href)}">{esc(name)}</a></li>')
    return f'<nav class="breadcrumb" aria-label="麵包屑"><ol>{"".join(lis)}</ol></nav>'


def breadcrumb_ld(items):
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": name, "item": url}
            for i, (name, url) in enumerate(items)
        ],
    }


def faq_ld(faqs):
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}}
            for q, a in faqs
        ],
    }


def faq_html(faqs):
    parts = ['<section class="card faq" aria-labelledby="faq-h"><h2 id="faq-h">常見問題</h2>']
    for q, a in faqs:
        parts.append(f"<h3>{esc(q)}</h3><p>{esc(a)}</p>")
    parts.append("</section>")
    return "\n".join(parts)


def run_url(year, run):
    return f"/{year}/{run['slug']}/"


def plan_sentence(plan, year=None):
    """「請 2 天（2/11（四）、2/12（五）），可從 2/4（四）連休到 2/14（日），共 11 天」；給 year 時跨年的日期會加年份。"""
    leave = [iso_to_date(x) for x in plan["leaveDates"]]
    s, e = iso_to_date(plan["offRange"]["start"]), iso_to_date(plan["offRange"]["end"])
    return (f"請 {plan['leaveSpent']} 天（{join_dates(leave, year)}），"
            f"可從 {mdw(s, year)} 連休到 {mdw(e, year)}，共 {plan['totalDaysOff']} 天")


def plan_html(index, plan, run_name):
    leave = [iso_to_date(x) for x in plan["leaveDates"]]
    s, e = iso_to_date(plan["offRange"]["start"]), iso_to_date(plan["offRange"]["end"])
    combo = plan.get("combined")
    title = f"方案{'一二三四五'[index]}" + ("（方案一＋方案二合併，連假前後都請）" if combo else "")
    eff = f"{round(plan['efficiency'], 2):g}"
    return f"""<article class="plan{' combo' if combo else ''}">
<h3>{esc(title)}</h3>
<p class="plan-summary">請 <b>{plan['leaveSpent']}</b> 天，連休 <b>{plan['totalDaysOff']}</b> 天（每請 1 天假換到 {eff} 天假期）</p>
<p>請假日期：{"、".join(time_tag(d) for d in leave)}</p>
<p>連休區間：{time_tag(s)} 至 {time_tag(e)}，共 {plan['totalDaysOff']} 天：{len(leave)} 天請假，其餘 {plan['totalDaysOff'] - len(leave)} 天是{esc(run_name)}、週末或其他放假日。</p>
</article>"""


# ---------------------------------------------------------------------------
# 年度總覽頁
# ---------------------------------------------------------------------------

def makeup_sentence(ym, since):
    y = ym["year"]
    if ym["makeup"]:
        dates = "、".join(mdw(d) for d in ym["makeup_dates"])
        return (f"{y} 年有 {len(ym['makeup'])} 天補班日：{dates}。補班日是上班日，"
                f"計算連假與請假時都視為工作日。")
    text = f"{y} 年沒有任何補班日。"
    if since is not None and since <= y:
        if since < y:
            text += f"依本站資料，{since} 年起政府公告的辦公日曆都沒有補班日，"
        else:
            text += f"依本站資料，{y} 年起政府公告的辦公日曆不再有補班日，"
        text += "國定假日遇上週六、週日時改以「補假」處理"
        if ym["flex_holiday_count"] == 0:
            text += "，也沒有過去那種需要週六補班的「彈性放假」"
        text += "。"
    return text


def faq_total(ym):
    y = ym["year"]
    return (
        f"{y} 年台灣有幾天國定假日？",
        f"依政府公告的辦公日曆，{y} 年有 {len(ym['holidays'])} 筆放假紀錄（含 {ym['buja_count']} 天補假，"
        f"以及 {ym['weekend_holiday_count']} 個落在週六、週日的假日），全年 {ym['total_days']} 天中放假 "
        f"{ym['off_days']} 天（含週末）、上班 {ym['work_days']} 天。",
    )


ROC_FAQ_FROM_YEAR = 2027  # 民國年 FAQ 只用在這個年度（含）以後；更早的年度維持原本的頁面


def roc_holidays_faq(ym):
    """「{民國年} 年（{西元}）國定假日有哪幾天？」：把 data/<year>/holidays.json 的每一筆（含補假）逐日列出，不手打。"""
    y = ym["year"]
    if y < ROC_FAQ_FROM_YEAR or not ym["holidays"]:
        return None
    roc = poster.roc_year(y)
    items = "、".join(f"{mdw(parse_compact(h['date']))}{h['description']}" for h in ym["holidays"])
    return (
        f"{roc} 年（{y}）國定假日有哪幾天？",
        f"民國 {roc} 年就是西元 {y} 年。依政府公告的辦公日曆，{roc} 年（{y}）共有 {len(ym['holidays'])} 筆放假紀錄"
        f"（含 {ym['buja_count']} 天補假）：{items}。"
        + ("全年沒有補班日。" if not ym["makeup"] else f"全年有 {len(ym['makeup'])} 天補班日。"),
    )


def next_roc_faq(ym, all_years):
    """「{民國年+1} 年（{西元+1}）行事曆公布了嗎？」：下一年還沒有資料時才出現；不列任何下一年的日期。"""
    y = ym["year"]
    if y < ROC_FAQ_FROM_YEAR or (y + 1) in all_years:
        return None
    ny, nroc = y + 1, poster.roc_year(y + 1)
    return (
        f"{nroc} 年（{ny}）行事曆公布了嗎？",
        f"民國 {nroc} 年就是西元 {ny} 年。截至目前，本站資料只到 {y} 年，行政院人事行政總處還沒有公布 {nroc} 年（{ny}）的辦公日曆，"
        f"所以這裡不放任何 {ny} 年的假日日期。人事行政總處通常在前一年公布隔年的辦公日曆；公布後本站會同步更新，"
        f"並新增 {ny} 年頁面。",
    )


def faq_runs(ym):
    """連假有幾個、合計幾天、各是哪幾天；沒有連假時回傳 None。"""
    y, runs = ym["year"], ym["runs"]
    if not runs:
        return None
    total = sum(r["length"] for r in runs)
    return (
        f"{y} 年有幾個連假？有哪些？",
        f"{y} 年（民國 {poster.roc_year(y)} 年）共有 {len(runs)} 個 3 天以上的連假（含週末），合計 {total} 天："
        + "、".join(f"{r['name']} {date_span(r['start'], r['end'])}（{r['length']} 天）" for r in runs) + "。",
    )


def longest_ranking_text(ym):
    """最長連假排名句（全部由 ym['runs'] 算出）：最長、其次、其餘都是幾天。只有 1 個連假時回傳空字串。"""
    runs = sorted(ym["runs"], key=lambda r: (-r["length"], r["start"]))
    if len(runs) < 2:
        return ""
    second = [r for r in runs[1:] if r["length"] == runs[1]["length"]]
    rest = [r for r in runs[1:] if r["length"] < runs[1]["length"]]
    text = f"全年 {len(runs)} 個連假裡，其次是" + "、".join(f"{r['name']}（{date_span(r['start'], r['end'])}）" for r in second) + f"，{'各 ' if len(second) > 1 else ''}{second[0]['length']} 天"
    if rest:
        text += f"；其餘 {len(rest)} 個都是 {rest[0]['length']} 天" if len({r['length'] for r in rest}) == 1 else f"；其餘 {len(rest)} 個較短"
    return text + "。"


def faq_longest(ym, ranked=False):
    y, lg = ym["year"], ym["longest"]
    if not lg:
        return None
    ranked = ranked and y >= ALL_RUNS_FROM_YEAR  # 只有年度頁用「哪個連假最長」並補排名；首頁沿用原本的題目
    q = f"{y} 哪個連假最長？" if ranked else f"{y} 年最長的連假是哪一段？"
    a = f"{y} 年最長的連假是{lg['name']}：{long_date(lg['start'])} 至 {long_date(lg['end'])}，共 {lg['length']} 天。"
    if ranked:
        a += longest_ranking_text(ym)
    if lg.get("combo"):
        a += f"若在前後請 {lg['combo']['leaveSpent']} 天假，最長可連休 {lg['combo']['totalDaysOff']} 天。"
    return (q, a)


def faq_makeup(ym, since):
    return (f"{ym['year']} 年有補班日嗎？", makeup_sentence(ym, since))


def run_makeup_text(ym, run):
    """連假前後兩週內有沒有補班日（連假頁 FAQ 與春節答案區塊共用）。"""
    y = ym["year"]
    near = [d for d in ym["makeup_dates"] if run["start"] - timedelta(days=14) <= d <= run["end"] + timedelta(days=14)]
    if near:
        return f"要。{run['name']}前後兩週內有補班日：{join_dates(near)}，當天要上班。"
    if not ym["makeup"]:
        return f"不用。{y} 年整年都沒有補班日，{run['name']}前後照常週休，不需要補上班。"
    return f"{run['name']}前後兩週內沒有補班日；{y} 年的補班日是 {join_dates(ym['makeup_dates'])}。"


# 春節答案區塊、FAQ 與 title／description 的春節句型只用在這個年度（含）以後；
# 更早的年度春節已過，維持原本的頁面。
LNY_ANSWER_FROM_YEAR = 2027

ANSWER_STYLE = """    <style>
        section.card.answer { border-left: 4px solid var(--primary); }
        section.card.answer h2 { margin-top: 0; }
        .answer-lead { font-size: 1.05rem; color: var(--text-2); }
        section.card.answer ul ul { margin: 0.25rem 0 0; }
    </style>
"""


def lny_info(ym):
    """春節連假的事實（全部取自資料）；年度早於 LNY_ANSWER_FROM_YEAR 或該年沒有春節連假時回傳 None。"""
    if ym["year"] < LNY_ANSWER_FROM_YEAR:
        return None
    run = next((r for r in ym["runs"] if r["slug"].startswith("lunar-new-year")), None)
    if not run:
        return None
    eve = next((parse_compact(e["date"]) for e in run["entries"] if e["description"] == "農曆除夕"), None)
    day1 = next((parse_compact(e["date"]) for e in ym["calendar"]
                 if (e.get("lunar") or {}).get("date") == "正月初一"), None)
    buja = [parse_compact(e["date"]) for e in run["entries"] if e["description"] == "補假"]
    nearby = {}
    for key, prefix in (("peace", "peace-memorial-day"), ("tomb", "tomb-sweeping")):
        nearby[key] = next((r for r in ym["runs"] if r["slug"].startswith(prefix)), None)
    return {"run": run, "eve": eve, "day1": day1, "buja": buja, "nearby": nearby}


def lny_plan_sentences(run):
    """最省假、連休最久、前後都請（有的才列）的請假句子。"""
    out = []
    if run["plans"]:
        out.append(("最省假", run["plans"][0]))
    if len(run["plans"]) > 1:
        out.append(("再多請一點", run["plans"][1]))
    if run.get("combo"):
        out.append(("前後都請", run["combo"]))
    return out


def lny_nearby_text(ym, info):
    """228、清明連假的日期與最佳請法（沒有的就略過）；兩個都沒有時回傳 None。"""
    y = ym["year"]
    parts = []
    for key in ("peace", "tomb"):
        r = info["nearby"][key]
        if not r:
            continue
        t = (f"{r['name']}是 {long_date(r['start'])} 至 {long_date(r['end'])}，共 {r['length']} 天，"
             f"包含{'、'.join(r['holiday_names'])}")
        if r["plans"]:
            t += f"；{plan_sentence(r['plans'][0])}"
        parts.append(t)
    return "。".join(parts) + "。" if parts else None


def lny_faqs(ym):
    """春節連假的 4 題 FAQ（放幾天、補班、請假、228／清明）。沒有春節連假時為空。"""
    info = lny_info(ym)
    if not info:
        return []
    y, run = ym["year"], info["run"]
    names = "、".join(run["holiday_names"])
    a = (f"{y} 年春節連假（過年）放 {run['length']} 天：從 {long_date(run['start'])} 放到 {long_date(run['end'])}，"
         f"包含{names}" + (f"與 {run['weekend_days']} 天週末" if run["weekend_days"] else "") + "。")
    if info["eve"] and info["day1"]:
        a += f"農曆除夕是 {long_date(info['eve'])}，大年初一是 {long_date(info['day1'])}。"
    if info["buja"]:
        a += f"春節假日遇到週末，政府在 {join_dates(info['buja'])} 補假。"
    a += "以上是政府行政機關辦公日曆；民間企業依勞動基準法與公司規定，放假天數以雇主公告為準。"
    faqs = [(f"{y} 年春節連假放幾天？過年是哪幾天放假？", a)]
    faqs.append((f"{y} 年春節連假前後要補班嗎？", run_makeup_text(ym, run)))
    plans = lny_plan_sentences(run)
    if plans:
        a = "；".join(f"{label}：{plan_sentence(p)}" for label, p in plans) + "。"
        faqs.append((f"{y} 年春節怎麼請假最划算？", a))
    near = lny_nearby_text(ym, info)
    if near:
        label = "、".join(info["nearby"][k]["label"] for k in ("peace", "tomb") if info["nearby"][k])
        faqs.append((f"{y} 年二二八與清明連假是哪幾天？" if info["nearby"]["peace"] and info["nearby"]["tomb"]
                     else f"{y} 年{label}連假是哪幾天？", near))
    return faqs


def lny_day_rows(ym, run, all_by_date):
    """春節頁的小表資料：連假每一天、連假後第一個上班日，以及前後兩週內的補班日；每列 (日期, 資料列, 種類)。
    種類：off（放假）、makeup（補班，要上班）、work（一般上班日）。全部取自 data/，不推測。"""
    rows = [(parse_compact(e["date"]), e, "off") for e in run["entries"]]
    near = [d for d in ym["makeup_dates"] if run["start"] - timedelta(days=14) <= d <= run["end"] + timedelta(days=14)]
    for d in near:
        rows.append((d, all_by_date[d], "makeup"))
    after = run["end"] + timedelta(days=1)
    if after in all_by_date and after not in near and not all_by_date[after]["isHoliday"]:
        rows.append((after, all_by_date[after], "work"))
    rows.sort(key=lambda r: r[0])
    return rows


def lny_lunar_label(entry):
    """農曆欄：除夕、初一…直接寫出來，其餘用資料裡的農曆日期。"""
    if entry["description"] == "農曆除夕":
        return "除夕"
    lunar = (entry.get("lunar") or {}).get("date") or ""
    return lunar.replace("正月", "") if lunar.startswith("正月") else lunar


def lny_run_answer_sentence(ym, info, plain=False):
    """春節頁頂的一句直接答案：除夕、初一到初五日期、連放天數、請幾天假可連休幾天。plain=True 給 FAQ／JSON-LD（純文字）。"""
    y, run = ym["year"], info["run"]
    tag = (lambda d: mdw(d)) if plain else (lambda d: time_tag(d))
    # 初一～初五：依資料裡的農曆日期對應
    names = ["初一", "初二", "初三", "初四", "初五"]
    day_of = {}
    for e in run["entries"]:
        lunar = (e.get("lunar") or {}).get("date") or ""
        if lunar.startswith("正月") and lunar[2:] in names:
            day_of[lunar[2:]] = parse_compact(e["date"])
    parts = []
    if info["eve"]:
        parts.append(f"除夕 {tag(info['eve'])}")
    if day_of:
        first, last = names[0], max(day_of, key=names.index)
        if first in day_of and last in day_of and last != first:
            parts.append(f"大年初一 {tag(day_of[first])} 到{last} {tag(day_of[last])}")
        elif first in day_of:
            parts.append(f"大年初一 {tag(day_of[first])}")
    sent = (f"{y} 年春節連假連放 {'' if plain else '<b>'}{run['length']} 天{'' if plain else '</b>'}"
            f"（{tag(run['start'])}–{tag(run['end'])}）：" + "、".join(parts) + "。")
    if info["buja"]:
        sent += f"其中 {'、'.join(tag(d) for d in info['buja'])} 是補假。"
    sent += f"{tag(run['end'] + timedelta(days=1))} 起恢復上班。"
    best = run["plans"][0] if run["plans"] else None
    if best:
        sent += f"最省假：{plan_sentence(best)}"
        combo = run.get("combo")
        if combo:
            sent += f"；前後都請：{plan_sentence(combo)}"
        sent += "。"
    return sent


def render_lny_run_answer(ym, run, all_by_date, en_href):
    """/<年>/lunar-new-year/ 頁首：一句直接答案＋小表（日期、星期、農曆、放假或補班）；非春節頁或早於 LNY_ANSWER_FROM_YEAR 回傳空字串。"""
    info = lny_info(ym)
    if not info or run is not info["run"]:
        return ""
    y = ym["year"]
    trs = []
    for d, e, kind in lny_day_rows(ym, run, all_by_date):
        if kind == "off":
            status = f"放假：{esc(e['description'] or '週末')}"
            cls = "is-off"
        elif kind == "makeup":
            status = f"補班：{esc(e['description'])}，這天要上班"
            cls = "is-makeup"
        else:
            status = "上班：連假後第一個上班日"
            cls = ""
        trs.append(f'<tr class="{cls}"><th scope="row" data-label="日期">{time_tag(d)}</th><td data-label="星期">週{esc(e["week"])}</td>'
                   f'<td data-label="農曆">{esc(lny_lunar_label(e))}</td><td class="wrap" data-label="放假或補班">{status}</td></tr>')
    return f"""<section class="card answer" id="answer" aria-labelledby="answer-h">
<h2 id="answer-h">{y} 春節放幾天？{run['length']} 天，{esc(date_span(run['start'], run['end']))}</h2>
<p class="answer-lead">{lny_run_answer_sentence(ym, info)}</p>
<div class="table-wrap"><table class="runs-table">
<caption>{y} 春節連假每天是放假還是上班（含連假後第一個上班日）</caption>
<thead><tr><th scope="col">日期</th><th scope="col">星期</th><th scope="col">農曆</th><th scope="col">放假或補班</th></tr></thead>
<tbody>
{chr(10).join(trs)}
</tbody></table></div>
<p class="note">補班：{esc(run_makeup_text(ym, run))}資料依行政院人事行政總處辦公日曆（<a href="{DATA_SOURCE_URL}" rel="noopener noreferrer">政府資料開放平台資料集 14718</a>），以政府最終公告為準；民間企業放假天數以雇主公告為準。
<a href="/{y}/#lunar-new-year">{y} 全年連假總覽</a>・<a href="{en_href}" hreflang="en">Lunar New Year {y} (English)</a></p>
</section>"""


def render_lny_answer(ym, en_href):
    """年度頁頂部的春節連假直接答案；沒有春節連假時回傳空字串。"""
    info = lny_info(ym)
    if not info:
        return ""
    y, run = ym["year"], info["run"]
    span = date_span(run["start"], run["end"])
    first = (f"{y} 年春節連假（過年）連放 <b>{run['length']} 天</b>，從 {time_tag(run['start'])} 放到 {time_tag(run['end'])}，"
             f"包含{esc('、'.join(run['holiday_names']))}"
             + (f"與 {run['weekend_days']} 天週末" if run["weekend_days"] else "") + "。")
    if info["eve"] and info["day1"]:
        first += f"農曆除夕是 {time_tag(info['eve'])}，大年初一是 {time_tag(info['day1'])}。"
    items = []
    if info["buja"]:
        items.append(f"<li><b>補假：</b>春節假日遇到週末，政府在 {'、'.join(time_tag(d) for d in info['buja'])} 補放，這些都是正式放假日。</li>")
    items.append(f"<li><b>補班：</b>{esc(run_makeup_text(ym, run))}</li>")
    plans = lny_plan_sentences(run)
    if plans:
        lis = "".join(f"<li>{esc(label)}：{esc(plan_sentence(p))}</li>" for label, p in plans)
        items.append(f"<li><b>要請幾天假才能連休更久：</b><ul>{lis}</ul></li>")
    near = lny_nearby_text(ym, info)
    if near:
        items.append(f"<li><b>228、清明連假：</b>{esc(near)}</li>")
    return f"""<section class="card answer" id="lunar-new-year" aria-labelledby="lny-h">
<h2 id="lny-h">{y} 春節連假放幾天？{run['length']} 天，{esc(span)}</h2>
<p class="answer-lead">{first}</p>
<ul>
{chr(10).join(items)}
</ul>
<p class="note">以上是政府行政機關辦公日曆（行政院人事行政總處）；民間企業依勞動基準法與公司規定，放假天數以雇主公告為準。
<a href="{run_url(y, run)}#answer">{y} 春節放幾天？每天放假或上班的小表、補班與請假完整答案</a>・<a href="{en_href}" hreflang="en">Lunar New Year {y} (English)</a>・<a href="/">回首頁互動行事曆</a></p>
</section>"""


# ---------------------------------------------------------------------------
# 年曆頁「連假請假攻略」整理表（只有中文年曆頁用，LEAVE_GUIDE_FROM_YEAR 年起）
# ---------------------------------------------------------------------------

LEAVE_GUIDE_FROM_YEAR = 2027

# 表格上的假期名稱（slug 沿用 HOLIDAY_GROUPS；沒列到的改用資料裡的假日名稱）
LEAVE_GUIDE_NAMES = {
    "lunar-new-year": "春節",
    "peace-memorial-day": "228 和平紀念日",
    "tomb-sweeping": "清明（含兒童節）",
    "dragon-boat": "端午節",
    "mid-autumn": "中秋節",
    "national-day": "國慶",
    "new-year": "元旦",
    "labor-day": "勞動節",
    "teachers-day": "教師節",
    "taiwan-retrocession-day": "光復節",
    "constitution-day": "行憲紀念日",
}

LEAVE_STYLE = """    <style>
        .leave-table th, .leave-table td { white-space: normal; }
        .leave-table td small { display: block; color: var(--muted); }
        .leave-table td.leave-days { white-space: nowrap; }
        @media (max-width: 47.99rem) {
            .leave-table, .leave-table tbody, .leave-table tr, .leave-table th, .leave-table td { display: block; }
            .leave-table caption, .leave-table thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
            .leave-table tbody tr { border: 1px solid var(--border); border-radius: var(--radius); padding: 0.6rem 0.8rem; margin: 0 0 0.75rem; }
            .leave-table tbody th, .leave-table tbody td { border: 0; padding: 0.15rem 0; }
            .leave-table tbody th { font-size: 1.05rem; font-weight: 700; }
            .leave-table tbody td::before { content: attr(data-label) "："; color: var(--muted); font-size: 0.85rem; }
        }
    </style>
"""


def leave_timeline(ym):
    """前一年、本年、後一年的逐日資料接起來，讓元旦、年底補假這類跨年連假也能用同一套引擎算。

    後一年資料還沒公布時，只在本年最後一天放假的情況下補上緊接著的週六、週日（標 assumed）；
    週末一定放假，除此之外 1 月的放假日不推估。
    """
    days = []
    if ym.get("prev_calendar"):
        days += ym["prev_calendar"]
    days += ym["calendar"]
    nxt = ym.get("next_calendar")
    if nxt:
        days += nxt
    elif ym["calendar"] and ym["calendar"][-1]["isHoliday"]:
        d = parse_compact(ym["calendar"][-1]["date"]) + timedelta(days=1)
        while d.weekday() >= 5:
            days.append({"date": d.strftime("%Y%m%d"), "week": WEEK_CHARS[d.weekday()],
                         "isHoliday": True, "description": "", "assumed": True})
            d += timedelta(days=1)
    return days


def plan_key(plan):
    return (tuple(plan["leaveDates"]), plan["offRange"]["start"], plan["offRange"]["end"])


def leave_guide_rows(ym):
    """每個假期（含單日假期）的最省假方案，依日期排序；兩個假期的最佳方案相同時併成一列。"""
    year = ym["year"]
    ys = str(year)
    days = leave_timeline(ym)
    plans = bridge_plans(days, LEAVE_BUDGET)
    page_runs = {(r["start"], r["end"]): r for r in ym["runs"]}
    items = []
    for s, e in off_runs(days):
        entries = days[s:e + 1]
        inyear = [x for x in entries if x["date"].startswith(ys) and x["isHoliday"] and x["description"]]
        if not inyear:
            continue
        start, end = parse_compact(entries[0]["date"]), parse_compact(entries[-1]["date"])
        named = [x for x in inyear if is_nameable(x["description"])]
        slug = None
        if named:
            slug, _, _ = classify_run(inyear)
            names = []
            for x in named:
                if x["description"] not in names:
                    names.append(x["description"])
            name = LEAVE_GUIDE_NAMES.get(slug) or "、".join(names)
        else:
            d0 = parse_compact(inyear[0]["date"])
            name = "年底補假" if (d0.month, d0.day) == (12, 31) else f"{md(d0)} {inyear[0]['description']}"
        page = page_runs.get((start, end))
        covering = [p for p in plans if p["offRange"]["start"] <= start.isoformat() and p["offRange"]["end"] >= end.isoformat()]
        best = []
        if covering:
            top = covering[0]
            best = [p for p in covering
                    if p["totalDaysOff"] == top["totalDaysOff"] and p["leaveSpent"] == top["leaveSpent"]]
        items.append({
            "name": name,
            "slug": slug,
            "start": start,
            "end": end,
            "length": (end - start).days + 1,
            "href": run_url(year, page) if page else None,
            "assumed": [parse_compact(x["date"]) for x in entries if x.get("assumed")],
            "plans": best,
            "holiday_names": [x["description"] for x in inyear],
            "buja": [parse_compact(x["date"]) for x in inyear if x["description"] == "補假"],
        })
    rows = []
    for it in items:
        key = tuple(plan_key(p) for p in it["plans"])
        prev = rows[-1] if rows else None
        if prev and key and tuple(plan_key(p) for p in prev["plans"]) == key:
            prev["holidays"].append(it)
        else:
            rows.append({"holidays": [it], "plans": it["plans"]})
    return rows


def leave_plan_side(plan, first):
    """請假日在假日之前、之後，或兩邊都有（回傳 'before'、'after'、None）。"""
    leave = plan["leaveDates"]
    s, e = first["start"].isoformat(), first["end"].isoformat()
    if all(d < s for d in leave):
        return "before"
    if all(d > e for d in leave):
        return "after"
    return None


LEAVE_SIDE_TEXT = {"before": "放在假日前", "after": "放在假日後"}


def fmt_leave_dates(dates, year):
    """連續請假日：3 天以上寫成 12/27（一）–12/30（四），否則用頓號列出。"""
    if len(dates) >= 3 and all((b - a).days == 1 for a, b in zip(dates, dates[1:])):
        return f"{time_tag(dates[0], mdw(dates[0], year))}–{time_tag(dates[-1], mdw(dates[-1], year))}"
    return "、".join(time_tag(d, mdw(d, year)) for d in dates)


def makeup_leave_line(ym):
    y = ym["year"]
    if ym["makeup"]:
        return (f"{y} 年有 {len(ym['makeup'])} 天補班日（{join_dates(ym['makeup_dates'])}），"
                f"補班日算上班日，下表已照此計算。")
    return f"{y} 年沒有補班日，不用週末補上班，下表的連休天數不會被扣掉。"


def render_leave_guide_section(ym, rows):
    y = ym["year"]
    trs = []
    assumed = sorted({d for r in rows for h in r["holidays"] for d in h["assumed"]})
    has_tie = any(len(r["plans"]) > 1 for r in rows)
    for r in rows:
        hs = r["holidays"]
        names = "<br>".join(
            (f'<a href="{h["href"]}">{esc(h["name"])}</a>' if h["href"] else esc(h["name"])) for h in hs)
        dates = []
        for h in hs:
            if h["length"] == 1:
                dates.append(time_tag(h["start"], mdw(h["start"], y)))
                continue
            mark = "*" if h["assumed"] else ""
            dates.append(f"{time_tag(h['start'], mdw(h['start'], y))}–{time_tag(h['end'], mdw(h['end'], y))}{mark}，{h['length']} 天")
        dates_html = "<br>".join(dates)
        if not r["plans"]:
            trs.append(f'<tr><th scope="row" data-label="假期">{names}</th><td data-label="放假日期">{dates_html}</td>'
                       f'<td colspan="3" data-label="請假">前後的上班日超過 {LEAVE_BUDGET} 天，沒有 {LEAVE_BUDGET} 天內能接上其他假期的請法</td></tr>')
            continue
        for p in r["plans"]:
            leave = [iso_to_date(x) for x in p["leaveDates"]]
            s, e = iso_to_date(p["offRange"]["start"]), iso_to_date(p["offRange"]["end"])
            side = leave_plan_side(p, hs[0]) if len(r["plans"]) > 1 else None
            tag = f"<small>{LEAVE_SIDE_TEXT[side]}</small>" if side else ""
            mark = "*" if e in assumed else ""  # 連休區間含還沒公布年度的週末
            trs.append(
                f'<tr><th scope="row" data-label="假期">{names}</th>'
                f'<td data-label="放假日期">{dates_html}</td>'
                f'<td data-label="請哪幾天"><b>{p["leaveSpent"]} 天</b>：{fmt_leave_dates(leave, y)}{tag}</td>'
                f'<td class="leave-days" data-label="連休幾天"><b>{p["totalDaysOff"]} 天</b>{mark}</td>'
                f'<td data-label="從哪天到哪天">{time_tag(s, mdw(s, y))}–{time_tag(e, mdw(e, y))}{mark}</td></tr>')
    notes = []
    if has_tie:
        notes.append("單日假期放在週間，請在假日前或假日後連休天數一樣，所以兩種都列。")
    if assumed:
        notes.append(f"* {join_dates(assumed, y)}是週末，所以算進連休；{assumed[0].year} 年的放假日政府還沒公布，之後以公告為準。")
    notes_html = "".join(f'<p class="note">{esc(n)}</p>' for n in notes)
    return f"""<section class="card leave-guide poster-after" id="leave-guide" aria-labelledby="leave-h">
<h2 id="leave-h">{y} 連假請假攻略：請幾天、連休幾天</h2>
<p>{esc(makeup_leave_line(ym))}每個假期列最省假的請法（每請 1 天換到最多連休），前後的週末和其他假日都算進連休天數。</p>
<table class="leave-table">
<caption>{y} 年各假期的請假方案（請哪幾天、連休幾天、從哪天到哪天）</caption>
<thead><tr><th scope="col">假期</th><th scope="col">放假日期</th><th scope="col">請哪幾天</th><th scope="col">連休幾天</th><th scope="col">從哪天到哪天</th></tr></thead>
<tbody>
{chr(10).join(trs)}
</tbody></table>
{notes_html}
<p>前後都請、請更多天的方案與逐日表，看<a href="/{y}/">{y} 連假總覽</a>。</p>
</section>"""


def leave_guide_faqs(ym, rows):
    """端午與中秋、國慶、最划算 3 題 FAQ（內容全部由資料算出；找不到對應假期就略過該題）。"""
    y = ym["year"]
    by_slug = {}
    for r in rows:
        for h in r["holidays"]:
            if h["slug"]:
                by_slug.setdefault(h["slug"], (r, h))
    faqs = []

    pair = [by_slug[s] for s in ("dragon-boat", "mid-autumn") if s in by_slug]
    if len(pair) == 2:
        intro = []
        parts = []
        for r, h in pair:
            if h["length"] == 1:
                intro.append(f"{h['name']}是 {long_date(h['start'])}，放 1 天")
            else:
                intro.append(f"{h['name']}是 {long_date(h['start'])} 至 {long_date(h['end'])}，共 {h['length']} 天")
            if len(r["plans"]) == 1:
                parts.append(f"{h['name']}：{plan_sentence(r['plans'][0], y)}。")
            elif r["plans"]:
                opts = "；".join(
                    (f"{LEAVE_SIDE_TEXT[leave_plan_side(p, h)]}：" if leave_plan_side(p, h) else "") + plan_sentence(p, y)
                    for p in r["plans"])
                parts.append(f"{h['name']}有兩種請法，連休天數一樣。{opts}。")
        faqs.append((f"{y} 年端午節、中秋節放幾天？怎麼請假可以連休？",
                     f"{y} 年{'；'.join(intro)}。" + "".join(parts)))

    if "national-day" in by_slug:
        r, h = by_slug["national-day"]
        run = next((x for x in ym["runs"] if x["start"] == h["start"] and x["end"] == h["end"]), None)
        a = (f"{y} 年國慶連假是 {long_date(h['start'])} 至 {long_date(h['end'])}，共 {h['length']} 天，"
             f"包含{'、'.join(dict.fromkeys(h['holiday_names']))}")
        a += f"（補假在 {join_dates(h['buja'])}）。" if h["buja"] else "。"
        plans = lny_plan_sentences(run) if run else []
        if not plans and r["plans"]:
            plans = [("最省假", r["plans"][0])]
        if plans:
            a += "；".join(f"{label}：{plan_sentence(p, y)}" for label, p in plans) + "。"
        faqs.append((f"{y} 年國慶連假是哪幾天？怎麼請假？", a))

    ranked = sorted((r for r in rows if r["plans"]),
                    key=lambda r: (-r["plans"][0]["efficiency"], -r["plans"][0]["totalDaysOff"], r["plans"][0]["offRange"]["start"]))
    top = ranked[:3]
    if len(top) == 3:
        bits = []
        for r in top:
            p = r["plans"][0]
            s, e = iso_to_date(p["offRange"]["start"]), iso_to_date(p["offRange"]["end"])
            bits.append(f"{'、'.join(h['name'] for h in r['holidays'])}請 {p['leaveSpent']} 天連休 {p['totalDaysOff']} 天"
                        f"（{mdw(s, y)}–{mdw(e, y)}）")
        faqs.append((f"{y} 年請假怎麼排最划算？",
                     f"以每請 1 天換到的連休天數來看，{y} 年最划算的是：{'；'.join(bits)}。"
                     f"年假不多的話，先挑這幾段；每個假期的請假日與連休區間，見本頁「{y} 連假請假攻略」。"))
    return faqs


def leave_guide(ym):
    """中文年曆頁的請假攻略；年度早於 LEAVE_GUIDE_FROM_YEAR 或算不出假期時回傳 None。"""
    if not ym or ym["year"] < LEAVE_GUIDE_FROM_YEAR:
        return None
    rows = leave_guide_rows(ym)
    if not rows:
        return None
    return {"html": render_leave_guide_section(ym, rows), "faqs": leave_guide_faqs(ym, rows), "rows": rows}


# ---------------------------------------------------------------------------
# 清明連假直接答案（年度頁頂部的表格式答案、FAQ 第一題，年曆頁的內鏈）
# ---------------------------------------------------------------------------

# 清明答案區塊、FAQ 與 title／description 的清明句型只用在這個年度（含）以後；更早的年度維持原本的頁面。
QINGMING_ANSWER_FROM_YEAR = 2027
QINGMING_ID = "qingming"

# 表格在手機上改成一列一張卡片，規則與請假攻略表相同，只換 class 名稱
QINGMING_STYLE = LEAVE_STYLE.replace(".leave-table", ".qm-table")
QINGMING_STYLE_EN = QINGMING_STYLE.replace('"："', '": "')


def qingming_info(ym):
    """清明連假（含兒童節）；年度早於 QINGMING_ANSWER_FROM_YEAR 或該年沒有清明連假時回傳 None。"""
    if ym["year"] < QINGMING_ANSWER_FROM_YEAR:
        return None
    return next((r for r in ym["runs"] if r["slug"].startswith("tomb-sweeping")), None)


def qingming_day_labels(run):
    """連假逐日：[(日期, 說明)]；沒有假日名稱的日子是週末。"""
    return [(parse_compact(e["date"]), e["description"] or "週末") for e in run["entries"]]


def qingming_buja_text(run):
    """補假的來由（只用資料算：哪個假日落在週末、補在哪天）；沒有補假時回傳 None。"""
    buja = [parse_compact(e["date"]) for e in run["entries"] if e["description"] == "補假"]
    if not buja:
        return None
    on_weekend = [e for e in run["entries"]
                  if e["description"] and e["description"] != "補假" and parse_compact(e["date"]).weekday() >= 5]
    if on_weekend:
        names = "、".join(f"{mdw(parse_compact(e['date']))}{e['description']}" for e in on_weekend)
        return f"{names}落在週末，政府在 {join_dates(buja)} 補假。"
    return f"政府在 {join_dates(buja)} 補假，這天是正式放假日。"


def qingming_faq(ym):
    """FAQ 第一題：「{年} 清明連假是哪幾天？」；沒有清明連假時回傳 None。"""
    run = qingming_info(ym)
    if not run:
        return None
    y = ym["year"]
    days = "、".join(f"{mdw(d)}{label}" for d, label in qingming_day_labels(run))
    a = (f"{y} 清明連假是 {long_date(run['start'])} 至 {long_date(run['end'])}，連放 {run['length']} 天：{days}。"
         f"{mdw(run['end'] + timedelta(days=1))} 恢復上班。")
    buja = qingming_buja_text(run)
    if buja:
        a += buja
    a += f"補班：{run_makeup_text(ym, run)}"
    plans = lny_plan_sentences(run)
    if plans:
        a += "請假：" + "；".join(f"{label}：{plan_sentence(p)}" for label, p in plans) + "。"
    a += "以上是政府行政機關辦公日曆；民間企業依勞動基準法與公司規定，放假天數以雇主公告為準。"
    return (f"{y} 清明連假是哪幾天？", a)


def render_qingming_answer(ym, en_href):
    """年度頁的清明連假直接答案（日期、放幾天、請幾天可連休幾天）；沒有清明連假時回傳空字串。"""
    run = qingming_info(ym)
    if not run:
        return ""
    y = ym["year"]
    span = date_span(run["start"], run["end"])
    days = "、".join(f"{time_tag(d)}{esc(label)}" for d, label in qingming_day_labels(run))
    lead = (f"{y} 年清明連假連放 <b>{run['length']} 天</b>，從 {time_tag(run['start'])} 放到 {time_tag(run['end'])}：{days}。"
            f"{time_tag(run['end'] + timedelta(days=1))} 恢復上班。")
    rows = [(f'<tr><th scope="row" data-label="請法">不請假</th><td data-label="請假日期">—</td>'
             f'<td data-label="請幾天"><b>0 天</b></td><td class="leave-days" data-label="連休幾天"><b>{run["length"]} 天</b></td>'
             f'<td data-label="連休區間">{time_tag(run["start"])}–{time_tag(run["end"])}</td></tr>')]
    for label, p in lny_plan_sentences(run):
        leave = [iso_to_date(x) for x in p["leaveDates"]]
        s, e = iso_to_date(p["offRange"]["start"]), iso_to_date(p["offRange"]["end"])
        rows.append(f'<tr><th scope="row" data-label="請法">{esc(label)}</th>'
                    f'<td data-label="請假日期">{fmt_leave_dates(leave, y)}</td>'
                    f'<td data-label="請幾天"><b>{p["leaveSpent"]} 天</b></td>'
                    f'<td class="leave-days" data-label="連休幾天"><b>{p["totalDaysOff"]} 天</b></td>'
                    f'<td data-label="連休區間">{time_tag(s)}–{time_tag(e)}</td></tr>')
    items = []
    buja = qingming_buja_text(run)
    if buja:
        items.append(f"<li><b>補假：</b>{esc(buja)}</li>")
    items.append(f"<li><b>補班：</b>{esc(run_makeup_text(ym, run))}</li>")
    return f"""<section class="card answer" id="{QINGMING_ID}" aria-labelledby="qingming-h">
<h2 id="qingming-h">{y} 清明連假是哪幾天？{esc(span)} 放 {run['length']} 天</h2>
<p class="answer-lead">{lead}</p>
<div class="table-wrap"><table class="qm-table">
<caption>{y} 清明連假：請幾天假可以連休幾天</caption>
<thead><tr><th scope="col">請法</th><th scope="col">請假日期</th><th scope="col">請幾天</th><th scope="col">連休幾天</th><th scope="col">連休區間</th></tr></thead>
<tbody>
{chr(10).join(rows)}
</tbody></table></div>
<ul>
{chr(10).join(items)}
</ul>
<p class="note">以上是政府行政機關辦公日曆（行政院人事行政總處）；民間企業依勞動基準法與公司規定，放假天數以雇主公告為準。
<a href="{run_url(y, run)}">{y} 清明連假完整請假攻略與逐日表</a>・<a href="{en_href}" hreflang="en">Tomb Sweeping Day {y} (English)</a>・<a href="/">回首頁互動行事曆</a></p>
</section>"""


# 全年連假總表（年度頁頂部的直接答案）只用在這個年度（含）以後；更早的年度維持原本的頁面。
ALL_RUNS_FROM_YEAR = 2027
ALL_RUNS_ID = "all-runs"
RUNS_STYLE = LEAVE_STYLE.replace(".leave-table", ".runs-table")
RUNS_STYLE_EN = RUNS_STYLE.replace('"："', '": "')


def all_runs_rows(ym):
    """全年連假總表的每一列（名稱、日期、連放天數、最省假請法）；全部取自 ym['runs']。"""
    rows = []
    for r in ym["runs"]:
        best = r["plans"][0] if r["plans"] else None
        rows.append({"run": r, "best": best})
    return rows


def all_runs_singles(ym):
    """不成 3 天連假的單日假期（端午、中秋、教師節等）；年底接到下一年初的補假另外交代、不在此列。"""
    last = parse_compact(ym["calendar"][-1]["date"])
    out = []
    for h in ym["holidays"]:
        d = parse_compact(h["date"])
        if d in ym["run_lookup"] or (ym["leads_into_next_year"] and d == last):
            continue
        out.append((d, h["description"]))
    return out


def all_runs_lead_text(ym):
    y, runs, lg = ym["year"], ym["runs"], ym["longest"]
    total = sum(r["length"] for r in runs)
    return (f"{y} 年台灣有 <b>{len(runs)} 個</b> 3 天以上的連假，合計 {total} 天；"
            f"最長是{esc(lg['name'])}（{time_tag(lg['start'])}–{time_tag(lg['end'])}，連放 <b>{lg['length']} 天</b>）。")


def render_all_runs_table(ym):
    """年度頁頂部「全年連假總表」；沒有連假、或年度早於 ALL_RUNS_FROM_YEAR 時回傳空字串。"""
    y = ym["year"]
    if y < ALL_RUNS_FROM_YEAR or not ym["runs"]:
        return ""
    lny, qm, ny = lny_info(ym), qingming_info(ym), new_year_info(ym)
    trs = []
    for row in all_runs_rows(ym):
        r, best = row["run"], row["best"]
        href = run_url(y, r)
        extra = ""
        if lny and r is lny["run"]:
            extra = ' <a class="note" href="#lunar-new-year">看春節答案</a>'
        elif qm and r is qm:
            extra = f' <a class="note" href="#{QINGMING_ID}">看清明對照表</a>'
        elif ny and r is ny:
            extra = f' <a class="note" href="#{NEW_YEAR_ID}">看元旦答案</a>'
        plan = (f'<b>請 {best["leaveSpent"]} 天</b>，連休 <b>{best["totalDaysOff"]} 天</b>'
                f'（{time_tag(iso_to_date(best["offRange"]["start"]))}–{time_tag(iso_to_date(best["offRange"]["end"]))}）'
                if best else f"前後 {LEAVE_BUDGET} 天內沒有能接上的請法")
        trs.append(f'<tr><th scope="row" data-label="連假"><a href="{href}">{esc(r["name"])}</a>{extra}</th>'
                   f'<td data-label="放假日期">{time_tag(r["start"])}–{time_tag(r["end"])}</td>'
                   f'<td class="leave-days" data-label="連放幾天"><b>{r["length"]} 天</b></td>'
                   f'<td data-label="最划算的請法">{plan}</td></tr>')
    notes = []
    singles = all_runs_singles(ym)
    if singles:
        items = "、".join(f"{esc(name)} {time_tag(d)}" for d, name in singles)
        guide = (f'，請假方案看<a href="{poster.poster_path(y, "zh")}#leave-guide">{y} 年曆頁的全年請假攻略</a>'
                 if leave_guide(ym) else "")
        notes.append(f"另有 {items} 是單日假期，沒有連成 3 天{guide}。")
    if ym["leads_into_next_year"]:
        last = parse_compact(ym["calendar"][-1]["date"])
        notes.append(f"{mdw(last)}的假期會接到 {y + 1} 年初；{y + 1} 年的放假日人事行政總處尚未公布，依公告為準，本表不列入。")
    notes.append(f'資料依行政院人事行政總處辦公日曆（<a href="{DATA_SOURCE_URL}" rel="noopener noreferrer">政府資料開放平台資料集 14718</a>）整理，每週同步；'
                 f"「最划算」是每請 1 天換到最多連休的方案，週末與其他假日都算進連休；實際放假以政府最終公告為準。")
    notes_html = "".join(f'<p class="note">{n}</p>' for n in notes)
    return f"""<section class="card answer" id="{ALL_RUNS_ID}" aria-labelledby="all-runs-h">
<h2 id="all-runs-h">{y} 全年連假總表：哪些連假、放幾天、要請幾天</h2>
<p class="answer-lead">{all_runs_lead_text(ym)}</p>
<div class="table-wrap"><table class="runs-table">
<caption>{y} 年台灣 3 天以上連假：放假日期、連放天數、最划算的請法</caption>
<thead><tr><th scope="col">連假</th><th scope="col">放假日期</th><th scope="col">連放幾天</th><th scope="col">最划算的請法</th></tr></thead>
<tbody>
{chr(10).join(trs)}
</tbody></table></div>
{notes_html}
</section>"""


def qingming_teaser(ym):
    """年曆頁用的一行摘要與連到年度頁 #qingming 的連結；沒有清明連假時回傳空字串。"""
    run = qingming_info(ym)
    if not run:
        return ""
    y = ym["year"]
    best = (lny_plan_sentences(run) or [(None, None)])[0][1]
    plan = ""
    if best:
        plan = f"請 {best['leaveSpent']} 天可連休 {best['totalDaysOff']} 天。"
    return (f'<p class="note qingming-link"><b>清明連假：</b>{esc(date_span(run["start"], run["end"]))}（{run["length"]} 天），{plan}'
            f'<a href="/{y}/#{QINGMING_ID}">{y} 清明連假是哪幾天？日期與請假對照表</a></p>')


# ---------------------------------------------------------------------------
# 元旦連假直接答案（年度頁 #new-year 區塊、FAQ 三題、首頁 FAQ 一題）
# ---------------------------------------------------------------------------

# 元旦答案區塊與 FAQ 只用在這個年度（含）以後；更早的年度維持原本的頁面。
NEW_YEAR_ANSWER_FROM_YEAR = 2027
NEW_YEAR_ID = "new-year"


def new_year_info(ym):
    """元旦連假（從 1/1 起算的那一段）；年度早於 NEW_YEAR_ANSWER_FROM_YEAR 或該年 1/1 沒有 3 天以上連假時回傳 None。"""
    if ym["year"] < NEW_YEAR_ANSWER_FROM_YEAR:
        return None
    return next((r for r in ym["runs"] if r["slug"].startswith("new-year") and r["start"] == date(ym["year"], 1, 1)), None)


def new_year_eve_entry(ym):
    """前一年 12/31 的逐日資料（取自前一年的 data/<年>.json）；沒有前一年資料時回傳 None。"""
    cal = ym.get("prev_calendar")
    key = f"{ym['year'] - 1}1231"
    return next((e for e in cal or [] if e["date"] == key), None)


def new_year_eve_text(ym):
    """前一年 12/31 要不要上班（只依資料）；沒有資料時回傳 None。"""
    e = new_year_eve_entry(ym)
    if not e:
        return None
    y, d = ym["year"] - 1, parse_compact(e["date"])
    if e["isHoliday"]:
        return f"不用上班。辦公日曆把 {y} 年 {mdw(d)} 列為放假日（{e['description'] or '週末'}）。"
    return (f"要上班。依辦公日曆，{y} 年 {mdw(d)} 是一般上班日，沒有補假也沒有調整上班；"
            f"元旦連假從 {mdw(date(ym['year'], 1, 1))} 才開始。")


def new_year_answer_sentence(ym, run):
    return f"{ym['year']} 元旦連假：{mdw(run['start'])}至 {mdw(run['end'])}，共 {run['length']} 天"


def new_year_faqs(ym):
    """元旦三題：連假是哪幾天、要補班嗎、前一年 12/31 要上班嗎；沒有元旦連假時回傳 []。"""
    run = new_year_info(ym)
    if not run:
        return []
    y = ym["year"]
    days = "、".join(f"{mdw(d)}{label}" for d, label in qingming_day_labels(run))
    a = f"{new_year_answer_sentence(ym, run)}。每天：{days}。{mdw(run['end'] + timedelta(days=1))} 恢復上班。"
    buja = qingming_buja_text(run)
    if buja:
        a += buja
    plans = lny_plan_sentences(run)
    if plans:
        a += f"請假：{plan_sentence(plans[0][1])}。"
    a += "以上是政府行政機關辦公日曆；民間企業依勞動基準法與公司規定，放假天數以雇主公告為準。"
    faqs = [(f"{y} 元旦連假是哪幾天？", a),
            (f"{y} 元旦連假要補班嗎？", run_makeup_text(ym, run))]
    eve = new_year_eve_text(ym)
    if eve:
        faqs.append((f"{y - 1} 年 12/31 要上班嗎？",
                     eve + "以上是政府行政機關辦公日曆；民間企業以雇主公告為準。"))
    return faqs


def render_new_year_answer(ym, en_href):
    """年度頁的元旦連假直接答案（#new-year）；沒有元旦連假時回傳空字串。"""
    run = new_year_info(ym)
    if not run:
        return ""
    y = ym["year"]
    days = "、".join(f"{time_tag(d)}{esc(label)}" for d, label in qingming_day_labels(run))
    lead = (f"{esc(new_year_answer_sentence(ym, run))}。每天：{days}。"
            f"{time_tag(run['end'] + timedelta(days=1))} 恢復上班。")
    items = []
    buja = qingming_buja_text(run)
    if buja:
        items.append(f"<li><b>補假：</b>{esc(buja)}</li>")
    items.append(f"<li><b>補班：</b>{esc(run_makeup_text(ym, run))}</li>")
    eve = new_year_eve_text(ym)
    if eve:
        items.append(f"<li><b>{y - 1} 年 12/31：</b>{esc(eve)}</li>")
    plans = lny_plan_sentences(run)
    if plans:
        items.append(f"<li><b>請假：</b>{esc(plan_sentence(plans[0][1]))}。</li>")
    return f"""<section class="card answer" id="{NEW_YEAR_ID}" aria-labelledby="new-year-h">
<h2 id="new-year-h">{y} 元旦連假是哪幾天？{esc(date_span(run['start'], run['end']))} 放 {run['length']} 天</h2>
<p class="answer-lead">{lead}</p>
<ul>
{chr(10).join(items)}
</ul>
<p class="note">以上是政府行政機關辦公日曆（行政院人事行政總處）；民間企業依勞動基準法與公司規定，放假天數以雇主公告為準。
<a href="{run_url(y, run)}">{y} 元旦連假完整請假攻略與逐日表</a>・<a href="{en_href}" hreflang="en">New Year's Day {y} (English)</a>・<a href="/">回首頁互動行事曆</a></p>
</section>"""


def hub_faqs(ym, since, years=()):
    y = ym["year"]
    runs = ym["runs"]
    qm = qingming_faq(ym)
    faqs = [qm] if qm else []  # 清明連假是哪幾天？放第一題
    faqs += [f for f in (faq_runs(ym), faq_longest(ym, ranked=True)) if f]
    faqs.append(faq_total(ym))
    new_lny = lny_faqs(ym)
    if new_lny:
        faqs.extend(new_lny)
    else:  # 早於 LNY_ANSWER_FROM_YEAR 的年度維持原本的單題春節 FAQ
        lny = next((r for r in runs if r["slug"].startswith("lunar-new-year")), None)
        if lny:
            faqs.append((
                f"{y} 年春節連假是哪幾天？",
                f"{y} 年春節連假從 {long_date(lny['start'])} 放到 {long_date(lny['end'])}，連續 {lny['length']} 天，"
                f"包含{'、'.join(lny['holiday_names'])}" + (f"與 {lny['weekend_days']} 天週末" if lny["weekend_days"] else "") + "。",
            ))
    faqs.append(faq_makeup(ym, since))
    if ym["plans"]:
        best = ym["plans"][0]
        host = ym["run_lookup"].get(iso_to_date(best["offRange"]["start"])) or ym["run_lookup"].get(iso_to_date(best["offRange"]["end"]))
        host_text = f"接在{host['name']}前後，" if host else ""
        a = f"{y} 年最划算的請法是{host_text}{plan_sentence(best)}。"
        if len(ym["plans"]) > 1:
            a += f"次佳方案：{plan_sentence(ym['plans'][1])}。"
        faqs.append((f"{y} 年請哪幾天假最划算？", a))
    for slug in ("national-day", "tomb-sweeping", "dragon-boat", "mid-autumn"):
        r = next((r for r in runs if r["slug"].startswith(slug)), None)
        if r:
            faqs.append((
                f"{y} 年{r['label']}連假是哪幾天？",
                f"{y} 年{r['name']}是 {long_date(r['start'])} 至 {long_date(r['end'])}，共 {r['length']} 天，"
                f"包含{'、'.join(r['holiday_names'])}。"
                + (f"最佳請法：{plan_sentence(r['plans'][0])}。" if r["plans"] else ""),
            ))
            break
    faqs.append((
        f"{y} 年的國定假日資料從哪裡來？可以用程式讀取嗎？",
        f"資料來自政府資料開放平台的「中華民國政府行政機關辦公日曆表」（行政院人事行政總處，資料集 14718），"
        f"每週自動同步。程式可直接讀取 JSON：{CDN}/{y}/holidays.json（國定假日）、"
        f"{CDN}/{y}/makeup-workdays.json（補班日）、{CDN}/{y}.json（全年逐日）；"
        f"AI agent 可透過 MCP server {MCP_ENDPOINT} 計算工作日與請假方案。",
    ))
    faqs = faqs[:(12 if new_lny else 8) + (1 if qm else 0)]
    return with_roc_faqs(ym, faqs, years)


def with_roc_faqs(ym, faqs, years):
    """民國年兩題：放在清明題（若有）之後；「下一年公布了嗎」放在資料來源題之前。"""
    faqs = list(faqs)
    roc_q = roc_holidays_faq(ym)
    if roc_q:
        faqs.insert(1 if qingming_faq(ym) else 0, roc_q)
    at = (1 if qingming_faq(ym) else 0) + (1 if roc_q else 0)
    faqs[at:at] = new_year_faqs(ym)
    next_q = next_roc_faq(ym, years)
    if next_q:
        faqs.insert(len(faqs) - 1 if len(faqs) > 1 else len(faqs), next_q)
    return faqs


def render_hub(ym, years, all_loaded, since):
    y = ym["year"]
    runs = ym["runs"]
    lg = ym["longest"]
    canonical = f"{SITE}/{y}/"
    roc = poster.roc_year(y)
    lny = lny_info(ym)
    qm = qingming_info(ym)
    desc_runs = f"{len(runs)} 個 3 天以上連假" if runs else "沒有 3 天以上的連假"
    desc_long = f"，最長是{lg['name']} {date_span(lg['start'], lg['end'])} 共 {lg['length']} 天" if lg else ""
    desc_makeup = "沒有補班日" if not ym["makeup"] else f"補班 {len(ym['makeup'])} 天"
    if lny:
        lny_run = lny["run"]
        lny_span = date_span(lny_run["start"], lny_run["end"])
        lny_makeup = "春節前後不用補班；" if not any(
            lny_run["start"] - timedelta(days=14) <= d <= lny_run["end"] + timedelta(days=14) for d in ym["makeup_dates"]) else ""
        qm_title = f"、{y} 清明連假 {date_span(qm['start'], qm['end'])} 放 {qm['length']} 天" if qm else ""
        qm_best = lny_plan_sentences(qm)[:1] if qm else []
        qm_desc = (f"{y} 清明連假 {date_span(qm['start'], qm['end'])} 共 {qm['length']} 天"
                   + (f"，請 {qm_best[0][1]['leaveSpent']} 天連休 {qm_best[0][1]['totalDaysOff']} 天" if qm_best else "") + "；") if qm else ""
        title = f"{y} 連假・國定假日・{roc} 年行事曆｜{y} 春節連假 {lny_span} 放 {lny_run['length']} 天{qm_title}｜{SITE_NAME}"
        description = (f"{y} 連假一次看：{y} 春節連假（過年放幾天）{lny_span} 共 {lny_run['length']} 天，{lny_makeup}"
                       f"{qm_desc}全年 {desc_runs}。{y} 年（民國 {roc} 年）國定假日 {len(ym['holidays'])} 筆放假紀錄、{desc_makeup}。"
                       f"附全年假期表、請假攻略與 JSON API。")
    else:
        title = f"{y} 連假・國定假日・{roc} 年行事曆與請假攻略｜{SITE_NAME}"
        description = (f"{y} 連假一次看：{desc_runs}{desc_long}。{y} 年（民國 {roc} 年）國定假日 {len(ym['holidays'])} 筆放假紀錄、{desc_makeup}。"
                       f"附全年假期表、每個連假的請假攻略（請幾天、連休幾天）與 JSON API。")

    prev_year = y - 1 if (y - 1) in years else None
    next_year = y + 1 if (y + 1) in years else None

    # ---- 結構化資料 ----
    crumbs = [("首頁", f"{SITE}/"), (f"{y} 年國定假日", canonical)]
    faqs = hub_faqs(ym, since, years)
    all_runs = render_all_runs_table(ym)
    dataset = {
        "@context": "https://schema.org",
        "@type": "Dataset",
        "name": f"{y} 年台灣國定假日、補班日與連假資料",
        "description": f"{y} 年中華民國政府行政機關辦公日曆：國定假日 {len(ym['holidays'])} 筆、補班日 {len(ym['makeup'])} 筆、全年逐日 isHoliday 標記與農民曆資訊，JSON 格式。",
        "url": canonical,
        "inLanguage": "zh-TW",
        "keywords": [f"{y} 國定假日", f"{y} 連假", f"{y} 補班", f"{y} 行事曆", "台灣 假日 JSON API"],
        "license": LICENSE_URL,
        "temporalCoverage": f"{y}-01-01/{y}-12-31",
        "spatialCoverage": {"@type": "Place", "name": "Taiwan"},
        "creator": {"@type": "Organization", "name": "Gooliya", "url": "https://www.gooliya.com/"},
        "isBasedOn": {"@type": "CreativeWork", "name": "中華民國政府行政機關辦公日曆表（行政院人事行政總處）", "url": DATA_SOURCE_URL},
        "distribution": [
            {"@type": "DataDownload", "name": f"{y} 全年逐日行事曆（中文，含農民曆）", "encodingFormat": "application/json", "contentUrl": f"{CDN}/{y}.json"},
            {"@type": "DataDownload", "name": f"{y} 國定假日", "encodingFormat": "application/json", "contentUrl": f"{CDN}/{y}/holidays.json"},
            {"@type": "DataDownload", "name": f"{y} 補班日", "encodingFormat": "application/json", "contentUrl": f"{CDN}/{y}/makeup-workdays.json"},
            {"@type": "DataDownload", "name": f"{y} 全年逐日行事曆（英文）", "encodingFormat": "application/json", "contentUrl": f"{CDN}/{y}/calendar-en.json"},
            {"@type": "DataDownload", "name": f"{y} 國定假日（英文）", "encodingFormat": "application/json", "contentUrl": f"{CDN}/{y}/holidays-en.json"},
        ],
    }
    ld = "\n".join([json_ld(breadcrumb_ld(crumbs)), json_ld(faq_ld(faqs)), json_ld(dataset)])
    extra_head = (en_pages.alternates(sys.modules[__name__], y)
                  + f'    <link rel="alternate" type="application/json" href="/data/{y}/holidays.json" title="{y} 國定假日 JSON">\n'
                  + (ANSWER_STYLE if (lny or qm or all_runs or new_year_info(ym)) else "") + (QINGMING_STYLE if qm else "") + (RUNS_STYLE if all_runs else ""))

    out = [page_head(title, description, canonical, "website", ld, extra_head), site_header(years, y, en_pages.en_path(y))]
    out.append(breadcrumb_html([(n, u.replace(SITE, "")) for n, u in crumbs]))
    out.append(f"<h1>{y} 連假與國定假日：民國 {roc} 年行事曆、請假攻略</h1>")
    if all_runs:
        out.append(all_runs)
    lny_block = render_lny_answer(ym, en_pages.en_path(y) + "#lunar-new-year")
    if lny_block:
        out.append(lny_block)
    qm_block = render_qingming_answer(ym, en_pages.en_path(y) + f"#{QINGMING_ID}")
    if qm_block:
        out.append(qm_block)
    ny_block = render_new_year_answer(ym, en_pages.en_path(y) + f"#{NEW_YEAR_ID}")
    if ny_block:
        out.append(ny_block)

    # ---- 總覽 ----
    if runs:
        run_items = "、".join(f'<a href="{run_url(y, r)}">{esc(r["name"])}</a> {esc(date_span(r["start"], r["end"]))}（{r["length"]} 天）' for r in runs)
        lead_runs = (f"{y} 年（民國 {roc} 年）共有 {len(runs)} 個 3 天以上的連假，合計 {sum(r['length'] for r in runs)} 天："
                     f"{run_items}。最長的是<a href=\"{run_url(y, lg)}\">{esc(lg['name'])}</a>"
                     f"（{time_tag(lg['start'])} 至 {time_tag(lg['end'])}，連續 {lg['length']} 天）。")
    else:
        lead_runs = f"{y} 年（民國 {roc} 年）沒有 3 天以上的連假。"
    out.append(f"""<p class="lead">{lead_runs}</p>
<p>{y} 年台灣的辦公日曆共 {ym['total_days']} 天：放假 {ym['off_days']} 天（含週六、週日）、上班 {ym['work_days']} 天。政府公告的放假紀錄有 {len(ym['holidays'])} 筆（含 {ym['buja_count']} 天補假、{ym['weekend_holiday_count']} 個落在週末的假日）。{esc(makeup_sentence(ym, since))}</p>""")
    out.append(f"""<div class="stats">
<div class="stat"><b>{len(ym['holidays'])}</b>筆放假紀錄</div>
<div class="stat"><b>{len(runs)}</b>個 3 天以上連假</div>
<div class="stat"><b>{lg['length'] if lg else 0}</b>天最長連假{('（' + esc(lg['label']) + '）') if lg else ''}</div>
<div class="stat"><b>{len(ym['makeup'])}</b>天補班日</div>
<div class="stat"><b>{ym['work_days']}</b>天上班日</div>
</div>""")
    out.append(f'<p class="note">想要一張可以印出來或存成圖的全年行事曆？<a href="{poster.poster_path(y, "zh")}" target="_blank" rel="noopener">{y} 年曆一頁圖（A4，可下載 PNG／PDF）</a>・<a href="{poster.poster_path(y, "en")}" target="_blank" rel="noopener" hreflang="en">English</a></p>')

    # ---- 連假列表 ----
    if runs:
        items = []
        for r in runs:
            items.append(f'<li><a class="run-name" href="{run_url(y, r)}">{esc(r["name"])}</a>'
                         f'<span class="run-days">{r["length"]} 天</span>'
                         f'<span class="run-dates">{time_tag(r["start"])} 至 {time_tag(r["end"])}・含{esc("、".join(r["holiday_names"]))}</span></li>')
        trailing = ""
        if ym["leads_into_next_year"]:
            last = parse_compact(ym["calendar"][-1]["date"])
            trailing = f"<p class=\"note\">{time_tag(last)} 的假期會接到 {y + 1} 年初，本頁連假以年度為單位計算，未列入。</p>"
        out.append(f"""<section class="card" aria-labelledby="runs-h">
<h2 id="runs-h">{y} 年連假列表（3 天以上）</h2>
<p>連假指連續放假（含週六、週日）3 天以上的區段；名稱依春節、清明、端午、中秋、國慶、元旦、其他的順序決定，點進去看每個連假的請假方案與逐日表。</p>
<ul class="run-list">
{chr(10).join(items)}
</ul>
{trailing}
</section>""")

    # ---- 假期表 ----
    rows = []
    for h in ym["holidays"]:
        d = parse_compact(h["date"])
        run = ym["run_lookup"].get(d)
        n = ym["off_len"].get(d, 1)
        if run:
            cell = f'<a href="{run_url(y, run)}">{esc(run["name"])}</a>（{run["length"]} 天）'
        elif n >= 2:
            cell = f"連休 {n} 天（接週末）"
        else:
            cell = "單日"
        rows.append(f'<tr><th scope="row">{time_tag(d, d.isoformat())}</th><td>週{esc(h["week"])}</td>'
                    f'<td class="wrap">{esc(h["description"])}</td><td>{cell}</td></tr>')
    out.append(f"""<section class="card" aria-labelledby="holidays-h">
<h2 id="holidays-h">{y} 年國定假日一覽表</h2>
<p>共 {len(ym['holidays'])} 筆放假紀錄，依政府公告的辦公日曆列出（含補假與落在週末的假日；一般週末不列入）。</p>
<div class="table-wrap"><table>
<caption>{y} 年國定假日（日期、星期、假日名稱、所屬連假）</caption>
<thead><tr><th scope="col">日期</th><th scope="col">星期</th><th scope="col">假日名稱</th><th scope="col">連假</th></tr></thead>
<tbody>
{chr(10).join(rows)}
</tbody></table></div>
</section>""")

    # ---- 補班日 ----
    if ym["makeup"]:
        mrows = "".join(f'<tr><th scope="row">{time_tag(parse_compact(m["date"]), compact_to_iso(m["date"]))}</th><td>週{esc(m["week"])}</td><td class="wrap">{esc(m["description"])}</td></tr>' for m in ym["makeup"])
        mk_body = f"""<div class="table-wrap"><table><caption>{y} 年補班日</caption>
<thead><tr><th scope="col">日期</th><th scope="col">星期</th><th scope="col">說明</th></tr></thead><tbody>{mrows}</tbody></table></div>"""
    else:
        mk_body = f"<p>{esc(makeup_sentence(ym, since))}</p>"
    out.append(f"""<section class="card" aria-labelledby="makeup-h">
<h2 id="makeup-h">{y} 年補班日</h2>
{mk_body}
<p class="note">補班日的機器可讀版本：<code>{CDN}/{y}/makeup-workdays.json</code>（沒有補班時為空陣列 <code>[]</code>）。</p>
</section>""")

    # ---- 請假攻略 ----
    if runs or ym["extra_plans"]:
        prow = []
        for r in runs:
            if not r["plans"]:
                prow.append(f'<tr><th scope="row"><a href="{run_url(y, r)}">{esc(r["name"])}</a></th><td colspan="4">前後的上班日超過 {LEAVE_BUDGET} 天，沒有 {LEAVE_BUDGET} 天內的橋接方案</td></tr>')
                continue
            p = r["plans"][0]
            leave = [iso_to_date(x) for x in p["leaveDates"]]
            s, e = iso_to_date(p["offRange"]["start"]), iso_to_date(p["offRange"]["end"])
            prow.append(f'<tr><th scope="row"><a href="{run_url(y, r)}">{esc(r["name"])}</a></th>'
                        f'<td>{p["leaveSpent"]} 天</td><td>{p["totalDaysOff"]} 天</td>'
                        f'<td>{"、".join(time_tag(d) for d in leave)}</td>'
                        f'<td>{time_tag(s)}–{time_tag(e)}</td></tr>')
        extra = ""
        if ym["extra_plans"]:
            erows = []
            for p in ym["extra_plans"]:
                leave = [iso_to_date(x) for x in p["leaveDates"]]
                s, e = iso_to_date(p["offRange"]["start"]), iso_to_date(p["offRange"]["end"])
                names = []
                d = s
                while d <= e:
                    en = ym["by_date"].get(d)
                    if en and is_nameable(en["description"]) and en["description"] not in names:
                        names.append(en["description"])
                    d += timedelta(days=1)
                erows.append(f'<tr><th scope="row" class="wrap">{esc("、".join(names) or "週末")}</th>'
                             f'<td>{p["leaveSpent"]} 天</td><td>{p["totalDaysOff"]} 天</td>'
                             f'<td>{"、".join(time_tag(d) for d in leave)}</td>'
                             f'<td>{time_tag(s)}–{time_tag(e)}</td></tr>')
            spent = sorted({p["leaveSpent"] for p in ym["extra_plans"]})
            spent_text = f"{spent[0]} 天" if len(spent) == 1 else f"{spent[0]}–{spent[-1]} 天"
            extra = f"""<h3>單日假期也能加碼</h3>
<p>落在週間的單日假期雖然不是 3 天連假，但請 {spent_text}就能接上週末或其他假期：</p>
<div class="table-wrap"><table>
<caption>{y} 年不在 3 天連假內的高效率請假方案</caption>
<thead><tr><th scope="col">假日</th><th scope="col">請假</th><th scope="col">連休</th><th scope="col">請假日期</th><th scope="col">連休區間</th></tr></thead>
<tbody>{chr(10).join(erows)}</tbody></table></div>"""
        out.append(f"""<section class="card" aria-labelledby="leave-h">
<h2 id="leave-h">{y} 年請假攻略：每個連假怎麼請最划算</h2>
<p>方案由本站的工作日計算引擎（與 <a href="{MCP_DOCS}" rel="noopener noreferrer">MCP server</a> 的 <code>optimize_leave</code> 相同演算法）算出：把連假前後最多 {LEAVE_BUDGET} 天的上班日請掉，接上另一段假期。下表是每個連假的最佳方案，完整三種方案在各連假頁。</p>
<div class="table-wrap"><table>
<caption>{y} 年各連假的最佳請假方案</caption>
<thead><tr><th scope="col">連假</th><th scope="col">請假</th><th scope="col">連休</th><th scope="col">請假日期</th><th scope="col">連休區間</th></tr></thead>
<tbody>
{chr(10).join(prow)}
</tbody></table></div>
{extra}
</section>""")

    # ---- FAQ ----
    out.append(faq_html(faqs))

    # ---- API 與資料 ----
    out.append(f"""<section class="card" aria-labelledby="api-h">
<h2 id="api-h">{y} 年資料下載與 API</h2>
<p>所有數字都來自下列 JSON 檔，免費、免金鑰，可直接用程式讀取（日期格式 <code>YYYYMMDD</code>）：</p>
<ul class="link-list">
<li><a href="/data/{y}/holidays.json">holidays.json</a> — {y} 年國定假日（CDN：<code>{CDN}/{y}/holidays.json</code>）</li>
<li><a href="/data/{y}/makeup-workdays.json">makeup-workdays.json</a> — {y} 年補班日（CDN：<code>{CDN}/{y}/makeup-workdays.json</code>）</li>
<li><a href="/data/{y}.json">{y}.json</a> — {y} 年全年逐日行事曆，含 <code>isHoliday</code> 與農民曆（CDN：<code>{CDN}/{y}.json</code>）</li>
<li><a href="/data/{y}/calendar-en.json">calendar-en.json</a>、<a href="/data/{y}/holidays-en.json">holidays-en.json</a> — 英文版</li>
</ul>
<p>想算「N 個工作天後是哪天」「這段期間有幾個工作日」「怎麼請假最划算」？給 AI agent 用的 <a href="{MCP_DOCS}" rel="noopener noreferrer">MCP server</a>（端點 <code>{MCP_ENDPOINT}</code>，Streamable HTTP、免認證）提供 <code>count_workdays</code>、<code>add_workdays</code>、<code>next_makeup_workday</code>、<code>optimize_leave</code>、<code>find_travel_windows</code> 五個工具。</p>
<p>更多：<a href="/calendar/">訂閱行事曆（含補班日）</a>・<a href="/api.html">API 說明文件</a>・<a href="/llms-full.txt">llms-full.txt（給 LLM 的完整說明）</a>・<a href="/">互動式行事曆（含農民曆）</a></p>
</section>""")

    # ---- 前後年度 ----
    prev_link = f'<a href="/{prev_year}/" rel="prev">← {prev_year} 年國定假日與連假</a>' if prev_year else f'<span class="disabled">{y - 1} 年頁面未產生</span>'
    next_link = f'<a href="/{next_year}/" rel="next">{next_year} 年國定假日與連假 →</a>' if next_year else f'<span class="disabled">{y + 1} 年行事曆政府尚未公布</span>'
    out.append(f'<nav class="pager" aria-label="前後年度">{prev_link}{next_link}</nav>')

    out.append(site_footer())
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 連假頁
# ---------------------------------------------------------------------------

def monday_of(d):
    return d - timedelta(days=d.weekday())


def sunday_of(d):
    return d + timedelta(days=6 - d.weekday())


def day_table(ym, run, plan, all_by_date):
    """逐日表：涵蓋連假與方案一的連休區間，向前後補滿整週。"""
    s, e = run["start"], run["end"]
    leave = set()
    if plan:
        s = min(s, iso_to_date(plan["offRange"]["start"]))
        e = max(e, iso_to_date(plan["offRange"]["end"]))
        leave = {iso_to_date(x) for x in plan["leaveDates"]}
    start, end = monday_of(s), sunday_of(e)
    rows = []
    d = start
    while d <= end:
        en = all_by_date.get(d)
        if en is None:
            d += timedelta(days=1)
            continue
        if d in leave:
            status, cls, note = "請假", "is-leave", "方案一"
        elif en["isHoliday"]:
            status, cls = "放假", "is-off"
            note = en["description"] or "週末"
        else:
            status, cls = "上班", ""
            note = en["description"] or ""
        badge = {"放假": "badge-off", "請假": "badge-leave", "上班": "badge-work"}[status]
        rows.append(f'<tr class="{cls}"><th scope="row">{time_tag(d, d.isoformat())}</th><td>週{wk(d)}</td>'
                    f'<td><span class="badge {badge}">{status}</span></td><td class="wrap">{esc(note)}</td></tr>')
        d += timedelta(days=1)
    return start, end, "\n".join(rows)


def run_faqs(ym, run, idx):
    y = ym["year"]
    runs = ym["runs"]
    faqs = []
    lny = lny_info(ym)
    is_lny = bool(lny) and run is lny["run"]
    if is_lny:  # 春節頁：第一題直接答「春節放幾天？」，補班題用「哪天補班？」
        faqs.append((f"{y} 春節放幾天？", lny_run_answer_sentence(ym, lny, plain=True)
                     + "以上是政府行政機關辦公日曆；民間企業放假天數以雇主公告為準。"))
    faqs.append((
        f"{y} 年{run['name']}是哪幾天？",
        f"{y} 年{run['name']}從 {long_date(run['start'])} 放到 {long_date(run['end'])}，連續 {run['length']} 天，"
        f"其中 {run['weekend_days']} 天是週末、{run['length'] - run['weekend_days']} 天是平日放假（{'、'.join(run['holiday_names'])}）。",
    ))
    all_plans = list(run["plans"]) + ([run["combo"]] if run.get("combo") else [])
    if all_plans:
        best_eff = all_plans[0]
        best_long = max(all_plans, key=lambda p: (p["totalDaysOff"], -p["leaveSpent"]))
        a = f"最省假的請法：{plan_sentence(best_eff)}。"
        if best_long is not best_eff:
            a += f"想休最久：{plan_sentence(best_long)}。"
        faqs.append((f"{y} 年{run['name']}要請幾天假才能連休最久？", a))
    faqs.append((f"{y} 春節哪天補班？" if is_lny else f"{y} 年{run['name']}前後需要補班嗎？", run_makeup_text(ym, run)))
    if run["buja_days"]:
        faqs.append((
            f"{y} 年{run['name']}為什麼有補假？",
            f"{run['name']}裡有 {run['buja_days']} 天「補假」：{join_dates([parse_compact(e['date']) for e in run['entries'] if e['description'] == '補假'])}。"
            f"政府公告的辦公日曆在國定假日遇上週六、週日時，會在相鄰的上班日補放一天，所以這些補假也是正式放假日。",
        ))
    prev_run = runs[idx - 1] if idx > 0 else None
    next_run = runs[idx + 1] if idx + 1 < len(runs) else None
    if next_run:
        gap = (next_run["start"] - run["end"]).days - 1
        a = f"{run['name']}之後，{y} 年的下一個連假是{next_run['name']}（{long_date(next_run['start'])} 至 {long_date(next_run['end'])}，共 {next_run['length']} 天），中間相隔 {gap} 天。"
    else:
        a = f"{run['name']}是 {y} 年最後一個 3 天以上的連假。"
        if prev_run:
            a += f"上一個是{prev_run['name']}（{date_span(prev_run['start'], prev_run['end'])}，{prev_run['length']} 天）。"
    faqs.append((f"{y} 年{run['name']}之後的下一個連假是什麼時候？", a))
    return faqs


def render_run(ym, run, idx, years, all_by_date):
    y = ym["year"]
    runs = ym["runs"]
    canonical = f"{SITE}{run_url(y, run)}"
    plans = run["plans"]
    combo = run.get("combo")
    shown_plans = list(plans)
    if combo and len(shown_plans) < PLANS_PER_RUN:
        shown_plans.append(combo)
    best = plans[0] if plans else None

    alias = f"（{run['alias']}）" if run.get("alias") else ""
    title = f"{y} {run['name']}{alias} {date_span(run['start'], run['end'])} 共 {run['length']} 天・請假攻略｜{SITE_NAME}"
    desc_plan = f"{plan_sentence(best)}。" if best else f"前後上班日較多，沒有 {LEAVE_BUDGET} 天內的橋接請假方案。"
    description = (f"{y} 年{run['name']}{alias}從 {mdw(run['start'])} 放到 {mdw(run['end'])}，連續 {run['length']} 天"
                   f"（{'、'.join(run['holiday_names'])}）。{desc_plan}附逐日放假表、{len(shown_plans)} 種請假方案與前後連假。")

    crumbs = [("首頁", f"{SITE}/"), (f"{y} 年國定假日", f"{SITE}/{y}/"), (run["name"], canonical)]
    faqs = run_faqs(ym, run, idx)
    ld = "\n".join([json_ld(breadcrumb_ld(crumbs)), json_ld(faq_ld(faqs))])

    lny_page = bool(lny_info(ym)) and run is lny_info(ym)["run"]
    out = [page_head(title, description, canonical, "article", ld,
                     extra_head=en_pages.alternates(sys.modules[__name__], y, run["slug"]) + ((ANSWER_STYLE + RUNS_STYLE) if lny_page else "")),
           site_header(years, y, en_pages.en_path(y, run["slug"]))]
    out.append(breadcrumb_html([(n, u.replace(SITE, "")) for n, u in crumbs]))
    out.append(f"<h1>{y} 年{esc(run['name'])}：{long_date(run['start'])} 至 {long_date(run['end'])}，共 {run['length']} 天</h1>")

    longer = sum(1 for r in runs if r["length"] > run["length"])
    same = sum(1 for r in runs if r["length"] == run["length"]) - 1
    if longer == 0:
        rank_text = f"是 {y} 年最長的連假" + (f"（與另外 {same} 個連假並列）" if same else "")
    else:
        rank_text = f"長度在 {y} 年 {len(runs)} 個連假中排第 {longer + 1}" + (f"（與另外 {same} 個連假並列）" if same else "")
    lead_plan = f"最划算的請法：{plan_sentence(best)}。" if best else ""
    out.append(f"""<p class="lead">{y} 年{esc(run['name'])}{esc(alias)}從 {time_tag(run['start'])} 放到 {time_tag(run['end'])}，連續放假 {run['length']} 天（{run['weekend_days']} 天週末＋{run['length'] - run['weekend_days']} 天平日假期：{esc('、'.join(run['holiday_names']))}），{rank_text}。{esc(lead_plan)}</p>""")

    lny_answer = render_lny_run_answer(ym, run, all_by_date, en_pages.en_path(y, run["slug"]))
    if lny_answer:  # 春節頁：答案與小表放最前面，取代下方重複的「每一天」表
        out.append(lny_answer)

    # ---- 連假日期表 ----
    rows = []
    for en in run["entries"]:
        d = parse_compact(en["date"])
        rows.append(f'<tr class="is-off"><th scope="row">{time_tag(d, d.isoformat())}</th><td>週{esc(en["week"])}</td><td class="wrap">{esc(en["description"] or "週末")}</td></tr>')
    if not lny_answer:
        out.append(f"""<section class="card" aria-labelledby="dates-h">
<h2 id="dates-h">{y} 年{esc(run['name'])}的每一天</h2>
<div class="table-wrap"><table>
<caption>{esc(run['name'])}放假日期（{date_span(run['start'], run['end'])}，共 {run['length']} 天）</caption>
<thead><tr><th scope="col">日期</th><th scope="col">星期</th><th scope="col">假日</th></tr></thead>
<tbody>
{chr(10).join(rows)}
</tbody></table></div>
</section>""")

    # ---- 請假方案 ----
    if shown_plans:
        plan_blocks = "\n".join(plan_html(i, p, run["name"]) for i, p in enumerate(shown_plans))
        out.append(f"""<section class="card" aria-labelledby="plans-h">
<h2 id="plans-h">{y} 年{esc(run['name'])}請假攻略：{len(shown_plans)} 種方案</h2>
<p>方案一、二由本站工作日計算引擎（與 MCP <code>optimize_leave</code> 相同）算出：把連假前或後的上班日請掉，接上另一段週末或假期。{'方案三是前後一起請的合併結果。' if combo and len(shown_plans) == PLANS_PER_RUN else ''}</p>
{plan_blocks}
</section>""")
    else:
        out.append(f"""<section class="card" aria-labelledby="plans-h">
<h2 id="plans-h">{y} 年{esc(run['name'])}請假攻略</h2>
<p>{esc(run['name'])}前後的上班日都超過 {LEAVE_BUDGET} 天，{LEAVE_BUDGET} 天內沒有能接上另一段假期的方案；想延長可以直接在連假前或後請假。</p>
</section>""")

    # ---- 逐日表 ----
    t_start, t_end, t_rows = day_table(ym, run, best, all_by_date)
    out.append(f"""<section class="card" aria-labelledby="daily-h">
<h2 id="daily-h">{esc(run['name'])}前後逐日表（{date_span(t_start, t_end)}）</h2>
<p>涵蓋{esc(run['name'])}所在的整週{'與方案一的連休區間' if best else ''}：<span class="badge badge-off">放假</span> 為政府公告的放假日或週末、<span class="badge badge-leave">請假</span> 為方案一建議的請假日、<span class="badge badge-work">上班</span> 為一般上班日。</p>
<div class="table-wrap"><table>
<caption>{date_span(t_start, t_end)} 逐日狀態</caption>
<thead><tr><th scope="col">日期</th><th scope="col">星期</th><th scope="col">狀態</th><th scope="col">說明</th></tr></thead>
<tbody>
{t_rows}
</tbody></table></div>
</section>""")

    # ---- 前後連假 ----
    prev_run = runs[idx - 1] if idx > 0 else None
    next_run = runs[idx + 1] if idx + 1 < len(runs) else None
    prev_link = (f'<a href="{run_url(y, prev_run)}" rel="prev">← {esc(prev_run["name"])} {date_span(prev_run["start"], prev_run["end"])}（{prev_run["length"]} 天）</a>'
                 if prev_run else f'<span class="disabled">{esc(run["name"])}是 {y} 年第一個連假</span>')
    next_link = (f'<a href="{run_url(y, next_run)}" rel="next">{esc(next_run["name"])} {date_span(next_run["start"], next_run["end"])}（{next_run["length"]} 天）→</a>'
                 if next_run else f'<span class="disabled">{esc(run["name"])}是 {y} 年最後一個連假</span>')
    out.append(f"""<section class="card" aria-labelledby="neighbors-h">
<h2 id="neighbors-h">{y} 年前後的連假</h2>
<nav class="pager" aria-label="前後連假">{prev_link}{next_link}</nav>
<p>{y} 年共有 {len(runs)} 個 3 天以上的連假，完整列表、全年假期表與補班日請看 <a href="/{y}/">{y} 年國定假日總覽</a>。</p>
</section>""")

    out.append(faq_html(faqs))

    out.append(f"""<section class="card" aria-labelledby="more-h">
<h2 id="more-h">資料來源與 API</h2>
<ul class="link-list">
<li><a href="/{y}/">{y} 年國定假日、連假與請假攻略總覽</a></li>
<li><a href="/data/{y}/holidays.json">{y} 年國定假日 JSON</a>（CDN：<code>{CDN}/{y}/holidays.json</code>）</li>
<li><a href="/api.html">JSON API 說明</a>・<a href="/llms-full.txt">llms-full.txt</a>・<a href="{MCP_DOCS}" rel="noopener noreferrer">MCP server（AI agent 工作日計算）</a></li>
<li><a href="/">互動式行事曆（含農民曆、英文介面）</a></li>
</ul>
</section>""")

    out.append(site_footer())
    return "\n".join(out)


# ---------------------------------------------------------------------------
# calendar/index.html：日曆訂閱說明頁
# ---------------------------------------------------------------------------

CALENDAR_STYLE = """    <style>
        .subscribe-btn { display: inline-block; padding: 0.75rem 1.25rem; border-radius: var(--radius); background: var(--primary); color: #fff; font-weight: 700; text-decoration: none; }
        .subscribe-btn:hover, .subscribe-btn:focus-visible { filter: brightness(1.1); text-decoration: underline; }
        @media (prefers-color-scheme: dark) { .subscribe-btn { color: #0F172A; } }
        .url-box { display: block; padding: 0.6rem 0.75rem; border: 1px solid var(--border); border-radius: var(--radius); background: var(--surface-2); overflow-wrap: anywhere; user-select: all; }
    </style>
"""


def calendar_faqs(first_year, last_year):
    return [
        ("訂閱後行事曆會自動更新嗎？",
         "會。檔案內建每日更新提示，我們每週檢查一次政府公告；新年度公布或政府臨時調整假期後，訂閱中的行事曆會跟著更新。實際多久重新抓一次，由 Google、Apple、Microsoft 各自決定，可能延遲半天到一天以上。"),
        ("補班日也會出現在行事曆嗎？",
         "會。每個補班日是一筆全天事件，標題為「補班：…」，一眼就能分辨。政府該年度沒有公告補班時，就不會有補班事件。"),
        ("訂閱的假日會讓我的行程顯示忙碌嗎？",
         "不會。所有事件都標成「有空」，只是提醒，不會擋住別人排會議的時段；實際顯示方式仍取決於你的行事曆 App。"),
        ("Apple 行事曆跳出不安全提示該怎麼辦？",
         "訂閱時 iPhone 或 Mac 可能提示來源不安全，原因是 webcal:// 這個網址格式本身沒有標示是否加密。本站檔案實際以 HTTPS 提供、內容只有公開的假日資料。想避開提示，可改用手動加入訂閱行事曆，貼上 https:// 開頭的網址；實際跳出的文字依系統版本而異。"),
        ("資料從哪裡來、可以拿去用嗎？",
         f"來源是行政院人事行政總處的「中華民國政府行政機關辦公日曆表」（政府資料開放平台資料集 14718），依政府資料開放授權條款－第 1 版釋出。本站整理後的資料以 CC BY 4.0 提供，引用請標示出處。目前涵蓋 {first_year}–{last_year} 年，以政府最終公告為準。"),
    ]


def render_calendar_page(years, all_years=None):
    """日曆訂閱說明頁。years 供導覽列使用；all_years 決定「涵蓋年度」文字（預設同 years）。"""
    all_years = all_years or years
    first_year, last_year = min(all_years), max(all_years)
    canonical = f"{SITE}/calendar/"
    ys = "／".join(str(y) for y in sorted(years)[-2:])  # 目前提供頁面的最後兩個年度，例如 2026／2027
    h1 = f"台灣行事曆 {ys}：國定假日、連假、補班日查詢"
    title = f"{h1}｜{SITE_NAME}"
    description = (f"查台灣 {ys} 年國定假日、連假與補班日（含民國年），也能一鍵訂閱到 Google 日曆、Apple 行事曆、Outlook，"
                   f"新年度與政府臨時調整會自動更新；涵蓋 {first_year}–{last_year} 年，免費、免登入。")
    crumbs = [("首頁", f"{SITE}/"), ("訂閱行事曆", canonical)]
    faqs = calendar_faqs(first_year, last_year)
    webpage = {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "name": h1,
        "description": description,
        "url": canonical,
        "inLanguage": "zh-TW",
        "license": LICENSE_URL,
        "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": f"{SITE}/"},
        "isBasedOn": {"@type": "CreativeWork", "name": "中華民國政府行政機關辦公日曆表（行政院人事行政總處）", "url": DATA_SOURCE_URL},
        "about": "台灣國定假日與補班日的 iCalendar（.ics）訂閱行事曆",
    }
    ld = "\n".join([json_ld(breadcrumb_ld(crumbs)), json_ld(faq_ld(faqs)), json_ld(webpage)])
    extra_head = f'    <link rel="alternate" type="text/calendar" href="{ICS_PATH}" title="台灣國定假日與補班日">\n{CALENDAR_STYLE}'

    out = [page_head(title, description, canonical, "website", ld, extra_head), site_header(years)]
    out.append(breadcrumb_html([(n, u.replace(SITE, "")) for n, u in crumbs]))
    out.append(f"<h1>{esc(h1)}</h1>")
    lookup = "".join(
        f'<li><a href="/{y}/">{y} 年（民國 {poster.roc_year(y)} 年）國定假日與連假總覽</a>：連假列表、請假攻略、補班日</li>'
        f'<li><a href="{poster.poster_path(y, "zh")}">{y} 年行事曆一頁圖</a>：A4 全年 12 個月，可下載 PNG／PDF</li>'
        for y in sorted(years, reverse=True)[:2])
    out.append(f"""<section class="card" aria-labelledby="lookup-h">
<h2 id="lookup-h">直接查假日：連假、國定假日、補班日</h2>
<ul class="link-list">{lookup}</ul>
<p class="note">想把假日放進自己的行事曆？往下看「一鍵訂閱」，訂閱後新年度與政府調整都會自動更新。</p>
</section>""")
    out.append(f"""<p class="lead">把台灣國定假日與補班日一次加進你的 Google 日曆、Apple 行事曆或 Outlook：訂閱一次，之後新年度公布、政府臨時調整假期，行事曆都會自己更新。免費、免登入，涵蓋 {first_year}–{last_year} 年。</p>""")

    out.append(f"""<section class="card" aria-labelledby="subscribe-h">
<h2 id="subscribe-h">一鍵訂閱</h2>
<p><a class="subscribe-btn" href="{WEBCAL_URL}">訂閱台灣假日行事曆</a></p>
<p>點上方按鈕，iPhone、iPad、Mac 與多數桌面行事曆 App 會自動打開並詢問是否訂閱。Google 日曆與 Outlook 網頁版不接受這種網址，請照下面的步驟手動貼上。</p>
<p>訂閱網址（HTTPS，手動貼上時用這個）：</p>
<code class="url-box">{ICS_URL}</code>
<p class="note">只想匯入一次、不要自動更新？可以<a href="{ICS_PATH}" download>下載 .ics 檔</a>，但匯入的內容之後不會跟著更新，通常不建議。</p>
</section>""")

    out.append(f"""<section class="card" aria-labelledby="google-h">
<h2 id="google-h">Google 日曆</h2>
<ol>
<li>用電腦打開 Google 日曆（calendar.google.com）。手機 App 不能新增訂閱，但在電腦加好後，登入同一個帳號的手機會一併顯示。</li>
<li>在左側「其他日曆」旁按「＋」，選「從網址新增」。</li>
<li>貼上 <code>{ICS_URL}</code>，按「新增日曆」。</li>
</ol>
<p class="note">Google 重新抓訂閱日曆的時間由 Google 決定，可能延遲半天到一天以上，無法手動要求立即更新。</p>
</section>""")

    out.append("""<section class="card" aria-labelledby="apple-h">
<h2 id="apple-h">Apple 行事曆（iPhone、iPad、Mac）</h2>
<ol>
<li>最快的方式：在 iPhone、iPad 或 Mac 上點本頁上方的「訂閱台灣假日行事曆」按鈕，再按系統跳出的「訂閱」。</li>
<li>手動加入（iPhone、iPad）：打開齒輪圖示的系統 App，進入「行事曆」→「帳號」→「加入帳號」→「其他」→「加入訂閱行事曆」，貼上 https 網址。</li>
<li>手動加入（Mac）：行事曆 App 的選單列選「檔案」→「新增行事曆訂閱⋯」，貼上 https 網址，更新頻率選「每天」。</li>
</ol>
<p class="note"><strong>Apple 可能顯示不安全提示：</strong>訂閱時系統有時會警告來源不安全，原因是 webcal:// 這個網址格式本身沒有標示是否加密，系統無法事先確認。本站檔案實際以 HTTPS 提供，內容只有公開的假日資料，不含任何個人資料。你可以選「訂閱」繼續；想避開提示，就用上面的手動方式貼 https:// 網址。實際跳出的文字依系統版本而異。</p>
</section>""")

    out.append(f"""<section class="card" aria-labelledby="outlook-h">
<h2 id="outlook-h">Outlook</h2>
<ol>
<li>用瀏覽器打開 Outlook 網頁版（outlook.live.com 或公司的 Microsoft 365 信箱），切到「行事曆」。</li>
<li>按「新增行事曆」，選「從網際網路訂閱」。</li>
<li>貼上 <code>{ICS_URL}</code>，取個名稱（例如「台灣國定假日與補班日」），按「匯入」。</li>
</ol>
<p class="note">傳統桌面版 Outlook 的操作路徑因版本而異，建議先在網頁版訂閱，桌面版登入同一個帳號後會一併顯示。Outlook 重新抓訂閱的間隔由 Microsoft 決定，可能需要數小時到一天以上。</p>
</section>""")

    out.append("""<section class="card" aria-labelledby="content-h">
<h2 id="content-h">訂閱內容</h2>
<ul>
<li><strong>國定假日</strong>：每個放假日一筆全天事件，含補假、調整放假與落在週末的假日；一般週末不列入。</li>
<li><strong>補班日</strong>：每個補班日一筆全天事件，標題為「補班：…」。</li>
<li>事件備註附上本站對應的連假頁或年度頁，可直接點進去看請假攻略。</li>
<li>所有事件都標成「有空」，不會讓你的行程顯示忙碌。</li>
<li>內容由 <code>scripts/generate_ics.py</code> 從 <code>data/</code> 自動產生，與本站 JSON API 是同一份資料。</li>
</ul>
</section>""")

    out.append(faq_html(faqs))

    out.append(f"""<section class="card" aria-labelledby="source-h">
<h2 id="source-h">資料來源與授權</h2>
<p>資料來源：行政院人事行政總處「中華民國政府行政機關辦公日曆表」（<a href="{DATA_SOURCE_URL}" rel="noopener noreferrer">政府資料開放平台資料集 14718</a>），依<a href="https://data.gov.tw/license" rel="noopener noreferrer">政府資料開放授權條款－第 1 版</a>釋出。本站整理後的資料以 <a href="{LICENSE_URL}" rel="noopener noreferrer">CC BY 4.0</a> 提供，引用請標示出處與本站網址。一切以政府最終公告為準。</p>
<p>想用 API 讀取？見 <a href="/api.html">JSON API 說明</a>・<a href="/">互動式行事曆</a>・<a href="/{max(years)}/">{max(years)} 年國定假日與連假</a></p>
</section>""")

    out.append(site_footer())
    return "\n".join(out)


# ---------------------------------------------------------------------------
# index.html 內鏈區塊（<!-- pages:begin/end -->）
# ---------------------------------------------------------------------------

def replace_marked_block(text, markers, body):
    """把 text 中 begin／end 標記之間的內容換成 body（標記保留；沿用 begin 標記行的縮排）。冪等。"""
    begin, end = markers
    i, j = text.find(begin), text.find(end)
    if i < 0 or j < 0 or j < i:
        raise SystemExit(f"index.html 找不到標記 {begin} … {end}")
    line_start = text.rfind("\n", 0, i) + 1
    indent = text[line_start:i]
    if indent.strip():
        indent = ""
    lines = [(indent + ln) if ln else ln for ln in body.split("\n")]
    return text[:i + len(begin)] + "\n" + "\n".join(lines) + "\n" + indent + text[j:]


def render_pages_block(years, runs_by_year):
    """頁尾的「各年度連假頁」：純靜態 <a href>，爬蟲不需要 JavaScript 就看得到。

    畫面上預設只顯示各年度總覽與訂閱連結；各連假頁收進 <details>（內容仍在原始 HTML 裡）。"""
    main = [f'<a href="/{y}/">{y} 年連假總覽</a>' for y in years]
    main.extend(f'<a href="{poster.poster_path(y, "zh")}" target="_blank" rel="noopener">{y} 年曆一頁圖</a>' for y in years)
    main.append('<a href="/calendar/">訂閱行事曆（.ics）</a>')
    main.append('<a href="/en/" hreflang="en">English</a>')
    rows = []
    for y in years:
        links = [f'<a href="{run_url(y, r)}">{esc(r["name"])}</a>' for r in runs_by_year[y]]
        rows.append(f"<p><strong>{y}</strong>\n" + "\n".join(links) + "</p>")
    return ('<nav class="footer-pages" aria-label="各年度連假頁">\n'
            '<p class="footer-pages-main">' + "\n".join(main) + "</p>\n"
            '<details>\n<summary>各連假頁</summary>\n' + "\n".join(rows) + "\n</details>\n</nav>")


def render_pages_noscript(years):
    links = "｜".join(f'<a href="/{y}/">{y} 年連假頁</a>' for y in years)
    return f'<p>各年度連假頁：{links}｜<a href="/calendar/">訂閱行事曆</a></p>'


def upcoming_runs(all_loaded, today, limit=UPCOMING_LIMIT):
    """今天（含）以後的連續放假區段，只留含具名假日的（純週末不算）。

    3 天以上的沿用 find_runs 的名稱與連假頁網址；1–2 天的假日（例如週三的端午節）以假日名稱稱呼、沒有專頁。
    每項：{start, end, length, name, names, run}（run 為 find_runs 的連假，短假日為 None）。不跨年度。"""
    out = []
    for y in sorted(all_loaded):
        if y < today.year:
            continue
        calendar = all_loaded[y][0]
        long_runs = {r["start"]: r for r in find_runs(calendar)}
        for s, e in off_runs(calendar):
            entries = calendar[s:e + 1]
            start, end = parse_compact(entries[0]["date"]), parse_compact(entries[-1]["date"])
            if end < today:
                continue
            names = []
            for en in entries:
                if is_nameable(en["description"]) and en["description"] not in names:
                    names.append(en["description"])
            if not names:
                continue
            run = long_runs.get(start)
            out.append({"start": start, "end": end, "length": len(entries), "names": names, "run": run,
                        "name": run["name"] if run else "、".join(names)})
    out.sort(key=lambda r: r["start"])
    return out[:limit]


def render_today_answer(items, years, today):
    """首頁 H1 下的「今天台灣放假嗎？」區塊。

    靜態部分只有「接下來的假日」清單（來自 data/，build 時算好）；「今天是否放假」那一句由 today-answer.js
    依台灣時間當天日期即時填入。JS 沒跑時 #todayAnswerNow 維持中性說明，不會顯示錯誤的答案。"""
    lis = []
    for it in items:
        label = esc(it["name"])
        name_html = f'<a href="{run_url(it["start"].year, it["run"])}">{label}</a>' if it["run"] else label
        dates = time_tag(it["start"], mdw(it["start"], today.year))  # 非今年才帶年份
        if it["end"] != it["start"]:
            dates += "–" + time_tag(it["end"], mdw(it["end"], it["start"].year))
        lis.append(f'<li data-start="{it["start"].isoformat()}" data-end="{it["end"].isoformat()}" '
                   f'data-name="{label}" data-days="{it["length"]}">'
                   f'<span class="today-item-name">{name_html}</span>'
                   f'<span class="today-item-dates">{dates}，{"連放" if it["length"] > 1 else "放"} {it["length"]} 天</span></li>')
    upcoming = ""
    if lis:
        upcoming = ('<p class="today-upcoming-title font-noto">接下來的假日與連假（依政府辦公日曆）</p>\n'
                    '<ul id="todayUpcoming" class="today-upcoming font-noto">\n' + "\n".join(lis) + "\n</ul>")
    year_links = "、".join(f'<a href="/{y}/">{y} 年連假總覽</a>' for y in years)
    return (
        '<section id="todayAnswer" class="today-answer glass-panel max-w-7xl" data-lang="zh" data-state="unknown" aria-labelledby="todayAnswerTitle">\n'
        '<h2 id="todayAnswerTitle" class="font-outfit text-xl font-bold text-slate-900">今天台灣放假嗎？</h2>\n'
        '<p id="todayAnswerNow" class="today-answer-now font-noto" aria-live="polite">'
        '今天放不放假，頁面載入後會依台灣時間自動顯示在這裡；也可以直接對照下方的日期。</p>\n'
        '<p id="todayAnswerNext" class="today-answer-next font-noto" hidden></p>\n'
        + upcoming + "\n"
        f'<p class="today-answer-note font-noto">放假＝週六、週日加上政府公告的國定假日與補假（補班日要上班）。{year_links}。'
        '以上依行政院人事行政總處辦公日曆，民間公司以雇主公告為準。</p>\n'
        f'<script src="{TODAY_JS}" defer></script>\n'
        '</section>'
    )


HOME_FAQ_SOURCE = (
    "這份假日資料多久更新一次、來源是哪裡？",
    "資料每週透過 GitHub Actions 自動從中華民國行政院人事行政總處的政府開放資料（data.gov.tw）同步，"
    "並提供 JSON API 供程式串接，不是人工維護的靜態清單。",
)
HOME_FAQ_AGENT = (
    "可以用程式或 AI agent 直接查詢、計算工作日嗎？",
    "可以。除了網站與 JSON API，本專案也提供一個 MCP server，讓 AI agent 能直接計算工作日、扣抵補班、規劃最佳請假組合，而不只是查詢單日是否放假。",
    f'可以。除了網站與 <a href="api.html">JSON API</a>，本專案也提供一個 <a href="{MCP_DOCS}" target="_blank" rel="noopener noreferrer">MCP server</a>，'
    '讓 AI agent 能直接計算工作日、扣抵補班、規劃最佳請假組合，而不只是查詢單日是否放假。設定方式見上方「<a href="#developers">給開發者與 AI 的入口</a>」。',
)
HOME_FAQ_TODAY_Q = "今天台灣放假嗎？"


def home_faq_today(years):
    """第一題：寫「怎麼看」，不寫死某一天的結果（今天是否放假由頁面最上方依台灣時間即時顯示）。回傳 (問, 純文字, HTML)。"""
    span = "、".join(str(y) for y in years)
    plain = ("要看你查的那一天：台灣的放假日是每週六、週日，加上政府公告的國定假日與補假；補班日即使落在週末也要上班。"
             "本頁最上方會依台灣時間（UTC+8）自動顯示「今天」是否放假，並列出接下來的假日日期與天數。"
             f"也可以看 {span} 年的連假總覽，或用 JSON API、MCP server 查任何一天是不是工作日。"
             "以上依行政院人事行政總處辦公日曆，民間公司以雇主公告為準。")
    links = "、".join(f'<a href="/{y}/">{y} 年連假總覽</a>' for y in years)
    html_ = ("要看你查的那一天：台灣的放假日是每週六、週日，加上政府公告的國定假日與補假；補班日即使落在週末也要上班。"
             "本頁最上方會依台灣時間（UTC+8）自動顯示「今天」是否放假，並列出接下來的假日日期與天數。"
             f"也可以看 {links}，或用 <a href=\"api.html\">JSON API</a>、<a href=\"#developers\">MCP server</a> 查任何一天是不是工作日。"
             "以上依行政院人事行政總處辦公日曆，民間公司以雇主公告為準。")
    return HOME_FAQ_TODAY_Q, plain, html_


# app.js 會依目前顯示的年份改寫前三題（依 id）；id 要保留。
HOME_FAQ_IDS = ("faqHolidays", "faqLongest", "faqMakeup")


def home_faq_items(latest_ym, since, years=()):
    """首頁 FAQ（畫面與 FAQPage JSON-LD 共用同一份）：最新年度的假日數、最長連假、補班、連假清單，全部由 data/ 算出。
    回傳 [(問, 答純文字, 答 HTML 或 None, id 前綴或 None)]。"""
    items = []
    if years:
        q, a, a_html = home_faq_today(years)
        items.append((q, a, a_html, None))
    ny = new_year_faqs(latest_ym)
    if ny:
        items.append((ny[0][0], ny[0][1], None, None))
    for faq, ident in ((faq_total(latest_ym), HOME_FAQ_IDS[0]), (faq_longest(latest_ym), HOME_FAQ_IDS[1]),
                       (faq_makeup(latest_ym, since), HOME_FAQ_IDS[2]), (faq_runs(latest_ym), None)):
        if faq:
            items.append((faq[0], faq[1], None, ident))
    items.append((HOME_FAQ_SOURCE[0], HOME_FAQ_SOURCE[1], None, None))
    items.append((HOME_FAQ_AGENT[0], HOME_FAQ_AGENT[1], HOME_FAQ_AGENT[2], None))
    return items


def render_home_faq_html(items):
    out = []
    for q, a, a_html, ident in items:
        sid = f' id="{ident}Q"' if ident else ""
        pid = f' id="{ident}A"' if ident else ""
        out.append('<details class="glass-panel faq-item">\n'
                   f'    <summary{sid} class="font-noto font-bold text-slate-900">{esc(q)}</summary>\n'
                   f'    <p{pid} class="font-noto text-slate-600">{a_html or esc(a)}</p>\n'
                   '</details>')
    return "\n".join(out)


def home_title_and_description(latest):
    title = f"台灣國定假日行事曆・{latest} 連假與請假攻略｜{SITE_NAME}"
    description = (f"今天台灣放假嗎？台灣國定假日行事曆：{latest} 連假、補班日、農民曆與請假攻略一次查。"
                   f"免費 JSON API 與 AI agent 用的 MCP server，資料每週同步政府開放資料。")
    return title, description


def render_index_html(text, all_years, today):
    years = select_years(all_years, today)
    runs_by_year = {y: find_runs(load_year(y)[0]) for y in years}
    text = replace_marked_block(text, PAGES_BLOCK, render_pages_block(years, runs_by_year))
    text = replace_marked_block(text, PAGES_NOSCRIPT_BLOCK, render_pages_noscript(years))
    loaded = {y: load_year(y) for y in all_years}
    items = home_faq_items(build_year(max(all_years), loaded), no_makeup_since(loaded), years)
    text = replace_marked_block(text, TODAY_ANSWER_BLOCK, render_today_answer(upcoming_runs(loaded, today), years, today))
    text = replace_marked_block(text, HOME_FAQ_BLOCK, json_ld(faq_ld([(q, a) for q, a, _, _ in items])))
    text = replace_marked_block(text, HOME_FAQ_HTML_BLOCK, render_home_faq_html(items))
    # <title>、description 與社群分享標題帶最新年度（例如「2027 連假」），年度資料增加時自動跟著換。
    title, description = home_title_and_description(max(all_years))
    for pattern, repl in (
        (r"<title>.*?</title>", f"<title>{esc(title)}</title>"),
        (r'(<meta name="description"\s+content=")[^"]*(")', rf"\g<1>{esc(description)}\g<2>"),
        (r'(<meta property="og:title" content=")[^"]*(")', rf"\g<1>{esc(title)}\g<2>"),
        (r'(<meta property="twitter:title" content=")[^"]*(")', rf"\g<1>{esc(title)}\g<2>"),
    ):
        text, n = re.subn(pattern, repl, text, count=1, flags=re.S)
        if n != 1:
            raise SystemExit(f"index.html 找不到要更新的標籤：{pattern}")
    return text


# ---------------------------------------------------------------------------
# sitemap.xml
# ---------------------------------------------------------------------------

def data_lastmod(years, today):
    """data/ 最後一次變動的日期（git 提交日；有未提交的變動時為今天）；取不到時用今天。"""
    paths = [str(DATA_DIR / "years.json")] + [str(DATA_DIR / f"{y}.json") for y in years] + [str(DATA_DIR / str(y)) for y in years]
    paths += [str(SCRIPTS_DIR / name) for name in PAGE_SCRIPTS]  # 頁面樣板改了，lastmod 也要跟著動
    try:
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", *paths],
            cwd=ROOT, capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()
        if dirty:  # 資料剛更新、尚未提交（Action 流程）：以今天為準，否則 lastmod 會落後一輪
            return today.isoformat()
        out = subprocess.run(
            ["git", "log", "-1", "--format=%cs", "--", *paths],
            cwd=ROOT, capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", out):
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    return today.isoformat()


def with_alternates(entries):
    """中英文成對的網址（/ ↔ /en/、/<y>/… ↔ /en/<y>/…）互加 xhtml:link alternate。"""
    en_prefix = f"{SITE}/en/"
    zh_of = {}
    for e in entries:
        loc = e[0]
        if loc.startswith(en_prefix):
            zh_of[loc] = f"{SITE}/" + loc[len(en_prefix):]
    by_loc = {e[0] for e in entries}
    out = []
    for e in entries:
        loc = e[0]
        zh = zh_of.get(loc) if loc in zh_of else loc
        en = loc if loc in zh_of else f"{en_prefix}{loc[len(SITE) + 1:]}"
        if zh in by_loc and en in by_loc:
            out.append(tuple(e[:4]) + ([("zh-TW", zh), ("en", en), ("x-default", zh)],))
        else:
            out.append(tuple(e[:4]))
    return out


def render_sitemap(entries):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">']
    for entry in entries:
        loc, lastmod, changefreq, priority = entry[:4]
        alts = entry[4] if len(entry) > 4 else ()
        lines.append("  <url>")
        lines.append(f"    <loc>{esc(loc)}</loc>")
        for hl, href in alts:
            lines.append(f'    <xhtml:link rel="alternate" hreflang="{hl}" href="{esc(href)}"/>')
        lines.append(f"    <lastmod>{lastmod}</lastmod>")
        lines.append(f"    <changefreq>{changefreq}</changefreq>")
        lines.append(f"    <priority>{priority}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 組裝
# ---------------------------------------------------------------------------

def render_site(all_years, today, lastmod=None):
    """回傳 {相對路徑: 內容}；不寫檔，方便測試。"""
    years = select_years(all_years, today)
    loaded = {y: load_year(y) for y in all_years}
    since = no_makeup_since(loaded)
    all_by_date = {}
    for y in all_years:
        for e in loaded[y][0]:
            all_by_date[parse_compact(e["date"])] = e

    files = {}
    sitemap = [(f"{SITE}/", lastmod, "weekly", "1.0"), (f"{SITE}{API_PATH}", lastmod, "monthly", "0.8")]
    yms = {}
    for y in years:
        ym = yms[y] = build_year(y, loaded)
        files[f"{y}/index.html"] = render_hub(ym, years, loaded, since)
        sitemap.append((f"{SITE}/{y}/", lastmod, "monthly", "0.9"))
        for idx, run in enumerate(ym["runs"]):
            files[f"{y}/{run['slug']}/index.html"] = render_run(ym, run, idx, years, all_by_date)
            sitemap.append((f"{SITE}{run_url(y, run)}", lastmod, "monthly", "0.7"))
    for y in years:
        calendar, holidays, _ = loaded[y]
        for lang in ("zh", "en"):
            files[poster.poster_path(y, lang).strip("/") + "/index.html"] = poster.render_poster_page(
                sys.modules[__name__], y, calendar, holidays, years, lang, ym=yms[y], since=since)
            sitemap.append((f"{SITE}{poster.poster_path(y, lang)}", lastmod, "monthly", "0.7"))
    files["calendar/index.html"] = render_calendar_page(years, all_years)
    sitemap.append((f"{SITE}/calendar/", lastmod, "monthly", "0.6"))
    en_files, en_sitemap = en_pages.render_en_site(sys.modules[__name__], years, loaded, since, all_by_date, lastmod, today)
    files.update(en_files)
    sitemap.extend(en_sitemap)
    if lastmod is not None:
        files["sitemap.xml"] = render_sitemap(with_alternates(sitemap))
    return files


def prune_stale(years, keep):
    """移除本腳本先前產生、但這次沒再產生的連假子頁。"""
    removed = []
    for y in years:
        for prefix in ("", "en/"):
            ydir = ROOT / (prefix + str(y))
            if not ydir.is_dir():
                continue
            for sub in ydir.iterdir():
                idx = sub / "index.html"
                rel = f"{prefix}{y}/{sub.name}/index.html"
                if sub.is_dir() and idx.is_file() and rel not in keep:
                    try:
                        if GENERATED_MARK in idx.read_text(encoding="utf-8"):
                            shutil.rmtree(sub)
                            removed.append(rel)
                    except OSError:
                        pass
    return removed


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    check = "--check" in argv
    today = date.today()
    all_years = load_years()
    years = select_years(all_years, today)
    if not years:
        raise SystemExit(f"data/years.json 沒有 >= {today.year + MIN_YEAR_OFFSET} 的年度，無頁面可產生")
    files = render_site(all_years, today, lastmod=data_lastmod(years, today))
    index_path = ROOT / "index.html"
    files["index.html"] = render_index_html(index_path.read_text(encoding="utf-8"), all_years, today)

    stale = []
    for rel, content in files.items():
        path = ROOT / rel
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old != content:
            stale.append(rel)
            if not check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
    removed = [] if check else prune_stale(years, set(files))

    if check:
        if stale:
            print("以下頁面已過期，請執行 python3 scripts/generate_pages.py：")
            for s in stale:
                print(f"  - {s}")
            sys.exit(1)
        print("靜態頁面已是最新。")
        return
    print(f"年度：{', '.join(str(y) for y in years)}；共 {len(files)} 個檔案，更新 {len(stale)} 個，移除 {len(removed)} 個。")
    for s in stale:
        print(f"  已更新 {s}")
    for r in removed:
        print(f"  已移除 {r}")


if __name__ == "__main__":
    main()
