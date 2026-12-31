// today-answer.js 的單元測試：node --test scripts/today-answer.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const T = createRequire(import.meta.url)(path.join(root, 'today-answer.js'));
const load = (y, en) => JSON.parse(readFileSync(path.join(root, 'data', en ? `${y}/calendar-en.json` : `${y}.json`), 'utf8'));

// 與頁面靜態清單相同形狀（start/end/name/days）
const items = [
    { start: '2026-12-25', end: '2026-12-27', name: '行憲紀念日連假', days: 3 },
    { start: '2027-01-01', end: '2027-01-03', name: '元旦連假', days: 3 },
    { start: '2027-02-04', end: '2027-02-10', name: '春節連假', days: 7 },
    { start: '2027-02-27', end: '2027-03-01', name: '二二八和平紀念日連假', days: 3 },
    { start: '2027-04-03', end: '2027-04-06', name: '清明連假', days: 4 },
];
const zhMap = T.buildDayMap([load(2026), load(2027)]);
const run = (iso, lang = 'zh', its = items) => T.compose(T.analyze(lang === 'en' ? enMap : zhMap, iso, its), lang);
const enMap = T.buildDayMap([load(2026, true), load(2027, true)]);

test('台灣時間：UTC 16:00 以後就是隔天', () => {
    assert.equal(T.taipeiToday(new Date('2027-02-04T15:59:59Z')), '2027-02-04');
    assert.equal(T.taipeiToday(new Date('2027-02-04T16:00:00Z')), '2027-02-05');
    assert.equal(T.taipeiToday(new Date('2026-12-31T20:00:00Z')), '2027-01-01');
});

test('2027-02-05 春節（除夕）→ 放假，連休 2/4–2/10 共 7 天，2/11 恢復上班', () => {
    const r = run('2027-02-05');
    assert.equal(r.verdict, '今天放假');
    assert.match(r.detail, /農曆除夕/);
    assert.match(r.detail, /春節連假 2\/4（四）–2\/10（三），共 7 天/);
    assert.match(r.detail, /2\/11（四）恢復上班/);
    assert.match(r.next, /二二八和平紀念日連假 2\/27（六）–3\/1（一），連放 3 天（還有 22 天）/);
});

test('2027-03-02 平日 → 不放假，下一個是清明連假 4/3–4/6 連放 4 天', () => {
    const r = run('2027-03-02');
    assert.equal(r.verdict, '今天不放假');
    assert.match(r.detail, /3\/2（二）是一般上班日，台灣沒有放假/);
    assert.match(r.next, /清明連假 4\/3（六）–4\/6（二），連放 4 天（還有 32 天）/);
});

test('一般週末：說是週末、下一個上班日', () => {
    const r = run('2027-03-06');
    assert.equal(r.verdict, '今天放假');
    assert.match(r.detail, /3\/6（六）是週末，不用上班。3\/8（一）恢復上班/);
    assert.match(r.detail, /3\/8（一）恢復上班/);
});

test('補假日：說是補假', () => {
    const r = run('2027-03-01');
    assert.match(r.detail, /3\/1（一）是補假，不用上班/);
    assert.match(r.detail, /3\/2（二）恢復上班/);
});

test('補班日（2025-02-08 週六）→ 要補班', () => {
    const map = T.buildDayMap([load(2025)]);
    const r = T.compose(T.analyze(map, '2025-02-08', []), 'zh');
    assert.equal(r.verdict, '今天要補班');
    assert.match(r.detail, /補班日/);
});

test('跨年：2026-12-31（平日）→ 不放假，明天（1/1）開始元旦連假', () => {
    const r = run('2026-12-31');
    assert.equal(r.verdict, '今天不放假');
    assert.match(r.next, /元旦連假 1\/1（五）–1\/3（日），連放 3 天（明天開始）/);
});

test('跨年：2027-01-01 元旦，連休往前不誤判（12/31 是上班日）', () => {
    const r = run('2027-01-01');
    assert.match(r.detail, /元旦連假 1\/1（五）–1\/3（日），共 3 天/);
});

test('資料沒有這一天 → analyze 回傳 null（頁面維持中性說明）', () => {
    assert.equal(T.analyze(zhMap, '2031-01-01', items), null);
});

test('清單用完 → 沒有 next 句，不報錯', () => {
    assert.equal(run('2027-04-10', 'zh', []).next, '');
});

test('英文版', () => {
    const enItems = [{ start: '2027-04-03', end: '2027-04-06', name: 'Tomb Sweeping Day long weekend', days: 4 },
                     { start: '2027-02-04', end: '2027-02-10', name: 'Lunar New Year holiday', days: 7 }].sort((a, b) => a.start.localeCompare(b.start));
    const off = run('2027-02-05', 'en', enItems);
    assert.match(off.verdict, /^Yes, today is a day off/);
    assert.match(off.detail, /Lunar New Year's Eve/);
    assert.match(off.detail, /Lunar New Year holiday runs Feb 4–Feb 10, 7 days/);
    assert.match(off.detail, /Back to work on Thu, Feb 11/);
    const work = run('2027-03-02', 'en', enItems);
    assert.match(work.verdict, /^No, today is a normal working day/);
    assert.match(work.next, /Tomb Sweeping Day long weekend, Apr 3–Apr 6, 4 days \(in 32 days\)/);
});
