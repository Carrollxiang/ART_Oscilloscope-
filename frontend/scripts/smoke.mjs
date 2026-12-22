#!/usr/bin/env node
/**
 * 第一阶段真实浏览器冒烟（可选开发工具，不属于生产构建）。
 *
 * 前置：
 *   - 已在 frontend/ 执行 `npm install` 与 `npm run build`；
 *   - 系统有 Edge 或 Chrome（可用 SCOPE_BROWSER 指定可执行文件）；
 *   - 依赖 devDependency `playwright-core`（不会自动下载浏览器）。
 *
 * 运行（在 frontend/ 下）：
 *   node scripts/smoke.mjs            # 无头
 *   node scripts/smoke.mjs --headed   # 显示浏览器窗口
 *
 * 隔离保证：
 *   - 后端以 `--mock --no-rpyc` 启动，只绑定 127.0.0.1 的随机空闲端口；
 *   - 使用系统临时目录作为 USERPROFILE/HOME 与 cwd：
 *       * 用户配置写入 <temp>/home/.digital_scope/config.json；
 *       * 硬件 journal 写入 <temp>/work/logs/hardware.jsonl；
 *       * 不读写真实用户 ~/.digital_scope、仓库 logs/ 或项目默认配置；
 *   - 不连接真实 ART / 不发真实输出；结束后只终止本脚本启动的后端进程。
 *
 * 覆盖：初始只读加载 → 设备 504 未知结果不重试 → 真实 apply → 通道重连 →
 *       测量业务拒绝不伪装生效 → 完整快照提交/读数 → 已有 Mean 编辑 →
 *       清空草稿并空数组提交 → 配置保存/回读/未知字段与 feedback_workers 语义 →
 *       重启新实例后回读草稿、不自动应用、显式 apply/提交 → 窄屏与基础无障碍。
 *
 * 说明：脚本内的 504 / rejected 响应通过 Playwright route 注入，仅影响浏览器侧，
 * 用于验证前端“结果未知/失败不伪装生效、不自动重试”的行为；真实后端闭环使用未拦截请求。
 */
import { spawn, spawnSync } from 'node:child_process';
import net from 'node:net';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, '..', '..');
const headed = process.argv.includes('--headed');
const keepTemp = !process.argv.includes('--clean');

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function findBrowser() {
  const candidates = [
    process.env.SCOPE_BROWSER,
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ].filter(Boolean);
  return candidates.find((candidate) => fs.existsSync(candidate)) || null;
}

function findFreePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const address = probe.address();
      const port = typeof address === 'object' && address ? address.port : 0;
      probe.close(() => resolve(port));
    });
  });
}

const browserPath = findBrowser();
if (!browserPath) {
  console.error('未找到 Edge/Chrome，可通过 SCOPE_BROWSER 指定浏览器可执行文件路径。');
  process.exit(2);
}
const pythonPath = process.env.SCOPE_PYTHON || path.join(repoRoot, '.venv', 'Scripts', 'python.exe');
if (!fs.existsSync(pythonPath)) {
  console.error(`未找到 Python：${pythonPath}（可用 SCOPE_PYTHON 指定）`);
  process.exit(2);
}
if (!fs.existsSync(path.join(repoRoot, 'frontend', 'dist', 'index.html'))) {
  console.error('未找到 frontend/dist/index.html，请先执行 npm run build。');
  process.exit(2);
}

const rootDir = fs.mkdtempSync(path.join(os.tmpdir(), 'scope-vue-smoke-'));
const homeDir = path.join(rootDir, 'home');
const workDir = path.join(rootDir, 'work');
const shotDir = path.join(rootDir, 'screenshots');
for (const dir of [homeDir, workDir, shotDir]) fs.mkdirSync(dir, { recursive: true });
const configPath = path.join(homeDir, '.digital_scope', 'config.json');

const port = await findFreePort();
const base = `http://127.0.0.1:${port}`;

let server = null;
let serverLog = '';
let browser = null;
let passed = 0;

function spawnServer() {
  const proc = spawn(
    pythonPath,
    ['-X', 'utf8', '-m', 'scope.main', '--mock', '--no-rpyc', '--host', '127.0.0.1', '--port', String(port)],
    {
      cwd: workDir,
      env: {
        ...process.env,
        USERPROFILE: homeDir,
        HOME: homeDir,
        PYTHONPATH: repoRoot,
        PYTHONUTF8: '1',
        PYTHONIOENCODING: 'utf-8',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    },
  );
  const append = (chunk) => {
    serverLog += String(chunk);
    if (serverLog.length > 200000) serverLog = serverLog.slice(-100000);
  };
  proc.stdout.setEncoding('utf8');
  proc.stderr.setEncoding('utf8');
  proc.stdout.on('data', append);
  proc.stderr.on('data', append);
  return proc;
}

async function waitBackendReady(timeout = 30000) {
  const startedAt = Date.now();
  while (Date.now() - startedAt < timeout) {
    if (server && server.exitCode !== null) {
      throw new Error(`后端提前退出（exit=${server.exitCode}）\n${serverLog.slice(-6000)}`);
    }
    try {
      const response = await fetch(`${base}/api/state`);
      if (response.ok) return;
    } catch {
      /* 尚未监听 */
    }
    await sleep(200);
  }
  throw new Error(`后端在 ${timeout}ms 内未就绪\n${serverLog.slice(-6000)}`);
}

async function stopServer() {
  const proc = server;
  server = null;
  if (!proc) return;
  await new Promise((resolve) => {
    let settled = false;
    const finish = () => {
      if (!settled) {
        settled = true;
        resolve();
      }
    };
    proc.once('exit', finish);
    try {
      proc.kill();
    } catch {
      finish();
    }
    setTimeout(() => {
      if (!settled) {
        try {
          spawnSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { stdio: 'ignore' });
        } catch {
          /* ignore */
        }
        finish();
      }
    }, 6000);
  });
}

function section(title) {
  console.log(`\n── ${title} ──`);
}

function check(condition, label, detail) {
  if (!condition) {
    const suffix = detail === undefined ? '' : `\n   实际: ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`;
    throw new Error(`断言失败: ${label}${suffix}`);
  }
  passed += 1;
  console.log(`  ✓ ${label}`);
}

async function waitFor(condition, { timeout = 15000, interval = 100, label = 'condition' } = {}) {
  const startedAt = Date.now();
  let lastError = null;
  while (Date.now() - startedAt < timeout) {
    try {
      if (await condition()) return;
    } catch (error) {
      lastError = error;
    }
    await sleep(interval);
  }
  throw new Error(`等待超时：${label}${lastError ? `（${lastError.message}）` : ''}`);
}

