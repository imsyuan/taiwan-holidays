#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/generate_pages.py 的單元測試（僅標準函式庫 unittest）。

    python3 scripts/test_generate_pages.py
    python3 -m unittest scripts.test_generate_pages -v

Parity 測試比對 Python 移植版的 optimize_leave 與 TypeScript 引擎（mcp/src/engine/index.ts）
輸出的 golden 檔 scripts/golden/leave_plans.json。golden 檔的重新產生方式：

    cd mcp && npx --yes tsx@4 scripts/dump-leave-plans.ts && cd ..

其餘測試：slug 年內唯一、連假命名優先序、過去年度不產生頁面、JSON-LD 可解析、
title／description 不重複、站內連結都指向存在的檔案。
"""

import json
import re
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generate_pages as gp  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "golden" / "leave_plans.json"


def synthetic_calendar(start, days, holidays=None, workday_weekend=()):
    """產生測試用行事曆：週末放假、指定日期放假並標名稱。"""
    holidays = holidays or {}
    cal = []
    for i in range(days):
        d = start + timedelta(days=i)
        compact = d.strftime("%Y%m%d")
        desc = holidays.get(compact, "")
        off = compact in holidays or (d.weekday() >= 5 and compact not in workday_weekend)
        if compact in workday_weekend:
            desc = "補行上班"
        cal.append({"date": compact, "week": gp.WEEK_CHARS[d.weekday()], "isHoliday": off, "description": desc})
    return cal


class LeaveEngineParity(unittest.TestCase):
    """Python 版 optimize_leave 必須與 TS 引擎的 golden 輸出完全一致。"""

    @classmethod
    def setUpClass(cls):
        with open(GOLDEN, encoding="utf-8") as f:
            cls.golden = json.load(f)

    def test_golden_file_covers_2026_and_2027(self):
        self.assertIn("2026", self.golden)
        self.assertIn("2027", self.golden)

    def test_python_plans_equal_typescript_golden(self):
        for year, by_budget in self.golden.items():
            calendar, _, _ = gp.load_year(int(year))
            for budget, expected in by_budget.items():
                with self.subTest(year=year, budget=budget):
                    actual = gp.optimize_leave(calendar, int(budget))
                    # 經 JSON 往返，消除 4 vs 4.0 之類的型別差異；順序也必須相同
                    self.assertEqual(json.loads(json.dumps(actual)), expected)

    def test_plan_order_matches_engine_sort(self):
        plans = gp.optimize_leave(gp.load_year(2027)[0], 5)
        keys = [(-p["efficiency"], -p["totalDaysOff"], p["offRange"]["start"]) for p in plans]
        self.assertEqual(keys, sorted(keys))

    def test_makeup_saturday_counts_as_workday_gap(self):
        # 週六補班 → 上班日，會把兩段假期分開
        cal = synthetic_calendar(date(2030, 1, 1), 14, holidays={"20300101": "開國紀念日"},
                                 workday_weekend=("20300105",))
        days = sorted(cal, key=lambda d: d["date"])
        self.assertTrue(gp.is_makeup_workday(days[4]))
        runs = gp.off_runs(days)
        self.assertIn((0, 0), runs)


class RunNaming(unittest.TestCase):
    def _run(self, descriptions):
        start = date(2030, 1, 5)  # 週六
        entries = [{"date": (start + timedelta(days=i)).strftime("%Y%m%d"), "week": "六",
                    "isHoliday": True, "description": d} for i, d in enumerate(descriptions)]
        return gp.classify_run(entries)

    def test_priority_lunar_new_year_beats_new_year(self):
        slug, label, _ = self._run(["開國紀念日", "春節", "補假"])
        self.assertEqual((slug, label), ("lunar-new-year", "春節"))

    def test_priority_tomb_sweeping_over_children_day_and_buja(self):
        slug, label, _ = self._run(["補假", "兒童節", "清明節"])
        self.assertEqual((slug, label), ("tomb-sweeping", "清明"))

    def test_priority_order_dragon_boat_mid_autumn_national_day(self):
        self.assertEqual(self._run(["中秋節", "端午節"])[0], "dragon-boat")
        self.assertEqual(self._run(["國慶日", "中秋節"])[0], "mid-autumn")
        self.assertEqual(self._run(["開國紀念日", "國慶日"])[0], "national-day")

    def test_never_named_after_buja_or_adjustment(self):
        slug, label, _ = self._run(["補假", "", "彈性放假"])
        self.assertTrue(slug.startswith("holiday-"))
        self.assertNotIn("補假", label)
        self.assertNotIn("調整", label)
        self.assertNotIn("彈性", label)
        self.assertEqual(slug, "holiday-0105")

    def test_real_2027_runs_use_expected_slugs_and_names(self):
        runs = gp.find_runs(gp.load_year(2027)[0])
        self.assertEqual(
            [r["slug"] for r in runs],
            ["new-year", "lunar-new-year", "peace-memorial-day", "tomb-sweeping", "labor-day",
             "national-day", "taiwan-retrocession-day", "constitution-day"],
        )
        for r in runs:
            self.assertFalse(r["name"].startswith("補假"), r["name"])
            self.assertGreaterEqual(r["length"], gp.MIN_RUN_DAYS)

    def test_real_2026_mid_autumn_run_includes_teachers_day_but_named_mid_autumn(self):
        runs = {r["slug"]: r for r in gp.find_runs(gp.load_year(2026)[0])}
        self.assertIn("mid-autumn", runs)
        self.assertIn("孔子誕辰紀念日/教師節", runs["mid-autumn"]["holiday_names"])


class SlugUniqueness(unittest.TestCase):
    def test_unique_slugs_helper_suffixes_duplicates(self):
        self.assertEqual(gp.unique_slugs(["a", "b", "a", "a"]), ["a", "b", "a-2", "a-3"])

    def test_two_runs_with_same_group_get_distinct_slugs(self):
        # 兩段互不相連、都含「春節」的假期（合成資料）
        cal = synthetic_calendar(date(2030, 1, 7), 21, holidays={
            "20300108": "春節", "20300109": "春節", "20300110": "春節",
            "20300122": "春節", "20300123": "春節", "20300124": "春節",
        })
        runs = gp.find_runs(cal)
        slugs = [r["slug"] for r in runs]
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertEqual(slugs, ["lunar-new-year", "lunar-new-year-2"])

    def test_real_years_have_unique_slugs(self):
        for y in gp.load_years():
            runs = gp.find_runs(gp.load_year(y)[0])
            slugs = [r["slug"] for r in runs]
            self.assertEqual(len(slugs), len(set(slugs)), f"{y}: {slugs}")


class YearSelection(unittest.TestCase):
    def test_select_years_drops_past_years(self):
        years = [2024, 2025, 2026, 2027]
        self.assertEqual(gp.select_years(years, date(2026, 10, 28)), [2026, 2027])
        self.assertEqual(gp.select_years(years, date(2027, 1, 1)), [2027])
        self.assertEqual(gp.select_years(years, date(2028, 1, 1)), [])

    def test_render_site_generates_no_page_for_past_year(self):
        files = gp.render_site(gp.load_years(), date(2027, 1, 1), lastmod="2027-01-01")
        self.assertTrue(any(p.startswith("2027/") for p in files))
        self.assertFalse(any(p.startswith("2026/") for p in files))
        self.assertFalse(any(p.startswith("2025/") for p in files))
        self.assertNotIn("/2026/", files["sitemap.xml"])


class GeneratedPages(unittest.TestCase):
    """針對 render_site 的輸出做結構檢查（不寫檔）。"""

    @classmethod
    def setUpClass(cls):
        cls.files = gp.render_site(gp.load_years(), date(2026, 10, 28), lastmod="2026-10-28")
        cls.pages = {p: c for p, c in cls.files.items() if p.endswith(".html")}

    def test_every_json_ld_block_parses(self):
        for path, content in self.pages.items():
            blocks = re.findall(r'<script type="application/ld\+json">\n(.*?)\n</script>', content, re.S)
            self.assertGreaterEqual(len(blocks), 2, path)  # BreadcrumbList + FAQPage 至少兩個
            types = []
            for b in blocks:
                obj = json.loads(b)
                types.append(obj["@type"])
            self.assertIn("BreadcrumbList", types, path)
            self.assertIn("FAQPage", types, path)
            if re.fullmatch(r"\d{4}/index\.html", path):
                self.assertIn("Dataset", types, path)

    def test_titles_and_descriptions_unique(self):
        titles = [re.search(r"<title>(.*?)</title>", c).group(1) for c in self.pages.values()]
        descs = [re.search(r'<meta name="description" content="(.*?)">', c).group(1) for c in self.pages.values()]
        self.assertEqual(len(titles), len(set(titles)))
        self.assertEqual(len(descs), len(set(descs)))

    def test_single_h1_lang_canonical_skip_link(self):
        for path, content in self.pages.items():
            self.assertEqual(content.count("<h1>"), 1, path)
            self.assertIn('<html lang="en">' if path.startswith("en/") else '<html lang="zh-TW">', content, path)
            self.assertIn(f'<link rel="canonical" href="{gp.SITE}/{path[:-len("index.html")]}">', content, path)
            self.assertIn('class="skip-link"', content, path)
            self.assertIn(f"gtag/js?id={gp.GA_ID}", content, path)

    def test_internal_links_resolve(self):
        root = gp.ROOT
        for path, content in self.pages.items():
            for href in re.findall(r'href="(/[^"#?]*)', content):
                target = root / href.lstrip("/")
                if href.endswith("/"):
                    ok = (target / "index.html").is_file() or f"{href.strip('/')}/index.html" in self.files or href == "/"
                else:
                    ok = target.is_file()
                self.assertTrue(ok, f"{path}: 連結 {href} 不存在")

    def test_hub_lists_runs_before_holiday_table(self):
        """年度總覽的順序：連假列表要在國定假日一覽表之前（使用者先看到連假）。"""
        for y in (2026, 2027):
            html = self.pages[f"{y}/index.html"]
            ids = [html.index(f'id="{i}"') for i in ("runs-h", "holidays-h", "makeup-h")]
            self.assertEqual(ids, sorted(ids), f"{y} 年總覽區塊順序不對")

    def test_sitemap_lists_every_page_and_keeps_root_entries(self):
        sm = self.files["sitemap.xml"]
        self.assertIn(f"<loc>{gp.SITE}/</loc>", sm)
        self.assertIn(f"<loc>{gp.SITE}/api</loc>", sm)  # 線上 /api.html 會 307 到 /api
        self.assertNotIn("/api.html", sm)
        self.assertIn(f"<loc>{gp.SITE}/calendar/</loc>", sm)
        for p in self.pages:
            self.assertIn(f"<loc>{gp.SITE}/{p[:-len('index.html')]}</loc>", sm)
        self.assertNotIn("llms", sm)
        self.assertNotIn(".json", sm)


class IndexPagesBlock(unittest.TestCase):
    """首頁 <!-- pages:begin/end --> 內鏈區塊：靜態 <a href>、冪等、只動標記之間。"""

    TODAY = date(2026, 10, 28)

    @classmethod
    def setUpClass(cls):
        cls.src = (gp.ROOT / "index.html").read_text(encoding="utf-8")
        cls.years = gp.load_years()

    def render(self, text):
        return gp.render_index_html(text, self.years, self.TODAY)

    def test_committed_index_is_up_to_date(self):
        self.assertEqual(self.render(self.src), self.src)

    def test_idempotent(self):
        once = self.render(self.src)
        self.assertEqual(self.render(once), once)

    def test_footer_block_has_static_links_to_year_and_run_pages(self):
        out = self.render(self.src)
        block = out[out.index(gp.PAGES_BLOCK[0]):out.index(gp.PAGES_BLOCK[1])]
        self.assertIn('href="/2026/"', block)
        self.assertIn('href="/2027/"', block)
        self.assertIn('href="/calendar/"', block)
        for y in (2026, 2027):
            for run in gp.find_runs(gp.load_year(y)[0]):
                self.assertIn(f'href="/{y}/{run["slug"]}/"', block)
        self.assertNotIn("<script", block)  # 不靠 JavaScript

    def test_noscript_block_links_hubs_and_calendar(self):
        out = self.render(self.src)
        block = out[out.index(gp.PAGES_NOSCRIPT_BLOCK[0]):out.index(gp.PAGES_NOSCRIPT_BLOCK[1])]
        for href in ("/2026/", "/2027/", "/calendar/"):
            self.assertIn(f'href="{href}"', block)

    def test_only_marked_regions_change(self):
        stale = self.src
        for begin, end in (gp.PAGES_BLOCK, gp.PAGES_NOSCRIPT_BLOCK):
            i, j = stale.index(begin) + len(begin), stale.index(end)
            stale = stale[:i] + "\nSTALE\n" + stale[j:]
        self.assertEqual(self.render(stale), self.src)

    def test_past_year_is_dropped_from_block(self):
        out = gp.render_index_html(self.src, self.years, date(2027, 1, 1))
        block = out[out.index(gp.PAGES_BLOCK[0]):out.index(gp.PAGES_BLOCK[1])]
        self.assertNotIn('href="/2026/', block)
        self.assertIn('href="/2027/"', block)

    def test_missing_marker_fails_loudly(self):
        with self.assertRaises(SystemExit):
            gp.replace_marked_block("<p>no markers</p>", gp.PAGES_BLOCK, "x")


class CalendarPage(unittest.TestCase):
    def test_subscription_urls_present(self):
        html = gp.render_calendar_page([2026, 2027], gp.load_years())
        self.assertIn('href="webcal://tw-holidays.gooliya.com/calendar/tw-holidays.ics"', html)
        self.assertIn("https://tw-holidays.gooliya.com/calendar/tw-holidays.ics", html)
        self.assertIn("政府資料開放授權條款", html)
        self.assertIn("CC BY 4.0", html)

    def test_no_mainland_terms(self):
        html = gp.render_calendar_page([2026, 2027], gp.load_years())
        main = html[html.index("<main"):html.index("</main>")]  # 共用頁尾是既有內容，不在檢查範圍
        meta = " ".join(re.findall(r'content="([^"]*)"', html))
        text = re.sub(r"<[^>]+>", "", main) + meta
        for word in ("螢幕", "資訊", "使用者", "預設", "文件", "設定", "程式", "伺服器", "介面", "呼叫", "支援", "影片", "品質", "軟體", "開啟", "連結"):
            self.assertNotIn(word, text, word)


class SearchIntentCopy(unittest.TestCase):
    """2027 連假頁、首頁的 title／description／FAQ 帶到搜尋用語，且數字都來自資料。"""

    TODAY = date(2026, 12, 12)

    @classmethod
    def setUpClass(cls):
        cls.years = gp.load_years()
        cls.files = gp.render_site(cls.years, cls.TODAY, lastmod="2026-12-12")
        cls.loaded = {y: gp.load_year(y) for y in cls.years}
        cls.ym = gp.build_year(2027, cls.loaded)
        cls.home = gp.render_index_html((gp.ROOT / "index.html").read_text(encoding="utf-8"), cls.years, cls.TODAY)

    def meta(self, html):
        return (re.search(r"<title>(.*?)</title>", html).group(1),
                re.search(r'<meta name="description"\s+content="([^"]*)"', html).group(1))

    def test_hub_title_description_h1_use_search_terms(self):
        html = self.files["2027/index.html"]
        title, desc = self.meta(html)
        self.assertIn("2027 連假", title)
        self.assertIn("116 年行事曆", title)
        self.assertIn("2027 連假", desc)
        self.assertIn("民國 116 年", desc)
        self.assertIn("<h1>2027 連假", html)

    def test_hub_lead_lists_every_run_from_data(self):
        html = self.files["2027/index.html"]
        lead = re.search(r'<p class="lead">(.*?)</p>', html, re.S).group(1)
        for r in self.ym["runs"]:
            self.assertIn(r["name"], lead)
            self.assertIn(gp.date_span(r["start"], r["end"]), lead)
        self.assertIn(f"共有 {len(self.ym['runs'])} 個", lead)

    def test_faq_counts_come_from_data(self):
        faqs = dict(gp.hub_faqs(self.ym, gp.no_makeup_since(self.loaded)))
        runs = self.ym["runs"]
        a = faqs["2027 年有幾個連假？有哪些？"]
        self.assertIn(f"共有 {len(runs)} 個", a)
        self.assertIn(f"合計 {sum(r['length'] for r in runs)} 天", a)
        longest = self.ym["longest"]
        self.assertIn(f"共 {longest['length']} 天", faqs["2027 年最長的連假是哪一段？"])
        self.assertIn(longest["name"], faqs["2027 年最長的連假是哪一段？"])

    def test_home_head_mentions_latest_year(self):
        title, desc = self.meta(self.home)
        self.assertIn("2027 連假", title)
        self.assertIn("2027 連假", desc)
        self.assertIn(f'<meta property="og:title" content="{title}">', self.home)

    def test_home_has_single_generated_faqpage(self):
        self.assertEqual(self.home.count('"@type": "FAQPage"'), 1)
        block = self.home[self.home.index(gp.HOME_FAQ_BLOCK[0]):self.home.index(gp.HOME_FAQ_BLOCK[1])]
        data = json.loads(re.search(r">\s*(\{.*\})\s*</script>", block, re.S).group(1))
        names = [q["name"] for q in data["mainEntity"]]
        self.assertIn("2027 年有幾個連假？有哪些？", names)
        self.assertIn("2027 年最長的連假是哪一段？", names)

    def test_home_visible_faq_matches_json_ld(self):
        block = self.home[self.home.index(gp.HOME_FAQ_BLOCK[0]):self.home.index(gp.HOME_FAQ_BLOCK[1])]
        data = json.loads(re.search(r">\s*(\{.*\})\s*</script>", block, re.S).group(1))
        visible = self.home[self.home.index(gp.HOME_FAQ_HTML_BLOCK[0]):self.home.index(gp.HOME_FAQ_HTML_BLOCK[1])]
        for q in data["mainEntity"]:
            self.assertIn(f">{q['name']}</summary>", visible)
        for ident in gp.HOME_FAQ_IDS:  # app.js 依 id 改寫前三題
            self.assertIn(f'id="{ident}Q"', visible)
            self.assertIn(f'id="{ident}A"', visible)

    def test_x_default_points_to_zh_everywhere(self):
        for path, html in self.files.items():
            if not path.endswith("index.html") or path in ("calendar/index.html",):
                continue
            m = re.search(r'hreflang="x-default" href="([^"]*)"', html)
            if not m:
                continue
            self.assertNotIn("/en/", m.group(1), path)

    def test_sitemap_lastmod_follows_page_scripts(self):
        self.assertIn("generate_pages.py", gp.PAGE_SCRIPTS)
        self.assertTrue(all((gp.SCRIPTS_DIR / n).exists() for n in gp.PAGE_SCRIPTS))


class LunarNewYearAnswer(unittest.TestCase):
    """2027 年度頁、年曆一頁圖（中英文）頂部有春節連假答案、FAQ 併進單一 FAQPage，且數字來自資料。"""

    TODAY = date(2026, 12, 18)
    PAGES = ("2027/index.html", "2027/calendar/index.html", "en/2027/index.html", "en/2027/calendar/index.html")

    @classmethod
    def setUpClass(cls):
        cls.years = gp.load_years()
        cls.files = gp.render_site(cls.years, cls.TODAY, lastmod="2026-12-18")
        cls.loaded = {y: gp.load_year(y) for y in cls.years}
        cls.ym = gp.build_year(2027, cls.loaded)
        cls.lny_run = gp.lny_info(cls.ym)["run"]

    def faqpages(self, html):
        blocks = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">\n(.*?)\n</script>', html, re.S)]
        return [b for b in blocks if b["@type"] == "FAQPage"]

    def test_lunar_new_year_facts_match_official_calendar(self):
        # 人事行政總處 116 年辦公日曆：春節連假 2/4（四）–2/10（三），共 7 天，初一 2/6，沒有補班日
        self.assertEqual((self.lny_run["start"].isoformat(), self.lny_run["end"].isoformat(), self.lny_run["length"]),
                         ("2027-02-04", "2027-02-10", 7))
        self.assertEqual(gp.lny_info(self.ym)["day1"].isoformat(), "2027-02-06")
        self.assertEqual(self.ym["makeup"], [])

    def test_each_page_has_answer_and_exactly_one_faqpage(self):
        for path in self.PAGES:
            html = self.files[path]
            self.assertEqual(html.count('id="lunar-new-year"'), 1, path)
            self.assertEqual(len(self.faqpages(html)), 1, path)
            self.assertEqual(html.count('"@type": "FAQPage"'), 1, path)

    def test_answer_comes_before_poster_or_lists(self):
        for path in ("2027/index.html", "2027/calendar/index.html"):
            html = self.files[path]
            self.assertLess(html.index('id="lunar-new-year"'), html.index("</h1>") + 1200, path)
            self.assertIn("春節連假放幾天", html)
            self.assertIn("2/4–2/10", html)

    def test_title_keeps_ranking_terms_first(self):
        title = re.search(r"<title>(.*?)</title>", self.files["2027/index.html"]).group(1)
        self.assertTrue(title.startswith("2027 連假・國定假日・116 年行事曆"))
        self.assertIn("春節連假", title)
        desc = re.search(r'<meta name="description"\s+content="([^"]*)"', self.files["2027/index.html"]).group(1)
        self.assertIn("過年放幾天", desc)
        poster_title = re.search(r"<title>(.*?)</title>", self.files["2027/calendar/index.html"]).group(1)
        self.assertTrue(poster_title.startswith("2027 年行事曆（民國 116 年）國定假日"))
        self.assertIn("春節連假", poster_title)

    def test_lunar_new_year_faqs_present_in_each_language(self):
        zh = [q["name"] for q in self.faqpages(self.files["2027/calendar/index.html"])[0]["mainEntity"]]
        self.assertTrue(any("春節連假放幾天" in q for q in zh))
        self.assertTrue(any("補班" in q and "春節" in q for q in zh))
        self.assertTrue(any("請假最划算" in q for q in zh))
        self.assertTrue(any("二二八" in q and "清明" in q for q in zh))
        en = [q["name"] for q in self.faqpages(self.files["en/2027/index.html"])[0]["mainEntity"]]
        self.assertTrue(any("How many days off is Lunar New Year 2027" in q for q in en))
        self.assertTrue(any("make-up workday" in q for q in en))
        self.assertTrue(any("Peace Memorial Day (228)" in q for q in en))

    def test_cross_links_zh_en_and_home(self):
        self.assertIn('href="/en/2027/#lunar-new-year"', self.files["2027/index.html"])
        self.assertIn('href="/en/2027/#lunar-new-year"', self.files["2027/calendar/index.html"])
        self.assertIn('href="/2027/#lunar-new-year"', self.files["en/2027/index.html"])
        self.assertIn('href="/2027/#lunar-new-year"', self.files["en/2027/calendar/index.html"])
        for path in ("2027/index.html", "2027/calendar/index.html"):
            answer = re.search(r'<section class="card answer".*?</section>', self.files[path], re.S).group(0)
            self.assertIn('href="/">回首頁', answer, path)

    def test_year_without_lunar_new_year_is_unchanged(self):
        ym = dict(self.ym, runs=[r for r in self.ym["runs"] if not r["slug"].startswith("lunar-new-year")])
        self.assertEqual(gp.render_lny_answer(ym, "/en/2027/"), "")
        self.assertEqual(gp.lny_faqs(ym), [])

    def test_years_before_2027_keep_original_pages(self):
        # 2026 春節已過：年度頁與年曆頁（中英）不加春節答案、不改 title，FAQ 維持原本單題
        for path in ("2026/index.html", "2026/calendar/index.html", "en/2026/index.html", "en/2026/calendar/index.html"):
            html = self.files[path]
            self.assertNotIn('id="lunar-new-year"', html, path)
            self.assertNotIn("answer-lead", html, path)
            self.assertNotIn(".answer", html, path)
            title = re.search(r"<title>(.*?)</title>", html).group(1)
            self.assertNotIn("春節連假 2/14", title, path)
            self.assertNotIn("Lunar New Year Feb", title, path)
            self.assertEqual(len(self.faqpages(html)), 1, path)
        names = [q["name"] for q in self.faqpages(self.files["2026/index.html"])[0]["mainEntity"]]
        self.assertIn("2026 年春節連假是哪幾天？", names)
        self.assertEqual(len(names), 8)
        self.assertEqual(gp.lny_info(gp.build_year(2026, self.loaded)), None)

    def test_sitemap_lastmod_updated(self):
        self.assertIn("<lastmod>2026-12-18</lastmod>", self.files["sitemap.xml"])


class QingmingAnswer(unittest.TestCase):
    """2027 年度頁（中英文）有清明連假直接答案（id=qingming、表格、FAQ 第一題）；年曆頁內鏈到錨點；2026 不動。"""

    TODAY = date(2026, 12, 22)

    @classmethod
    def setUpClass(cls):
        cls.years = gp.load_years()
        cls.files = gp.render_site(cls.years, cls.TODAY, lastmod="2026-12-22")
        cls.loaded = {y: gp.load_year(y) for y in cls.years}
        cls.ym = gp.build_year(2027, cls.loaded)
        cls.qm = gp.qingming_info(cls.ym)

    def faqpages(self, html):
        blocks = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">\n(.*?)\n</script>', html, re.S)]
        return [b for b in blocks if b["@type"] == "FAQPage"]

    def test_dates_match_official_calendar(self):
        # 人事行政總處 116 年辦公日曆：4/3（六）、4/4 兒童節（日）、4/5 清明節（一）、4/6 補假（二），4/7 起上班
        self.assertEqual((self.qm["start"].isoformat(), self.qm["end"].isoformat(), self.qm["length"]),
                         ("2027-04-03", "2027-04-06", 4))
        self.assertEqual([d for _, d in gp.qingming_day_labels(self.qm)], ["週末", "兒童節", "清明節", "補假"])
        self.assertEqual(self.qm["plans"][0]["leaveDates"], ["2027-04-07", "2027-04-08", "2027-04-09"])
        self.assertEqual(self.qm["plans"][0]["totalDaysOff"], 9)

    def test_zh_hub_has_anchor_table_and_first_faq(self):
        html = self.files["2027/index.html"]
        self.assertEqual(html.count('id="qingming"'), 1)
        block = re.search(r'<section class="card answer" id="qingming".*?</section>', html, re.S).group(0)
        self.assertIn("2027 清明連假是哪幾天？4/3–4/6 放 4 天", block)
        self.assertIn("<table", block)
        for text in ("不請假", "最省假", "<b>3 天</b>", "<b>9 天</b>", "<b>4 天</b>"):
            self.assertIn(text, block)
        self.assertLess(html.index('id="lunar-new-year"'), html.index('id="qingming"'))
        self.assertLess(html.index('id="qingming"'), html.index('id="runs-h"'))
        faqs = self.faqpages(html)
        self.assertEqual(len(faqs), 1)
        names = [q["name"] for q in faqs[0]["mainEntity"]]
        self.assertEqual(names[0], "2027 清明連假是哪幾天？")
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("<h3>2027 清明連假是哪幾天？</h3>", html)
        self.assertLess(html.index('<section class="card faq"'), html.index("<h3>2027 清明連假是哪幾天？</h3>"))
        self.assertEqual(html[html.index('<section class="card faq"'):].count("<h3>"), 12)

    def test_zh_faq_screen_text_matches_json_ld(self):
        html = self.files["2027/index.html"]
        q = self.faqpages(html)[0]["mainEntity"][0]
        self.assertIn(f"<h3>{q['name']}</h3><p>{gp.esc(q['acceptedAnswer']['text'])}</p>", html)
        self.assertIn("4 月 3 日（週六）", q["acceptedAnswer"]["text"])
        self.assertIn("4 月 6 日（週二）", q["acceptedAnswer"]["text"])

    def test_title_description_keep_lunar_new_year_and_add_qingming(self):
        html = self.files["2027/index.html"]
        title = re.search(r"<title>(.*?)</title>", html).group(1)
        desc = re.search(r'<meta name="description"\s+content="([^"]*)"', html).group(1)
        self.assertTrue(title.startswith("2027 連假・國定假日・116 年行事曆｜2027 春節連假 2/4–2/10 放 7 天"))
        self.assertIn("2027 清明連假 4/3–4/6 放 4 天", title)
        self.assertIn("2027 清明連假 4/3–4/6 共 4 天，請 3 天連休 9 天", desc)
        self.assertIn("過年放幾天", desc)

    def test_calendar_pages_link_to_anchor(self):
        zh = self.files["2027/calendar/index.html"]
        self.assertIn('href="/2027/#qingming"', zh)
        self.assertIn("2027 清明連假是哪幾天？", zh)
        self.assertNotIn('id="qingming"', zh)
        en = self.files["en/2027/calendar/index.html"]
        self.assertIn('href="/en/2027/#qingming"', en)
        self.assertNotIn('id="qingming"', en)
        self.assertEqual(len(self.faqpages(zh)), 1)
        self.assertEqual(len(self.faqpages(en)), 1)

    def test_english_hub_has_anchor_table_and_first_faq(self):
        html = self.files["en/2027/index.html"]
        self.assertEqual(html.count('id="qingming"'), 1)
        block = re.search(r'<section class="card answer" id="qingming".*?</section>', html, re.S).group(0)
        self.assertIn("<table", block)
        self.assertIn('href="/2027/#qingming"', block)
        names = [q["name"] for q in self.faqpages(html)[0]["mainEntity"]]
        self.assertEqual(names[0], "When is the Tomb Sweeping Day (Qingming) holiday in Taiwan in 2027?")
        self.assertIn('href="/en/2027/#qingming"', self.files["2027/index.html"])

    def test_2026_pages_and_year_without_qingming_unchanged(self):
        for path in ("2026/index.html", "2026/calendar/index.html", "en/2026/index.html", "en/2026/calendar/index.html"):
            html = self.files[path]
            self.assertNotIn('id="qingming"', html, path)
            self.assertNotIn("qm-table", html, path)
            self.assertNotIn("qingming-link", html, path)
        names = [q["name"] for q in self.faqpages(self.files["2026/index.html"])[0]["mainEntity"]]
        self.assertNotIn("2026 清明連假是哪幾天？", names)
        self.assertEqual(len(names), 8)
        self.assertIsNone(gp.qingming_info(gp.build_year(2026, self.loaded)))
        ym = dict(self.ym, runs=[r for r in self.ym["runs"] if not r["slug"].startswith("tomb-sweeping")])
        self.assertEqual(gp.render_qingming_answer(ym, "/en/2027/"), "")
        self.assertIsNone(gp.qingming_faq(ym))
        self.assertEqual(gp.qingming_teaser(ym), "")

    def test_sitemap_has_no_new_urls(self):
        locs = re.findall(r"<loc>(.*?)</loc>", self.files["sitemap.xml"])
        self.assertEqual(len(locs), len(set(locs)))
        self.assertFalse(any("qingming" in u for u in locs))


class LeaveGuide(unittest.TestCase):
    """2027 中文年曆頁的「連假請假攻略」：數字來自資料與引擎，只出現在中文 2027 年曆頁。"""

    TODAY = date(2026, 12, 20)
    PAGE = "2027/calendar/index.html"

    @classmethod
    def setUpClass(cls):
        cls.years = gp.load_years()
        cls.files = gp.render_site(cls.years, cls.TODAY, lastmod="2026-12-20")
        cls.loaded = {y: gp.load_year(y) for y in cls.years}
        cls.ym = gp.build_year(2027, cls.loaded)
        cls.rows = gp.leave_guide_rows(cls.ym)

    def row(self, name):
        for r in self.rows:
            if any(h["name"] == name for h in r["holidays"]):
                return r
        self.fail(f"沒有 {name} 這一列")

    def spans(self, name):
        return [(len(p["leaveDates"]) and p["leaveDates"], p["totalDaysOff"], p["offRange"]["start"], p["offRange"]["end"])
                for p in self.row(name)["plans"]]

    def test_hand_calculated_cases(self):
        # 端午 6/9（三）：請 6/10、6/11 → 6/9–6/13 共 5 天（另一種：請 6/7、6/8 → 6/5–6/9，同為 5 天）
        self.assertIn((["2027-06-10", "2027-06-11"], 5, "2027-06-09", "2027-06-13"), self.spans("端午節"))
        self.assertIn((["2027-06-07", "2027-06-08"], 5, "2027-06-05", "2027-06-09"), self.spans("端午節"))
        # 中秋 9/15（三）：請 9/16、9/17 → 9/15–9/19 共 5 天
        self.assertIn((["2027-09-16", "2027-09-17"], 5, "2027-09-15", "2027-09-19"), self.spans("中秋節"))
        # 國慶 10/9–10/11：請 10/12–10/15 → 10/9–10/17 共 9 天
        self.assertEqual(self.spans("國慶"), [(["2027-10-12", "2027-10-13", "2027-10-14", "2027-10-15"], 9, "2027-10-09", "2027-10-17")])

    def test_required_holidays_listed_in_date_order(self):
        names = [h["name"] for r in self.rows for h in r["holidays"]]
        for need in ("春節", "228 和平紀念日", "清明（含兒童節）", "端午節", "中秋節", "國慶", "勞動節", "光復節", "行憲紀念日", "年底補假", "元旦"):
            self.assertIn(need, names)
        starts = [r["holidays"][0]["start"] for r in self.rows]
        self.assertEqual(starts, sorted(starts))

    def test_new_year_uses_2026_data_and_year_end_uses_only_weekend(self):
        self.assertEqual(self.spans("元旦"), [(["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"], 10, "2026-12-25", "2027-01-03")])
        end_row = self.row("年底補假")
        h = next(h for h in end_row["holidays"] if h["name"] == "年底補假")
        # 只補上 2028/1/1（六）、1/2（日）；1/3（一）起不推估
        self.assertEqual([d.isoformat() for d in h["assumed"]], ["2028-01-01", "2028-01-02"])
        self.assertEqual(h["end"].isoformat(), "2028-01-02")
        timeline = gp.leave_timeline(self.ym)
        self.assertEqual(timeline[-1]["date"], "20280102")
        # 行憲與年底補假的最佳方案相同，併成一列
        self.assertEqual(self.spans("行憲紀念日"), [(["2027-12-27", "2027-12-28", "2027-12-29", "2027-12-30"], 10, "2027-12-24", "2028-01-02")])
        self.assertIn("*", self.files[self.PAGE])

    def test_no_weekend_guess_when_year_ends_on_a_workday(self):
        ym = gp.build_year(2026, {2026: self.loaded[2026]})  # 2026/12/31（四）是上班日；沒有 2027 資料
        self.assertEqual(gp.leave_timeline(ym)[-1]["date"], "20261231")
        ym = gp.build_year(2026, self.loaded)  # 有 2027 資料時用真實資料，不補週末
        self.assertFalse(any(d.get("assumed") for d in gp.leave_timeline(ym)))

    def test_section_after_buttons_and_figure_and_no_makeup_line(self):
        html = self.files[self.PAGE]
        self.assertEqual(html.count('id="leave-guide"'), 1)
        self.assertLess(html.index('id="print-pdf"'), html.index('id="leave-guide"'))
        self.assertLess(html.index("</figure>"), html.index('id="leave-guide"'))
        self.assertIn("<h2 id=\"leave-h\">2027 連假請假攻略", html)
        self.assertIn("2027 年沒有補班日", re.search(r'<section class="card leave-guide.*?</section>', html, re.S).group(0))
        self.assertEqual(gp.makeup_leave_line(dict(self.ym, makeup=[{"date": "20270102"}], makeup_dates=[date(2027, 1, 2)])).count("補班日"), 2)

    def test_links_point_to_existing_pages_and_none_for_dragon_boat_or_mid_autumn(self):
        sec = re.search(r'<section class="card leave-guide.*?</section>', self.files[self.PAGE], re.S).group(0)
        hrefs = re.findall(r'href="(/[^"]*)"', sec)
        for want in ("/2027/", "/2027/lunar-new-year/", "/2027/peace-memorial-day/", "/2027/tomb-sweeping/", "/2027/labor-day/",
                     "/2027/national-day/", "/2027/taiwan-retrocession-day/", "/2027/constitution-day/", "/2027/new-year/"):
            self.assertIn(want, hrefs)
        for href in hrefs:
            self.assertIn(href.strip("/") + "/index.html", self.files, href)
        self.assertNotIn("dragon-boat", sec)
        self.assertNotIn("mid-autumn", sec)

    def test_faq_screen_text_matches_json_ld(self):
        html = self.files[self.PAGE]
        blocks = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">\n(.*?)\n</script>', html, re.S)]
        faq = [b for b in blocks if b["@type"] == "FAQPage"]
        self.assertEqual(len(faq), 1)
        ld = [(q["name"], q["acceptedAnswer"]["text"]) for q in faq[0]["mainEntity"]]
        screen = re.findall(r"<h3>(.*?)</h3><p>(.*?)</p>", html.split('aria-labelledby="faq-h"')[1], re.S)
        self.assertEqual(len(ld), 10)  # 既有 7 題 + 新增 3 題
        self.assertEqual(len(screen), len(ld))
        import html as htmllib
        for (q, a), (sq, sa) in zip(ld, screen):
            self.assertEqual((q, a), (htmllib.unescape(sq), htmllib.unescape(sa)))
        names = [q for q, _ in ld]
        for want in ("2027 年端午節、中秋節放幾天？怎麼請假可以連休？", "2027 年國慶連假是哪幾天？怎麼請假？", "2027 年請假怎麼排最划算？"):
            self.assertIn(want, names)
        self.assertEqual(len(set(names)), len(names))

    def test_other_pages_unchanged(self):
        for path in ("2026/calendar/index.html", "en/2026/calendar/index.html", "en/2027/calendar/index.html", "2027/index.html", "2026/index.html"):
            html = self.files[path]
            self.assertNotIn("leave-guide", html, path)
            self.assertNotIn("leave-table", html, path)
        self.assertEqual(len(re.findall(r"<h3>", self.files["2026/calendar/index.html"])), 3)

    def test_before_guide_year_returns_none(self):
        self.assertIsNone(gp.leave_guide(gp.build_year(2026, self.loaded)))

    def test_title_description_h1_canonical_untouched(self):
        html = self.files[self.PAGE]
        self.assertIn("<title>2027 年行事曆（民國 116 年）國定假日・春節連假 2/4–2/10 放 7 天，A4 一頁圖下載 PNG／PDF｜Taiwan Holidays</title>", html)
        self.assertIn('<link rel="canonical" href="https://tw-holidays.gooliya.com/2027/calendar/">', html)
        self.assertIn("<h1>2027 年行事曆（民國 116 年）</h1>", html)
        self.assertEqual(html.count('hreflang="x-default"'), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
