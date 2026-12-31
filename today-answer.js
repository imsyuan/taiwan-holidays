/* 「今天台灣放假嗎？」直接答案。
 *
 * 頁面上的靜態 HTML（scripts/generate_pages.py 產生）只寫「接下來的假日」清單與日期，永遠不寫死「今天」的結果；
 * 這支腳本在瀏覽器端依台灣時間（UTC+8）的當天日期，讀同一份 data/ JSON 算出今天是否放假、連休到哪天、下一個假日還有幾天。
 * 腳本沒跑或資料讀不到時，維持靜態的中性說明，不會顯示錯誤的答案。
 *
 * 中文頁（/）讀 data/<年>.json；英文頁（/en/）讀 data/<年>/calendar-en.json。語言由 #todayAnswer 的 data-lang 決定。
 * 純函式（taipeiToday、analyze、compose）可在 Node 載入做單元測試：scripts/today-answer.test.mjs。 */
(function (root, factory) {
    var api = factory();
    if (typeof module === 'object' && module.exports) {
        module.exports = api;
    } else if (typeof document !== 'undefined') {
        root.TwhTodayAnswer = api;
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', function () { api.init(document); });
        } else {
            api.init(document);
        }
    }
})(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    var DAY_MS = 86400000;
    var WEEK_ZH = ['日', '一', '二', '三', '四', '五', '六'];
    var WEEK_EN = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
    var MONTH_EN = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    var MAKEUP_WORDS = ['調整上班', '補行上班', '補班', 'Make-up'];
    var COMPENSATORY = ['補假', 'Compensatory Leave'];

    /* ---------- 日期工具（全部用 UTC 運算，不受使用者所在時區與夏令時間影響） ---------- */

    function pad(n) { return (n < 10 ? '0' : '') + n; }

    function toUtc(iso) {
        return Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +iso.slice(8, 10));
    }

    function fromUtc(ms) {
        var d = new Date(ms);
        return d.getUTCFullYear() + '-' + pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate());
    }

    function addDays(iso, n) { return fromUtc(toUtc(iso) + n * DAY_MS); }

    function diffDays(a, b) { return Math.round((toUtc(a) - toUtc(b)) / DAY_MS); }

    function weekday(iso) { return new Date(toUtc(iso)).getUTCDay(); }

    /** 台灣（UTC+8，沒有夏令時間）此刻的日期 YYYY-MM-DD。 */
    function taipeiToday(now) {
        return fromUtc(now.getTime() + 8 * 3600 * 1000);
    }

    function compactToIso(c) { return c.slice(0, 4) + '-' + c.slice(4, 6) + '-' + c.slice(6, 8); }

    function includesAny(text, words) {
        for (var i = 0; i < words.length; i++) {
            if (text.indexOf(words[i]) !== -1) return true;
        }
        return false;
    }

    /* ---------- 判斷 ---------- */

    /** 把一或多年的資料（[{date:'YYYYMMDD', isHoliday, description}]）攤平成 {iso: {off, desc}}。 */
    function buildDayMap(lists) {
        var map = {};
        lists.forEach(function (list) {
            (list || []).forEach(function (e) {
                map[compactToIso(e.date)] = { off: !!e.isHoliday, desc: e.description || '' };
            });
        });
        return map;
    }

    /** 今天所在的連休區段：往前、往後找連續放假的日子（資料沒載入的那一天就停）。 */
    function runAround(map, iso) {
        var start = iso, end = iso;
        while (map[addDays(start, -1)] && map[addDays(start, -1)].off) start = addDays(start, -1);
        while (map[addDays(end, 1)] && map[addDays(end, 1)].off) end = addDays(end, 1);
        return { start: start, end: end, length: diffDays(end, start) + 1 };
    }

    /**
     * 回傳結構化答案：
     *   { today, off, desc, makeup, run:{start,end,length,back}|null, nextItem|null, daysToNext }
     * items：頁面清單 [{start,end,name,days,url}]（升冪）；nextItem 是「今天這波連休結束後」的第一個。
     */
    function analyze(map, todayIso, items) {
        var cell = map[todayIso];
        if (!cell) return null;
        var out = { today: todayIso, off: cell.off, desc: cell.desc, makeup: false, run: null, item: null, nextItem: null, daysToNext: null };
        var from = todayIso;
        if (cell.off) {
            var run = runAround(map, todayIso);
            run.back = addDays(run.end, 1);
            out.run = run;
            from = run.end;
            for (var i = 0; i < items.length; i++) {
                if (items[i].start === run.start && items[i].end === run.end) { out.item = items[i]; break; }
            }
        } else {
            out.makeup = includesAny(cell.desc, MAKEUP_WORDS);
        }
        for (var j = 0; j < items.length; j++) {
            if (items[j].start > from) {
                out.nextItem = items[j];
                out.daysToNext = diffDays(items[j].start, todayIso);
                break;
            }
        }
        return out;
    }

    /* ---------- 文字（兩種語言） ---------- */

    var LANG = {
        zh: {
            md: function (iso) { return (+iso.slice(5, 7)) + '/' + (+iso.slice(8, 10)) + '（' + WEEK_ZH[weekday(iso)] + '）'; },
            range: function (a, b) { return a === b ? this.md(a) : this.md(a) + '–' + this.md(b); },
            verdict: function (r) {
                if (r.off) return '今天放假';
                return r.makeup ? '今天要補班' : '今天不放假';
            },
            detail: function (r) {
                var d = this.md(r.today);
                if (!r.off) {
                    return r.makeup
                        ? d + '是補班日（' + r.desc + '），週末也要上班。'
                        : d + '是一般上班日，台灣沒有放假。';
                }
                var s;
                if (!r.desc) s = d + '是週末，不用上班。';
                else if (includesAny(r.desc, COMPENSATORY)) s = d + '是補假，不用上班。';
                else s = d + '放假：' + r.desc + '。';
                var run = r.run;
                if (run.length >= 3 || (run.length === 2 && r.desc)) {
                    s += (r.item ? r.item.name : '這波連休') + ' ' + this.range(run.start, run.end) + '，共 ' + run.length + ' 天；';
                }
                return s + this.md(run.back) + '恢復上班。';
            },
            next: function (r) {
                var it = r.nextItem;
                if (!it) return '';
                var when = r.daysToNext === 1 ? '明天開始' : '還有 ' + r.daysToNext + ' 天';
                return '下一個假日：' + it.name + ' ' + this.range(it.start, it.end) + '，' + (it.days > 1 ? '連放 ' : '放 ') + it.days + ' 天（' + when + '）。';
            },
            failed: '暫時讀不到今天的資料，請直接對照下面的日期。'
        },
        en: {
            md: function (iso) {
                return WEEK_EN[weekday(iso)] + ', ' + MONTH_EN[+iso.slice(5, 7) - 1] + ' ' + (+iso.slice(8, 10));
            },
            short: function (iso) { return MONTH_EN[+iso.slice(5, 7) - 1] + ' ' + (+iso.slice(8, 10)); },
            range: function (a, b) { return a === b ? this.md(a) : this.short(a) + '–' + this.short(b); },
            verdict: function (r) {
                if (r.off) return 'Yes, today is a day off in Taiwan';
                return r.makeup ? 'No, today is a make-up workday' : 'No, today is a normal working day';
            },
            detail: function (r) {
                var d = this.md(r.today);
                if (!r.off) {
                    return r.makeup
                        ? d + ' is a make-up workday (' + r.desc + '): offices work even though it may fall on a weekend.'
                        : d + ' is a regular working day, with no public holiday.';
                }
                var s;
                if (!r.desc) s = d + ' is a weekend.';
                else if (includesAny(r.desc, COMPENSATORY)) s = d + ' is a compensatory day off.';
                else s = d + ' is a public holiday: ' + r.desc + '.';
                var run = r.run;
                if (run.length >= 3 || (run.length === 2 && r.desc)) {
                    s += ' ' + (r.item ? r.item.name : 'This break') + ' runs ' + this.range(run.start, run.end) + ', ' + run.length + ' days.';
                }
                return s + ' Back to work on ' + this.md(run.back) + '.';
            },
            next: function (r) {
                var it = r.nextItem;
                if (!it) return '';
                var when = r.daysToNext === 1 ? 'starts tomorrow' : 'in ' + r.daysToNext + ' days';
                return 'Next holiday: ' + it.name + ', ' + this.range(it.start, it.end) + ', ' + it.days + (it.days === 1 ? ' day' : ' days') + ' (' + when + ').';
            },
            failed: 'Today\'s data could not be loaded. Use the dates below instead.'
        }
    };

    function compose(result, lang) {
        var t = LANG[lang] || LANG.zh;
        return { verdict: t.verdict(result), detail: t.detail(result), next: t.next(result) };
    }

    /* ---------- 頁面 ---------- */

    function readItems(listEl) {
        var items = [];
        if (!listEl) return items;
        var lis = listEl.querySelectorAll('li[data-start]');
        for (var i = 0; i < lis.length; i++) {
            var li = lis[i];
            items.push({
                start: li.getAttribute('data-start'),
                end: li.getAttribute('data-end'),
                name: li.getAttribute('data-name'),
                days: +li.getAttribute('data-days'),
                el: li
            });
        }
        return items;
    }

    function dataUrl(year, lang) {
        return lang === 'en' ? '/data/' + year + '/calendar-en.json' : '/data/' + year + '.json';
    }

    function fetchYear(year, lang) {
        return fetch(dataUrl(year, lang)).then(function (res) {
            if (!res.ok) throw new Error('HTTP ' + res.status);
            return res.json();
        });
    }

    /** 靜態清單裡已經過去的項目收起來（內容仍在原始 HTML 裡）；正在進行的標上 is-now。 */
    function markList(items, todayIso) {
        items.forEach(function (it) {
            if (it.end < todayIso) it.el.hidden = true;
            else if (it.start <= todayIso) it.el.classList.add('is-now');
        });
        return items.filter(function (it) { return it.end >= todayIso; });
    }

    function init(doc, nowOverride) {
        var box = doc.getElementById('todayAnswer');
        if (!box) return;
        var lang = box.getAttribute('data-lang') === 'en' ? 'en' : 'zh';
        var now = nowOverride || new Date();
        var todayIso = taipeiToday(now);
        var items = markList(readItems(doc.getElementById('todayUpcoming')), todayIso);
        var nowEl = doc.getElementById('todayAnswerNow');
        var nextEl = doc.getElementById('todayAnswerNext');
        if (!nowEl) return;

        var year = +todayIso.slice(0, 4);
        var month = +todayIso.slice(5, 7);
        var day = +todayIso.slice(8, 10);
        // 只有靠近跨年才需要相鄰年度（判斷連休從哪天開始／到哪天結束）。
        var wanted = [year];
        if (month === 12 && day >= 20) wanted.push(year + 1);
        if (month === 1 && day <= 10) wanted.unshift(year - 1);

        Promise.all(wanted.map(function (y) {
            return fetchYear(y, lang).catch(function (err) { if (y === year) throw err; return null; });
        })).then(function (lists) {
            var result = analyze(buildDayMap(lists), todayIso, items);
            if (!result) throw new Error('today not in data');
            var text = compose(result, lang);
            nowEl.textContent = '';
            var strong = doc.createElement('strong');
            strong.className = 'today-verdict';
            strong.textContent = text.verdict + (lang === 'en' ? '. ' : '。');
            nowEl.appendChild(strong);
            nowEl.appendChild(doc.createTextNode(text.detail));
            box.setAttribute('data-state', result.off ? 'off' : (result.makeup ? 'makeup' : 'work'));
            if (nextEl) {
                nextEl.textContent = text.next;
                nextEl.hidden = !text.next;
            }
        }).catch(function () {
            box.setAttribute('data-state', 'unknown');
            nowEl.textContent = LANG[lang].failed;
        });
    }

    return { init: init, taipeiToday: taipeiToday, buildDayMap: buildDayMap, analyze: analyze, compose: compose, addDays: addDays };
});