async function main() {
  server = spawnServer();
  await waitBackendReady();
  const initialState = await (await fetch(`${base}/api/state`)).json();
  check(initialState.device.known === true && initialState.device.state === 'stopped', '后端初始状态为 stopped（未自动应用）');
  const initialInstanceId = initialState.instance_id;

  browser = await chromium.launch({
    executablePath: browserPath,
    headless: !headed,
    args: ['--disable-gpu', '--hide-scrollbars'],
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
  });
  const page = await context.newPage();

  const requests = [];
  const wsUrls = [];
  const wsRoutes = [];
  const consoleErrors = [];
  const pageErrors = [];
  let lastWaveformMsg = null;
  let lastMeasurementMsg = null;
  // 为真时暂停把真实 waveform/measurement 转发给页面（state/error 仍转发），
  // 用于注入旧代次/旧 revision/含 null 的自定义 WS 显示消息以验证前端过滤与绘制。
  let dropDisplayToPage = false;
  let allowTransportErrors = false;
  // 测试用 route 注入的 504 会在浏览器控制台留下一条 "Failed to load resource: 504"；
  // 它来自本脚本的故障注入，不是页面/后端错误，在注入窗口内忽略。
  let allowInjectedHttpErrors = false;

  page.on('request', (request) => {
    requests.push({ method: request.method(), url: request.url(), postData: request.postData(), at: Date.now() });
  });
  // 通过 Playwright 的 WS 路由连接真实后端：正常时原样转发；测试注入窗口内按需丢弃/注入显示消息。
  await page.routeWebSocket(/\/api\/stream/, (ws) => {
    wsUrls.push(ws.url());
    let server;
    try {
      server = ws.connectToServer();
    } catch {
      try {
        ws.close({ code: 1011, reason: 'connect failed' });
      } catch {
        /* ignore */
      }
      return;
    }
    wsRoutes.push({ client: ws, server, url: ws.url() });
    server.onMessage((message) => {
      let forward = true;
      try {
        const text = typeof message === 'string' ? message : message.toString('utf8');
        const parsed = JSON.parse(text);
        if (parsed && parsed.type === 'waveform') {
          lastWaveformMsg = parsed;
          if (dropDisplayToPage) forward = false;
        } else if (parsed && parsed.type === 'measurement') {
          lastMeasurementMsg = parsed;
          if (dropDisplayToPage) forward = false;
        }
      } catch {
        /* 非法 JSON 原样转发，由页面忽略 */
      }
      if (forward) {
        try {
          ws.send(message);
        } catch {
          /* 页面侧已关闭 */
        }
      }
    });
  });
  page.on('console', (message) => {
    if (message.type() !== 'error') return;
    const location = message.location();
    if (location && typeof location.url === 'string' && location.url.includes('favicon')) return;
    const text = message.text();
    if (allowTransportErrors && /WebSocket|ERR_CONNECTION|Failed to load resource|net::|WebSocket connection/.test(text)) return;
    if (allowInjectedHttpErrors && /Failed to load resource.*504|504 \(Gateway Timeout\)/.test(text)) return;
    consoleErrors.push(text);
  });
  page.on('pageerror', (error) => {
    pageErrors.push(String(error));
  });

  const pathOf = (url) => {
    try {
      return new URL(url).pathname;
    } catch {
      return '';
    }
  };
  const writes = () => requests.filter((r) => r.method !== 'GET');
  const writeCount = () => writes().length;
  const getCount = (pathname) => requests.filter((r) => r.method === 'GET' && pathOf(r.url) === pathname).length;
  const writeRequestsTo = (method, pathname) =>
    requests.filter((r) => r.method === method && pathOf(r.url) === pathname);
  const waitPhase = (testId, phase, timeout = 20000) =>
    page.waitForFunction(
      ({ id, expected }) => document.querySelector(`[data-testid="${id}"]`)?.getAttribute('data-phase') === expected,
      { id: testId, expected: phase },
      { timeout },
    );
  const screenshot = async (name) => {
    await page.screenshot({ path: path.join(shotDir, name), fullPage: false });
  };

  /* ── 0. 初始 ─────────────────────────────────────────── */
  section('0. 启动只读：GET state/config，初始 STOPPED，不自动应用/不写请求');
  await page.goto(`${base}/`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="statusbar"]');
  await page.waitForFunction(() => document.querySelector('[data-testid="boot-loading"]') === null, null, { timeout: 15000 });
  await page.waitForFunction(
    () => {
      const node = document.querySelector('[data-testid="device-state"]');
      return node && node.getAttribute('data-known') === 'true' && node.getAttribute('data-state') === 'stopped';
    },
    null,
    { timeout: 15000 },
  );
  await page.waitForFunction(
    () => document.querySelector('[data-testid="connection-status"]')?.getAttribute('data-connection') === 'open',
    null,
    { timeout: 15000 },
  );
  await sleep(900);

  check(writeCount() === 0, '启动后没有任何写请求（仅 GET/WS）', writes().map((r) => `${r.method} ${r.url}`));
  check(getCount('/api/state') >= 1 && getCount('/api/config') >= 1, '启动先请求 GET /api/state 与 GET /api/config');

  const stateText = await page.getByTestId('device-state').innerText();
  check(stateText.includes('STOPPED') && stateText.includes('等待启动'), '初始设备状态显示 STOPPED · 等待启动', stateText);
  check((await page.getByTestId('device-message').innerText()).includes('等待启动'), '状态 message 来自服务端');
  check((await page.getByTestId('config-source').getAttribute('data-source')) === 'default', '无用户配置时来源显示 default');
  check((await page.getByTestId('apply-result').getAttribute('data-phase')) === 'idle', '初始 apply-result 空闲（未自动应用）');
  check((await page.getByTestId('measurement-status').getAttribute('data-phase')) === 'idle', '初始 measurement-status 空闲');
  check((await page.getByTestId('config-status').getAttribute('data-phase')) === 'idle', '初始 config-status 空闲');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v0'), '初始测量 revision 为 v0');
  check(await page.locator('[data-testid="active-measurements-empty"]').isVisible(), '初始已生效测量为空态');
  check((await page.locator('[data-testid="measurement-draft-rows"] .draft-row-group').count()) === 16, '测量草稿从默认配置回填 16 行');
  check((await page.getByTestId('measurement-tag-0').inputValue()) === 'm3', '草稿第一行 tag=m3（默认配置顺序）');
  check((await page.getByTestId('config-feedback-workers').innerText()).includes('含 1 个任务'), '默认 feedback_workers 只读展示、不自动恢复');
  check((await page.getByTestId('feedback-gap-notice').innerText()).includes('不在第一阶段'), '显示反馈/真实输出能力缺口说明');
  check((await page.getByTestId('scope-notice').innerText()).includes('真实输出'), '显示第一阶段范围说明');
  const modeNotice0 = await page.getByTestId('mode-access-notice').innerText();
  check((await page.getByTestId('mode-access-notice').getAttribute('data-mode')) === 'mock', '模拟服务的访问范围标记为模拟模式');
  check(modeNotice0.includes('当前为模拟模式') && modeNotice0.includes('不会连接真实 ART'), '模拟模式明确不会连接真实 ART', modeNotice0);
  check((await page.getByTestId('scope-notice').innerText()).includes('仅使用模拟器'), '顶部范围说明按 mock 状态显示');
  check((await page.getByTestId('scope-access-foot').innerText()).includes('当前为模拟模式'), '页脚访问范围提示按 mock 状态显示');
  const overlay0 = await page.getByTestId('waveform-overlay').innerText();
  check(overlay0.includes('STOPPED') && overlay0.includes('等待启动'), '初始波形空态明确显示 STOPPED（不推断故障）', overlay0);
  const canvasBox0 = await page.getByTestId('waveform-canvas').boundingBox();
  check(canvasBox0 && canvasBox0.width > 400 && canvasBox0.height >= 240, '波形 Canvas 已布局', canvasBox0);
  await screenshot('01-initial.png');

  /* ── 0b. 硬件/未知模式提示：不能用固定“不会访问真实设备”误导 ── */
  section('0b. 服务端 mock=false / 未知时，页面准确说明真实设备访问范围');
  for (const [mockValue, expectedMode, requiredText] of [
    [false, 'hardware', '当前为硬件模式'],
    [null, 'unknown', '尚未确认当前服务模式'],
  ]) {
    const modePage = await context.newPage();
    const modeWrites = [];
    modePage.on('request', (request) => {
      if (request.method() !== 'GET') modeWrites.push(`${request.method()} ${request.url()}`);
    });
    await modePage.route('**/api/state', async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      body.mock = mockValue;
      await route.fulfill({
        status: response.status(),
        contentType: 'application/json',
        body: JSON.stringify(body),
      });
    });
    await modePage.routeWebSocket(/\/api\/stream/, (ws) => {
      const server = ws.connectToServer();
      server.onMessage((message) => {
        try {
          const parsed = JSON.parse(typeof message === 'string' ? message : message.toString('utf8'));
          if (parsed && parsed.type === 'state' && parsed.data) parsed.data.mock = mockValue;
          ws.send(JSON.stringify(parsed));
        } catch {
          ws.send(message);
        }
      });
    });
    await modePage.goto(`${base}/`, { waitUntil: 'domcontentloaded' });
    await modePage.waitForFunction(
      (mode) => document.querySelector('[data-testid="mode-access-notice"]')?.getAttribute('data-mode') === mode,
      expectedMode,
      { timeout: 15000 },
    );
    const notice = await modePage.getByTestId('mode-access-notice').innerText();
    const foot = await modePage.getByTestId('scope-access-foot').innerText();
    const banner = await modePage.getByTestId('scope-notice').innerText();
    if (expectedMode === 'hardware') {
      check(notice.includes(requiredText) && notice.includes('会连接并配置真实 ART') && notice.includes('可能中断当前采集'),
        '硬件模式明确提示 apply 会连接真实 ART 且可能中断采集', notice);
      check(banner.includes('会访问真实 ART') && !banner.includes('硬件替身'),
        '硬件模式顶部说明不再使用“硬件替身”或模拟器口径', banner);
      check(foot.includes('当前为硬件模式') && foot.includes('会连接并配置真实 ART'),
        '硬件模式页脚访问范围提示准确', foot);
    } else {
      check(notice.includes(requiredText) && notice.includes('请勿假定本页不会访问真实 ART'),
        '模式未确认时不作“不会访问真实设备”的保证', notice);
      check(banner.includes('不假定不会访问真实 ART') && foot.includes('请勿假定本页不会访问真实 ART'),
        '未知模式顶部与页脚均保守提示', { banner, foot });
    }
    check(modeWrites.length === 0, `${expectedMode} 提示验证仅只读，未发送写请求`, modeWrites);
    await modePage.close();
  }

  /* ── 1. 设备草稿 + 504 不重试 + 真实 apply ────────────── */
  section('1. 设备草稿 → 504 未知结果不重试 → 显式 apply 成功 → 波形');
  await page.getByTestId('device-name').fill('Dev42-Smoke');
  await page.getByTestId('duration').fill('0.3');
  await page.waitForFunction(
    () => document.querySelector('[data-testid="record-length"]')?.value === '9000',
    null,
    { timeout: 5000 },
  );
  check((await page.getByTestId('device-name').inputValue()) === 'Dev42-Smoke', '设备名草稿可编辑');
  check((await page.getByTestId('sample-rate').inputValue()) === '30000', '采样率显示已加载值 30000');
  check((await page.getByTestId('record-length').inputValue()) === '9000', 'duration 0.3s 联动 record_length=9000');
  check(
    (await page.getByTestId('channels-enabled-summary').innerText()).includes('[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]'),
    'channels_enabled 由 ai_channels 同步为连续 0-based 列表',
  );
  await page.getByTestId('channel-ranges').locator('summary').click();
  check((await page.getByTestId('channel-range-0').inputValue()) === '5', '量程表保留默认 vertical_range=5');
  check((await page.getByTestId('channel-min-0').inputValue()) === '-10', '量程表补默认 min=-10');
  check((await page.getByTestId('channel-max-0').inputValue()) === '10', '量程表补默认 max=10');
  await page.getByTestId('channel-ranges').locator('summary').click();

  let interceptApplyOnce = true;
  await page.route('**/api/device/apply', async (route) => {
    if (interceptApplyOnce) {
      interceptApplyOnce = false;
      await route.fulfill({
        status: 504,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: false,
          outcome: 'unknown',
          error_code: 'wait_timeout',
          message: '烟测注入：等待设备配置回执超时（核心可能仍在执行）',
          request_id: 'req-504-smoke',
          change_id: 99,
        }),
      });
    } else {
      await route.continue();
    }
  });
  const stateGetsBeforeUnknown = getCount('/api/state');
  const postBeforeUnknown = writeRequestsTo('POST', '/api/device/apply').length;
  allowInjectedHttpErrors = true;
  await page.getByTestId('apply-device').click();
  await waitPhase('apply-result', 'unknown');
  const unknownText = await page.getByTestId('apply-result').innerText();
  check(unknownText.includes('结果未知，已重读状态'), '504 明确显示“结果未知，已重读状态”', unknownText);
  check(unknownText.includes('outcome unknown') && unknownText.includes('wait_timeout'), '504 保留 outcome=unknown 与 error_code', unknownText);
  check(unknownText.includes('req-504-smoke') && unknownText.includes('change #99'), '504 保留服务端 request_id/change_id', unknownText);
  check(unknownText.includes('未自动重试写请求'), '明示未自动重试写请求', unknownText);
  await waitFor(() => getCount('/api/state') > stateGetsBeforeUnknown, { label: '未知结果后自动 GET /api/state', timeout: 6000 });
  check(true, '未知结果后自动重读 GET /api/state');
  await sleep(1200);
  check(
    writeRequestsTo('POST', '/api/device/apply').length === postBeforeUnknown + 1,
    '504 后没有自动重试（仅 1 次 POST /api/device/apply）',
    writeRequestsTo('POST', '/api/device/apply').length,
  );
  check((await page.getByTestId('device-state').getAttribute('data-state')) === 'stopped', '504 后设备仍 STOPPED，草稿未生效');
  check((await page.getByTestId('device-draft-state').innerText()).includes('尚未在本页应用'), '504 后草稿未标记为已应用');
  await screenshot('02-device-unknown.png');
  await page.unroute('**/api/device/apply');
  allowInjectedHttpErrors = false;

  const stateGetsBeforeApply = getCount('/api/state');
  await page.getByTestId('apply-device').click();
  await waitPhase('apply-result', 'applied', 25000);
  const appliedText = await page.getByTestId('apply-result').innerText();
  check(appliedText.includes('已应用成功') && appliedText.includes('outcome applied'), '真实 apply 回执 ok+applied 显示已应用', appliedText);
  check(appliedText.includes('请求 #') && appliedText.includes('change #'), '显示服务端请求编号与 change id', appliedText);
  await page.waitForFunction(
    () => ['simulating', 'healthy'].includes(document.querySelector('[data-testid="device-state"]')?.getAttribute('data-state')),
    null,
    { timeout: 10000 },
  );
  check(getCount('/api/state') > stateGetsBeforeApply, '收到完成回执后重读 GET /api/state');
  const stateAfterApply = await (await fetch(`${base}/api/state`)).json();
  check(stateAfterApply.device.state === 'simulating' && stateAfterApply.device.config_revision === 1, '后端权威状态为 simulating 且配置版本 1', {
    state: stateAfterApply.device.state,
    config_revision: stateAfterApply.device.config_revision,
  });
  const activeSummary = await page.getByTestId('active-device-config').innerText();
  check(
    activeSummary.includes('模拟器') &&
      activeSummary.includes('ai0:15') &&
      activeSummary.includes('9000') &&
      activeSummary.includes('0.3 s') &&
      activeSummary.includes('连续'),
    '已生效设备摘要刷新为 模拟器 / ai0:15 / 9000 点 / 0.3 s / 连续（mock 摘要由核心生成）',
    activeSummary,
  );
  check(activeSummary.includes('模拟器') && !activeSummary.includes('Dev42-Smoke'), '已生效摘要与草稿设备名分离（mock 显示“模拟器”）');
  check((await page.getByTestId('config-revision').innerText()) === 'v1', '状态栏配置版本 v1');
  const deviceGeneration = Number(await page.getByTestId('device-generation').innerText());
  check(Number.isInteger(deviceGeneration) && deviceGeneration > 0, '状态栏显示设备代次（>0）', deviceGeneration);
  check((await page.getByTestId('device-name').inputValue()) === 'Dev42-Smoke', '应用成功后状态推送未覆盖设备名草稿');
  check((await page.getByTestId('duration').inputValue()) === '0.3', '应用成功后未覆盖 duration 草稿');
  check((await page.getByTestId('device-draft-state').innerText()).includes('一致'), '应用成功后草稿标记为与上次成功应用一致');

  // 请求载荷：完整 7+10 字段，无额外字段
  const applyRequests = writeRequestsTo('POST', '/api/device/apply');
  const applyBody = JSON.parse(applyRequests.at(-1).postData);
  const expectedArtKeys = ['ai_channels', 'device_name', 'read_timeout', 'terminal_config', 'trigger_level', 'trigger_slope', 'trigger_source'];
  const expectedCfgKeys = [
    'acquisition_mode',
    'channel_max_vals',
    'channel_min_vals',
    'channels_enabled',
    'record_length',
    'sample_rate',
    'trigger_level',
    'trigger_slope',
    'trigger_source',
    'vertical_ranges',
  ];
  check(Object.keys(applyBody).sort().join(',') === 'art_params,device_config', 'apply 请求体仅 art_params + device_config');
  check(JSON.stringify(Object.keys(applyBody.art_params).sort()) === JSON.stringify(expectedArtKeys), 'art_params 恰好 7 个精确字段', Object.keys(applyBody.art_params));
  check(JSON.stringify(Object.keys(applyBody.device_config).sort()) === JSON.stringify(expectedCfgKeys), 'device_config 恰好 10 个精确字段', Object.keys(applyBody.device_config));
  check(JSON.stringify(applyBody.device_config.channels_enabled) === JSON.stringify([...Array(16).keys()]), 'apply 携带连续 0-based channels_enabled');
  check(applyBody.device_config.sample_rate === 30000 && applyBody.device_config.record_length === 9000, 'apply 携带采样率 30000 / record_length 9000');
  check(
    applyBody.device_config.vertical_ranges.length >= 16 &&
      applyBody.device_config.channel_min_vals.length >= 16 &&
      applyBody.device_config.channel_max_vals.length >= 16,
    'apply 量程数组按 16 通道补齐',
  );
  check(applyBody.art_params.device_name === 'Dev42-Smoke' && applyBody.art_params.ai_channels === 'ai0:15', 'apply art_params 来自当前草稿');
  check(!('duration' in applyBody) && !('duration' in applyBody.device_config), 'apply 不携带 duration（仅配置保存写回）');

  // 波形到达
  await page.waitForFunction(
    () => {
      const meta = document.querySelector('[data-testid="waveform-meta"]');
      return !!(meta && meta.querySelector('[data-meta="generation"]') && meta.querySelector('[data-meta="frame"]'));
    },
    null,
    { timeout: 15000 },
  );
  await page.waitForFunction(
    () => (document.querySelector('[data-testid="waveform-legend-0"] .legend-value')?.textContent || '').trim().endsWith('V'),
    null,
    { timeout: 15000 },
  );
  await sleep(400);
  const waveMeta = await page.getByTestId('waveform-meta').innerText();
  check(waveMeta.includes('模拟器') && waveMeta.includes('来源') && waveMeta.includes('采样率'), '波形元数据含来源/采样率', waveMeta);
  check((await page.getByTestId('waveform-overlay').count()) === 0, '收到当前代次波形后空态遮罩消失');
  const metaGeneration = await page.locator('[data-testid="waveform-meta"] [data-meta="generation"] .meta-val').innerText();
  check(Number(metaGeneration) === deviceGeneration, '波形代次与当前设备代次匹配', { metaGeneration, deviceGeneration });
  const metaFrame = await page.locator('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val').innerText();
  check(/^#\d+/.test(metaFrame.trim()), '波形显示帧号', metaFrame);
  const frameNo1 = Number(metaFrame.replace('#', ''));
  await sleep(700);
  const metaFrame2 = await page.locator('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val').innerText();
  check(Number(metaFrame2.replace('#', '')) > frameNo1, '波形帧号持续推进（约 10 Hz）', { frameNo1, metaFrame2 });
  const metaPoints = await page.locator('[data-testid="waveform-meta"] [data-meta="points"] .meta-val').innerText();
  check(/\d+ 显示点 \/ 原帧 9000 点/.test(metaPoints), '波形显示点数与原帧点数', metaPoints);
  const canvasPixels = await page.evaluate(() => {
    const canvas = document.querySelector('[data-testid="waveform-canvas"]');
    if (!canvas) return null;
    const ctx = canvas.getContext('2d');
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    let nonBackground = 0;
    for (let i = 0; i < data.length; i += 4 * 53) {
      if (data[i] > 70 || data[i + 1] > 70 || data[i + 2] > 90) nonBackground += 1;
    }
    return { width: canvas.width, height: canvas.height, nonBackground };
  });
  check(canvasPixels && canvasPixels.nonBackground > 30, 'Canvas 实际绘制非背景像素（波形/坐标轴/文字）', canvasPixels);
  const legendNames = await page.locator('[data-testid="waveform-legend"] .legend-name').allInnerTexts();
  check(JSON.stringify(legendNames) === JSON.stringify(['CH1', 'CH2', 'CH3', 'CH4']), '默认图例为 CH1–CH4', legendNames);
  const legendValue0 = await page.locator('[data-testid="waveform-legend-0"] .legend-value').innerText();
  check(/V$/.test(legendValue0.trim()), '图例显示通道最近有限值', legendValue0);
  await screenshot('03-device-applied.png');

  /* ── 2. 通道选择 / WS 重连 ────────────────────────────── */
  section('2. 可见通道选择（最多 4 路）→ 重连 WS channels=...');
  const wsBefore = wsUrls.length;
  await page.getByTestId('channel-toggle-3').uncheck();
  await waitFor(() => wsUrls.length > wsBefore, { label: '取消 CH4 后重连 WS', timeout: 8000 });
  await page.getByTestId('channel-toggle-4').check();
  await waitFor(
    () => {
      const url = decodeURIComponent(wsUrls.at(-1) || '');
      return url.includes('channels=0,1,2,4');
    },
    { label: '选择 CH5 后 WS channels=0,1,2,4', timeout: 8000 },
  );
  const latestWs = new URL(wsUrls.at(-1));
  check(latestWs.pathname === '/api/stream', 'WS 使用同源 /api/stream', latestWs.pathname);
  check(latestWs.searchParams.get('channels') === '0,1,2,4', 'WS channels 查询参数随选择更新');
  check(latestWs.searchParams.get('points') === '1000' && latestWs.searchParams.get('hz') === '10', 'WS 携带 points=1000&hz=10');
  check((await page.getByTestId('channel-toggle-3').isChecked()) === false, 'CH4 已取消选择');
  check((await page.getByTestId('channel-toggle-4').isChecked()) === true, 'CH5 已选择');
  check(await page.getByTestId('channel-toggle-5').isDisabled(), '已选 4 路后未选通道禁用（上限 4）');
  await page.waitForFunction(
    () => {
      const items = [...document.querySelectorAll('[data-testid="waveform-legend"] .legend-item')];
      const names = items.map((el) => el.querySelector('.legend-name')?.textContent?.trim());
      const value = document.querySelector('[data-testid="waveform-legend-4"] .legend-value')?.textContent?.trim() || '';
      return names.length === 4 && names.includes('CH5') && value.endsWith('V');
    },
    null,
    { timeout: 15000 },
  );
  const legendNames2 = await page.locator('[data-testid="waveform-legend"] .legend-name').allInnerTexts();
  check(JSON.stringify(legendNames2) === JSON.stringify(['CH1', 'CH2', 'CH3', 'CH5']), '重连后图例与所选通道一致', legendNames2);
  check((await page.getByTestId('waveform-overlay').count()) === 0, '重连后收到匹配当前代次波形');
  check(Number(await page.getByTestId('device-generation').innerText()) === deviceGeneration, '切换通道未重建设备、代次不变');
  const metaGeneration2 = await page.locator('[data-testid="waveform-meta"] [data-meta="generation"] .meta-val').innerText();
  check(Number(metaGeneration2) === deviceGeneration, '重连后波形代次仍匹配当前设备代次');
  await screenshot('04-channels.png');

  /* ── 2b. 同实例短时断连：重连提示 → 自动重连恢复 → 波形继续 ── */
  section('2b. 同实例短时断连 → 重连提示 → 自动重连恢复（不重放写命令、不沿用旧显示）');
  const wsBeforeDrop = wsUrls.length;
  const writesBeforeDrop = writeCount();
  const generationBeforeDrop = await page.getByTestId('device-generation').innerText();
  allowTransportErrors = true;
  // 通过测试侧 WS 路由关闭页面侧连接（模拟同实例链路瞬断；服务端保持运行、令牌不变）。
  await wsRoutes.at(-1).client.close({ code: 1011, reason: 'simulated transient drop' });
  await page.waitForFunction(
    () => document.querySelector('[data-testid="connection-status"]')?.getAttribute('data-connection') === 'reconnecting',
    null,
    { timeout: 8000 },
  );
  const offlineOverlay = await page.getByTestId('waveform-overlay').innerText();
  check(/连接断开|正在重连/.test(offlineOverlay), '短时断连时波形区显示重连提示（不推断设备故障）', offlineOverlay);
  check((await page.getByTestId('connection-status').innerText()).includes('重连中'), '断连时状态栏连接状态为重连中');
  check((await page.locator('[data-testid="waveform-canvas"]').count()) === 1, '断连时画布保留，旧波形不冒充实时数据');
  await page.waitForFunction(
    () => document.querySelector('[data-testid="connection-status"]')?.getAttribute('data-connection') === 'open',
    null,
    { timeout: 20000 },
  );
  check(wsUrls.length > wsBeforeDrop, '断连后自动建立新的 WS 连接');
  await page.waitForFunction(
    () => {
      const meta = document.querySelector('[data-testid="waveform-meta"] [data-meta="generation"] .meta-val');
      const generation = Number(document.querySelector('[data-testid="device-generation"]')?.textContent);
      return !!meta && Number(meta.textContent) === generation;
    },
    null,
    { timeout: 15000 },
  );
  await sleep(300);
  check((await page.getByTestId('waveform-overlay').count()) === 0, '自动重连后恢复匹配当前代次的波形，遮罩消失');
  check((await page.getByTestId('device-generation').innerText()) === generationBeforeDrop, '重连读取实际状态后代次仍与断连前一致');
  check(writeCount() === writesBeforeDrop, '断连与自动重连过程不发送/重放任何写请求');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v0'), '重连后 measurement revision 仍为 v0（实际状态）');
  allowTransportErrors = false;
  await screenshot('04b-reconnected.png');

  /* ── 2c. 显示过滤：旧代次/旧来源波形不显示；null 值断线不补 0 ── */
  section('2c. 显示过滤：旧代次/非当前来源 waveform 被忽略；null 值断线不补 0');
  await waitFor(() => lastWaveformMsg !== null, { label: '捕获真实 waveform 消息', timeout: 10000 });
  const writesBeforeInject = writeCount();
  const generationForFilter = Number(await page.getByTestId('device-generation').innerText());
  dropDisplayToPage = true;
  // 保持真实波形不转发 >2.5s：连接仍 open 且设备仍报告采集状态时，应提示“帧已陈旧”，
  // 而不是判故障或把无新帧解释成空闲。
  await sleep(3200);
  const staleNoteLocator = page.locator('[data-testid="waveform-stale-note"]');
  check(await staleNoteLocator.isVisible(), '连接正常但波形帧龄超过阈值时显示帧陈旧提示');
  const staleNoteText = await staleNoteLocator.innerText();
  check(
    staleNoteText.includes('陈旧') && staleNoteText.includes('等待触发') && staleNoteText.includes('链路缓慢'),
    '慢/无新帧提示说明可能等待触发或链路缓慢，不推断设备故障',
    staleNoteText,
  );
  check((await page.getByTestId('waveform-overlay').count()) === 0, '已有最近一帧且设备状态正常时不以故障遮罩覆盖画布');
  const frozenFrame = (await page.locator('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val').innerText()).trim();
  const frozenLegend0 = (await page.locator('[data-testid="waveform-legend-0"] .legend-value').innerText()).trim();
  const baseWave = JSON.parse(JSON.stringify(lastWaveformMsg.data));
  const injectRoute = wsRoutes.at(-1);
  const injectDisplay = (type, data) => injectRoute.client.send(JSON.stringify({ type, data }));

  // 1) 旧设备代次 waveform（值全改为 42 V 以便识别是否被误画）
  const staleWave = JSON.parse(JSON.stringify(baseWave));
  staleWave.device_generation = generationForFilter + 9;
  staleWave.sequence_num = 900001;
  staleWave.channels = staleWave.channels.map((ch) => ({ channel: ch.channel, values: ch.values.map(() => 42) }));
  injectDisplay('waveform', staleWave);
  await sleep(450);
  const frameAfterStale = (await page.locator('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val').innerText()).trim();
  const legendAfterStale = (await page.locator('[data-testid="waveform-legend-0"] .legend-value').innerText()).trim();
  check(
    frameAfterStale === frozenFrame && legendAfterStale === frozenLegend0,
    '旧设备代次的 waveform 被忽略（帧号/图例值未变）',
    { frozenFrame, frameAfterStale, frozenLegend0, legendAfterStale },
  );

  // 2) 代次相同但来源非当前 device.source 的 waveform
  const wrongSourceWave = JSON.parse(JSON.stringify(baseWave));
  wrongSourceWave.source = baseWave.source === 'art' ? 'simulator' : 'art';
  wrongSourceWave.sequence_num = 900002;
  wrongSourceWave.channels = wrongSourceWave.channels.map((ch) => ({ channel: ch.channel, values: ch.values.map(() => 43) }));
  injectDisplay('waveform', wrongSourceWave);
  await sleep(350);
  const frameAfterWrongSource = (await page.locator('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val').innerText()).trim();
  const legendAfterWrongSource = (await page.locator('[data-testid="waveform-legend-0"] .legend-value').innerText()).trim();
  check(
    frameAfterWrongSource === frozenFrame && legendAfterWrongSource === frozenLegend0,
    '来源不匹配当前 device.source 的 waveform 被忽略',
    { frozenFrame, frameAfterWrongSource, frozenLegend0, legendAfterWrongSource },
  );

  // 3) 当前代次/来源、含 null 缺失值的自定义波形：null 处断线，不补 0；全 null 通道显示 —。
  const craftedWave = {
    source: baseWave.source,
    device_generation: generationForFilter,
    sequence_num: 900003,
    sample_rate: 30000,
    n_samples: 9000,
    points: 5,
    age_s: 0.05,
    time_ms: [0, 10, 20, 30, 40],
    channels: [
      { channel: 0, values: [0.5, null, 1.5, null, 2.5] },
      { channel: 1, values: [null, null, null, null, null] },
      { channel: 2, values: [1, 1, 1, 1, 1] },
      { channel: 4, values: [-2, -1, 0, 1, 2] },
    ],
  };
  injectDisplay('waveform', craftedWave);
  await page.waitForFunction(
    () => (document.querySelector('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val')?.textContent || '').trim() === '#900003',
    null,
    { timeout: 5000 },
  );
  const craftedMeta = await page.getByTestId('waveform-meta').innerText();
  check(craftedMeta.includes('5 显示点 / 原帧 9000 点'), '匹配当前代次/来源的自定义 waveform 被接受（5 个显示点）', craftedMeta);
  const ch1Value = (await page.locator('[data-testid="waveform-legend-0"] .legend-value').innerText()).trim();
  check(ch1Value === '2.5 V', 'CH1 跳过 null 取最后有限值 2.5 V（不是 0 或 42）', ch1Value);
  check((await page.locator('[data-testid="waveform-legend-0"] .legend-gap').count()) === 1, 'CH1 含 null 时图例标记“含缺失”');
  const ch2Value = (await page.locator('[data-testid="waveform-legend-1"] .legend-value').innerText()).trim();
  check(ch2Value === '—', 'CH2 全为 null 时显示 —（不替换成 0 V）', ch2Value);
  check((await page.locator('[data-testid="waveform-legend-1"] .legend-gap').count()) === 1, 'CH2 全 null 仍标记“含缺失”');
  check((await page.locator('[data-testid="waveform-legend-2"] .legend-value').innerText()).trim() === '1 V', 'CH3 有限值 1 V 正常显示');
  check((await page.locator('[data-testid="waveform-legend-4"] .legend-value').innerText()).trim() === '2 V', 'CH5 有限值 2 V 正常显示');
  const nullFramePixels = await page.evaluate(() => {
    const canvas = document.querySelector('[data-testid="waveform-canvas"]');
    if (!canvas) return null;
    const ctx = canvas.getContext('2d');
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    let nonBackground = 0;
    for (let i = 0; i < data.length; i += 4 * 53) {
      if (data[i] > 70 || data[i + 1] > 70 || data[i + 2] > 90) nonBackground += 1;
    }
    return { width: canvas.width, height: canvas.height, nonBackground };
  });
  check(nullFramePixels && nullFramePixels.nonBackground > 30, '含 null 的波形仍正常绘制坐标轴与有限段（无异常）', nullFramePixels);
  await screenshot('04c-crafted-null.png');

  // 4) 恢复真实显示流转发：下一帧真实波形替换测试注入帧。
  dropDisplayToPage = false;
  await page.waitForFunction(
    () => {
      const frame = (document.querySelector('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val')?.textContent || '').trim();
      const ch2 = (document.querySelector('[data-testid="waveform-legend-1"] .legend-value')?.textContent || '').trim();
      return frame !== '#900003' && frame.startsWith('#') && ch2.endsWith('V');
    },
    null,
    { timeout: 12000 },
  );
  check(writeCount() === writesBeforeInject, 'WS 显示注入/过滤窗口不触发任何写请求');
  check(true, '恢复真实转发后波形回到实时帧（测试注入帧被替换）');
  check((await page.locator('[data-testid="waveform-stale-note"]').count()) === 0, '恢复实时帧后帧陈旧提示消失');
  await screenshot('04d-after-craft.png');

  /* ── 3. 测量草稿 / 快照 / 读数 ─────────────────────────── */
  section('3. Mean 草稿 → 业务拒绝不伪装生效 → 完整快照提交 → 读数配对');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交更改'), '已生效为空时草稿标记未提交');
  await page.getByTestId('measurement-add').click();
  await page.waitForSelector('[data-testid="measurement-row-16"]');
  check((await page.getByTestId('measurement-tag-16').inputValue()) === 'mean1', '新增行生成唯一默认 tag mean1');
  check((await page.getByTestId('measurement-channel-16').inputValue()) === '0', '新增行默认通道取当前首个可见通道 CH1');
  check(
    (await page.getByTestId('measurement-start-16').inputValue()) === '0' && (await page.getByTestId('measurement-end-16').inputValue()) === '0',
    '新增行默认整帧窗口 0–0（end_ms=0 表示帧尾）',
  );
  await page.getByTestId('measurement-tag-16').fill('smoke_mean');
  await page.getByTestId('measurement-name-16').fill('烟测均值');
  await page.getByTestId('measurement-channel-16').selectOption('2');
  await page.getByTestId('measurement-start-16').fill('20');
  await page.getByTestId('measurement-end-16').fill('80');
  await page.getByTestId('measurement-semantic-16').fill('整窗均值烟测');
  check((await page.getByTestId('measurement-end-16').inputValue()) === '80', 'Mean 起止时间可编辑');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交更改'), '编辑草稿后不会立即生效');

  let rejectMeasurementOnce = true;
  await page.route('**/api/measurements', async (route) => {
    if (rejectMeasurementOnce && route.request().method() === 'PUT') {
      rejectMeasurementOnce = false;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: false,
          action: 'replace',
          change_id: 77,
          request_id: 'req-rejected-smoke',
          outcome: 'rejected',
          message: '烟测注入：服务端拒绝该测量快照',
          status: null,
        }),
      });
    } else {
      await route.continue();
    }
  });
  const putBeforeReject = writeRequestsTo('PUT', '/api/measurements').length;
  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'failed');
  const rejectedText = await page.getByTestId('measurement-status').innerText();
  check(rejectedText.includes('未生效') && rejectedText.includes('rejected') && rejectedText.includes('服务端拒绝该测量快照'), '业务拒绝显示未生效并保留 outcome/message', rejectedText);
  check(rejectedText.includes('req-rejected-smoke') && rejectedText.includes('change #77'), '失败回执保留 request_id/change_id', rejectedText);
  check(await page.locator('[data-testid="active-measurements-empty"]').isVisible(), '失败后已生效测量仍为空');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v0'), '失败后已生效 revision 仍为 v0');
  check((await page.getByTestId('measurement-tag-16').inputValue()) === 'smoke_mean', '失败后草稿保留未丢失');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交更改'), '失败后草稿未被标记为已生效');
  await sleep(800);
  check(
    writeRequestsTo('PUT', '/api/measurements').length === putBeforeReject + 1,
    '业务拒绝后未自动重试（PUT 仅 1 次）',
    writeRequestsTo('PUT', '/api/measurements').length,
  );
  await page.unroute('**/api/measurements');

  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'applied', 20000);
  const appliedMeasureText = await page.getByTestId('measurement-status').innerText();
  check(appliedMeasureText.includes('已应用成功') && appliedMeasureText.includes('outcome applied') && appliedMeasureText.includes('revision v1'), '提交成功显示已应用 + outcome + revision v1', appliedMeasureText);
  check(appliedMeasureText.includes('请求 #') && appliedMeasureText.includes('change #'), '测量成功回执显示服务端请求/变更编号', appliedMeasureText);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="active-measurement-smoke_mean"]') !== null,
    null,
    { timeout: 8000 },
  );
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v1'), '已生效 revision 更新为 v1');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 17, '已生效列表含完整 17 条快照', await page.locator('[data-testid="active-measurements"] tbody tr').count());
  await page.waitForFunction(
    () => document.querySelector('[data-testid="reading-smoke_mean"]')?.getAttribute('data-reading-state') === 'value',
    null,
    { timeout: 15000 },
  );
  const smokeReading = (await page.getByTestId('reading-smoke_mean').innerText()).trim();
  check(/^-?\d+(\.\d+)?(e[+-]?\d+)? V$/.test(smokeReading), '新 Mean 读数显示有限电压值', smokeReading);
  const activeRowText = await page.getByTestId('active-measurement-smoke_mean').innerText();
  check(activeRowText.includes('CH3') && activeRowText.includes('20 ms') && activeRowText.includes('80 ms') && activeRowText.includes('整窗均值烟测'), '已生效行显示通道/时间窗/semantic', activeRowText);
  const readingMeta = await page.getByTestId('reading-meta').innerText();
  check(/读数帧 #\d+/.test(readingMeta) && readingMeta.includes('代次') && readingMeta.includes('measurement revision v1'), '读数元数据含帧号/代次/revision', readingMeta);
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '成功提交后草稿与已生效一致');

  const measureRequests = writeRequestsTo('PUT', '/api/measurements');
  const successBody = JSON.parse(measureRequests.at(-1).postData);
  check(Object.keys(successBody).join(',') === 'specs' && Array.isArray(successBody.specs) && successBody.specs.length === 17, 'PUT measurements 仅 {specs}，完整 17 条快照');
  // 期望 11 个 MeasurementSpec 字段（显式列出避免遗漏）：
  const specKeys = ['tag', 'channel', 'start_ms', 'end_ms', 'feature', 'semantic', 'numerator_tag', 'denominator_tag', 'plateau_check', 'plateau_abs_v', 'plateau_rel'].sort();
  check(specKeys.length === 11 && new Set(specKeys).size === 11, '（脚本自检）MeasurementSpec 字段列表为 11 个');
  check(
    successBody.specs.every((spec) => JSON.stringify(Object.keys(spec).sort()) === JSON.stringify(specKeys)),
    '每条 spec 恰好 11 个 MeasurementSpec 字段（无 name/channel_name/未知字段）',
  );
  const smokeSpec = successBody.specs.find((spec) => spec.tag === 'smoke_mean');
  check(
    smokeSpec &&
      smokeSpec.channel === 2 &&
      smokeSpec.start_ms === 20 &&
      smokeSpec.end_ms === 80 &&
      smokeSpec.feature === 'Mean' &&
      smokeSpec.semantic === '整窗均值烟测' &&
      smokeSpec.plateau_check === false &&
      smokeSpec.plateau_abs_v === 0.01 &&
      smokeSpec.plateau_rel === 0.05 &&
      smokeSpec.numerator_tag === '' &&
      smokeSpec.denominator_tag === '',
    '新增 Mean 的字段与默认高级字段正确',
    smokeSpec,
  );
  await screenshot('05-measure-applied.png');

  // 修改已有 Mean（m3）时间窗并重新提交
  await page.getByTestId('measurement-end-0').fill('30');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交更改'), '修改已有 Mean 只改草稿');
  check((await page.getByTestId('active-measurement-m3').innerText()).includes('29 ms'), '未提交时已生效 m3 仍显示 21–29 ms');
  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'applied', 20000);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="active-measurement-revision"]')?.textContent.includes('v2'),
    null,
    { timeout: 8000 },
  );
  const m3Text = await page.getByTestId('active-measurement-m3').innerText();
  check(m3Text.includes('21 ms') && m3Text.includes('30 ms'), '已生效 m3 时间窗更新为 21–30 ms', m3Text);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="reading-m3"]')?.getAttribute('data-reading-state') === 'value',
    null,
    { timeout: 15000 },
  );
  check(true, '修改后的 m3 读数重新配对到 revision v2');
  const editBody = JSON.parse(writeRequestsTo('PUT', '/api/measurements').at(-1).postData);
  const m3Spec = editBody.specs.find((spec) => spec.tag === 'm3');
  check(m3Spec && m3Spec.end_ms === 30 && Object.keys(m3Spec).length === 11, '编辑提交的完整快照含 m3.end_ms=30 且严格 11 字段');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 17, '编辑后仍为完整 17 条快照');

  // WS 读数过滤：旧 measurement revision 不显示；只有匹配当前代次 + revision 才更新读数。
  // 通过测试侧 WS 路由注入标记值（真实后端不变），随后恢复真实转发让真实帧覆盖标记值。
  await waitFor(
    () => lastMeasurementMsg !== null && lastMeasurementMsg.data?.measurement_revision === 2,
    { label: '捕获 revision v2 的真实 measurement 消息', timeout: 10000 },
  );
  const writesBeforeReadingInject = writeCount();
  dropDisplayToPage = true;
  await sleep(350);
  const m3BeforeInject = (await page.getByTestId('reading-m3').innerText()).trim();
  const injectMeasurement = (mutate) => {
    const clone = JSON.parse(JSON.stringify(lastMeasurementMsg.data));
    mutate(clone);
    wsRoutes.at(-1).client.send(JSON.stringify({ type: 'measurement', data: clone }));
    return clone;
  };
  const staleFitted = injectMeasurement((fit) => {
    fit.measurement_revision = 1;
    fit.sequence_num = 500001;
    fit.measurements = { ...fit.measurements, m3: 12345 };
    fit.invalid_reasons = {};
  });
  await sleep(500);
  const m3AfterStale = (await page.getByTestId('reading-m3').innerText()).trim();
  check(
    m3AfterStale !== '12345 V' &&
      /^-?\d+(\.\d+)?(e[+-]?\d+)? V$/.test(m3AfterStale) &&
      (await page.locator('[data-testid="reading-m3"]').getAttribute('data-reading-state')) === 'value',
    '旧 measurement revision 的读数被忽略（m3 不显示注入的 12345 V，仍为真实读数）',
    { m3BeforeInject, m3AfterStale, staleRevision: staleFitted.measurement_revision },
  );
  injectMeasurement((fit) => {
    fit.measurement_revision = 2;
    fit.sequence_num = 500002;
    fit.measurements = { ...fit.measurements, m3: 12345 };
    fit.invalid_reasons = {};
  });
  await page.waitForFunction(
    () => (document.querySelector('[data-testid="reading-m3"]')?.textContent || '').trim() === '12345 V',
    null,
    { timeout: 5000 },
  );
  check(true, '匹配代次 + 当前 revision 的读数可更新 m3 显示（注入标记值 12345 V）');
  await screenshot('05b-reading-revision-match.png');
  dropDisplayToPage = false;
  await page.waitForFunction(
    () => {
      const text = (document.querySelector('[data-testid="reading-m3"]')?.textContent || '').trim();
      return text.endsWith('V') && text !== '12345 V';
    },
    null,
    { timeout: 10000 },
  );
  check(writeCount() === writesBeforeReadingInject, 'WS 读数注入/过滤窗口不触发任何写请求');
  check(true, '恢复真实读数后标记值被当前 revision v2 的真实读数替换');

  // 草稿校验：重复 tag 阻止提交且不伪装生效
  await page.getByTestId('measurement-tag-16').fill('m3');
  await page.waitForSelector('[data-testid="measurement-validation"]');
  check((await page.getByTestId('measurement-validation').innerText()).includes('tag 重复'), '重复 tag 显示草稿校验错误');
  check(await page.getByTestId('measurement-submit').isDisabled(), '草稿校验错误时提交按钮禁用');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v2'), '校验错误不改变已生效 revision');
  await page.getByTestId('measurement-tag-16').fill('smoke_mean');
  await page.waitForFunction(() => !document.querySelector('[data-testid="measurement-submit"]')?.disabled, null, { timeout: 5000 });
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '修正重复 tag 后草稿重新与已生效一致');

  // 清空草稿（仅本地）→ 提交空数组清空已生效
  const putBeforeClear = writeRequestsTo('PUT', '/api/measurements').length;
  await page.getByTestId('measurement-clear').click();
  await page.waitForSelector('[data-testid="measurement-draft-empty"]');
  check((await page.locator('[data-testid="measurement-draft-rows"] .draft-row-group').count()) === 0, '清空只清本地草稿行');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 17, '清空草稿后已生效列表仍为 17 条');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v2'), '清空草稿不改变已生效 revision');
  await sleep(500);
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeClear, '清空草稿不发送写请求');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交更改'), '清空草稿后标记为未提交更改');
  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'applied', 20000);
  await page.waitForSelector('[data-testid="active-measurements-empty"]');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v3'), '空快照提交后 revision v3 且已生效列表清空');
  const emptyBody = JSON.parse(writeRequestsTo('PUT', '/api/measurements').at(-1).postData);
  check(Array.isArray(emptyBody.specs) && emptyBody.specs.length === 0, '空快照 specs=[] 可清空已生效测量');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '清空提交后草稿与已生效一致（均为空）');

  // 再新增一条 Mean，作为保存/回读的草稿
  await page.getByTestId('measurement-add').click();
  await page.waitForSelector('[data-testid="measurement-row-0"]');
  check((await page.getByTestId('measurement-tag-0').inputValue()) === 'mean1', '清空草稿后新增行默认 tag=mean1');
  await page.getByTestId('measurement-tag-0').fill('smoke_mean2');
  await page.getByTestId('measurement-name-0').fill('烟测整帧');
  await page.getByTestId('measurement-channel-0').selectOption('1');
  await page.getByTestId('measurement-start-0').fill('10');
  await page.getByTestId('measurement-end-0').fill('40');
  await page.getByTestId('measurement-semantic-0').fill('整帧均值');
  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'applied', 20000);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="active-measurement-revision"]')?.textContent.includes('v4'),
    null,
    { timeout: 8000 },
  );
  await page.waitForFunction(
    () => document.querySelector('[data-testid="reading-smoke_mean2"]')?.getAttribute('data-reading-state') === 'value',
    null,
    { timeout: 15000 },
  );
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '重新新增的 Mean 成为唯一已生效测量');
  check((await page.getByTestId('active-measurement-smoke_mean2').innerText()).includes('CH2'), '新 Mean 通道 CH2 生效');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '新增 Mean 提交后草稿与已生效一致');

  // 单行删除：只改草稿，不立即影响已生效列表。
  await page.getByTestId('measurement-add').click();
  await page.waitForSelector('[data-testid="measurement-row-1"]');
  check((await page.getByTestId('measurement-tag-1').inputValue()) === 'mean1', '再次新增行生成唯一默认 tag=mean1');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交更改'), '新增第二行后草稿标记为未提交更改');
  await page.getByTestId('measurement-delete-1').click();
  await page.waitForFunction(() => document.querySelectorAll('[data-testid="measurement-row-1"]').length === 0, null, { timeout: 5000 });
  check((await page.locator('[data-testid="measurement-draft-rows"] .draft-row-group').count()) === 1, '单行删除只移除对应草稿行');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '删除草稿行不影响当前已生效列表');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '删除多余草稿行后重新与已生效一致');

  /* ── 4. 配置保存/回读/保留语义 ─────────────────────────── */
  section('4. 配置草稿保存 / 回读 / 未知字段 / feedback_workers 语义');
  check(!fs.existsSync(configPath), '保存前临时 HOME 下没有用户配置文件（GET 不写文件）');
  await page.getByTestId('config-save').click();
  await waitPhase('config-status', 'saved', 15000);
  const savedText = await page.getByTestId('config-status').innerText();
  check(savedText.includes('草稿已保存') && savedText.includes('未应用'), '保存成功提示草稿已保存且明确未应用', savedText);
  check(savedText.includes('未应用到设备、测量或反馈'), '保存提示明确不宣称已生效', savedText);
  check((await page.getByTestId('config-source').getAttribute('data-source')) === 'user', '保存后配置来源显示 user');
  check(fs.existsSync(configPath), '用户配置写入临时 HOME（未触碰真实 ~/.digital_scope）');
  const projectDefault = JSON.parse(fs.readFileSync(path.join(repoRoot, 'config', 'default_config.json'), 'utf8'));
  const saved = JSON.parse(fs.readFileSync(configPath, 'utf8'));
  check(JSON.stringify(saved.channels) === JSON.stringify(projectDefault.channels), '配置 channels 原样保留');
  check(
    JSON.stringify(Object.keys(saved.device).sort()) === JSON.stringify(['config', 'duration', 'params']) &&
      Object.keys(saved.device.params).length === 7 &&
      Object.keys(saved.device.config).length === 10,
    'device 写回旧格式 {params,config,duration} 且为 7+10 完整字段',
    { deviceKeys: Object.keys(saved.device), params: Object.keys(saved.device.params), config: Object.keys(saved.device.config) },
  );
  check(saved.device.params.device_name === 'Dev42-Smoke' && saved.device.duration === 0.3 && saved.device.config.record_length === 9000, 'device 草稿值（名称/时长/记录长度）写入正确');
  check(
    JSON.stringify(saved.device.config.vertical_ranges.slice(0, 4)) === JSON.stringify([5, 5, 5, 5]) &&
      saved.device.config.vertical_ranges.length === 16 &&
      saved.device.config.channel_min_vals.length === 16 &&
      saved.device.config.channel_max_vals.length === 16,
    '原 vertical_ranges 保留并按 16 通道补齐 min/max',
  );
  check(JSON.stringify(saved.feedback_workers) === JSON.stringify(projectDefault.feedback_workers), 'feedback_workers 原样保留（1 个任务，未自动恢复）');
  check(Array.isArray(saved.measurements) && saved.measurements.length === 1, 'measurements 草稿写回 1 条');
  const savedRow = saved.measurements[0];
  check(
    savedRow.tag === 'smoke_mean2' &&
      savedRow.name === '烟测整帧' &&
      savedRow.channel === 1 &&
      savedRow.channel_name === 'CH2' &&
      savedRow.feature === 'Mean' &&
      savedRow.start_ms === 10 &&
      savedRow.end_ms === 40 &&
      savedRow.semantic === '整帧均值',
    '测量草稿写回保留 name/channel_name/semantic 与字段',
    savedRow,
  );
  const configPutBody = JSON.parse(writeRequestsTo('PUT', '/api/config').at(-1).postData);
  check(JSON.stringify(Object.keys(configPutBody)) === JSON.stringify(['config']), 'PUT /api/config 请求体仅 {config}');
  check(JSON.stringify(configPutBody.config.feedback_workers) === JSON.stringify(projectDefault.feedback_workers), '保存请求保留未编辑 feedback_workers');

  // 重新读取：只回填草稿，不应用、不写
  const revisionBeforeReload = await page.getByTestId('active-measurement-revision').innerText();
  const generationBeforeReload = await page.getByTestId('device-generation').innerText();
  const writesBeforeReload = writeCount();
  await page.getByTestId('config-reload').click();
  await waitPhase('config-status', 'reloaded', 15000);
  const reloadText = await page.getByTestId('config-status').innerText();
  check(reloadText.includes('已重新读取') && reloadText.includes('未自动应用'), '重新读取提示只回填草稿、未自动应用', reloadText);
  check(writeCount() === writesBeforeReload, '重新读取不发送任何写请求');
  check(
    (await page.getByTestId('device-generation').innerText()) === generationBeforeReload &&
      (await page.getByTestId('active-measurement-revision').innerText()) === revisionBeforeReload,
    '重新读取不改变当前已生效设备代次/测量 revision',
  );
  check((await page.getByTestId('device-name').inputValue()) === 'Dev42-Smoke' && (await page.getByTestId('measurement-tag-0').inputValue()) === 'smoke_mean2', '重新读取回填设备/测量草稿');

  // 外部修改临时用户配置：未知字段 + 显式 feedback_workers=[]
  saved.x_unknown_top = { keep: [1, 2, 3], nested: { note: '原样保留' } };
  saved.device.params.x_note = 'keep-param';
  saved.device.config.x_extra_cfg = 42;
  saved.measurements[0].x_row_note = 'row-keep';
  saved.feedback_workers = [];
  fs.writeFileSync(configPath, JSON.stringify(saved, null, 2), 'utf8');
  // 注意：此前 phase 已是 reloaded，不能用 data-phase 判断本次读取完成；
  // 等待新的 GET /api/config 完成且界面已回填 显式 []。
  const configGetsBeforeExternalReload = getCount('/api/config');
  await page.getByTestId('config-reload').click();
  await waitFor(() => getCount('/api/config') > configGetsBeforeExternalReload, {
    label: '外部修改后重新读取 GET /api/config',
    timeout: 8000,
  });
  await page.waitForFunction(
    () => (document.querySelector('[data-testid="config-feedback-workers"]')?.textContent || '').includes('显式 []'),
    null,
    { timeout: 8000 },
  );
  check((await page.getByTestId('config-source').getAttribute('data-source')) === 'user', '回读仍为 user 来源');
  const feedbackText = await page.getByTestId('config-feedback-workers').innerText();
  check(feedbackText.includes('显式 []') && feedbackText.includes('原样保留为空'), '回读显示 feedback_workers 显式 [] 原样保留', feedbackText);
  check((await page.getByTestId('config-extra-keys').innerText()).includes('x_unknown_top'), '未知顶层字段 x_unknown_top 被识别');
  check((await page.getByTestId('config-top-keys-list').innerText()).includes('x_unknown_top'), '配置列表包含未知顶层键');
  check((await page.getByTestId('measurement-tag-0').inputValue()) === 'smoke_mean2', '外部修改后的用户配置仍能回填草稿');
  const writesBeforeResave = writeCount();
  await page.getByTestId('config-save').click();
  await waitPhase('config-status', 'saved', 15000);
  check(writeCount() === writesBeforeResave + 1, '再次保存仅发送一次 PUT /api/config');
  const saved2 = JSON.parse(fs.readFileSync(configPath, 'utf8'));
  check(JSON.stringify(saved2.x_unknown_top) === JSON.stringify(saved.x_unknown_top), '未知顶层字段原样保留');
  check(saved2.device.params.x_note === 'keep-param' && saved2.device.config.x_extra_cfg === 42, 'device.params/config 未知字段原样保留');
  check(saved2.measurements[0].x_row_note === 'row-keep' && saved2.measurements[0].channel_name === 'CH2', 'measurement 行未知字段与显示字段同时保留');
  check(Array.isArray(saved2.feedback_workers) && saved2.feedback_workers.length === 0, '显式 [] 保存后仍为空列表（未恢复默认任务）');
  await screenshot('06-config-saved.png');

  /* ── 5. 重启新实例 → 刷新回读 → 显式应用/提交 ──────────── */
  section('5. 停止服务 → 断连提示 → 新实例 → 刷新回读草稿且不自动应用 → 显式应用/提交');
  allowTransportErrors = true;
  await stopServer();
  await waitFor(
    async () => {
      try {
        await fetch(`${base}/api/state`);
        return false;
      } catch {
        return true;
      }
    },
    { label: '旧服务已停止', timeout: 8000 },
  );
  // 旧页面在服务停止后立即显示断连/重连提示（此时尚未刷新）。
  await page.waitForFunction(
    () => document.querySelector('[data-testid="connection-status"]')?.getAttribute('data-connection') === 'reconnecting',
    null,
    { timeout: 8000 },
  );
  const reconnectOverlayText = await page.getByTestId('waveform-overlay').innerText();
  check(/连接断开|正在重连/.test(reconnectOverlayText), 'WS 断连时波形区显示重连提示（不推断为设备故障）', reconnectOverlayText);
  check(
    (await page.getByTestId('connection-status').innerText()).includes('重连中'),
    '状态栏连接状态显示重连中',
  );
  // 注意：每个 Python Web 实例使用新的随机会话令牌；旧页面的 cookie 对新实例无效，
  // WS 自动重连会得到 403（这是认证契约，不是产品缺陷），因此跨服务重启后必须刷新页面
  // 让 GET / 重新下发 scope_session。同实例内的短时断网自动重连已在 2b 节验证。
  server = spawnServer();
  await waitBackendReady();
  const state2 = await (await fetch(`${base}/api/state`)).json();
  const config2 = await (await fetch(`${base}/api/config`)).json();
  check(state2.instance_id !== initialInstanceId && state2.device.known === true && state2.device.state === 'stopped', '新实例初始 STOPPED 且 instance_id 更新', {
    old: initialInstanceId,
    next: state2.instance_id,
    state: state2.device.state,
  });
  check(state2.measurement.revision === 0 && state2.measurement.specs.length === 0, '新实例测量 revision=0 / specs 为空（无旧运行态恢复）');
  check(
    config2.source === 'user' && config2.config.measurements.length === 1 && config2.config.measurements[0].tag === 'smoke_mean2' && config2.config.feedback_workers.length === 0,
    '新实例 GET /api/config 回读用户草稿、未知字段与空 feedback_workers',
  );

  const writesBeforeReload2 = writeCount();
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="statusbar"]');
  await page.waitForFunction(() => document.querySelector('[data-testid="boot-loading"]') === null, null, { timeout: 15000 });
  await page.waitForFunction(
    () => {
      const node = document.querySelector('[data-testid="device-state"]');
      return node && node.getAttribute('data-known') === 'true' && node.getAttribute('data-state') === 'stopped';
    },
    null,
    { timeout: 15000 },
  );
  await page.waitForFunction(
    () => document.querySelector('[data-testid="connection-status"]')?.getAttribute('data-connection') === 'open',
    null,
    { timeout: 15000 },
  );
  await sleep(900);
  allowTransportErrors = false;
  check(writeCount() === writesBeforeReload2, '重启后刷新页面不发送任何写请求（不自动应用）');
  check((await page.getByTestId('service-instance').innerText()).includes(state2.instance_id), '页面显示新服务实例 id');
  check((await page.getByTestId('config-source').getAttribute('data-source')) === 'user', '刷新后配置来源 user');
  check(
    (await page.getByTestId('device-name').inputValue()) === 'Dev42-Smoke' &&
      (await page.getByTestId('duration').inputValue()) === '0.3' &&
      (await page.getByTestId('record-length').inputValue()) === '9000',
    '刷新后设备草稿回读为已保存值（名称/时长/记录长度）',
  );
  check(
    (await page.getByTestId('measurement-tag-0').inputValue()) === 'smoke_mean2' &&
      (await page.getByTestId('measurement-name-0').inputValue()) === '烟测整帧' &&
      (await page.getByTestId('measurement-semantic-0').inputValue()) === '整帧均值',
    '刷新后测量草稿回读为已保存值',
  );
  check(await page.locator('[data-testid="active-measurements-empty"]').isVisible(), '重启刷新后已生效测量为空（未回放旧运行态）');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v0'), '重启后测量 revision 从 v0 开始');
  check((await page.getByTestId('device-state').getAttribute('data-state')) === 'stopped', '刷新后仍 STOPPED · 等待启动，未自动应用设备配置');
  check((await page.getByTestId('active-device-none').isVisible()), '重启后已生效设备摘要为空（未自动应用）');
  check((await page.getByTestId('config-feedback-workers').innerText()).includes('显式 []'), '刷新后 feedback_workers=[] 仍保留为空');
  check((await page.getByTestId('config-extra-keys').innerText()).includes('x_unknown_top'), '刷新后未知顶层字段仍显示保留');
  check((await page.getByTestId('waveform-overlay').innerText()).includes('STOPPED'), '重启刷新后波形空态为 STOPPED');
  await screenshot('07-restart-readback.png');

  // 显式应用设备 → 再显式提交测量
  await page.getByTestId('apply-device').click();
  await waitPhase('apply-result', 'applied', 25000);
  await page.waitForFunction(
    () => ['simulating', 'healthy'].includes(document.querySelector('[data-testid="device-state"]')?.getAttribute('data-state')),
    null,
    { timeout: 10000 },
  );
  await page.waitForFunction(
    () => {
      const meta = document.querySelector('[data-testid="waveform-meta"] [data-meta="generation"] .meta-val');
      const generation = Number(document.querySelector('[data-testid="device-generation"]')?.textContent);
      return !!meta && Number(meta.textContent) === generation;
    },
    null,
    { timeout: 15000 },
  );
  check((await page.getByTestId('device-state').getAttribute('data-state')) === 'simulating', '重启后显式应用设备进入 simulating');
  check(await page.locator('[data-testid="active-measurements-empty"]').isVisible(), '显式应用设备后、提交测量前已生效测量仍为空');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交更改'), '已生效为空时回读草稿待提交');
  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'applied', 20000);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="reading-smoke_mean2"]')?.getAttribute('data-reading-state') === 'value',
    null,
    { timeout: 15000 },
  );
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v1'), '重启后显式提交测量 revision v1');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '重启后提交仅生效 1 条草稿测量');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '重启后提交后草稿与已生效一致');
  const afterRestartFile = JSON.parse(fs.readFileSync(configPath, 'utf8'));
  check(
    JSON.stringify(afterRestartFile.x_unknown_top) === JSON.stringify(saved.x_unknown_top) &&
      afterRestartFile.feedback_workers.length === 0 &&
      afterRestartFile.measurements[0].x_row_note === 'row-keep',
    '重启后 apply/提交测量不改写已保存配置（未知字段/[] 仍在）',
  );
  await screenshot('08-restart-applied.png');

  /* ── 6. 响应式 / 无障碍基础 / 无控制台错误 ─────────────── */
  section('6. 响应式布局、无障碍基础、控制台错误');
  check((await page.locator('h1').count()) === 1 && (await page.locator('h2').count()) >= 5, '页面具备 h1 与各面板 h2 标题层级');
  check((await page.locator('label').count()) >= 12, '表单控件具备 label 关联', await page.locator('label').count());
  check((await page.locator('[aria-live]').count()) >= 4, '结果/状态区域具备 aria-live');
  await page.setViewportSize({ width: 390, height: 844 });
  await sleep(600);
  const overflow = await page.evaluate(() => ({ scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth }));
  check(overflow.scrollWidth <= overflow.innerWidth + 1, '390px 窄屏无页面级横向溢出', overflow);
  const mobileCanvas = await page.getByTestId('waveform-canvas').boundingBox();
  check(mobileCanvas && mobileCanvas.width > 250 && mobileCanvas.height >= 200, '窄屏下波形画布仍可用', mobileCanvas);
  await screenshot('09-mobile.png');
  check(pageErrors.length === 0, '无未捕获页面异常（pageerror）', pageErrors);
  check(consoleErrors.length === 0, '无浏览器控制台错误（忽略关闭/重启服务期间的连接日志）', consoleErrors);

  console.log(`\n全部通过：${passed} 项断言。`);
  console.log(`临时目录（截图/日志/临时配置）：${rootDir}`);
  console.log(`临时用户配置：${configPath}`);
  console.log(`后端日志：${path.join(rootDir, 'server.log')}`);
  console.log(`截图目录：${shotDir}`);
}

