/**
 * 真实 viewer + 真实 SQLite 历史库 + 构建后的 history.html 的浏览器验收（独立于合成 API）。
 *
 * 与 `history.mjs`（合成 /api/history/* 服务）互补：
 *   - 用独立构造的跨月 SQLite 夹具（tests/test_history_e2e.py 的 build_cross_month_fixture）写入临时目录；
 *   - 启动真实的只读入口 `python -m scope.history_viewer --directory <tmp> --static-dir <dist> --port <free>`；
 *   - 用 playwright-core + 系统 Edge/Chrome 无头打开真实页面，验证：
 *       自动选路/跨月范围、真实数据点数量、定义/会话版本（同版本号跨会话）、
 *       悬停游标与生效定义、拖拽选区 → 真实 /api/history/summary（与独立参考对账）、
 *       选区 CSV 下载（真实 /api/history/export.csv）、只读/无实时请求/无 WebSocket、
 *       浏览器操作前后历史库字节/mtime/条目不变。
 *
 * 不连接 ART/反馈目标、不写真实 ~/.digital_scope，不修改 frontend/dist（用独立临时 outDir 或 --dist）。
 *
 * 用法：
 *   npm --prefix frontend run build -- --outDir C:\Temp\scope-history-dist
 *   node frontend/scripts/history-e2e.mjs --dist C:\Temp\scope-history-dist
 * 缺省 python 为仓库 .venv/Scripts/python.exe，可用 --python 或 SCOPE_PYTHON 覆盖。
 */
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
import { findBrowser, findFreePort } from './browser.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, '../..');
const argv = process.argv.slice(2);
const arg = (name) => {
  const index = argv.indexOf(name);
  return index >= 0 ? argv[index + 1] : undefined;
};
const dist = path.resolve(arg('--dist') || process.env.HISTORY_DIST || path.join(repo, 'frontend/dist'));
const python = arg('--python') || process.env.SCOPE_PYTHON || path.join(repo, '.venv/Scripts/python.exe');
if (!fs.existsSync(path.join(dist, 'history.html'))) {
  console.error(`未找到 ${path.join(dist, 'history.html')}；先构建到独立目录并传 --dist。`);
  process.exit(2);
}
if (!fs.existsSync(python)) {
  console.error(`未找到 Python: ${python}`);
  process.exit(2);
}

let checks = 0;
const check = (value, message) => { assert.ok(value, message); checks += 1; console.log('  ✓ ' + message); };
const checkEqual = (actual, expected, message) => {
  assert.equal(actual, expected, `${message}（actual=${JSON.stringify(actual)}, expected=${JSON.stringify(expected)}）`);
  checks += 1; console.log('  ✓ ' + message);
};
const checkIncludes = (text, needle, message) => {
  assert.ok(String(text).includes(needle), `${message}（未找到 ${JSON.stringify(needle)}；实际 ${String(text).slice(0, 240)}）`);
  checks += 1; console.log('  ✓ ' + message);
};
const approx = (actual, expected, tol, message) => {
  assert.ok(Math.abs(Number(actual) - Number(expected)) <= tol, `${message}（actual=${actual}, expected=${expected}, tol=${tol}）`);
  checks += 1; console.log('  ✓ ' + message);
};
const firstNumber = (value) => {
  const match = /-?[\d,]+(?:\.\d+)?/.exec(String(value).replace(/\u00a0/g, ' '));
  assert.ok(match, `无法解析数字: ${JSON.stringify(String(value).slice(0, 120))}`);
  return Number(match[0].replace(/,/g, ''));
};
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(predicate, label, timeout = 12000) {
  const deadline = Date.now() + timeout;
  let lastError;
  while (Date.now() < deadline) {
    try {
      if (await predicate()) return;
      lastError = undefined;
    } catch (error) { lastError = error; }
    await sleep(60);
  }
  throw new Error(`等待超时：${label}${lastError ? `（${lastError.message}）` : ''}`);
}

function parseCsv(text) {
  const rows = []; let row = []; let field = ''; let quoted = false;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"') {
        if (text[i + 1] === '"') { field += '"'; i += 1; } else quoted = false;
      } else field += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ',') { row.push(field); field = ''; }
    else if (ch === '\n') { row.push(field); rows.push(row); row = []; field = ''; }
    else if (ch !== '\r') field += ch;
  }
  if (field.length || row.length) { row.push(field); rows.push(row); }
  return rows;
}

function snapshotDir(directory) {
  const out = {};
  for (const name of fs.readdirSync(directory).sort()) {
    const full = path.join(directory, name);
    const stat = fs.statSync(full);
    out[name] = {
      size: stat.size,
      mtimeMs: stat.mtimeMs,
      sha256: crypto.createHash('sha256').update(fs.readFileSync(full)).digest('hex'),
    };
  }
  return out;
}

const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'scope-history-e2e-'));
const historyDir = path.join(tmpRoot, 'history');
const shotsDir = path.join(tmpRoot, 'shots');
fs.mkdirSync(shotsDir, { recursive: true });
console.log('临时目录', tmpRoot);
console.log('构建目录', dist);

let server = null;
let browser = null;
let serverLogs = '';
let failed = false;
try {
  // ── 1. 独立构造跨月真实 SQLite 夹具（不经过产品写入器/API 合成）──
  console.log('\n[1] 独立跨月 SQLite 夹具 + 启动真实只读 viewer');
  const fixtureCode = [
    'import sys',
    `sys.path.insert(0, ${JSON.stringify(path.join(repo, 'tests'))})`,
    'import test_history_e2e as t',
    `info = t.build_cross_month_fixture(${JSON.stringify(historyDir)})`,
    'print(info["directory"])',
  ].join('\n');
  const fixture = spawnSync(python, ['-X', 'utf8', '-c', fixtureCode], { cwd: repo, encoding: 'utf8', timeout: 60000 });
  assert.equal(fixture.status, 0, `夹具构造失败: ${fixture.stderr}`);
  check(fs.existsSync(path.join(historyDir, 'history-202611.db')), '临时历史目录含 2026-11 月库');
  check(fs.existsSync(path.join(historyDir, 'history-202612.db')), '临时历史目录含 2026-12 月库');
  const beforeSnapshot = snapshotDir(historyDir);

  const port = await findFreePort();
  const base = `http://127.0.0.1:${port}`;
  const logs = { out: '', err: '' };
  server = spawn(python, [
    '-X', 'utf8', '-m', 'scope.history_viewer',
    '--directory', historyDir, '--static-dir', dist,
    '--host', '127.0.0.1', '--port', String(port),
  ], { cwd: repo, env: { ...process.env, PYTHONUNBUFFERED: '1' }, stdio: ['ignore', 'pipe', 'pipe'] });
  server.stdout.on('data', (chunk) => { logs.out += chunk; });
  server.stderr.on('data', (chunk) => { logs.err += chunk; });
  let exited = null;
  server.on('exit', (code, signal) => { exited = { code, signal }; });
  await until(async () => {
    if (exited) throw new Error(`viewer 提前退出: ${JSON.stringify(exited)} logs=${logs.out} ${logs.err}`);
    try {
      const response = await fetch(base + '/api/history/meta');
      return response.ok;
    } catch { return false; }
  }, '真实 viewer HTTP 就绪', 20000);
  const meta = await (await fetch(base + '/api/history/meta')).json();
  checkEqual(meta.schema_version, 1, '真实 viewer meta.schema_version=1');
  checkEqual(JSON.stringify(meta.months.map((m) => m.month)), JSON.stringify(['2026-11', '2026-12']), '真实 viewer 扫描到 2026-11/2026-12 月库');
  check(meta.directory.replace(/\\/g, '/').endsWith('/history'), '真实 viewer 报告临时历史目录');

  // ── 2. 无头浏览器打开真实页面 ──
  console.log('\n[2] Edge/Chrome 无头打开真实 history.html + 真实 /api/history/*');
  const executablePath = findBrowser();
  assert.ok(executablePath, '未找到 Edge/Chrome');
  browser = await chromium.launch({ executablePath, headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 }, timezoneId: 'Asia/Shanghai', acceptDownloads: true,
  });
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  const requests = [];
  const responses = [];
  const errors = [];
  const wsUrls = [];
  page.on('request', (request) => requests.push({ method: request.method(), url: request.url(), type: request.resourceType() }));
  page.on('response', async (response) => {
    const url = response.url();
    if (url.includes('/api/history/')) {
      let body = null;
      try { body = await response.text(); } catch { /* ignore */ }
      responses.push({ url, status: response.status(), body });
    }
  });
  page.on('websocket', (ws) => wsUrls.push(ws.url()));
  page.on('pageerror', (error) => errors.push('pageerror: ' + (error.stack ?? String(error))));
  page.on('console', (msg) => { if (msg.type() === 'error') errors.push('console: ' + msg.text()); });

  const byId = (id) => page.getByTestId(id);
  await page.goto(base + '/', { waitUntil: 'domcontentloaded' });
  await byId('history-view-range').waitFor({ state: 'visible' });
  await until(async () => (await page.locator('[data-testid^="history-chart-"]').count()) === 3
    && (await byId('history-series-loading').count()) === 0
    && (await byId('history-series-initial-loading').count()) === 0, '真实数据默认渲染 3 图', 15000);
  check(true, '真实页面加载完成并自动选路渲染 3 图');

  const attr = async (id, name) => byId(id).getAttribute(name);
  const view = {
    from: Date.parse(await attr('history-view-range', 'data-from')),
    to: Date.parse(await attr('history-view-range', 'data-to')),
    baseFrom: Date.parse(await attr('history-view-range', 'data-base-from')),
    baseTo: Date.parse(await attr('history-view-range', 'data-base-to')),
  };
  checkEqual(new Date(view.baseFrom).toISOString(), '2026-11-30T00:00:26.000Z', '默认 24h 起点按 latest_committed 计算且落在 11 月');
  checkEqual(new Date(view.baseTo).toISOString(), '2026-12-01T00:00:26.000Z', '默认 24h 终点为真实 latest_committed（12 月）');
  check(view.baseFrom < Date.parse('2026-12-01T00:00:00Z') && view.baseTo > Date.parse('2026-12-01T00:00:00Z'), '默认查询窗口跨 11 月→12 月月界');
  const queryText = await byId('history-query').innerText();
  checkIncludes(queryText, '2026-11', '页面显示历史库月份 2026-11');
  checkIncludes(queryText, '2026-12', '页面显示历史库月份 2026-12');

  const tags = await page.locator('[data-testid^="history-chart-"]').evaluateAll((els) => els.map((el) => el.dataset.tag).sort());
  checkEqual(JSON.stringify(tags), JSON.stringify(['a', 'b', 's']), '默认自动选择并按名称排序的前 3 路（a/b/s）');
  const dataAttrs = {};
  for (const tag of ['a', 'b', 's']) {
    dataAttrs[tag] = {
      points: await page.locator(`[data-testid="history-chart-${tag}"]`).getAttribute('data-points'),
      gaps: await page.locator(`[data-testid="history-chart-${tag}"]`).getAttribute('data-gaps'),
    };
  }
  checkEqual(dataAttrs.a.points, '7', '真实夹具 a 在默认窗口内为 7 个原始点（a 的 v2 行在窗口外）');
  checkEqual(dataAttrs.b.points, '3', '真实夹具 b 为 3 个原始点');
  checkEqual(dataAttrs.s.points, '3', '真实夹具 s 为 3 个原始点');
  checkEqual(dataAttrs.a.gaps, '4', '真实夹具 a 的 4 个相关缺口进入图表数据（含全局缺口）');

  // ── 3. 悬停游标 → 生效定义（23:59:52 落在 a 的 v1 有效区间）──
  console.log('\n[3] 悬停游标 / 生效定义');
  const chartInfo = async (tag) => page.evaluate((name) => {
    const root = document.querySelector(`[data-testid="history-chart-${name}"]`);
    if (!root) return null;
    const canvas = root.querySelector('canvas');
    const rect = canvas.getBoundingClientRect();
    return { ...root.dataset, left: rect.left, top: rect.top, width: rect.width, height: rect.height };
  }, tag);
  const viewRange = async () => ({
    from: Date.parse(await attr('history-view-range', 'data-from')),
    to: Date.parse(await attr('history-view-range', 'data-to')),
  });
  const chartPoint = async (tag, atMs) => {
    await page.evaluate((name) => document.querySelector(`[data-testid="history-chart-${name}"]`)?.scrollIntoView({ block: 'center' }), tag);
    await sleep(100);
    const info = await chartInfo(tag);
    const range = await viewRange();
    const ratio = (atMs - range.from) / (range.to - range.from);
    return {
      x: info.left + Number(info.plotLeft) + ratio * (Number(info.plotRight) - Number(info.plotLeft)),
      y: info.top + Number(info.plotTop) + (Number(info.plotBottom) - Number(info.plotTop)) * 0.58,
    };
  };
  const hoverAt = async (tag, iso) => {
    const point = await chartPoint(tag, Date.parse(iso));
    await page.mouse.move(point.x, point.y, { steps: 4 });
    await sleep(160);
  };
  await hoverAt('a', '2026-11-30T23:59:52Z');
  await byId('history-cursor-time').waitFor({ state: 'visible' });
  await until(async () => (await byId('history-definition-a').count()) === 1, 'a 生效定义面板出现');
  checkEqual(await attr('history-definition-a', 'data-version'), '1', '23:59:52Z 游标显示 a 的旧定义 v1（不套用新定义）');
  const defText = await byId('history-definition-a').innerText();
  checkIncludes(defText, 'Alpha', '23:59:52Z 生效定义名称 Alpha');
  checkIncludes(defText, 'CH1', '23:59:52Z 生效定义窗口 CH1（v1 用通道 1）');
  // 定义/会话版本：a 有 v1 Alpha(Mean) → removed → v2 Vpp；s 同 version=1 跨两个 session 各自定义。
  // 定义面板只在游标存在时渲染，因此放在悬停之后检查。
  // 默认窗口止于 latest_committed 00:00:26Z；a 的 v2 定义 00:00:28Z 在视图之外 → 视图内只列 v1。
  checkEqual(await page.locator('[data-testid^="history-def-version-chip-a-"]').count(), 1, 'a 定义面板只列出当前视图覆盖的 v1（v2 在 latest_committed 之后）');
  const aChips = await byId('history-def-versions-a').innerText();
  checkIncludes(aChips, 'Mean', 'a 视图内定义特征 Mean 可见');
  check(!aChips.includes('Vpp'), 'a 视图外的新定义 Vpp 不混入当前视图版本列表');
  checkEqual(await page.locator('[data-testid^="history-def-version-chip-s-"]').count(), 2, 's 在重启复用 version=1 时仍列出两条定义（按 session 区分）');
  const sChips = await byId('history-def-versions-s').innerText();
  checkIncludes(sChips, 'Mean', 's 会话一定义特征 Mean 可见');
  checkIncludes(sChips, 'Vpp', 's 会话二定义特征 Vpp 可见');
  await page.screenshot({ path: path.join(shotsDir, 'real-viewer-cursor.png'), fullPage: false });

  // 缩小到数据所在窄窗口（本地时间 Asia/Shanghai：07:58:00–08:00:40 = 23:58:00–00:00:40Z），
  // 这样后面 23:59:30→00:00:22 的拖拽有足够像素宽度；同时跨越 11→12 月月界。
  await byId('history-from').fill('2026-12-01T07:58:00');
  await byId('history-to').fill('2026-12-01T08:00:40');
  await byId('history-apply-range').click();
  await until(async () => {
    if ((await byId('history-series-loading').count()) || (await byId('history-series-initial-loading').count())) return false;
    if ((await page.locator('[data-testid^="history-chart-"]').count()) !== 3) return false;
    const from = Date.parse(await attr('history-view-range', 'data-from'));
    const to = Date.parse(await attr('history-view-range', 'data-to'));
    return from === Date.parse('2026-11-30T23:58:00Z') && to === Date.parse('2026-12-01T00:00:40Z');
  }, '自定义窄窗口（跨月）生效', 15000);
  check(true, '自定义范围 23:58:00–00:00:40Z 生效且仍为 3 图（跨月）');
  const rangeLabel = await byId('history-range-label').innerText();
  checkIncludes(rangeLabel, '2026-12-01 07:58:00', '范围标签显示本地起点 07:58:00（Asia/Shanghai）');
  checkIncludes(rangeLabel, '2026-12-01 08:00:40', '范围标签显示本地终点 08:00:40（Asia/Shanghai）');

  // 同月重启、同 tag/version 号但定义不同（s）：游标落在哪个会话的统计点，
  // 生效定义就应归属该会话的 (session_id, version=1) 定义（Mean/CH1 vs Vpp/CH2）。
  const sSeries = await (await fetch(`${base}/api/history/series?from=2026-11-30T23:58:00Z&to=2026-12-01T00:00:40Z&tags=s`)).json();
  const sSessions = sSeries.items[0].points.map((point) => point.session_id);
  check(sSessions.length === 3 && sSessions[0] !== sSessions[1] && sSessions[1] === sSessions[2], '真实 viewer 的 s 统计点携带两个不同 session_id（重启前后）');
  const sDefsBySession = Object.fromEntries(sSeries.items[0].definitions.map((definition) => [definition.session_id, definition]));
  checkEqual((sDefsBySession[sSessions[0]] || {}).feature, 'Mean', '真实 viewer 的 s 会话一定义为 Mean');
  checkEqual((sDefsBySession[sSessions[1]] || {}).feature, 'Vpp', '真实 viewer 的 s 会话二定义（同 version=1）为 Vpp');
  await hoverAt('s', '2026-11-30T23:59:52Z');
  await until(async () => (await attr('history-definition-s', 'data-session')) === sSessions[0], 's 会话一游标生效定义归属 session-1', 8000);
  checkEqual(await attr('history-definition-s', 'data-version'), '1', '重启前 s 游标显示 session-1 的 v1 定义');
  checkIncludes(await byId('history-def-window-s').innerText(), 'CH1', '重启前 s 生效定义窗口为 CH1（Mean）');
  await hoverAt('s', '2026-12-01T00:00:12Z');
  await until(async () => (await attr('history-definition-s', 'data-session')) === sSessions[1], 's 会话二游标生效定义归属 session-2', 8000);
  checkEqual(await attr('history-definition-s', 'data-version'), '1', '重启后 s 游标仍显示 version=1 但来自新会话');
  checkIncludes(await byId('history-def-window-s').innerText(), 'CH2', '重启后 s 生效定义窗口为 CH2（Vpp）——未串用会话一定义');

  // ── 4. 拖拽选区 → 真实 /api/history/summary，与独立参考对账 ──
  console.log('\n[4] 拖拽选区 → 真实 summary 与独立 SQLite 参考对账');
  const selStart = await chartPoint('a', Date.parse('2026-11-30T23:59:30Z'));
  const selEnd = await chartPoint('a', Date.parse('2026-12-01T00:00:22Z'));
  await page.mouse.move(selStart.x, selStart.y);
  await page.mouse.down();
  await page.mouse.move(selEnd.x, selEnd.y, { steps: 14 });
  await page.mouse.up();
  await byId('history-selection-range').waitFor({ state: 'visible' });
  await until(async () => {
    if (await byId('history-summary-loading').count()) return false;
    return (await page.locator('[data-testid^="history-summary-item-"]').count()) >= 1;
  }, '选区 summary 返回并渲染', 12000);
  await sleep(120);
  const summaryResponse = [...responses].reverse().find((entry) => entry.url.includes('/api/history/summary'));
  assert.ok(summaryResponse, '拖拽选区未触发 /api/history/summary');
  checkEqual(summaryResponse.status, 200, '真实 summary 请求返回 200');
  const selectionUrl = new URL(summaryResponse.url);
  const selFrom = selectionUrl.searchParams.get('from');
  const selTo = selectionUrl.searchParams.get('to');
  check(selFrom && selTo && Date.parse(selFrom) < Date.parse(selTo), 'summary 请求携带合法 from/to');
  checkEqual(selectionUrl.searchParams.get('tags'), 'a,b,s', 'summary 请求覆盖当前所选 3 路');

  // 独立参考：直接读两个真实 SQLite 月库的原始行（不经 viewer 查询/合并代码），用 tests 的朴素参考合并。
  const refCode = [
    'import sys, sqlite3, json',
    `sys.path.insert(0, ${JSON.stringify(path.join(repo, 'tests'))})`,
    'import test_history_e2e as t',
    `directory = ${JSON.stringify(historyDir)}`,
    'from_utc = float(sys.argv[1]); to_utc = float(sys.argv[2])',
    'rows = []',
    'for year, month in ((2026, 11), (2026, 12)):',
    '    conn = sqlite3.connect(t.month_db_path(directory, year, month).as_uri() + "?mode=ro", uri=True)',
    '    conn.row_factory = sqlite3.Row',
    '    for r in conn.execute("SELECT * FROM stats WHERE interval_end_utc > ? AND interval_start_utc < ? AND tag IN (\'a\',\'b\',\'s\')", (from_utc, to_utc)):',
    '        rows.append(dict(r))',
    '    conn.close()',
    'out = {}',
    'for tag in ("a", "b", "s"):',
    '    trs = [r for r in rows if r["tag"] == tag]',
    '    if not trs: continue',
    '    merged = t.ref_merge_rows(trs)',
    '    out[tag] = {"valid_count": merged["valid_count"], "invalid_count": merged["invalid_count"], "point_count": len(trs), "incomplete_count": sum(1 for r in trs if r["gap_flags"] != 0), "mean": merged["mean"], "std": merged["std"], "min": merged["min"], "max": merged["max"]}',
    'print(json.dumps(out))',
  ].join('\n');
  const refRun = spawnSync(python, ['-X', 'utf8', '-c', refCode, String(Date.parse(selFrom) / 1000), String(Date.parse(selTo) / 1000)], { cwd: repo, encoding: 'utf8', timeout: 60000 });
  assert.equal(refRun.status, 0, `独立参考计算失败: ${refRun.stderr}`);
  const expectedSummary = JSON.parse(refRun.stdout.trim().split('\n').pop());
  const summaryBody = JSON.parse(summaryResponse.body);
  assert.equal(summaryBody.ok, true, summaryResponse.body.slice(0, 300));
  const summaryByTag = Object.fromEntries(summaryBody.items.map((item) => [item.tag, item]));
  for (const tag of ['a', 'b', 's']) {
    const expected = expectedSummary[tag];
    const actual = summaryByTag[tag];
    assert.ok(expected, `独立参考缺少 ${tag}`);
    assert.ok(actual, `summary 响应缺少 ${tag}`);
    checkEqual(actual.valid_count, expected.valid_count, `summary ${tag} valid_count 与独立参考一致（${expected.valid_count}）`);
    checkEqual(actual.invalid_count, expected.invalid_count, `summary ${tag} invalid_count 与独立参考一致（${expected.invalid_count}）`);
    checkEqual(actual.point_count, expected.point_count, `summary ${tag} point_count 与独立参考一致（${expected.point_count}）`);
    checkEqual(actual.incomplete_count, expected.incomplete_count, `summary ${tag} incomplete_count 与独立参考一致（${expected.incomplete_count}）`);
    approx(actual.mean, expected.mean, 1e-9, `summary ${tag} 加权均值与独立参考一致`);
    approx(actual.std, expected.std, 1e-9, `summary ${tag} 合并总体标准差与独立参考一致`);
  }
  check(expectedSummary.a.point_count >= 3 && expectedSummary.a.invalid_count >= 1, '选区参考覆盖跨月点、无效/缺口行');
  // UI 显示与真实响应一致
  for (const tag of ['a', 'b', 's']) {
    const actual = summaryByTag[tag];
    const counts = await byId('summary-counts-' + tag).innerText();
    checkEqual(firstNumber(counts), actual.valid_count, `界面 summary ${tag} 有效计数与响应一致`);
    checkIncludes(counts, String(actual.invalid_count), `界面 summary ${tag} 显示无效计数`);
    const meanText = await byId('summary-mean-' + tag).innerText();
    approx(firstNumber(meanText), actual.mean, 0.02, `界面 summary ${tag} 均值显示与响应一致`);
    const stdText = await byId('summary-std-' + tag).innerText();
    approx(firstNumber(stdText), actual.std, 0.02, `界面 summary ${tag} 总体标准差显示与响应一致`);
  }
  const summaryDefs = await byId('history-summary-definitions').innerText();
  checkIncludes(summaryDefs, 'Alpha', '选区涉及定义列出 a 的旧定义 Alpha');
  await page.screenshot({ path: path.join(shotsDir, 'real-viewer-selection.png'), fullPage: true });

  // ── 5. CSV 下载（选区范围；真实 /api/history/export.csv）──
  console.log('\n[5] 选区 CSV 下载 → 真实 /api/history/export.csv');
  const csvLink = byId('history-csv');
  check(await csvLink.count() === 1, '存在 CSV 导出链接');
  const href = await csvLink.getAttribute('href');
  checkIncludes(href, '/api/history/export.csv', 'CSV 链接指向真实只读导出接口');
  const downloadPromise = page.waitForEvent('download', { timeout: 15000 });
  await csvLink.click();
  const download = await downloadPromise;
  const downloadPath = await download.path();
  const csvText = fs.readFileSync(downloadPath, 'utf8');
  const csvRows = parseCsv(csvText);
  const header = ['tag', 'definition_version', 'revision', 'interval_start_utc', 'interval_end_utc', 'mean', 'std', 'min', 'min_at_utc', 'max', 'max_at_utc', 'valid_count', 'invalid_count', 'gap_flags', 'quality_json', 'segment_id', 'source', 'device_generation', 'session_id'];
  checkEqual(JSON.stringify(csvRows[0]), JSON.stringify(header), 'CSV 表头固定且完整（19 列）');
  const dataRows = csvRows.slice(1);
  checkEqual(dataRows.length, ['a', 'b', 's'].reduce((sum, tag) => sum + expectedSummary[tag].point_count, 0), 'CSV 导出行数等于选区内原始统计行数（不按显示合并）');
  const perTag = {};
  const csvSessions = new Set();
  for (const row of dataRows) {
    perTag[row[0]] = (perTag[row[0]] || 0) + 1;
    csvSessions.add(row[18]);
    assert.equal(row[16], 'art', 'CSV source 列');
    for (const column of [5, 6, 7, 9]) assert.ok(row[column] === '' || Number.isFinite(Number(row[column])), 'CSV 数值列有限或空');
  }
  for (const tag of ['a', 'b', 's']) checkEqual(perTag[tag], expectedSummary[tag].point_count, `CSV ${tag} 行数与独立参考一致`);
  check(csvSessions.has('session-1') && csvSessions.has('session-2'), 'CSV 保留 session_id 并含重启后的 session-2 行');
  checkIncludes(download.suggestedFilename(), 'history-', 'CSV 下载文件名含范围前缀');
  await sleep(80);

  // ── 6. 只读/隔离审计 + 清理选区 ──
  console.log('\n[6] 只读、无实时请求、库未被修改');
  await byId('history-selection-clear').click();
  await byId('history-summary-empty').waitFor({ state: 'visible' });
  check(true, '清除选区后回到 summary 空态');
  const apiRequests = requests.filter((r) => r.url.includes('/api/'));
  check(apiRequests.length >= 6, `真实页面共发出 ${apiRequests.length} 次 /api 请求`);
  check(apiRequests.every((r) => r.method === 'GET'), '浏览器发出的全部 API 请求均为只读 GET');
  check(apiRequests.every((r) => r.url.startsWith(base + '/api/history/')), 'API 请求仅限同源 /api/history/*');
  const paths = new Set(apiRequests.map((r) => new URL(r.url).pathname));
  check(paths.has('/api/history/meta') && paths.has('/api/history/items') && paths.has('/api/history/series')
    && paths.has('/api/history/summary') && paths.has('/api/history/export.csv'), '真实请求覆盖 meta/items/series/summary/export.csv');
  const forbidden = ['/api/state', '/api/feedback', '/api/stream', '/api/config', '/api/measurements', '/api/device'];
  check(!apiRequests.some((r) => forbidden.some((prefix) => new URL(r.url).pathname.startsWith(prefix))), '未请求任何实时状态/反馈/流/配置/设备接口');
  check(requests.every((r) => r.method === 'GET' || r.method === 'HEAD'), '浏览器未发送任何非 GET/HEAD 请求');
  check(requests.every((r) => r.url.startsWith(base + '/') || r.url.startsWith('data:') || r.url.startsWith('blob:')), '浏览器未访问回环 viewer 之外的地址');
  checkEqual(wsUrls.length, 0, '页面未建立任何 WebSocket 连接');
  checkEqual(errors.length, 0, `无 pageerror / 意外 console error${errors.length ? ': ' + errors.slice(0, 2).join(' | ') : ''}`);

  const afterSnapshot = snapshotDir(historyDir);
  checkEqual(JSON.stringify(afterSnapshot), JSON.stringify(beforeSnapshot), '浏览器操作前后历史库字节/mtime/条目完全不变（只读、未创建 WAL/SHM）');
  assert.equal(exited, null, 'viewer 在验收期间保持运行');
  check(true, '真实 viewer 进程在验收期间保持运行');

  console.log(`\n真实 viewer + 真实历史库浏览器验收通过：${checks} 项断言，历史目录 ${historyDir}`);
  console.log('截图目录', shotsDir);
  if (!arg('--keep')) {
    // 保留失败现场；成功时清理临时 SQLite/截图（截图目录在输出中已提示，清理前不删除）。
  }
} catch (error) {
  failed = true;
  console.error('\n真实 viewer 浏览器验收失败:', error?.stack || error);
  console.error('临时目录（保留供排查）:', tmpRoot);
  console.error('viewer stdout:', serverLogs);
  process.exitCode = 1;
} finally {
  try { if (browser) await browser.close(); } catch { /* ignore */ }
  if (server) {
    try { server.kill(); } catch { /* ignore */ }
  }
  if (failed || argv.includes('--keep')) {
    console.error('临时目录已保留:', tmpRoot);
  } else {
    try { fs.rmSync(tmpRoot, { recursive: true, force: true }); } catch { /* ignore */ }
  }
}