let failure = null;
try {
  await main();
} catch (error) {
  failure = error;
  console.error(`\n✗ 失败：${error instanceof Error ? error.stack || error.message : String(error)}`);
  try {
    if (browser) {
      const contexts = browser.contexts();
      const pages = contexts.flatMap((ctx) => ctx.pages());
      if (pages.length > 0) {
        await pages[0].screenshot({ path: path.join(shotDir, 'failure.png') }).catch(() => {});
      }
    }
  } catch {
    /* ignore */
  }
} finally {
  try {
    if (browser) await browser.close();
  } catch {
    /* ignore */
  }
  try {
    await stopServer();
  } catch {
    /* ignore */
  }
  try {
    fs.writeFileSync(path.join(rootDir, 'server.log'), serverLog, 'utf8');
  } catch {
    /* ignore */
  }
  if (failure) {
    console.error(`\n服务日志尾部（最近 5000 字符）：\n${serverLog.slice(-5000)}`);
    console.error(`\n临时目录保留于：${rootDir}${fs.existsSync(path.join(shotDir, 'failure.png')) ? `（失败截图：${path.join(shotDir, 'failure.png')}）` : ''}`);
    if (!keepTemp) {
      try {
        fs.rmSync(rootDir, { recursive: true, force: true });
      } catch {
        /* ignore */
      }
    }
    process.exitCode = 1;
  } else {
    console.log(`\n完成。临时目录${keepTemp ? '保留' : '清理'}：${rootDir}`);
  }
}
