#!/usr/bin/env node
/**
 * 第二阶段真实浏览器冒烟（可选开发工具，不属于生产构建）。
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
 *   - 使用系统临时目录作为 USERPROFILE/HOME、cwd 与 SCOPE_CONFIG_DIR：
 *       * 默认用户配置写入 <temp>/config/config.json（仓库默认是 <repo>/config/config.json）；
 *       * 硬件 journal 写入 <temp>/work/logs/hardware.jsonl；
 *       * 不读写仓库 config/config.json、仓库 logs/、真实用户 ~/.digital_scope 或项目默认配置；
 *   - 不连接真实 ART / 不发真实输出；结束后只终止本脚本启动的后端进程。
 *
 * 第二阶段覆盖：
 *   - 启动默认自动恢复（measurements + feedback_workers；device 不应用；真实目标暂停/无 sender/无输出）；
 *     只读启动无写请求、无自动 apply；restore 状态可见；
 *   - 设备通讯测试（mock 不伪成功、不改代次/配置、发送当前草稿 7+10 字段）与人工 retry（仅 `{}`、
 *     不读草稿）；通过 WS 状态注入故障 requires_attention/incident_id，验证同 incident 去重、新 incident
 *     再提示、故障区/提醒/重建日志提示、retry 只调用 `{}`；
 *   - 第一阶段关键断言保留：读只读、模式访问范围提示、504 未知不重试、显式 apply、通道重连、
 *     断连恢复、旧代次/旧 revision/来源过滤、null 断线、业务拒绝不伪装、完整快照、配置保存/回读/
 *     未知字段/显式 feedback_workers=[]、重启回读、桌面布局与无障碍、无控制台异常；
 *   - 完整测量：Vpp/Vmax/Vmin/Mean/Ratio、plateau_check/abs/rel%（提交为比例）、11 字段完整快照、
 *     校验失败不生效（重复 tag、Ratio 分子分母）、选中 vs 定位缩放、解锁拖动预览后单次提交、
 *     数字起止结束单次提交、旧 revision 过滤；
 *   - 平台告警：受控 WS 注入 plateau_quality.exceeded，验证同 tag 30s 去重（页面时钟可控）、
 *     30s 后可再次提示、旧 revision 快照不提醒、反馈 worker 保持 running、读数保持真实有限值；
 *   - 趋势：多测量有效读数累积、图例显隐、测量 revision 变化保留未变 tag / 清理改定义 tag、
 *     设备换代清空并重新累积；
 *   - 反馈真实 mock CRUD：初始恢复任务 w0 暂停原因；新增无目标测试任务 w1；PID 编辑与旧 revision
 *     冲突拒绝；目标改为回环 DAC 后核心仍暂停（mock 无输出许可）、人工 resume 确认后仍暂停且显示
 *     核心原因；target=null 移除；暂停/恢复；确认取消不发送；移除；命令回执/结果提示；
 *   - 显式配置恢复：首先测试 active 为空时新增反馈不可用；启动恢复终态；显式 restore（[] 只测量、
 *     有效批次先测量后反馈、feedback_failed 分开提示、504 unknown 不自动重试、cancelled 提示）、
 *     不应用 device/不写保存文件/旧失败批次保留原 worker；
 *   - 桌面布局与无障碍基础。
 *
 * 说明：脚本内的 504 / 业务拒绝 / 取消 / plateau / 故障 / 旧修订响应通过 Playwright route 或
 * 测试侧 WS 注入，仅影响浏览器侧，用于验证前端“失败/未知/旧快照不伪装、不过度显示、不自动重试”；
 * 真实后端闭环（启动/显式 restore、反馈 CRUD、测量提交、设备 apply/test/retry）使用未拦截请求。
 * 全部目标/配置均在临时目录；默认配置中的真实目标只保持暂停，不创建 sender、不探测、不输出。
 */
import { spawn, spawnSync } from 'node:child_process';
import { findBrowser, findFreePort } from './browser.mjs';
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
// 默认用户配置目录已改为仓库 config/：用 SCOPE_CONFIG_DIR 把它隔离到临时目录。
const configDir = path.join(rootDir, 'config');
for (const dir of [homeDir, workDir, shotDir, configDir]) fs.mkdirSync(dir, { recursive: true });
const configPath = path.join(configDir, 'config.json');

const port = await findFreePort();
const base = `http://127.0.0.1:${port}`;

let server = null;
let serverLog = '';
let browser = null;
let passed = 0;

function spawnServer() {
  const proc = spawn(
    pythonPath,
    ['-X', 'utf8', '-c', [
      'import runpy, sys',
      'from scripts.run_offline_tests import offline_guard',
      'sys.modules["artdaq"] = None',
      'sys.addaudithook(offline_guard)',
      'runpy.run_module("scope.main", run_name="__main__")',
    ].join('\n'), '--mock', '--no-rpyc', '--host', '127.0.0.1', '--port', String(port)],
    {
      cwd: workDir,
      env: {
        ...process.env,
        USERPROFILE: homeDir,
        HOME: homeDir,
        SCOPE_CONFIG_DIR: configDir,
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

/** 键顺序无关的 JSON 文本：用于比较经过后端规范化、键顺序可能不同的对象。 */
function canonicalText(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalText).join(',')}]`;
  if (value !== null && typeof value === 'object') {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonicalText(value[key])}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

async function fetchState() {
  const response = await fetch(`${base}/api/state`);
  if (!response.ok) throw new Error(`GET /api/state HTTP ${response.status}`);
  return response.json();
}

async function fetchConfig() {
  const response = await fetch(`${base}/api/config`);
  if (!response.ok) throw new Error(`GET /api/config HTTP ${response.status}`);
  return response.json();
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

/** 等待 main 默认启动恢复到达终态（只读 GET；本脚本不发送写请求）。 */
async function waitInitialRestore(timeout = 30000) {
  const startedAt = Date.now();
  let last = null;
  while (Date.now() - startedAt < timeout) {
    if (server && server.exitCode !== null) {
      throw new Error(`后端提前退出（exit=${server.exitCode}）\n${serverLog.slice(-6000)}`);
    }
    try {
      last = await fetchState();
      const restore = last.restore || {};
      const terminal = ['applied', 'failed', 'cancelled'].includes(restore.phase);
      if (terminal && last.restore && last.restore.known === true) return last;
    } catch {
      /* 尚未就绪 */
    }
    await sleep(150);
  }
  throw new Error(`启动恢复未在 ${timeout}ms 内到达终态；last=${JSON.stringify(last && last.restore)}`);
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

const SPEC_KEYS = [
  'tag', 'channel', 'start_ms', 'end_ms', 'feature', 'semantic',
  'numerator_tag', 'denominator_tag', 'plateau_check', 'plateau_abs_v', 'plateau_rel',
].sort();

function fullPid(overrides = {}) {
  return {
    preset_value: 3.3,
    kp: 0.03,
    ki: 0,
    kd: 0,
    i_limit: 0.1,
    output_limit: 0.1,
    window_size: 10,
    deadband: 0,
    max_error_ratio: 0.3,
    trend_window: 5,
    ...overrides,
  };
}

let currentRevision = 1;

async function main() {
  server = spawnServer();
  await waitBackendReady();
  const initialState = await waitInitialRestore();
  currentRevision = initialState.measurement.revision;

  check(initialState.device.known === true && initialState.device.state === 'stopped', '启动恢复后设备仍为 stopped（未自动应用 device）');
  check(initialState.device.generation === 0 && initialState.device.config_revision === 0, '启动后设备代次/配置版本为 0（不自动应用）');
  check(initialState.device.output_allowed === false, '启动后无输出许可（output_allowed=false）');
  check(initialState.restore.known === true && initialState.restore.phase === 'applied', '启动恢复到达 applied 终态', initialState.restore);
  check(initialState.restore.source === 'startup' && initialState.restore.outcome === 'applied', '恢复来源 startup / outcome applied', initialState.restore);
  check(initialState.measurement.revision === 1 && initialState.measurement.specs.length === 16, '启动恢复提交 16 条默认测量（revision v1）', {
    revision: initialState.measurement.revision, count: initialState.measurement.specs.length,
  });
  check(initialState.measurement.specs.some((spec) => spec.tag === 'smoke_none') === false, '（自检）默认配置不含烟测标签');
  const initialFeedback = initialState.feedback || {};
  check(initialFeedback.known === true && initialFeedback.total_count === 1 && initialFeedback.running_count === 0, '启动恢复 1 个真实目标反馈任务且暂停（running 0/1）', initialFeedback);
  check(Array.isArray(initialFeedback.workers) && initialFeedback.workers[0]?.worker_id === 'w0', '初始反馈任务为默认配置 w0');
  check(initialFeedback.workers[0]?.status === 'paused' && String(initialFeedback.workers[0]?.stop_reason || '').length > 0, 'w0 为 paused 且有核心原因', initialFeedback.workers?.[0]);
  check(initialState.feedback.workers[0]?.chain_type === 'ad9910', 'w0 链路为真实目标 ad9910（保持暂停）');
  check(initialState.latest_fitted === null, '启动恢复不依赖新帧（尚无 latest_fitted）');
  check(
    workDir.startsWith(os.tmpdir()) && homeDir.startsWith(os.tmpdir())
      && configDir.startsWith(os.tmpdir()) && configPath.startsWith(configDir),
    '（隔离）HOME、工作目录与默认配置目录均位于系统临时目录',
  );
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
  // 可控页面时钟：仅用于平台告警 30s 去重（Date.now），不影响 performance.now 时间轴。
  await page.addInitScript(() => {
    const realNow = Date.now.bind(Date);
    let clockOffset = 0;
    Object.defineProperty(window, '__scopeClock', {
      value: { advance(ms) { clockOffset += ms; } },
      configurable: true,
    });
    Date.now = () => realNow() + clockOffset;
  });

  const requests = [];
  const wsUrls = [];
  const wsRoutes = [];
  const consoleErrors = [];
  const pageErrors = [];
  let lastStateMsg = null;
  let lastWaveformMsg = null;
  let lastMeasurementMsg = null;
  // 页面最后收到的 measurement 消息：平台告警注入要复用与当前显示读数同一份快照，
  // 不能拿丢弃窗口里继续更新的 lastMeasurementMsg 当基线（模拟器每帧读数会变化）。
  let lastForwardedMeasurementMsg = null;
  // 为真时暂停把真实 waveform/measurement 转发给页面（state/error 仍转发），
  // 用于注入旧代次/旧 revision/含 null/平台超限的自定义 WS 显示消息以验证前端过滤、绘制与告警。
  let dropDisplayToPage = false;
  // 为真时把转发给页面的 WS state 中 latest_fitted 置空：用于确定性验证“旧读数/旧趋势不沿用到新 revision”。
  let stripStateFitted = false;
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
    let serverSide;
    try {
      serverSide = ws.connectToServer();
    } catch {
      try {
        ws.close({ code: 1011, reason: 'connect failed' });
      } catch {
        /* ignore */
      }
      return;
    }
    wsRoutes.push({ client: ws, server: serverSide, url: ws.url() });
    serverSide.onMessage((message) => {
      let forward = true;
      let outbound = message;
      try {
        const text = typeof message === 'string' ? message : message.toString('utf8');
        const parsed = JSON.parse(text);
        if (parsed && parsed.type === 'state') {
          lastStateMsg = parsed;
          if ((stripStateFitted || dropDisplayToPage) && parsed.data) {
            // 同时冻结 state.latest_fitted：只暂停 measurement 消息时，state 仍可能把
            // 新读数送进页面，令“当前显示读数保持不变/旧 revision 不沿用”断言偶发失败。
            outbound = JSON.stringify({
              ...parsed,
              data: { ...parsed.data, latest_fitted: null },
            });
          }
        } else if (parsed && parsed.type === 'waveform') {
          lastWaveformMsg = parsed;
          if (dropDisplayToPage) forward = false;
        } else if (parsed && parsed.type === 'measurement') {
          lastMeasurementMsg = parsed;
          if (dropDisplayToPage) forward = false;
          else lastForwardedMeasurementMsg = parsed;
        }
      } catch {
        /* 非法 JSON 原样转发，由页面忽略 */
      }
      if (forward) {
        try {
          ws.send(outbound);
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
  const waitActiveRevision = (rev, timeout = 15000) =>
    page.waitForFunction(
      (expected) => (document.querySelector('[data-testid="active-measurement-revision"]')?.textContent || '').includes(`v${expected}`),
      rev,
      { timeout },
    );
  const activeRevisionNumber = async () => {
    const text = await page.getByTestId('active-measurement-revision').innerText();
    const match = /v(\d+)/.exec(text);
    return match ? Number(match[1]) : NaN;
  };
  const screenshot = async (name) => {
    await page.screenshot({ path: path.join(shotDir, name), fullPage: false });
  };
  const waitAttr = (testId, attr, expected, timeout = 12000) =>
    page.waitForFunction(
      ({ id, name, value }) => document.querySelector(`[data-testid="${id}"]`)?.getAttribute(name) === value,
      { id: testId, name: attr, value: expected },
      { timeout },
    );
  const waitReadingValue = (tag, timeout = 15000) =>
    page.waitForFunction(
      (name) => document.querySelector(`[data-testid="reading-${name}"]`)?.getAttribute('data-reading-state') === 'value',
      tag,
      { timeout },
    );
  /** 直接向页面发送测试侧 WS 消息（不经过真实后端写入）。 */
  const sendDisplayToPage = (type, data) => {
    const route = wsRoutes.at(-1);
    if (!route) throw new Error('没有可用的页面 WS 路由');
    route.client.send(JSON.stringify({ type, data }));
  };
  /** 克隆最近一次真实 state 并注入浏览器（模拟服务端状态推送/故障事件）。 */
  const injectState = (mutate) => {
    if (!lastStateMsg) throw new Error('尚未捕获真实 WS state');
    const data = JSON.parse(JSON.stringify(lastStateMsg.data));
    mutate(data);
    sendDisplayToPage('state', data);
  };

  const switchTab = async (id) => {
    await page.getByTestId('tab-' + id).click();
    await waitAttr('tab-' + id, 'aria-pressed', 'true');
  };
  const openTool = async (id) => {
    if (id === 'trends') {
      await switchTab('scope');
      await page.getByTestId('open-trends').click();
    } else {
      const key = page.getByTestId('open-' + id);
      if (await key.getAttribute('aria-pressed') !== 'true') await key.click();
    }
    await page.getByTestId('tool-back').waitFor();
  };
  const clearSelection = async () => {
    const clear = page.getByTestId('measurement-selection-clear');
    if (await clear.isVisible()) await clear.click();
    await waitAttr('connection-status', 'data-connection', 'open');
  };

  /* ── 0. 初始：只读 + 启动恢复终态 ─────────────────────── */
  section('0. 启动只读：GET state/config/feedback；启动恢复测量+反馈，设备 STOPPED，不写请求');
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
  await waitAttr('restore-status', 'data-phase', 'applied', 15000);
  await page.waitForFunction(() => document.querySelector('[data-testid="active-measurements"] tbody tr') !== null, null, { timeout: 15000 });
  await sleep(900);

  check(writeCount() === 0, '启动后没有任何写请求（仅 GET/WS）', writes().map((r) => `${r.method} ${r.url}`));
  check(getCount('/api/state') >= 1 && getCount('/api/config') >= 1 && getCount('/api/feedback') >= 1, '启动读取 GET /api/state、/api/config、/api/feedback');
  check(await page.getByTestId('feedback-overview').isVisible(), '默认打开反馈总览');
  check(await page.getByTestId('watch-row-w0').getAttribute('data-status') === 'paused' &&
    await page.getByTestId('watch-row-w0').getAttribute('data-tag') === 'm18', '首页可直接识别 w0 暂停与 m18 订阅');
  await screenshot('00-watch-stopped.png');
  await openTool('measurements');

  const stateText = await page.getByTestId('device-state').innerText();
  check(stateText.includes('STOPPED') && stateText.split('等待启动').length === 2, '初始设备状态显示 STOPPED，仅显示一次“等待启动”', stateText);
  check((await page.getByTestId('device-message').innerText()).includes('等待启动'), '状态 message 来自服务端');
  check((await page.getByTestId('config-source').getAttribute('data-source')) === 'default', '无用户配置时来源显示 default');
  check((await page.getByTestId('apply-result').getAttribute('data-phase')) === 'idle', '初始 apply-result 空闲（未自动应用）');
  check((await page.getByTestId('device-test-result').getAttribute('data-phase')) === 'idle', '初始 device-test-result 空闲（未自动测试）');
  check((await page.getByTestId('device-retry-result').getAttribute('data-phase')) === 'idle', '初始 device-retry-result 空闲');
  check((await page.getByTestId('measurement-status').getAttribute('data-phase')) === 'idle', '初始 measurement-status 空闲');
  check((await page.getByTestId('config-status').getAttribute('data-phase')) === 'idle', '初始 config-status 空闲');
  check((await page.getByTestId('config-restore-status').getAttribute('data-phase')) === 'idle', '初始 config-restore-status 空闲（未显式恢复）');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v1'), '已生效测量 revision 为启动恢复后的 v1');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 16, '启动恢复后已生效测量 16 条可见', await page.locator('[data-testid="active-measurements"] tbody tr').count());
  check((await page.locator('[data-testid="active-measurements-empty"]').count()) === 0, '启动恢复后不显示已生效测量空态');
  check((await page.locator('[data-testid="active-measurement-m18"]').count()) === 1, '默认测量 m18 已生效可见');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '启动恢复后测量草稿与已生效一致');
  check((await page.locator('[data-testid="measurement-draft-rows"] .draft-row-group').count()) === 16, '测量草稿从默认配置回填 16 行');
  check((await page.getByTestId('measurement-tag-0').inputValue()) === 'm3', '草稿第一行 tag=m3（默认配置顺序）');
  check(
    (await page.getByTestId('reading-waiting-all').count()) === 1
      && (await page.locator('[data-reading-state="waiting"]').count()) >= 16
      && (await page.locator('[data-reading-state="value"], [data-reading-state="invalid"]').count()) === 0,
    '无帧时所有读数等待，不显示旧值/伪值',
  );
  await openTool('trends');
  check(await page.locator('[data-testid="trend-empty"]').isVisible(), '启动无帧时趋势为空态');
  check((await page.getByTestId('config-feedback-workers').innerText()).includes('含 1 个任务'), 'config 摘要显示默认 feedback_workers 含 1 个任务（草稿未自动改写）');
  await openTool('status');
  check((await page.locator('[data-testid="feedback-gap-notice"]').count()) === 0, '第二阶段已移除“反馈不在第一阶段”的缺口提示');
  const restoreTitle = await page.getByTestId('restore-title').innerText();
  check(restoreTitle.includes('配置恢复完成'), '顶部恢复状态显示完成', restoreTitle);
  check((await page.getByTestId('restore-status').getAttribute('data-source')) === 'startup', '顶部恢复来源标记 startup');
  check((await page.getByTestId('restore-status').getAttribute('data-outcome')) === 'applied', '顶部恢复 outcome applied');
  check((await page.getByTestId('restore-status').getAttribute('data-measurement-revision')) === '1', '顶部恢复记录 measurement revision v1');
  check((await page.getByTestId('restore-message').innerText()).includes('16'), '恢复 message 说明恢复了 16 项测量', await page.getByTestId('restore-message').innerText());
  const restoreAppliedNote = await page.getByTestId('restore-applied-note').innerText();
  check(restoreAppliedNote.includes('设备配置未被应用') && restoreAppliedNote.includes('未被自动放行'), '恢复完成明确不表示设备已应用或输出已放行', restoreAppliedNote);

  // 反馈面板：默认 w0 带真实目标，但被核心暂停，无 sender/无输出。
  await openTool('feedback');
  const fbSummary0 = await page.getByTestId('feedback-state-summary').getAttribute('data-known');
  check(fbSummary0 === 'true', '反馈实时状态已知（不伪装空闲）');
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-total-count')) === '1', '反馈实时状态 total_count=1');
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '0', '反馈实时状态 running_count=0（真实目标暂停）');
  await page.waitForSelector('[data-testid="feedback-worker-w0"]');
  check((await page.getByTestId('feedback-worker-w0').getAttribute('data-status')) === 'paused', '反馈任务 w0 显示 paused');
  check((await page.getByTestId('feedback-worker-w0').getAttribute('data-target-real')) === 'true', 'w0 标记真实目标');
  check((await page.getByTestId('feedback-worker-w0').getAttribute('data-measurement-key')) === 'm18', 'w0 订阅默认测量 m18');
  const w0Chain = await page.getByTestId('feedback-worker-chain-w0').innerText();
  check(w0Chain.includes('真实目标') && /ad9910/i.test(w0Chain), 'w0 链路显示真实目标 AD9910', w0Chain);
  const w0Reason = await page.getByTestId('feedback-worker-reason-w0').innerText();
  check(w0Reason.includes('禁止输出') || w0Reason.includes('手动恢复') || w0Reason.includes('待确认'), 'w0 显示核心暂停原因（非空闲/非假 running）', w0Reason);
  check((await page.locator('[data-testid="feedback-worker-sender-error-w0"]').count()) === 0, 'w0 未创建 sender（无 sender_error）');
  check((await page.locator('[data-testid="feedback-empty"]').count()) === 0, '恢复的反馈任务存在时不显示空态');
  await waitAttr('feedback-edit-state', 'data-loaded', 'true', 10000);
  check((await page.getByTestId('feedback-edit-state').innerText()).includes('1 个任务'), 'GET /api/feedback 读取到 1 个任务编辑数据');
  const fbRestoreNote = await page.getByTestId('feedback-restore-note').innerText();
  check(fbRestoreNote.includes('启动恢复') && fbRestoreNote.includes('暂停'), '反馈面板提示启动恢复来源及真实目标暂停语义', fbRestoreNote);

  await openTool('status');
  check(await page.getByTestId('scope-notice').isVisible(), '运行详情中可见设备访问范围说明');
  check((await page.getByTestId('scope-notice').innerText()).includes('真实输出'), '顶部范围说明保留真实输出安全边界');
  const modeNotice0 = await page.getByTestId('mode-access-notice').innerText();
  check((await page.getByTestId('mode-access-notice').getAttribute('data-mode')) === 'mock', '模拟服务的访问范围标记为模拟模式');
  check(modeNotice0.includes('当前为模拟模式') && modeNotice0.includes('不会连接真实 ART'), '模拟模式明确不会连接真实 ART', modeNotice0);
  check((await page.getByTestId('scope-notice').innerText()).includes('仅使用模拟器'), '顶部范围说明按 mock 状态显示');
  check((await page.getByTestId('scope-access-foot').innerText()).includes('当前为模拟模式'), '页脚访问范围提示按 mock 状态显示');
  await switchTab('scope');
  await clearSelection();
  const overlay0 = await page.getByTestId('waveform-overlay').innerText();
  check(overlay0.includes('STOPPED') && overlay0.includes('等待启动'), '初始波形空态明确显示 STOPPED（不推断故障）', overlay0);
  const canvasBox0 = await page.getByTestId('waveform-canvas').boundingBox();
  check(canvasBox0 && canvasBox0.width > 400 && canvasBox0.height >= 240, '波形 Canvas 已布局', canvasBox0);
  await screenshot('01-initial-restored.png');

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
      const serverSide = ws.connectToServer();
      serverSide.onMessage((message) => {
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
    await modePage.getByTestId('open-status').click();
    const notice = await modePage.getByTestId('mode-access-notice').innerText();
    const foot = await modePage.getByTestId('scope-access-foot').innerText();
    const banner = await modePage.getByTestId('scope-notice').innerText();
    if (expectedMode === 'hardware') {
      check(notice.includes(requiredText) && notice.includes('会连接并配置真实 ART') && notice.includes('可能中断当前采集'),
        '硬件模式明确提示 apply 会连接真实 ART 且可能中断采集', notice);
      check(notice.includes('测试硬件通讯') && notice.includes('重试连接'), '硬件模式区分测试/重试/应用语义', notice);
      check(banner.includes('会访问真实 ART') && !banner.includes('硬件替身'),
        '硬件模式顶部说明不再使用“硬件替身”或模拟器口径', banner);
      check(foot.includes('当前为硬件模式') && foot.includes('会访问真实 ART') && foot.includes('测试不应用、重试不读草稿'),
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

  /* ── 1. 设备草稿 + 通讯测试/人工 retry + 故障注入 + 504 不重试 + 真实 apply ── */
  section('1. 设备草稿 → 通讯测试/重试（mock 不伪成功）→ 故障注入去重 → 504 未知不重试 → 显式 apply');
  await openTool('device');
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
  check(await page.getByTestId('channel-range-0').isVisible(), '量程表和采集草稿同时可编辑');
  check((await page.getByTestId('channel-range-0').inputValue()) === '5', '量程表保留默认 vertical_range=5');
  check((await page.getByTestId('channel-min-0').inputValue()) === '-10', '量程表补默认 min=-10');
  check((await page.getByTestId('channel-max-0').inputValue()) === '10', '量程表补默认 max=10');
  check((await page.getByTestId('channel-ranges').locator('tbody tr').count()) === 16, '量程表显示全部 16 路');

  const expectedArtKeys = ['ai_channels', 'device_name', 'read_timeout', 'terminal_config', 'trigger_level', 'trigger_slope', 'trigger_source'];
  const expectedCfgKeys = [
    'acquisition_mode', 'channel_max_vals', 'channel_min_vals', 'channels_enabled',
    'record_length', 'sample_rate', 'trigger_level', 'trigger_slope', 'trigger_source', 'vertical_ranges',
  ];
  const draftDevicePayloadCheck = (body, label) => {
    check(Object.keys(body).sort().join(',') === 'art_params,device_config', `${label} 请求体仅 art_params + device_config`);
    check(JSON.stringify(Object.keys(body.art_params).sort()) === JSON.stringify(expectedArtKeys), `${label} art_params 恰好 7 个精确字段`);
    check(JSON.stringify(Object.keys(body.device_config).sort()) === JSON.stringify(expectedCfgKeys), `${label} device_config 恰好 10 个精确字段`);
    check(body.art_params.device_name === 'Dev42-Smoke' && body.art_params.ai_channels === 'ai0:15', `${label} 使用当前草稿设备名/通道`);
    check(body.device_config.sample_rate === 30000 && body.device_config.record_length === 9000, `${label} 使用当前草稿采样率/记录长度`);
  };

  // 1a) 测试硬件通讯：经真实后端 ConfigControl action=test；mock 返回 outcome=mock 且不伪成功。
  const testBefore = writeRequestsTo('POST', '/api/device/test').length;
  const applyBeforeTest = writeRequestsTo('POST', '/api/device/apply').length;
  await page.getByTestId('device-test').click();
  await waitPhase('device-test-result', 'failed', 15000);
  const testBody = await page.getByTestId('device-test-result').innerText();
  check(testBody.includes('outcome mock') && testBody.includes('不可视为测试通过'), '通讯测试 mock 显示未通过并保留 outcome mock', testBody);
  check(!testBody.includes('通讯测试通过（outcome test_passed）'), 'mock 通讯测试不显示通过文案');
  const testRequests = writeRequestsTo('POST', '/api/device/test');
  check(testRequests.length === testBefore + 1, '测试按钮仅发送一次 POST /api/device/test', testRequests.length);
  draftDevicePayloadCheck(JSON.parse(testRequests.at(-1).postData), 'test');
  check(writeRequestsTo('POST', '/api/device/apply').length === applyBeforeTest, '测试通讯不触发 apply');
  const stateAfterTest = await fetchState();
  check(stateAfterTest.device.state === 'stopped' && stateAfterTest.device.generation === 0 && stateAfterTest.device.config_revision === 0, '通讯测试后设备仍 STOPPED、代次/配置版本为 0');
  check(stateAfterTest.latest_fitted === null, '通讯测试不产生设备帧');
  check((await page.getByTestId('apply-result').getAttribute('data-phase')) === 'idle', '通讯测试不改写 apply-result（仍空闲）');
  check((await page.getByTestId('device-test-result').getAttribute('data-outcome')) === 'mock', 'device-test-result 记录 data-outcome=mock');

  // 1b) 人工重试：body 精确 {}，不读草稿；mock 明确失败，不改变设备状态。
  const retryBefore = writeRequestsTo('POST', '/api/device/retry').length;
  const applyBeforeRetry = writeRequestsTo('POST', '/api/device/apply').length;
  await page.getByTestId('device-retry').click();
  await waitPhase('device-retry-result', 'failed', 15000);
  const retryText = await page.getByTestId('device-retry-result').innerText();
  check(retryText.includes('outcome mock') && retryText.includes('模拟模式下不执行真实 ART 重试'), 'retry mock 明确未执行/未成功', retryText);
  const retryRequests = writeRequestsTo('POST', '/api/device/retry');
  check(retryRequests.length === retryBefore + 1, '重试按钮仅发送一次 POST /api/device/retry', retryRequests.length);
  check(retryRequests.at(-1).postData === '{}', 'POST /api/device/retry 请求体精确为 {}（不携带草稿）', retryRequests.at(-1).postData);
  check(writeRequestsTo('POST', '/api/device/apply').length === applyBeforeRetry, '重试连接不触发 apply');
  const stateAfterRetry = await fetchState();
  check(stateAfterRetry.device.state === 'stopped' && stateAfterRetry.device.generation === 0 && stateAfterRetry.device.config_revision === 0, 'mock retry 后设备仍 STOPPED、代次/配置版本为 0');
  check((await page.getByTestId('apply-result').getAttribute('data-phase')) === 'idle', '重试不改写 apply-result');
  await sleep(300);
  check(writeRequestsTo('POST', '/api/device/test').length === testBefore + 1 && writeRequestsTo('POST', '/api/device/retry').length === retryBefore + 1, '测试/重试失败后无自动重试');

  // 1c) 设备故障提示（WS 状态注入）：同 incident 去重、新 incident 再提示、retry 只发 {}。
  section('1c. 故障提示：requires_attention/incident_id 去重 → 新 incident 再提示 → 人工 retry {}');
  await waitFor(() => lastStateMsg !== null, { label: '捕获真实 WS state 用于故障注入', timeout: 10000 });
  const injectFault = (incidentId, message, recoveryAttempt = 1) => {
    injectState((data) => {
      data.device.requires_attention = true;
      data.device.incident_id = incidentId;
      data.device.message = message;
      data.device.state = 'error';
      data.device.recovery_attempt = recoveryAttempt;
    });
  };
  const writesBeforeFault = writeCount();
  injectFault('inc-smoke-1', '烟测注入：ART 通讯中断（incident 1）', 1);
  await page.waitForSelector('[data-testid="device-fault"][data-incident-id="inc-smoke-1"]', { timeout: 8000 });
  await page.waitForSelector('[data-testid="device-fault-alert"][data-incident-id="inc-smoke-1"]', { timeout: 8000 });
  const faultText = await page.getByTestId('device-fault').innerText();
  check(faultText.includes('硬件故障') && faultText.includes('inc-smoke-1') && faultText.includes('烟测注入：ART 通讯中断'), '故障区显示 incident_id 与服务端 message', faultText);
  check((await page.getByTestId('device-fault-log-hint').innerText()).includes('journal'), '故障区提示查看服务端硬件 journal/日志');
  check((await page.getByTestId('device-fault-state').innerText()).includes('设备状态'), '故障区显示权威设备状态');
  check((await page.locator('[data-testid="device-fault-alert"]').count()) === 1, '首个故障事件追加 1 条去重提醒');
  check((await page.getByTestId('device-fault-alerts').getAttribute('data-alert-count')) === '1', '故障提醒容器计数=1');
  check(writeCount() === writesBeforeFault, '故障状态注入本身不发送写请求');

  // 同 incident 的状态刷新/新帧：不得再次追加提醒，也不能清除故障区。
  injectFault('inc-smoke-1', '烟测注入：同 incident 状态刷新/新帧', 1);
  await sleep(450);
  check((await page.locator('[data-testid="device-fault-alert"]').count()) === 1, '同一 incident_id 重复状态/新帧不追加提醒');
  check((await page.getByTestId('device-fault-alerts').getAttribute('data-alert-count')) === '1', '同 incident 去重后提醒计数仍为 1');
  check((await page.locator('[data-testid="device-fault"][data-incident-id="inc-smoke-1"]').count()) === 1, '同 incident 状态刷新不清除持久故障区');
  check(writeCount() === writesBeforeFault, '同 incident 刷新不触发写请求');

  // 新 incident：再次提示。
  injectFault('inc-smoke-2', '烟测注入：新的 ART 故障（incident 2）', 1);
  await page.waitForSelector('[data-testid="device-fault-alert"][data-incident-id="inc-smoke-2"]', { timeout: 8000 });
  check((await page.locator('[data-testid="device-fault-alert"]').count()) === 2, '新 incident 再次追加提醒（共 2 条）');
  check((await page.getByTestId('device-fault').getAttribute('data-incident-id')) === 'inc-smoke-2', '故障区更新为最新 incident');
  check((await page.getByTestId('device-fault-message').innerText()).includes('incident 2'), '故障区 message 更新为新故障');
  check(writeCount() === writesBeforeFault, '新故障注入不发送写请求');

  // 仅关闭提醒：权威故障区仍在。
  await page.locator('[data-testid="device-fault-alert"][data-incident-id="inc-smoke-2"] [data-testid="device-fault-alert-dismiss"]').click();
  await sleep(200);
  check((await page.locator('[data-testid="device-fault-alert"]').count()) === 1, '关闭单条提醒只移除该条提醒');
  check((await page.locator('[data-testid="device-fault"][data-incident-id="inc-smoke-2"]').count()) === 1, '关闭提醒后持久故障区仍保留（权威状态未恢复）');

  // 故障区人工 retry：仅 POST /api/device/retry {}；随后只读刷新真实（mock STOPPED）状态关闭故障区。
  const retryFaultBefore = writeRequestsTo('POST', '/api/device/retry').length;
  const testFaultBefore = writeRequestsTo('POST', '/api/device/test').length;
  const applyFaultBefore = writeRequestsTo('POST', '/api/device/apply').length;
  const writesBeforeFaultRetry = writeCount();
  await page.getByTestId('device-fault-retry').click();
  await waitFor(() => writeRequestsTo('POST', '/api/device/retry').length === retryFaultBefore + 1, { label: '故障区 retry 请求', timeout: 8000 });
  await page.waitForFunction(() => document.querySelector('[data-testid="device-fault"]') === null, null, { timeout: 12000 });
  await waitFor(() => writeCount() === writesBeforeFaultRetry + 1, { label: '故障区 retry 只发 1 个写请求', timeout: 6000 });
  const faultRetryReq = writeRequestsTo('POST', '/api/device/retry').at(-1);
  check(faultRetryReq.postData === '{}', '故障区 retry 请求体精确为 {}（不读取草稿）', faultRetryReq.postData);
  check(writeRequestsTo('POST', '/api/device/test').length === testFaultBefore && writeRequestsTo('POST', '/api/device/apply').length === applyFaultBefore, '故障区 retry 不触发 test/apply');
  check((await page.locator('[data-testid="device-fault-alert"]').count()) === 0, '只读刷新权威状态后故障提醒全部清除');
  check((await page.getByTestId('device-retry-result').innerText()).includes('outcome mock'), '故障区 retry 结果如实显示 outcome mock（未恢复健康）');
  check((await page.getByTestId('device-state').getAttribute('data-state')) === 'stopped', '故障 retry 后设备回到权威 STOPPED');
  const stateAfterFaultRetry = await fetchState();
  check(stateAfterFaultRetry.device.requires_attention === false, '后端权威状态 requires_attention=false（未替用户伪造恢复）');
  await screenshot('02-device-test-fault.png');

  // 1d) apply 504 未知：不自动重试，只读重读状态。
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
  check((await page.getByTestId('device-draft-state').innerText()).includes('未提交') || (await page.getByTestId('device-draft-state').innerText()).includes('尚未'), '504 后草稿未标记为已应用');
  await screenshot('03-device-unknown.png');
  await page.unroute('**/api/device/apply');
  allowInjectedHttpErrors = false;

  // 1e) 显式 apply（真实 ConfigControl/ConfigWorker/DeviceManager + 模拟器）。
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
  const stateAfterApply = await fetchState();
  check(stateAfterApply.device.state === 'simulating' && stateAfterApply.device.config_revision === 1, '后端权威状态为 simulating 且配置版本 1', {
    state: stateAfterApply.device.state, config_revision: stateAfterApply.device.config_revision,
  });
  check(stateAfterApply.device.output_allowed === false, '模拟器运行仍无真实输出许可');
  check(stateAfterApply.measurement.revision === 1 && stateAfterApply.measurement.specs.length === 16, 'apply 设备不改变已恢复的测量规格/revision');
  check(stateAfterApply.feedback.total_count === 1 && stateAfterApply.feedback.running_count === 0, 'apply 设备不自动放行恢复的真实目标反馈任务');
  const activeSummary = await page.getByTestId('active-device-config').innerText();
  check(
    activeSummary.includes('模拟器') && activeSummary.includes('ai0:15') && activeSummary.includes('9000')
      && activeSummary.includes('0.3 s') && activeSummary.includes('连续'),
    '已生效设备摘要刷新为 模拟器 / ai0:15 / 9000 点 / 0.3 s / 连续（mock 摘要由核心生成）',
    activeSummary,
  );
  check(activeSummary.includes('模拟器') && !activeSummary.includes('Dev42-Smoke'), '已生效摘要与草稿设备名分离（mock 显示“模拟器”）');
  check((await page.getByTestId('config-revision').innerText()) === '设备版本 v1', '状态栏配置版本 v1');
  const deviceGeneration = Number(await page.getByTestId('device-generation').innerText());
  check(Number.isInteger(deviceGeneration) && deviceGeneration > 0, '状态栏显示设备代次（>0）', deviceGeneration);
  check((await page.getByTestId('device-name').inputValue()) === 'Dev42-Smoke', '应用成功后状态推送未覆盖设备名草稿');
  check((await page.getByTestId('duration').inputValue()) === '0.3', '应用成功后未覆盖 duration 草稿');
  check((await page.getByTestId('device-draft-state').innerText()).includes('一致'), '应用成功后草稿标记为与上次成功应用一致');
  check((await page.getByTestId('restore-status').getAttribute('data-source')) === 'startup', 'apply 后顶部 restore 仍是最近一次启动恢复（未伪造新恢复）');

  // 请求载荷：完整 7+10 字段，无额外字段
  const applyRequests = writeRequestsTo('POST', '/api/device/apply');
  const applyBody = JSON.parse(applyRequests.at(-1).postData);
  check(Object.keys(applyBody).sort().join(',') === 'art_params,device_config', 'apply 请求体仅 art_params + device_config');
  check(JSON.stringify(Object.keys(applyBody.art_params).sort()) === JSON.stringify(expectedArtKeys), 'art_params 恰好 7 个精确字段', Object.keys(applyBody.art_params));
  check(JSON.stringify(Object.keys(applyBody.device_config).sort()) === JSON.stringify(expectedCfgKeys), 'device_config 恰好 10 个精确字段', Object.keys(applyBody.device_config));
  check(JSON.stringify(applyBody.device_config.channels_enabled) === JSON.stringify([...Array(16).keys()]), 'apply 携带连续 0-based channels_enabled');
  check(applyBody.device_config.sample_rate === 30000 && applyBody.device_config.record_length === 9000, 'apply 携带采样率 30000 / record_length 9000');
  check(
    applyBody.device_config.vertical_ranges.length >= 16 && applyBody.device_config.channel_min_vals.length >= 16 && applyBody.device_config.channel_max_vals.length >= 16,
    'apply 量程数组按 16 通道补齐',
  );
  check(applyBody.art_params.device_name === 'Dev42-Smoke' && applyBody.art_params.ai_channels === 'ai0:15', 'apply art_params 来自当前草稿');
  check(!('duration' in applyBody) && !('duration' in applyBody.device_config), 'apply 不携带 duration（仅配置保存写回）');

  await switchTab('scope');
  await clearSelection();
  await page.getByTestId('frame-details').click();
  // 波形到达 + 已恢复测量产生真实读数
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
  await page.waitForFunction(
    () => document.querySelector('[data-testid="reading-m3"]')?.getAttribute('data-reading-state') === 'value',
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
  const m3ReadingInitial = (await page.getByTestId('reading-m3').innerText()).trim();
  check(/^-?\d+(\.\d+)?(e[+-]?\d+)? V$/.test(m3ReadingInitial), '启动恢复的默认测量 m3 在 apply 后产生真实有限读数', m3ReadingInitial);
  const readingMeta0 = await page.getByTestId('reading-meta').innerText();
  check(readingMeta0.includes('代次') && readingMeta0.includes('测量 v1') && /读数帧 #\d+/.test(readingMeta0), '恢复的测量读数配对当前代次 + revision v1', readingMeta0);
  await page.getByTestId('frame-details').click();
  await screenshot('04-device-applied.png');

  /* ── 2. 通道选择 / WS 重连 ────────────────────────────── */
  section('2. 可见通道选择（最多 4 路）→ 重连 WS channels=...');
  const wsBefore = wsUrls.length;
  await page.getByTestId('channel-menu').click();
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
  check(latestWs.searchParams.get('points') === '12000' && latestWs.searchParams.get('hz') === '10', 'WS 携带 points=12000（每路 3000 点 × 4 路）&hz=10');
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
  await page.getByTestId('channel-menu').click();
  await page.getByTestId('frame-details').click();
  const legendNames2 = await page.locator('[data-testid="waveform-legend"] .legend-name').allInnerTexts();
  check(JSON.stringify(legendNames2) === JSON.stringify(['CH1', 'CH2', 'CH3', 'CH5']), '重连后图例与所选通道一致', legendNames2);
  check((await page.getByTestId('waveform-overlay').count()) === 0, '重连后收到匹配当前代次波形');
  check(Number(await page.getByTestId('device-generation').innerText()) === deviceGeneration, '切换通道未重建设备、代次不变');
  const metaGeneration2 = await page.locator('[data-testid="waveform-meta"] [data-meta="generation"] .meta-val').innerText();
  check(Number(metaGeneration2) === deviceGeneration, '重连后波形代次仍匹配当前设备代次');
  await screenshot('05-channels.png');

  /* ── 2b. 同实例短时断连：重连提示 → 自动重连恢复 → 波形继续 ── */
  section('2b. 同实例短时断连 → 重连提示 → 自动重连恢复（不重放写命令、不沿用旧显示）');
  const wsBeforeDrop = wsUrls.length;
  const writesBeforeDrop = writeCount();
  const generationBeforeDrop = await page.getByTestId('device-generation').innerText();
  allowTransportErrors = true;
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
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v1'), '重连后 measurement revision 仍为 v1（实际状态）');
  allowTransportErrors = false;
  await screenshot('05b-reconnected.png');

  /* ── 2c. 显示过滤：旧代次/旧来源波形不显示；null 值断线不补 0 ── */
  section('2c. 显示过滤：旧代次/非当前来源 waveform 被忽略；null 值断线不补 0');
  await waitFor(() => lastWaveformMsg !== null, { label: '捕获真实 waveform 消息', timeout: 10000 });
  const writesBeforeInject = writeCount();
  const generationForFilter = Number(await page.getByTestId('device-generation').innerText());
  dropDisplayToPage = true;
  await sleep(3200);
  const staleNoteLocator = page.locator('[data-testid="waveform-stale-note"]');
  check(await staleNoteLocator.isVisible(), '连接正常但波形帧龄超过阈值时显示帧陈旧提示');
  const staleNoteText = await staleNoteLocator.innerText();
  check(staleNoteText.includes('陈旧') && staleNoteText.includes('等待触发') && staleNoteText.includes('链路缓慢'), '慢/无新帧提示说明可能等待触发或链路缓慢，不推断设备故障', staleNoteText);
  check((await page.getByTestId('waveform-overlay').count()) === 0, '已有最近一帧且设备状态正常时不以故障遮罩覆盖画布');
  const frozenFrame = (await page.locator('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val').innerText()).trim();
  const frozenLegend0 = (await page.locator('[data-testid="waveform-legend-0"] .legend-value').innerText()).trim();
  const baseWave = JSON.parse(JSON.stringify(lastWaveformMsg.data));
  const injectDisplay = (type, data) => sendDisplayToPage(type, data);

  const staleWave = JSON.parse(JSON.stringify(baseWave));
  staleWave.device_generation = generationForFilter + 9;
  staleWave.sequence_num = 900001;
  staleWave.channels = staleWave.channels.map((ch) => ({ channel: ch.channel, values: ch.values.map(() => 42) }));
  injectDisplay('waveform', staleWave);
  await sleep(450);
  const frameAfterStale = (await page.locator('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val').innerText()).trim();
  const legendAfterStale = (await page.locator('[data-testid="waveform-legend-0"] .legend-value').innerText()).trim();
  check(frameAfterStale === frozenFrame && legendAfterStale === frozenLegend0, '旧设备代次的 waveform 被忽略（帧号/图例值未变）', { frozenFrame, frameAfterStale, frozenLegend0, legendAfterStale });

  const wrongSourceWave = JSON.parse(JSON.stringify(baseWave));
  wrongSourceWave.source = baseWave.source === 'art' ? 'simulator' : 'art';
  wrongSourceWave.sequence_num = 900002;
  wrongSourceWave.channels = wrongSourceWave.channels.map((ch) => ({ channel: ch.channel, values: ch.values.map(() => 43) }));
  injectDisplay('waveform', wrongSourceWave);
  await sleep(350);
  const frameAfterWrongSource = (await page.locator('[data-testid="waveform-meta"] [data-meta="frame"] .meta-val').innerText()).trim();
  const legendAfterWrongSource = (await page.locator('[data-testid="waveform-legend-0"] .legend-value').innerText()).trim();
  check(frameAfterWrongSource === frozenFrame && legendAfterWrongSource === frozenLegend0, '来源不匹配当前 device.source 的 waveform 被忽略', { frozenFrame, frameAfterWrongSource, frozenLegend0, legendAfterWrongSource });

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
  await screenshot('05c-crafted-null.png');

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
  await screenshot('05d-after-craft.png');

  /* ── 3. 完整测量：Vpp/Vmax/Vmin/Mean/Ratio + plateau → 完整快照 → 读数 → 趋势 → 反馈新增 → 平台告警 ── */
  await page.getByTestId('frame-details').click();
  section('3. 完整测量（Vpp/Vmax/Vmin/Mean/Ratio + plateau）→ 业务拒绝 → 21 条完整快照 → 读数与趋势');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '初始测量草稿与启动恢复的已生效规格一致');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 16, '提交前已生效测量仍为 16 条');

  // 3a) 多特征草稿：Mean + Vpp + Vmax + Vmin + Ratio；Mean 启用平台检查（rel 输入百分比）。
  await openTool('measurements');
  await page.getByTestId('measurement-add').click();
  await page.waitForSelector('[data-testid="measurement-row-16"]');
  check((await page.getByTestId('measurement-tag-16').inputValue()) === 'mean1', '新增 Mean 行生成唯一默认 tag mean1');
  check((await page.getByTestId('measurement-channel-16').inputValue()) === '0', '新增 Mean 默认通道取当前首个可见通道 CH1');
  check((await page.getByTestId('measurement-feature-16').inputValue()) === 'Mean', '新增行默认特征 Mean');
  check((await page.getByTestId('measurement-start-16').inputValue()) === '0' && (await page.getByTestId('measurement-end-16').inputValue()) === '0', '新增行默认整帧窗口 0–0（end_ms=0 表示帧尾）');
  await page.getByTestId('measurement-tag-16').fill('smoke_mean');
  await page.getByTestId('measurement-name-16').fill('烟测均值');
  await page.getByTestId('measurement-channel-16').selectOption('2');
  await page.getByTestId('measurement-start-16').fill('20');
  await page.getByTestId('measurement-end-16').fill('80');
  await page.getByTestId('measurement-semantic-16').fill('整窗均值烟测');
  check((await page.locator('[data-testid="measurement-plateau-fields"]').count()) >= 1, 'Mean 行显示 plateau 编辑字段');
  await page.getByTestId('measurement-plateau-check-16').check();
  await page.getByTestId('measurement-plateau-abs-16').fill('0.02');
  await page.getByTestId('measurement-plateau-rel-16').fill('7');
  check((await page.getByTestId('measurement-plateau-rel-16').inputValue()) === '7', 'plateau_rel 以百分比输入（7 表示 7%）');

  await page.getByTestId('measurement-add').click();
  await page.waitForSelector('[data-testid="measurement-row-17"]');
  await page.getByTestId('measurement-tag-17').fill('smoke_vpp');
  await page.getByTestId('measurement-name-17').fill('烟测Vpp');
  await page.getByTestId('measurement-feature-17').selectOption('Vpp');
  await page.getByTestId('measurement-channel-17').selectOption('0');
  await page.getByTestId('measurement-start-17').fill('5');
  await page.getByTestId('measurement-end-17').fill('60');

  await page.getByTestId('measurement-add').click();
  await page.waitForSelector('[data-testid="measurement-row-18"]');
  await page.getByTestId('measurement-tag-18').fill('smoke_vmax');
  await page.getByTestId('measurement-name-18').fill('烟测Vmax');
  await page.getByTestId('measurement-feature-18').selectOption('Vmax');
  await page.getByTestId('measurement-channel-18').selectOption('0');
  await page.getByTestId('measurement-start-18').fill('10');
  await page.getByTestId('measurement-end-18').fill('90');

  await page.getByTestId('measurement-add').click();
  await page.waitForSelector('[data-testid="measurement-row-19"]');
  await page.getByTestId('measurement-tag-19').fill('smoke_vmin');
  await page.getByTestId('measurement-name-19').fill('烟测Vmin');
  await page.getByTestId('measurement-feature-19').selectOption('Vmin');
  await page.getByTestId('measurement-channel-19').selectOption('1');
  await page.getByTestId('measurement-start-19').fill('15');
  await page.getByTestId('measurement-end-19').fill('95');

  await page.getByTestId('measurement-add-ratio').click();
  await page.waitForSelector('[data-testid="measurement-row-20"]');
  check((await page.getByTestId('measurement-row-20').getAttribute('data-ratio')) === 'true', '新增 Ratio 行标记 data-ratio=true');
  check((await page.locator('[data-testid="measurement-channel-20"]').count()) === 0, 'Ratio 行隐藏通道输入（不使用通道）');
  check((await page.locator('[data-testid="measurement-start-20"]').count()) === 0 && (await page.locator('[data-testid="measurement-end-20"]').count()) === 0, 'Ratio 行隐藏时间窗输入');
  check((await page.locator('[data-testid="measurement-plateau-check-20"]').count()) === 0, 'Ratio 行不显示平台检查字段');
  check((await page.getByTestId('measurement-tag-20').inputValue()).startsWith('ratio'), 'Ratio 行生成默认 tag（ratioN）');
  await page.getByTestId('measurement-tag-20').fill('smoke_ratio');
  await page.getByTestId('measurement-name-20').fill('烟测比值');
  await page.getByTestId('measurement-numerator-20').selectOption('smoke_vpp');
  await page.getByTestId('measurement-denominator-20').selectOption('smoke_vmax');
  await page.getByTestId('measurement-semantic-20').fill('Vpp/Mean 比值烟测');
  const ratioOptions = await page.getByTestId('measurement-numerator-20').locator('option').evaluateAll((nodes) => nodes.map((n) => n.value).filter(Boolean));
  check(ratioOptions.includes('smoke_vpp') && ratioOptions.includes('smoke_mean') && !ratioOptions.includes('smoke_ratio'), 'Ratio 下拉只提供标量 tag 且排除自身', ratioOptions);
  check((await page.locator('[data-testid="measurement-draft-rows"] .draft-row-group').count()) === 21, '草稿包含 16 条默认 + 5 条新增测量（共 21 行）');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交'), '编辑草稿后不会立即生效');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 16 && (await activeRevisionNumber()) === 1, '未提交时已生效列表仍为 16 条 / revision v1');
  check(await page.getByTestId('measurement-submit').isEnabled(), '完整草稿校验通过、可提交');

  // 3b) 业务拒绝注入：200 ok:false outcome=rejected，不伪装生效、不自动重试、草稿保留。
  let rejectMeasurementOnce = true;
  await page.route('**/api/measurements', async (route) => {
    if (rejectMeasurementOnce && route.request().method() === 'PUT') {
      rejectMeasurementOnce = false;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: false, action: 'replace', change_id: 77, request_id: 'req-rejected-smoke',
          outcome: 'rejected', message: '烟测注入：服务端拒绝该测量快照', status: null,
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
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 16 && (await activeRevisionNumber()) === 1, '失败后已生效测量仍为 16 条 / revision v1');
  check((await page.getByTestId('measurement-tag-20').inputValue()) === 'smoke_ratio', '失败后草稿保留未丢失');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交'), '失败后草稿未被标记为已生效');
  await sleep(800);
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeReject + 1, '业务拒绝后未自动重试（PUT 仅 1 次）', writeRequestsTo('PUT', '/api/measurements').length);
  await page.unroute('**/api/measurements');

  // 3c) 真实提交完整 21 条快照（严格 11 字段 / 无 name 等草稿字段）。
  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'applied', 20000);
  await waitActiveRevision(2, 20000);
  currentRevision = 2;
  const appliedMeasureText = await page.getByTestId('measurement-status').innerText();
  check(appliedMeasureText.includes('已应用成功') && appliedMeasureText.includes('outcome applied') && appliedMeasureText.includes('revision v2'), '提交成功显示已应用 + outcome + revision v2', appliedMeasureText);
  check(appliedMeasureText.includes('请求 #') && appliedMeasureText.includes('change #'), '测量成功回执显示服务端请求/变更编号', appliedMeasureText);
  await page.waitForFunction(() => document.querySelector('[data-testid="active-measurement-smoke_mean"]') !== null, null, { timeout: 8000 });
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 21, '已生效列表含完整 21 条快照', await page.locator('[data-testid="active-measurements"] tbody tr').count());
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '成功提交后草稿与已生效一致');
  const measureRequests = writeRequestsTo('PUT', '/api/measurements');
  const successBody = JSON.parse(measureRequests.at(-1).postData);
  check(Object.keys(successBody).join(',') === 'specs' && Array.isArray(successBody.specs) && successBody.specs.length === 21, 'PUT measurements 仅 {specs}，完整 21 条快照');
  check(SPEC_KEYS.length === 11 && new Set(SPEC_KEYS).size === 11, '（脚本自检）MeasurementSpec 字段列表为 11 个');
  check(successBody.specs.every((spec) => JSON.stringify(Object.keys(spec).sort()) === JSON.stringify(SPEC_KEYS)), '每条 spec 恰好 11 个 MeasurementSpec 字段（无 name/channel_name/未知字段）');
  const byTag = (tag) => successBody.specs.find((spec) => spec.tag === tag);
  const specMean = byTag('smoke_mean');
  check(
    specMean && specMean.channel === 2 && specMean.start_ms === 20 && specMean.end_ms === 80
      && specMean.feature === 'Mean' && specMean.semantic === '整窗均值烟测'
      && specMean.plateau_check === true && specMean.plateau_abs_v === 0.02 && specMean.plateau_rel === 0.07
      && specMean.numerator_tag === '' && specMean.denominator_tag === '',
    'smoke_mean 提交 Mean/通道 CH3/20–80ms 且 plateau_rel 7%→0.07', specMean,
  );
  const specVpp = byTag('smoke_vpp');
  check(specVpp && specVpp.feature === 'Vpp' && specVpp.channel === 0 && specVpp.start_ms === 5 && specVpp.end_ms === 60, 'smoke_vpp 提交 Vpp/CH1/5–60ms', specVpp);
  const specVmax = byTag('smoke_vmax');
  check(specVmax && specVmax.feature === 'Vmax' && specVmax.channel === 0 && specVmax.start_ms === 10 && specVmax.end_ms === 90, 'smoke_vmax 提交 Vmax/CH1/10–90ms', specVmax);
  const specVmin = byTag('smoke_vmin');
  check(specVmin && specVmin.feature === 'Vmin' && specVmin.channel === 1 && specVmin.start_ms === 15 && specVmin.end_ms === 95, 'smoke_vmin 提交 Vmin/CH2/15–95ms', specVmin);
  const specRatio = byTag('smoke_ratio');
  check(
    specRatio && specRatio.feature === 'Ratio' && specRatio.numerator_tag === 'smoke_vpp' && specRatio.denominator_tag === 'smoke_vmax'
      && specRatio.channel === 0 && specRatio.start_ms === 0 && specRatio.end_ms === 0
      && specRatio.plateau_check === false && specRatio.plateau_abs_v === 0.01 && specRatio.plateau_rel === 0.05,
    'smoke_ratio 提交 Ratio + 分子/分母（channel/窗口归零、默认高级字段）', specRatio,
  );
  const specM3 = byTag('m3');
  check(specM3 && specM3.start_ms === 21 && specM3.end_ms === 29 && specM3.feature === 'Mean', '完整快照保留默认 m3 定义（21–29ms）', specM3);
  check(successBody.specs.filter((spec) => spec.feature === 'Ratio').length === 1, '快照含且仅含 1 条 Ratio');
  await screenshot('06-measure-applied.png');

  // 3d) 新测量读数（Vpp/Vmax/Vmin/Mean/Ratio）与已生效行展示。
  for (const tag of ['smoke_mean', 'smoke_vpp', 'smoke_vmax', 'smoke_vmin']) {
    await waitReadingValue(tag);
  }
  await waitReadingValue('smoke_ratio');
  const smokeReading = (await page.getByTestId('reading-smoke_mean').innerText()).trim();
  check(/^-?\d+(\.\d+)?(e[+-]?\d+)? V$/.test(smokeReading), 'smoke_mean 显示有限电压读数', smokeReading);
  for (const tag of ['smoke_vpp', 'smoke_vmax', 'smoke_vmin']) {
    const text = (await page.getByTestId(`reading-${tag}`).innerText()).trim();
    check(/^-?\d+(\.\d+)?(e[+-]?\d+)? V$/.test(text), `${tag} 显示有限电压读数`, text);
  }
  const ratioReading = (await page.getByTestId('reading-smoke_ratio').innerText()).trim();
  check(/^-?\d+(\.\d+)?(e[+-]?\d+)?$/.test(ratioReading), 'smoke_ratio 显示无量纲有限比值（不带 V）', ratioReading);
  const meanRowText = await page.getByTestId('active-measurement-smoke_mean').innerText();
  check(meanRowText.includes('CH3') && meanRowText.includes('20 ms') && meanRowText.includes('80 ms') && meanRowText.includes('整窗均值烟测') && meanRowText.includes('平台检查'), '已生效 Mean 行显示通道/窗口/semantic/平台检查徽标', meanRowText);
  const ratioRowText = await page.getByTestId('active-measurement-smoke_ratio').innerText();
  check(ratioRowText.includes('Ratio') && ratioRowText.includes('smoke_vpp') && ratioRowText.includes('smoke_vmax'), '已生效 Ratio 行显示分子/分母引用', ratioRowText);
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 21, '已生效列表显示 21 行');
  const readingMeta2 = await page.getByTestId('reading-meta').innerText();
  check(readingMeta2.includes('代次') && readingMeta2.includes('测量 v2') && /读数帧 #\d+/.test(readingMeta2), '读数元数据含代次/revision v2/帧号', readingMeta2);
  await waitReadingValue('m3');
  check((await page.getByTestId('reading-m3').getAttribute('data-reading-state')) === 'value', '默认测量 m3 在 revision v2 下重新配对读数');

  // 3e) 趋势：多测量有效读数累积、图例与显隐。
  await openTool('trends');
  await page.waitForSelector('[data-testid="trend-legend-m3"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="trend-legend-smoke_mean"]', { timeout: 15000 });
  await page.waitForFunction(() => {
    const nodes = [...document.querySelectorAll('[data-testid^="trend-legend-"]')];
    const by = Object.fromEntries(nodes.map((n) => [n.getAttribute('data-testid'), Number(n.getAttribute('data-points'))]));
    return by['trend-legend-m3'] >= 2 && by['trend-legend-smoke_mean'] >= 2 && by['trend-legend-smoke_vpp'] >= 2;
  }, null, { timeout: 15000 });
  check((await page.locator('[data-testid="trend-empty"]').count()) === 0, '有有效读数后趋势空态消失');
  const trendLegendCount = await page.locator('[data-testid="trend-legend"] button[data-tag]').count();
  check(trendLegendCount >= 5, '趋势图例包含至少 5 条有效曲线（含新测量）', trendLegendCount);
  const visibleTextBefore = await page.getByTestId('trend-visible-count').innerText();
  const visibleBefore = Number(/(\d+)\/(\d+)/.exec(visibleTextBefore)?.[1] ?? -1);
  check(visibleBefore === trendLegendCount, '默认所有趋势曲线可见', { visibleTextBefore, trendLegendCount });
  await page.getByTestId('trend-legend-smoke_vpp').click();
  await waitAttr('trend-legend-smoke_vpp', 'data-visible', 'false', 5000);
  const visibleTextHidden = await page.getByTestId('trend-visible-count').innerText();
  const visibleHidden = Number(/(\d+)\/(\d+)/.exec(visibleTextHidden)?.[1] ?? -1);
  check(visibleHidden === visibleBefore - 1, '点击图例隐藏曲线后可见数量减 1', { visibleTextBefore, visibleTextHidden });
  check(Number(await page.getByTestId('trend-legend-smoke_vpp').getAttribute('data-points')) > 0, '隐藏曲线仍保留趋势缓冲点数');
  check((await page.locator('[data-testid="trend-all-hidden"]').count()) === 0, '仅隐藏一条曲线时仍显示其它曲线（非全部隐藏）');
  await page.getByTestId('trend-legend-smoke_vpp').click();
  await waitAttr('trend-legend-smoke_vpp', 'data-visible', 'true', 5000);
  check((await page.getByTestId('trend-visible-count').innerText()).includes(`${visibleBefore}/${trendLegendCount}`), '再次点击图例恢复显示');
  const trendPixels = await page.evaluate(() => {
    const canvas = document.querySelector('[data-testid="trend-canvas"]');
    if (!canvas) return null;
    const ctx = canvas.getContext('2d');
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    let nonBackground = 0;
    for (let i = 0; i < data.length; i += 4 * 53) {
      if (data[i] > 70 || data[i + 1] > 70 || data[i + 2] > 90) nonBackground += 1;
    }
    return { width: canvas.width, height: canvas.height, nonBackground };
  });
  check(trendPixels && trendPixels.nonBackground > 30, '趋势 Canvas 实际绘制非背景像素', trendPixels);
  await screenshot('06b-trend.png');

  // 3f) 真实反馈新增：无目标测试任务 w1（真实 FeedbackControl/Manager/Worker）。
  section('3f. 反馈新增（真实 core）：w1 无目标测试任务 → 运行；用于平台告警“反馈继续”验证');
  await openTool('feedback');
  await page.getByTestId('feedback-add-open').click();
  await page.waitForSelector('[data-testid="feedback-add-form"]');
  check((await page.getByTestId('feedback-add-worker-id').inputValue()) === 'w1', '自动生成未占用 worker_id=w1（跳过启动恢复的 w0）');
  const addOptions = await page.getByTestId('feedback-add-measurement').locator('option').evaluateAll((nodes) => nodes.map((n) => n.value).filter(Boolean));
  check(addOptions.includes('smoke_mean') && addOptions.includes('m3'), '新增任务测量下拉来自当前 active 测量 tag', addOptions.slice(0, 6));
  await page.getByTestId('feedback-add-measurement').selectOption('smoke_mean');
  await page.getByTestId('feedback-add-preset').fill('1.25');
  await page.getByTestId('feedback-add-kp').fill('0.04');
  await page.getByTestId('feedback-add-ki').fill('0.01');
  await page.getByTestId('feedback-add-window-size').fill('12');
  check((await page.getByTestId('feedback-add-target-type').inputValue()) === 'none', '新增表单默认链路 none（无真实目标）');
  check((await page.locator('[data-testid="feedback-add-risk"]').count()) === 0, '无目标链路不显示真实目标风险提示');
  check((await page.locator('[data-testid="feedback-add-none-note"]').count()) === 1, '无目标链路显示“仅测试”说明');
  const addReqBefore = writeRequestsTo('POST', '/api/feedback/workers').length;
  await page.getByTestId('feedback-submit-add').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'add' && el?.getAttribute('data-worker-id') === 'w1';
  }, null, { timeout: 15000 });
  await page.waitForSelector('[data-testid="feedback-worker-w1"]', { timeout: 10000 });
  await waitFor(async () => (await page.getByTestId('feedback-worker-w1').getAttribute('data-status')) === 'running', { label: 'w1 无目标任务运行', timeout: 10000 });
  const addReqs = writeRequestsTo('POST', '/api/feedback/workers');
  check(addReqs.length === addReqBefore + 1, '新增反馈仅发送一次 POST /api/feedback/workers');
  const addBody = JSON.parse(addReqs.at(-1).postData);
  check(JSON.stringify(Object.keys(addBody).sort()) === JSON.stringify(['measurement_key', 'pid_config', 'target', 'worker_id']), '新增反馈请求体精确 4 字段');
  check(addBody.worker_id === 'w1' && addBody.measurement_key === 'smoke_mean' && addBody.target === null, '新增反馈提交 worker_id/measurement_key/target=null');
  check(JSON.stringify(addBody.pid_config) === JSON.stringify(fullPid({ preset_value: 1.25, kp: 0.04, ki: 0.01, window_size: 12 })), '新增反馈提交完整 10 项 PID（含编辑值）', addBody.pid_config);
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-state-summary"]');
    return el?.getAttribute('data-total-count') === '2' && el?.getAttribute('data-running-count') === '1';
  }, null, { timeout: 12000 });
  check((await page.getByTestId('feedback-worker-w1').getAttribute('data-pid-revision')) === '0', 'w1 初始 pid_revision=0');
  check((await page.getByTestId('feedback-worker-w1').getAttribute('data-target-real')) === 'false', 'w1 为无真实目标任务');
  const w1PidText = await page.getByTestId('feedback-worker-pid-w1').innerText();
  check(w1PidText.includes('1.25') && w1PidText.includes('0.04'), 'w1 详情显示 PID 编辑值', w1PidText);
  check((await page.getByTestId('feedback-command-result').innerText()).includes('w1 已创建'), '新增成功回执明确说明由核心决定是否运行');
  check(await page.getByTestId('feedback-worker-w1').getAttribute('aria-pressed') === 'true', '新增完成定位新任务，避免重复提交');
  await page.waitForFunction(() => document.querySelector('[data-testid="feedback-add-form"]') === null, null, { timeout: 5000 });
  // 终态回执可手动关闭：只收起提示，不改变实时状态
  check(await page.getByTestId('feedback-command-result').isVisible(), '成功回执在操作后仍然可见');
  await page.getByTestId('feedback-command-dismiss').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'idle';
  }, null, { timeout: 5000 });
  check(!(await page.getByTestId('feedback-command-result').isVisible()), '点击关闭后回执框收起，不再占用底部空间');
  check((await page.getByTestId('feedback-worker-w1').getAttribute('data-status')) === 'running', '关闭回执不改变任务实时状态');
  await screenshot('06c-feedback-added.png');

  // 3g) 平台告警（WS 注入当前快照 plateau_quality.exceeded）：去重 30s、旧 revision 不提醒、反馈不暂停、不伪值。
  section('3g. 平台告警：当前快照超限提示 → 同 tag 30s 去重 → 30s 后再提示 → 旧 revision 不提示');
  await waitFor(
    () => lastMeasurementMsg !== null
      && lastMeasurementMsg.data?.measurement_revision === currentRevision
      && lastMeasurementMsg.data?.device_generation === generationForFilter,
    { label: '捕获当前 revision v2 的真实 measurement 消息', timeout: 12000 },
  );
  dropDisplayToPage = true;
  await sleep(350);
  const plateauWritesBefore = writeCount();
  const readingBeforePlateau = (await page.getByTestId('reading-smoke_mean').innerText()).trim();
  const w1StatusBeforePlateau = await page.getByTestId('feedback-worker-w1').getAttribute('data-status');
  check(w1StatusBeforePlateau === 'running', '告警前 w1 无目标反馈任务处于 running');
  const plateauBase = JSON.parse(JSON.stringify((lastForwardedMeasurementMsg ?? lastMeasurementMsg).data));
  const sendPlateauFitted = ({ revision = currentRevision, tag = 'smoke_mean', sequence = 600001, exceeded = true } = {}) => {
    const fitted = JSON.parse(JSON.stringify(plateauBase));
    fitted.measurement_revision = revision;
    fitted.sequence_num = sequence;
    fitted.invalid_reasons = {};
    fitted.plateau_quality = {
      [tag]: {
        mean: 1.2345, vpp: 0.55, limit: 0.1064, sample_count: 120,
        start_ms: 20, end_ms: 80, exceeded,
      },
    };
    sendDisplayToPage('measurement', fitted);
    return fitted;
  };
  sendPlateauFitted({ sequence: 600001 });
  await page.waitForSelector('[data-testid="plateau-alert"][data-tag="smoke_mean"]', { timeout: 6000 });
  const plateAlertText = await page.locator('[data-testid="plateau-alert"][data-tag="smoke_mean"]').innerText();
  check(plateAlertText.includes('均值') && plateAlertText.includes('Vpp') && plateAlertText.includes('limit') && plateAlertText.includes('窗口'), '平台告警显示均值/Vpp/limit/窗口', plateAlertText);
  check(plateAlertText.includes('请核对窗口位置'), '平台告警提示核对窗口位置，不替运行状态作结论');
  check(plateAlertText.includes('不会自动暂停 worker'), '平台告警明确不暂停 worker/不清测量值');
  check((await page.locator('[data-testid="plateau-alerts"]').getAttribute('data-count')) === '1', '平台告警容器计数=1');
  check((await page.getByTestId('plateau-alert').getAttribute('data-generation')) === String(generationForFilter) && (await page.getByTestId('plateau-alert').getAttribute('data-revision')) === String(currentRevision), '平台告警标注当前代次与 revision');
  check((await page.getByTestId('reading-smoke_mean').innerText()).trim() === readingBeforePlateau, '平台告警不改写/伪造测量读数', { readingBeforePlateau });
  check((await page.getByTestId('feedback-worker-w1').getAttribute('data-status')) === 'running', '平台告警不暂停 running 的反馈 worker');
  const statePlateau = await page.evaluate(async () => (await fetch('/api/state')).json());
  check(statePlateau.feedback.running_count === 1 && statePlateau.feedback.total_count === 2, '平台告警后权威状态仍 running 1/2（无自动 pause/resume 写请求）');
  check(writeCount() === plateauWritesBefore, '平台告警注入不产生任何写请求');

  // 旧 revision 的超限快照不提醒（即使 tag 不同）。
  sendPlateauFitted({ revision: currentRevision - 1, tag: 'm3', sequence: 600002 });
  await sleep(500);
  check((await page.locator('[data-testid="plateau-alert"]').count()) === 1 && (await page.locator('[data-testid="plateau-alert"][data-tag="m3"]').count()) === 0, '旧 measurement revision 的超限快照不触发告警');
  check((await page.getByTestId('reading-smoke_mean').innerText()).trim() === readingBeforePlateau, '旧 revision 快照不更新读数');

  // 同 tag 30 秒内去重：关闭提醒后再超限仍不重复弹。
  await page.getByTestId('plateau-alert-dismiss-smoke_mean').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="plateau-alert"]') === null, null, { timeout: 5000 });
  sendPlateauFitted({ sequence: 600003 });
  await sleep(500);
  check((await page.locator('[data-testid="plateau-alert"]').count()) === 0, '同 tag 在 30 秒冷却内再次超限不重复告警');
  check((await page.getByTestId('feedback-worker-w1').getAttribute('data-status')) === 'running', '去重窗口内反馈 worker 仍 running');
  check(writeCount() === plateauWritesBefore, '告警去重窗口不产生写请求');

  // 页面时钟前进 30s 后可再次提示；新告警仍针对当前快照。
  await page.evaluate(() => window.__scopeClock.advance(30001));
  sendPlateauFitted({ sequence: 600004 });
  await page.waitForSelector('[data-testid="plateau-alert"][data-tag="smoke_mean"]', { timeout: 6000 });
  check((await page.locator('[data-testid="plateau-alert"]').count()) === 1, '超过 30 秒冷却后同 tag 可再次提示');
  check((await page.getByTestId('plateau-alert').getAttribute('data-sequence')) === '600004', '新告警对应当前注入的当前快照');
  check((await page.getByTestId('feedback-worker-w1').getAttribute('data-status')) === 'running', '30 秒后再次告警仍不暂停反馈 worker');
  check(writeCount() === plateauWritesBefore, '整个平台告警验证窗口不产生写请求');
  await screenshot('06d-plateau-alert.png');
  await page.getByTestId('plateau-alert-dismiss-smoke_mean').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="plateau-alert"]') === null, null, { timeout: 5000 });
  dropDisplayToPage = false;
  await waitFor(
    () => lastMeasurementMsg !== null && lastMeasurementMsg.data?.measurement_revision === currentRevision,
    { label: '恢复真实 measurement 转发', timeout: 8000 },
  );
  await sleep(800);
  check((await page.locator('[data-testid="plateau-alert"]').count()) === 0, '恢复真实非超限快照后无告警（旧注入告警已关闭）');
  check((await page.getByTestId('feedback-worker-w1').getAttribute('data-status')) === 'running', '恢复真实帧后 w1 仍 running（未被告警暂停）');

  /* ── 3h. 选择 vs 定位；解锁拖动单次提交；数字结束单次提交；趋势改名清理/未改保留 ── */
  section('3h. 选中 vs 定位缩放；解锁拖动预览单次提交；数字结束单次提交；趋势按 tag 清理/保留');
  await openTool('measurements');
  const viewMetaBeforeSelect = await page.getByTestId('waveform-view-meta').textContent();
  check(viewMetaBeforeSelect.includes('自动（全帧'), '定位前视野为全帧自动', viewMetaBeforeSelect);
  const putBeforeSelect = writeRequestsTo('PUT', '/api/measurements').length;
  // 点击草稿行（非按钮区域）仅选中：不改变视野、不提交、不改缩放。
  await page.locator('[data-testid="measurement-row-16"] .mrow-index').click();
  await waitAttr('measurement-row-16', 'data-selected', 'true', 6000);
  await waitAttr('measurement-window-chip-smoke_mean', 'data-selected', 'true', 6000);
  check((await page.getByTestId('measurement-selection-indicator').getAttribute('data-selected-tag')) === 'smoke_mean', '点击草稿行选中 smoke_mean（selection indicator）');
  check((await page.getByTestId('waveform-view-meta').textContent()) === viewMetaBeforeSelect, '仅选中不改变缩放/视野');
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeSelect, '仅选中不发送写请求');
  check((await page.getByTestId('waveform-window-lock').getAttribute('data-locked')) === 'true', '窗口默认处于锁定状态');
  check((await page.locator('[data-testid="waveform-window-preview"]').count()) === 0, '未解锁拖动时不显示拖动预览');

  // 显式定位：缩放到窗口两侧，保留选中；仍不提交/不修改定义。
  await page.getByTestId('measurement-locate-16').click();
  await waitFor(async () => (await page.getByTestId('waveform-view-meta').textContent()).includes('已缩放/平移'), { label: '定位后视野缩放', timeout: 6000 });
  check((await page.getByTestId('measurement-selection-indicator').getAttribute('data-selected-tag')) === 'smoke_mean', '显式定位后仍保留选中');
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeSelect, '定位缩放不发送写请求');
  await page.getByTestId('waveform-reset-view').click();
  await waitFor(async () => (await page.getByTestId('waveform-view-meta').textContent()).includes('自动（全帧'), { label: '恢复默认视野', timeout: 6000 });
  check((await page.getByTestId('measurement-selection-indicator').getAttribute('data-selected-tag')) === 'smoke_mean', '恢复默认视野不清除选中');

  // 解锁窗口编辑：仅选中草稿标量行可解锁；解锁本身不发写请求。
  await page.getByTestId('measurement-window-edit-toggle').click();
  await waitAttr('waveform-window-lock', 'data-locked', 'false', 6000);
  check((await page.getByTestId('measurement-window-edit-state').getAttribute('data-unlocked')) === 'true', '测量工具栏同步显示窗口已解锁');
  check((await page.locator('[data-testid="waveform-window-edit-hint"]').count()) === 1, '解锁后显示窗口编辑提示（仅选中草稿行可拖动）');
  check((await page.getByTestId('measurement-row-16').getAttribute('data-selected')) === 'true', '解锁后选中行保持选中');
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeSelect, '解锁窗口编辑不发送写请求');

  // 拖动 smoke_mean 右边界：拖动中只预览，“待提交”且不发请求；松开仅 1 次完整快照 PUT。
  const waveCanvas = page.getByTestId('waveform-canvas');
  await waveCanvas.scrollIntoViewIfNeeded();
  await sleep(250);
  const waveBox = await waveCanvas.boundingBox();
  check(!!waveBox && waveBox.width > 300 && waveBox.height > 180, '波形画布可用于拖动（已滚入视口）', waveBox);
  const dragGeom = await waveCanvas.evaluate((el) => ({
    viewTmin: Number(el.dataset.viewTmin),
    viewTmax: Number(el.dataset.viewTmax),
    frameDuration: Number(el.dataset.frameDuration),
    padLeft: Number(el.dataset.padLeft),
    padRight: Number(el.dataset.padRight),
    padTop: Number(el.dataset.padTop),
    padBottom: Number(el.dataset.padBottom),
  }));
  check(
    [dragGeom.viewTmin, dragGeom.viewTmax, dragGeom.frameDuration, dragGeom.padLeft, dragGeom.padRight, dragGeom.padTop, dragGeom.padBottom].every(Number.isFinite)
      && dragGeom.padLeft > 0 && dragGeom.padRight > 0 && dragGeom.frameDuration > 0,
    'Canvas 暴露视图/边距/帧时长数据属性（用于精确窗口拖动）', dragGeom,
  );
  const plotW = waveBox.width - dragGeom.padLeft - dragGeom.padRight;
  const plotH = waveBox.height - dragGeom.padTop - dragGeom.padBottom;
  const xOfMs = (ms) => waveBox.x + dragGeom.padLeft + ((ms - dragGeom.viewTmin) / (dragGeom.viewTmax - dragGeom.viewTmin)) * plotW;
  // smoke_mean 在 CH3，实际显示顺序为 CH1/2/3/5，拖动只命中本轨道的窗口。
  const dragY = waveBox.y + dragGeom.padTop + plotH * 2.5 / 4;
  const rightEdgeX = xOfMs(80);
  const putBeforeDrag = writeRequestsTo('PUT', '/api/measurements').length;
  await page.mouse.move(rightEdgeX, dragY);
  await page.mouse.down();
  await page.waitForSelector('[data-testid="waveform-window-preview"][data-tag="smoke_mean"]', { timeout: 5000 });
  check(true, '窗口解锁后指针按下目标边界显示拖动预览');
  await page.mouse.move(rightEdgeX + 42, dragY, { steps: 8 });
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="waveform-window-preview"][data-tag="smoke_mean"]');
    return !!el && Number(el.getAttribute('data-end-ms')) > 80 && el.getAttribute('data-mode') === 'end';
  }, null, { timeout: 5000 });
  const previewText = await page.locator('[data-testid="waveform-window-preview"]').innerText();
  check(previewText.includes('待提交') && previewText.includes('smoke_mean'), '拖动中仅显示“待提交”预览文本', previewText);
  const previewEnd = Number(await page.locator('[data-testid="waveform-window-preview"]').getAttribute('data-end-ms'));
  const previewStart = Number(await page.locator('[data-testid="waveform-window-preview"]').getAttribute('data-start-ms'));
  check(previewStart === 20 && previewEnd > 80 && previewEnd <= dragGeom.frameDuration + 1e-6, '拖动预览起始保持 20ms、结束增大且在帧时长内', { previewStart, previewEnd, frameDuration: dragGeom.frameDuration });
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeDrag, '拖动过程中不连续发送写请求（预览阶段 0 PUT）');
  await page.mouse.up();
  await page.waitForFunction(() => document.querySelector('[data-testid="waveform-window-preview"]') === null, null, { timeout: 5000 });
  await waitFor(() => writeRequestsTo('PUT', '/api/measurements').length === putBeforeDrag + 1, { label: '松开后仅 1 次完整快照 PUT', timeout: 8000 });
  await waitPhase('measurement-status', 'applied', 20000);
  await waitActiveRevision(3, 20000);
  currentRevision = 3;
  await waitReadingValue('smoke_mean');
  const dragPut = writeRequestsTo('PUT', '/api/measurements').at(-1);
  const dragBody = JSON.parse(dragPut.postData);
  check(Array.isArray(dragBody.specs) && dragBody.specs.length === 21 && dragBody.specs.every((spec) => JSON.stringify(Object.keys(spec).sort()) === JSON.stringify(SPEC_KEYS)), '拖动松开提交完整 21 条快照且每条严格 11 字段');
  const dragMean = dragBody.specs.find((spec) => spec.tag === 'smoke_mean');
  check(dragMean && dragMean.start_ms === 20 && dragMean.end_ms === previewEnd, '拖动提交的 smoke_mean 窗口与最后一次预览一致', { dragMean, previewEnd });
  check(dragBody.specs.find((spec) => spec.tag === 'smoke_vpp').end_ms === 60, '拖动提交保留其它测量定义不变');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '拖动提交后草稿与已生效一致');
  const dragMeanRow = await page.getByTestId('active-measurement-smoke_mean').textContent();
  const dragWindowMatch = /20 ms\s*[–-]\s*(\d+(?:\.\d+)?) ms/.exec(dragMeanRow || '');
  check(
    dragWindowMatch && Math.abs(Number(dragWindowMatch[1]) - previewEnd) <= 0.01,
    '已生效行显示拖动后的新窗口（20 ms – 预览结束值）',
    dragMeanRow,
  );
  await sleep(600);
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeDrag + 1, '拖动松开后无重复提交（仍仅 1 次 PUT）');
  await screenshot('06e-window-dragged.png');

  // 数字起止编辑结束（解锁+选中）：blur/change 提交一次；先暂停真实显示流以确定性验证趋势清理。
  await waitFor(
    async () => Number(await page.getByTestId('trend-legend-smoke_mean').getAttribute('data-points')) >= 12,
    { label: '数字编辑前 smoke_mean 趋势累积到足够点数（用于辨别旧历史是否被清理）', timeout: 15000 },
  );
  const prePruneMeanPoints = Number(await page.getByTestId('trend-legend-smoke_mean').getAttribute('data-points'));
  const prePruneVppPoints = Number(await page.getByTestId('trend-legend-smoke_vpp').getAttribute('data-points'));
  const prePruneM3Points = Number(await page.getByTestId('trend-legend-m3').getAttribute('data-points'));
  check(prePruneMeanPoints >= 2 && prePruneVppPoints >= 2 && prePruneM3Points >= 2, '数字编辑前趋势已累积（smoke_mean/smoke_vpp/m3）', {
    prePruneMeanPoints, prePruneVppPoints, prePruneM3Points,
  });
  stripStateFitted = true;
  dropDisplayToPage = true;
  await sleep(450);
  const putBeforeNumeric = writeRequestsTo('PUT', '/api/measurements').length;
  await page.getByTestId('measurement-end-16').fill('110');
  await page.getByTestId('measurement-end-16').press('Tab');
  await waitFor(() => writeRequestsTo('PUT', '/api/measurements').length === putBeforeNumeric + 1, { label: '数字编辑结束自动提交 1 次 PUT', timeout: 8000 });
  await waitPhase('measurement-status', 'applied', 20000);
  await waitActiveRevision(4, 20000);
  currentRevision = 4;
  const numericPut = writeRequestsTo('PUT', '/api/measurements').at(-1);
  const numericBody = JSON.parse(numericPut.postData);
  const numericMean = numericBody.specs.find((spec) => spec.tag === 'smoke_mean');
  check(numericMean && numericMean.start_ms === 20 && numericMean.end_ms === 110, '数字编辑结束提交 smoke_mean 20–110ms', numericMean);
  check(numericBody.specs.length === 21 && numericBody.specs.every((spec) => JSON.stringify(Object.keys(spec).sort()) === JSON.stringify(SPEC_KEYS)), '数字编辑提交同样为完整 21 条、11 字段快照');
  await sleep(750);
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeNumeric + 1, '数字起止 change+blur 只提交一次（无重复 PUT）');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '数字编辑提交后草稿与已生效一致');
  const numericMeanRow = await page.getByTestId('active-measurement-smoke_mean').textContent();
  check(/20 ms\s*[–-]\s*110 ms/.test(numericMeanRow || ''), '已生效 smoke_mean 更新为 20–110 ms', numericMeanRow);

  // 测量 revision 变化（smoke_mean 定义改变）→ 趋势清理改定义 tag 旧历史；未变化 tag 保留历史。
  await sleep(850);
  const postPruneMeanCount = await page.locator('[data-testid="trend-legend-smoke_mean"]').count();
  const postPruneMeanPoints = postPruneMeanCount === 0
    ? 0
    : Number(await page.getByTestId('trend-legend-smoke_mean').getAttribute('data-points'));
  const keptVppPoints = Number(await page.getByTestId('trend-legend-smoke_vpp').getAttribute('data-points'));
  const keptM3Points = Number(await page.getByTestId('trend-legend-m3').getAttribute('data-points'));
  check(
    postPruneMeanPoints < prePruneMeanPoints,
    '改定义 tag 的趋势旧历史被清理（点数从变更前大幅回退，不沿用旧历史）',
    { prePruneMeanPoints, postPruneMeanPoints, postPruneMeanCount },
  );
  check(
    keptVppPoints >= prePruneVppPoints && keptM3Points >= prePruneM3Points,
    '未改定义 tag（smoke_vpp/m3）的趋势点数保留且不减少',
    { prePruneVppPoints, keptVppPoints, prePruneM3Points, keptM3Points },
  );
  check((await page.locator('[data-testid="trend-empty"]').count()) === 0, '仍有未变 tag 曲线，趋势不显示空态');
  // 恢复真实转发：新 revision 下的 smoke_mean 曲线重新出现。
  stripStateFitted = false;
  dropDisplayToPage = false;
  await waitReadingValue('smoke_mean');
  await page.waitForSelector('[data-testid="trend-legend-smoke_mean"]', { state: 'attached', timeout: 12000 });
  await waitFor(async () => Number(await page.getByTestId('trend-legend-smoke_mean').getAttribute('data-points')) >= 1, { label: '改定义 tag 的新 revision 曲线重新累积', timeout: 12000 });
  check(true, '改定义 tag 在新 revision 下重新建立趋势曲线');
  check((await page.getByTestId('trend-legend-smoke_vpp').getAttribute('data-points')) >= keptVppPoints, '未改定义 tag 趋势历史持续累积未被清空');
  await screenshot('06f-trend-pruned.png');

  // 锁定窗口编辑并清除选中。
  await page.getByTestId('measurement-window-edit-toggle').click();
  await waitAttr('waveform-window-lock', 'data-locked', 'true', 6000);
  check((await page.getByTestId('measurement-window-edit-state').getAttribute('data-unlocked')) === 'false', '再次点击锁定窗口编辑');
  await page.getByTestId('measurement-selection-clear').click();
  await waitFor(async () => (await page.getByTestId('measurement-selection-indicator').getAttribute('data-selected-tag')) === '', { label: '清除测量选中', timeout: 5000 });
  check((await page.getByTestId('measurement-window-chip-smoke_mean').getAttribute('data-selected')) === 'false', '清除选中后窗口标签取消高亮');
  check((await page.getByTestId('waveform-view-meta').textContent()).includes('已缩放/平移') === false, '清除选中不改变当前视野');

  // 修改已有 Mean（m3）时间窗并显式提交。
  await page.getByTestId('measurement-end-0').fill('30');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交'), '修改已有 Mean 只改草稿');
  check((await page.getByTestId('active-measurement-m3').innerText()).includes('29 ms'), '未提交时已生效 m3 仍显示 21–29 ms');
  const putBeforeM3 = writeRequestsTo('PUT', '/api/measurements').length;
  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'applied', 20000);
  await waitActiveRevision(5, 20000);
  currentRevision = 5;
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeM3 + 1, '显式提交 m3 编辑仅 1 次 PUT');
  const m3Text = await page.getByTestId('active-measurement-m3').innerText();
  check(m3Text.includes('21 ms') && m3Text.includes('30 ms'), '已生效 m3 时间窗更新为 21–30 ms', m3Text);
  await waitReadingValue('m3');
  const m3Body = JSON.parse(writeRequestsTo('PUT', '/api/measurements').at(-1).postData);
  const m3Spec = m3Body.specs.find((spec) => spec.tag === 'm3');
  check(m3Spec && m3Spec.end_ms === 30 && Object.keys(m3Spec).length === 11, '编辑提交的完整快照含 m3.end_ms=30 且严格 11 字段');
  check(m3Body.specs.find((spec) => spec.tag === 'smoke_mean').end_ms === 110, 'm3 编辑提交保留 smoke_mean 20–110ms 草稿定义');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 21, '编辑后仍为完整 21 条快照');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), 'm3 提交后草稿与已生效一致');

  // 草稿校验失败：重复 tag / Ratio 分子分母相同；不生效、不发送、不改变 revision。
  const putBeforeValidation = writeRequestsTo('PUT', '/api/measurements').length;
  await page.getByTestId('measurement-tag-16').fill('m3');
  await page.waitForSelector('[data-testid="measurement-validation"]', { timeout: 5000 });
  check((await page.getByTestId('measurement-validation').innerText()).includes('tag 重复'), '重复 tag 显示草稿校验错误');
  check(await page.getByTestId('measurement-submit').isDisabled(), '草稿校验错误时提交按钮禁用');
  check((await activeRevisionNumber()) === 5, '校验错误不改变已生效 revision');
  await page.getByTestId('measurement-tag-16').fill('smoke_mean');
  await page.waitForFunction(() => !document.querySelector('[data-testid="measurement-submit"]')?.disabled, null, { timeout: 5000 });
  await page.waitForFunction(() => document.querySelector('[data-testid="measurement-validation"]') === null, null, { timeout: 5000 });
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '修正重复 tag 后草稿重新与已生效一致');
  await page.getByTestId('measurement-denominator-20').selectOption('smoke_vpp');
  await page.waitForSelector('[data-testid="measurement-validation"]', { timeout: 5000 });
  const ratioValidation = await page.getByTestId('measurement-validation').innerText();
  check(ratioValidation.includes('分子与分母不能相同'), 'Ratio 分子分母相同显示校验错误', ratioValidation);
  check(await page.getByTestId('measurement-submit').isDisabled(), 'Ratio 校验错误时禁止提交');
  check((await activeRevisionNumber()) === 5, 'Ratio 校验错误不改变已生效 revision');
  await page.getByTestId('measurement-denominator-20').selectOption('smoke_vmax');
  await page.waitForFunction(() => !document.querySelector('[data-testid="measurement-submit"]')?.disabled, null, { timeout: 5000 });
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeValidation, '草稿校验错误/修正期间不发送任何写请求');

  /* ── 3i. 清空测量 → 无 active 时 feedback 新增不可用 → 再新增 smoke_mean2 → 设备换代清空趋势 ── */
  section('3i. 清空草稿/空快照清空 → 无 active 不可新增反馈 → smoke_mean2 → 再次 apply 换代清空趋势');
  const putBeforeClear = writeRequestsTo('PUT', '/api/measurements').length;
  await page.getByTestId('measurement-clear').click();
  await page.waitForSelector('[data-testid="measurement-draft-empty"]');
  check((await page.locator('[data-testid="measurement-draft-rows"] .draft-row-group').count()) === 0, '清空只清本地草稿行');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 21, '清空草稿后已生效列表仍为 21 条');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v5'), '清空草稿不改变已生效 revision');
  await sleep(450);
  check(writeRequestsTo('PUT', '/api/measurements').length === putBeforeClear, '清空草稿不发送写请求');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交'), '清空草稿后标记为未提交更改');
  await page.getByTestId('measurement-submit').click();
  await waitPhase('measurement-status', 'applied', 20000);
  await waitActiveRevision(6, 20000);
  currentRevision = 6;
  await page.waitForSelector('[data-testid="active-measurements-empty"]', { timeout: 8000 });
  check((await activeRevisionNumber()) === 6, '空快照提交后 revision v6 且已生效列表清空');
  const emptyBody = JSON.parse(writeRequestsTo('PUT', '/api/measurements').at(-1).postData);
  check(Array.isArray(emptyBody.specs) && emptyBody.specs.length === 0, '空快照 specs=[] 可清空已生效测量');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '清空提交后草稿与已生效一致（均为空）');
  await openTool('trends');
  await page.waitForSelector('[data-testid="trend-empty"]', { timeout: 8000 });
  check((await page.locator('[data-testid="trend-legend"] button').count()) === 0, '测量清空后旧趋势曲线全部清理');
  check((await page.locator('[data-testid="waveform-window-picker"] button').count()) === 0, '测量清空后画布窗口标签全部移除');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 0, '已生效测量为空');
  // 无 active 测量时：不能创建反馈任务。
  await openTool('feedback');
  await waitFor(async () => (await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '0', { label: '清空测量后反馈任务均暂停', timeout: 10000 });
  check(await page.getByTestId('feedback-add-unavailable').isVisible(), '无 active 测量时显示 feedback-add-unavailable 提示');
  const addUnavailableText = await page.getByTestId('feedback-add-unavailable').innerText();
  check(addUnavailableText.includes('当前没有生效测量') && addUnavailableText.includes('无法创建反馈任务'), '不可新增提示说明原因', addUnavailableText);
  check(await page.getByTestId('feedback-add-open').isDisabled(), '无 active 测量时新增反馈按钮禁用');
  const addOpenReqsBefore = writeRequestsTo('POST', '/api/feedback/workers').length;
  await page.getByTestId('feedback-add-open').click({ force: true }).catch(() => {});
  await sleep(250);
  check((await page.locator('[data-testid="feedback-add-form"]').count()) === 0, '无 active 测量时点击新增不会打开/发送表单');
  check(writeRequestsTo('POST', '/api/feedback/workers').length === addOpenReqsBefore, '无 active 测量时未发送新增反馈请求');
  check((await page.getByTestId('feedback-worker-w1').getAttribute('data-status')) === 'paused', '测量清空后原 w1 目标缺失被核心暂停（不伪造 running）');
  await page.getByTestId('feedback-worker-w1').click();
  const w1InvalidReason = await page.getByTestId('feedback-worker-reason-w1').innerText();
  check(w1InvalidReason.includes('输入无效') || w1InvalidReason.includes('测量项'), 'w1 显示核心“输入无效/测量项缺失”暂停原因', w1InvalidReason);

  // 再新增一条 smoke_mean2 并提交生效（后续启动恢复/趋势换代对象）。
  await openTool('measurements');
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
  await waitActiveRevision(7, 20000);
  currentRevision = 7;
  await waitReadingValue('smoke_mean2');
  await page.waitForSelector('[data-testid="trend-legend-smoke_mean2"]', { state: 'attached', timeout: 12000 });
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '重新新增的 Mean 成为唯一已生效测量');
  check((await page.getByTestId('active-measurement-smoke_mean2').innerText()).includes('CH2'), '新 Mean 通道 CH2 生效');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '新增 Mean 提交后草稿与已生效一致');
  check((await page.locator('[data-testid="trend-empty"]').count()) === 0, '新测量有效读数后趋势恢复显示');
  check((await page.locator('[data-testid="trend-legend-m3"]').count()) === 0 && (await page.locator('[data-testid="trend-legend-smoke_mean"]').count()) === 0, '测量 revision 清空重建后旧 tag 趋势不再存在');

  // 单行删除：只改草稿，不立即影响已生效列表。
  await page.getByTestId('measurement-add').click();
  await page.waitForSelector('[data-testid="measurement-row-1"]');
  check((await page.getByTestId('measurement-tag-1').inputValue()) === 'mean1', '再次新增行生成唯一默认 tag=mean1');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('未提交'), '新增第二行后草稿标记为未提交更改');
  await page.getByTestId('measurement-delete-1').click();
  await page.waitForFunction(() => document.querySelectorAll('[data-testid="measurement-row-1"]').length === 0, null, { timeout: 5000 });
  check((await page.locator('[data-testid="measurement-draft-rows"] .draft-row-group').count()) === 1, '单行删除只移除对应草稿行');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '删除草稿行不影响当前已生效列表');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '删除多余草稿行后重新与已生效一致');

  // 设备换代：清空旧波形/读数/趋势，再按新代次重新累积。
  await waitFor(async () => Number(await page.getByTestId('trend-legend-smoke_mean2').getAttribute('data-points')) >= 2, { label: '换代前 smoke_mean2 趋势累积', timeout: 12000 });
  dropDisplayToPage = true;
  await sleep(400);
  const genBeforeReapply = Number(await page.getByTestId('device-generation').innerText());
  const cfgRevBeforeReapply = Number((await page.getByTestId('config-revision').innerText()).replace(/[^\d]/g, ''));
  const writesBeforeReapply = writeCount();
  await openTool('device');
  await page.getByTestId('apply-device').click();
  await waitFor(async () => Number(await page.getByTestId('device-generation').innerText()) !== genBeforeReapply, { label: '再次 apply 产生新设备代次', timeout: 20000 });
  await waitPhase('apply-result', 'applied', 25000);
  const deviceGeneration2 = Number(await page.getByTestId('device-generation').innerText());
  check(Number.isInteger(deviceGeneration2) && deviceGeneration2 > genBeforeReapply, '再次显式 apply 产生新设备代次', { genBeforeReapply, deviceGeneration2 });
  await waitFor(() => writeCount() === writesBeforeReapply + 1, { label: '再次 apply 仅 1 个写请求', timeout: 6000 });
  const stateReapply = await fetchState();
  check(stateReapply.device.generation === deviceGeneration2 && stateReapply.device.config_revision === cfgRevBeforeReapply + 1, '再次 apply 后设备代次/配置版本推进', {
    generation: stateReapply.device.generation, config_revision: stateReapply.device.config_revision,
  });
  check(stateReapply.device.state === 'simulating' && stateReapply.device.output_allowed === false, '再次 apply 仍为模拟器且无真实输出许可');
  check(stateReapply.measurement.revision === 7 && stateReapply.measurement.specs.length === 1 && stateReapply.measurement.specs[0].tag === 'smoke_mean2', '设备换代不改变已生效测量 revision v7');
  check(stateReapply.feedback.total_count === 2 && stateReapply.feedback.running_count === 0, '设备换代不自动恢复暂停的反馈任务（仍 0/2）');
  await waitFor(async () => (await page.locator('[data-testid="trend-legend-smoke_mean2"]').count()) === 0, { label: '设备换代清空趋势曲线', timeout: 8000 });
  await page.waitForSelector('[data-testid="trend-empty"]', { state: 'attached', timeout: 8000 });
  check((await page.locator('[data-testid="trend-empty"]').count()) === 1, '设备换代后趋势显示空态（不沿用旧代次曲线）');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v7'), '换代后 measurement revision 仍为 v7');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '换代后已生效测量仍为 1 条');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '换代后草稿与已生效仍一致');
  await screenshot('06g-generation-cleared.png');

  // 恢复真实显示流：新代次波形/读数/趋势重新建立。
  dropDisplayToPage = false;
  await page.waitForFunction(
    (gen) => Number(document.querySelector('[data-testid="waveform-meta"] [data-meta="generation"] .meta-val')?.textContent) === gen,
    deviceGeneration2,
    { timeout: 15000 },
  );
  await waitReadingValue('smoke_mean2');
  await page.waitForSelector('[data-testid="trend-legend-smoke_mean2"]', { state: 'attached', timeout: 12000 });
  await waitFor(async () => Number(await page.getByTestId('trend-legend-smoke_mean2').getAttribute('data-points')) >= 1, { label: '新代次趋势重新累积', timeout: 12000 });
  await waitFor(async () => (await page.locator('[data-testid="trend-empty"]').count()) === 0, { label: '新代次趋势空态消失', timeout: 6000 });
  const readingMetaReapply = await page.getByTestId('reading-meta').innerText();
  check(readingMetaReapply.includes('代次') && readingMetaReapply.includes('测量 v7') && /读数帧 #\d+/.test(readingMetaReapply), '换代后读数重新配对当前代次 + revision v7', readingMetaReapply);
  check((await page.getByTestId('waveform-overlay').count()) === 0, '换代后收到新代次波形，遮罩消失');
  check((await page.getByTestId('waveform-meta').textContent()).includes('模拟器'), '换代后波形元数据来源仍为模拟器');
  check(writeCount() === writesBeforeReapply + 1, '换代恢复期间没有再发送其它写请求');
  await screenshot('06h-generation-restored.png');

  /* ── 3j. 反馈真实 CRUD：移除确认取消 → 新增无目标任务 → PID/旧 revision 冲突 → 目标 DAC 暂停 → 人工 resume 仍暂停 → target=null → 恢复/暂停/移除 ── */
  section('3j. 反馈真实 CRUD：新增无目标 → PID → 旧 pid_revision 冲突 → 目标 DAC 暂停 → 人工放行仍暂停 → target=null → 暂停/恢复/移除');
  // 先移除已无效的 w1；确认对话框“取消”不发送任何请求。
  const deleteBeforeCancel = writeRequestsTo('DELETE', '/api/feedback/workers/w1').length;
  await openTool('feedback');
  await page.getByTestId('feedback-worker-w1').click();
  await page.getByTestId('feedback-remove-w1').click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]', { timeout: 5000 });
  check((await page.getByTestId('feedback-confirm-title').innerText()).includes('确认移除反馈任务'), '移除任务先弹自定义确认对话框');
  check((await page.getByTestId('feedback-confirm-message').innerText()).includes('w1'), '确认对话框说明将移除的任务');
  await page.getByTestId('feedback-confirm-cancel').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="feedback-confirm-dialog"]') === null, null, { timeout: 5000 });
  await sleep(350);
  check(writeRequestsTo('DELETE', '/api/feedback/workers/w1').length === deleteBeforeCancel, '取消移除确认不发送 DELETE');
  check((await page.locator('[data-testid="feedback-worker-w1"]').count()) === 1, '取消移除后任务仍存在');
  await page.getByTestId('feedback-remove-w1').click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]');
  await page.getByTestId('feedback-confirm-ok').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'remove' && el?.getAttribute('data-worker-id') === 'w1';
  }, null, { timeout: 15000 });
  await page.waitForFunction(() => document.querySelector('[data-testid="feedback-worker-w1"]') === null, null, { timeout: 8000 });
  await waitFor(async () => (await page.getByTestId('feedback-state-summary').getAttribute('data-total-count')) === '1', { label: '移除 w1 后总数 1', timeout: 8000 });
  check(writeRequestsTo('DELETE', '/api/feedback/workers/w1').length === deleteBeforeCancel + 1, '确认移除仅发送一次 DELETE');
  check((await page.locator('[data-testid="feedback-empty"]').count()) === 0 && (await page.locator('[data-testid="feedback-worker-w0"]').count()) === 1, '移除 w1 后保留启动恢复的 w0');

  // 新增无目标任务（复用释放的 w1）到当前 active smoke_mean2。
  await page.getByTestId('feedback-add-open').click();
  await page.waitForSelector('[data-testid="feedback-add-form"]');
  const crudId = await page.getByTestId('feedback-add-worker-id').inputValue();
  check(crudId === 'w1', '同编号重建 w1，保留已经存在的 w0', crudId);
  await page.getByTestId('feedback-add-measurement').selectOption('smoke_mean2');
  check((await page.getByTestId('feedback-add-target-type').inputValue()) === 'none', 'CRUD 任务默认链路 none（无真实目标）');
  await page.getByTestId('feedback-submit-add').click();
  await page.waitForFunction((workerId) => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'add' && el?.getAttribute('data-worker-id') === workerId;
  }, crudId, { timeout: 15000 });
  await page.waitForSelector(`[data-testid="feedback-worker-${crudId}"]`, { timeout: 10000 });
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status')) === 'running', { label: `${crudId} 无目标任务运行`, timeout: 12000 });
  await waitFor(async () => (await page.getByTestId('feedback-state-summary').getAttribute('data-total-count')) === '2' && (await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '1', { label: '新增 CRUD 任务后 2 任务 / 运行 1', timeout: 10000 });
  check((await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-pid-revision')) === '1', `新增 ${crudId} 同编号重建后 pid_revision=1`);
  check((await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-measurement-key')) === 'smoke_mean2', `${crudId} 订阅当前 active smoke_mean2`);
  check(await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('aria-pressed') === 'true', '同编号重建定位到新任务');
  await page.waitForFunction(() => document.querySelector('[data-testid="feedback-add-form"]') === null, null, { timeout: 5000 });

  // 编辑 PID（仅 PID，无确认）：base 1 → 成功 → revision 2；编辑表单成功后保持打开并刷新基准。
  await page.getByTestId(`feedback-edit-${crudId}`).click();
  await page.waitForSelector('[data-testid="feedback-edit-form"]');
  check((await page.getByTestId('feedback-edit-form').getAttribute('data-worker-id')) === crudId, '编辑表单绑定唯一 worker');
  check((await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision')) === '1', '打开编辑表单时 base revision=1');
  const pidBeforeEdit = writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/pid`).length;
  await page.getByTestId('feedback-edit-preset').fill('2.5');
  await page.getByTestId('feedback-edit-kp').fill('0.05');
  await page.getByTestId('feedback-edit-window-size').fill('20');
  check((await page.getByTestId('feedback-edit-dirty').innerText()).includes('仅 PID'), '编辑 PID 后 dirty 标记为仅 PID 参数');
  await page.getByTestId('feedback-submit-edit').click();
  await page.waitForFunction((workerId) => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'update_pid' && el?.getAttribute('data-worker-id') === workerId;
  }, crudId, { timeout: 15000 });
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-pid-revision')) === '2', { label: 'PID 成功 revision 递增为 2', timeout: 10000 });
  const pidReqs = writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/pid`);
  check(pidReqs.length === pidBeforeEdit + 1, '仅改 PID 时只发送一次 PUT /pid（无 target 请求）');
  const pidReqBody = JSON.parse(pidReqs.at(-1).postData);
  check(JSON.stringify(Object.keys(pidReqBody).sort()) === JSON.stringify(['expected_pid_revision', 'pid_config']), 'PUT /pid 请求体仅 pid_config + expected_pid_revision');
  check(pidReqBody.expected_pid_revision === 1, 'PUT /pid 使用打开表单时 expected_pid_revision=1');
  check(JSON.stringify(pidReqBody.pid_config) === JSON.stringify(fullPid({ preset_value: 2.5, kp: 0.05, window_size: 20 })), 'PUT /pid 提交完整 10 项 PID 编辑值', pidReqBody.pid_config);
  await waitFor(async () => (await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision')) === '2', { label: '编辑表单刷新基准为 revision 2', timeout: 10000 });
  check((await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status')) === 'running', 'PID 更新不改变无目标任务运行状态');
  check(writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/target`).length === 0, '仅 PID 编辑不发送 target 请求');
  const wPidText = await page.getByTestId(`feedback-worker-pid-${crudId}`).innerText();
  check(wPidText.includes('2.5') && wPidText.includes('0.05') && wPidText.includes('20'), '任务详情显示更新后的 PID 值', wPidText);

  // 旧 pid_revision 冲突：外部客户端先把服务端更新到 revision 3；UI 表单仍以 base 2 提交 → 拒绝且不覆盖运行时。
  const sessionToken = await page.evaluate(() => {
    const match = document.cookie.match(/(?:^|; )scope_session=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : '';
  });
  check(typeof sessionToken === 'string' && sessionToken.length > 0, '页面可读取本地会话 cookie 供授权写请求（非 HttpOnly 约定）');
  const externalPid = fullPid({ preset_value: 2.5, kp: 0.08, ki: 0.01, window_size: 20 });
  const externalResult = await page.evaluate(async ({ token, workerId, pid }) => {
    const response = await fetch(`/api/feedback/workers/${workerId}/pid`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Scope-Token': token, Origin: window.location.origin },
      body: JSON.stringify({ pid_config: pid, expected_pid_revision: 2 }),
    });
    return { status: response.status, body: await response.json() };
  }, { token: sessionToken, workerId: crudId, pid: externalPid });
  check(externalResult.status === 200 && externalResult.body.ok === true, '（测试侧外部更新）服务端 PID 已推进到 revision 3', externalResult);
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-pid-revision')) === '3', { label: '外部更新后任务卡 revision 3', timeout: 10000 });
  await page.getByTestId('feedback-edit-kp').fill('0.07');
  await page.getByTestId('feedback-submit-edit').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'failed' && el?.getAttribute('data-action') === 'update_pid';
  }, null, { timeout: 15000 });
  const conflictResult = await page.getByTestId('feedback-command-result').innerText();
  check(conflictResult.includes('未生效') && (conflictResult.includes('PID configuration changed') || conflictResult.includes('重新') || conflictResult.includes('版本')), '旧 revision 冲突显示未生效并保留服务端原因', conflictResult);
  const conflictEditValidation = await page.getByTestId('feedback-edit-validation').innerText();
  check(conflictEditValidation.includes('冲突') || conflictEditValidation.includes('重新读取') || conflictEditValidation.includes('PID configuration changed'), '旧 revision 冲突在编辑区提示重新读取最新数据', conflictEditValidation);
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-pid-revision')) === '3', { label: '冲突后运行时 revision 仍为 3', timeout: 10000 });
  const conflictWorkerPid = await page.getByTestId(`feedback-worker-pid-${crudId}`).innerText();
  check(conflictWorkerPid.includes('0.08') && !conflictWorkerPid.includes('0.07'), '旧 revision 提交未覆盖运行时 PID（仍为外部更新值 0.08）', conflictWorkerPid);
  await sleep(500);
  check(
    writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/pid`).length === pidBeforeEdit + 3,
    '旧 revision 冲突后不自动重试（仅 UI 成功 1 次 + 外部 1 次 + UI 冲突 1 次）',
    writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/pid`).length,
  );
  // 重新读取最新编辑数据：基准回到 2，表单值恢复服务端运行时配置。
  await page.getByTestId('feedback-edit-reload').click();
  await waitFor(async () => (await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision')) === '3', { label: '重新读取后 base revision=3', timeout: 10000 });
  check((await page.getByTestId('feedback-edit-kp').inputValue()) === '0.08' && (await page.getByTestId('feedback-edit-window-size').inputValue()) === '20', '重新读取后编辑表单回填最新 PID');
  await screenshot('07a-feedback-pid-conflict.png');

  // 目标编辑：DAC 回环地址（不连网/不输出）；有变更→确认；取消确认不发请求；确认后核心暂停、revision 递增。
  const targetPutsBefore = writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/target`).length;
  const pidPutsBeforeTarget = writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/pid`).length;
  await page.getByTestId('feedback-edit-target-type').selectOption('dac');
  await page.waitForSelector('[data-testid="feedback-edit-dac-fields"]');
  check((await page.locator('[data-testid="feedback-edit-risk"]').count()) === 1, '编辑为目标链路时显示真实输出风险提示');
  await page.getByTestId('feedback-edit-dac-ip').fill('127.0.0.1');
  await page.getByTestId('feedback-edit-dac-port').fill('9');
  await page.getByTestId('feedback-edit-dac-scale').fill('1.5');
  await page.getByTestId('feedback-submit-edit').click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]', { timeout: 5000 });
  check((await page.getByTestId('feedback-confirm-title').innerText()).includes('确认变更目标链路'), '目标变更先弹确认对话框');
  const targetConfirmText = await page.getByTestId('feedback-confirm-message').innerText();
  check(targetConfirmText.includes('核心会把任务暂停') && targetConfirmText.includes('不会自动恢复输出'), '目标确认说明核心将暂停任务/不自动恢复输出', targetConfirmText);
  await page.getByTestId('feedback-confirm-cancel').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="feedback-confirm-dialog"]') === null, null, { timeout: 5000 });
  await sleep(350);
  check(writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/target`).length === targetPutsBefore, '取消目标变更确认不发送 target 请求');
  check((await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status')) === 'running', '取消目标变更后任务仍 running');
  check((await page.getByTestId('feedback-edit-dac-ip').inputValue()) === '127.0.0.1', '取消确认保留用户编辑表单值');
  await page.getByTestId('feedback-submit-edit').click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]');
  await page.getByTestId('feedback-confirm-ok').click();
  await page.waitForFunction((workerId) => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'update_target' && el?.getAttribute('data-worker-id') === workerId;
  }, crudId, { timeout: 15000 });
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-pid-revision')) === '4', { label: '目标更新后 pid_revision=4', timeout: 10000 });
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status')) === 'paused', { label: '目标更新后核心暂停任务', timeout: 10000 });
  const targetPuts = writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/target`);
  check(targetPuts.length === targetPutsBefore + 1, '确认目标变更后仅 1 次 PUT /target');
  const targetReqBody = JSON.parse(targetPuts.at(-1).postData);
  check(JSON.stringify(Object.keys(targetReqBody).sort()) === JSON.stringify(['expected_pid_revision', 'target']), 'PUT /target 请求体仅 target + expected_pid_revision');
  check(targetReqBody.expected_pid_revision === 3, '仅改 target 使用当前已知 pid_revision=3');
  check(JSON.stringify(targetReqBody.target) === JSON.stringify({ type: 'DACTarget', ip: '127.0.0.1', port: 9, scale: 1.5 }), 'PUT /target 提交 DAC 回环目标对象（不指向真实设备）', targetReqBody.target);
  check(writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/pid`).length === pidPutsBeforeTarget, '仅改 target 时不发送 PID PUT');
  check((await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-target-real')) === 'true', '更新后任务标记真实目标');
  const targetChainText = await page.getByTestId(`feedback-worker-chain-${crudId}`).innerText();
  check(targetChainText.includes('真实目标') && /dac/i.test(targetChainText) && targetChainText.includes('127.0.0.1:9'), '任务链路显示 DAC 回环目标', targetChainText);
  const targetReasonText = await page.getByTestId(`feedback-worker-reason-${crudId}`).innerText();
  check(targetReasonText.includes('禁止输出') || targetReasonText.includes('手动恢复') || targetReasonText.includes('待确认'), '目标更新后显示核心暂停原因（mock 无输出许可）', targetReasonText);
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '0', '目标更新后状态 running_count=0（不伪装 running）');
  await waitFor(async () => (await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision')) === '4', { label: '目标更新后编辑基准 revision 4', timeout: 10000 });
  const stateAfterTarget = await fetchState();
  check(stateAfterTarget.device.output_allowed === false && stateAfterTarget.feedback.running_count === 0, '后端权威状态仍无输出许可且任务暂停');
  await screenshot('07b-feedback-target-paused.png');
  await page.getByTestId('feedback-edit-cancel').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="feedback-edit-form"]') === null, null, { timeout: 5000 });

  // 人工 resume（带真实目标）：必须先确认；回执即使 ok 也不能显示 running；mock/无许可下核心保持暂停。
  const resumeReqsBefore = writeRequestsTo('POST', `/api/feedback/workers/${crudId}/resume`).length;
  await page.getByTestId(`feedback-resume-${crudId}`).click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]');
  const resumeTitle = await page.getByTestId('feedback-confirm-title').innerText();
  const resumeMsg = await page.getByTestId('feedback-confirm-message').innerText();
  check(resumeTitle.includes('人工放行') && resumeTitle.includes('恢复输出'), '真实目标 resume 确认标题含“人工放行 / 恢复输出”', resumeTitle);
  check(resumeMsg.includes('不会把任务标记为 running') && resumeMsg.includes('核心仍校验'), 'resume 确认说明回执不授予运行/许可，核心仍校验', resumeMsg);
  await page.getByTestId('feedback-confirm-ok').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-action') === 'resume' && ['failed', 'ok', 'unknown'].includes(el?.getAttribute('data-phase'));
  }, null, { timeout: 15000 });
  await sleep(700);
  check(writeRequestsTo('POST', `/api/feedback/workers/${crudId}/resume`).length === resumeReqsBefore + 1, '确认后仅发送一次 resume 请求');
  const afterResumeStatus = await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status');
  check(afterResumeStatus === 'paused', 'mock/无输出许可下人工 resume 后任务仍 paused（不因回执显示 running）', afterResumeStatus);
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '0', 'resume 后权威 running_count 仍为 0');
  const afterResumeReason = await page.getByTestId(`feedback-worker-reason-${crudId}`).innerText();
  check(afterResumeReason.includes('禁止输出') || afterResumeReason.includes('手动恢复'), 'resume 后仍显示核心暂停原因（禁止输出/需手动恢复）', afterResumeReason);
  const afterResumeCommand = await page.getByTestId('feedback-command-result').innerText();
  check(
    afterResumeCommand.includes('回执不代表任务已运行') || afterResumeCommand.includes('未生效') || afterResumeCommand.includes('禁止输出') || afterResumeCommand.includes('以实时状态为准'),
    'resume 回执文案明确不把受理当 running/已许可', afterResumeCommand,
  );
  check((await page.locator(`[data-testid="feedback-worker-sender-error-${crudId}"]`).count()) === 0, '带真实目标任务保持暂停、未创建 sender（无 sender_error）');
  const stateAfterResume = await fetchState();
  check(stateAfterResume.feedback.running_count === 0 && stateAfterResume.feedback.total_count === 2, '后端权威 resume 后 running 0/2（核心许可阻止输出）');
  await screenshot('07c-feedback-resume-still-paused.png');

  // 移除目标（target=null）：编辑目标为 none → 确认 → 目标移除且核心显式暂停。
  await page.getByTestId(`feedback-edit-${crudId}`).click();
  await page.waitForSelector('[data-testid="feedback-edit-form"]');
  check((await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision')) === '4', '目标移除前编辑基准 revision=4');
  const targetPutsBeforeNull = writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/target`).length;
  await page.getByTestId('feedback-edit-target-type').selectOption('none');
  await page.waitForFunction(() => document.querySelector('[data-testid="feedback-edit-dac-fields"]') === null, null, { timeout: 5000 });
  check((await page.getByTestId('feedback-edit-none-note').innerText()).includes('target=null'), 'Target 选择 none 时提示显式移除目标（target=null）');
  await page.getByTestId('feedback-submit-edit').click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]');
  await page.getByTestId('feedback-confirm-ok').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'update_target';
  }, null, { timeout: 15000 });
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-pid-revision')) === '5', { label: '移除目标后 pid_revision=5', timeout: 10000 });
  check(writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/target`).length === targetPutsBeforeNull + 1, '移除目标仅发送一次 PUT /target');
  const nullTargetReq = JSON.parse(writeRequestsTo('PUT', `/api/feedback/workers/${crudId}/target`).at(-1).postData);
  check(nullTargetReq.target === null && nullTargetReq.expected_pid_revision === 4, 'PUT /target 显式 target=null、expected_pid_revision=4', nullTargetReq);
  check((await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-target-real')) === 'false', 'target=null 后任务不再标记真实目标');
  check((await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status')) === 'paused', 'target=null 更新后核心显式暂停等待人工恢复');
  const nullChain = await page.getByTestId(`feedback-worker-chain-${crudId}`).innerText();
  check(nullChain.includes('无真实目标'), 'target=null 后链路显示无真实目标', nullChain);
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '0', 'target=null 后 running_count=0（等待人工恢复）');
  await waitFor(async () => (await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision')) === '5', { label: 'target=null 后编辑基准 revision 5', timeout: 10000 });
  await page.getByTestId('feedback-edit-cancel').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="feedback-edit-form"]') === null, null, { timeout: 5000 });

  // 无目标人工恢复：确认后核心允许 running；随后暂停/恢复各一次（pause 立即发，resume 先确认）。
  await page.getByTestId(`feedback-resume-${crudId}`).click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]');
  const freeResumeTitle = await page.getByTestId('feedback-confirm-title').innerText();
  check(freeResumeTitle.includes('确认恢复反馈任务'), '无目标任务的 resume 使用独立确认标题', freeResumeTitle);
  await page.getByTestId('feedback-confirm-ok').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'resume';
  }, null, { timeout: 15000 });
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status')) === 'running', { label: '无目标任务 resume 后 running', timeout: 10000 });
  await waitFor(async () => (await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '1', { label: '无目标 resume 后 running_count=1', timeout: 10000 });
  check(true, '无目标 worker 人工恢复后核心允许运行');
  const pauseReqsBefore = writeRequestsTo('POST', `/api/feedback/workers/${crudId}/pause`).length;
  await page.getByTestId(`feedback-pause-${crudId}`).click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'pause';
  }, null, { timeout: 15000 });
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status')) === 'paused', { label: 'pause 后 paused', timeout: 10000 });
  check(writeRequestsTo('POST', `/api/feedback/workers/${crudId}/pause`).length === pauseReqsBefore + 1, 'pause 立即发送（无确认）且仅 1 次请求');
  check((await page.locator('[data-testid="feedback-confirm-dialog"]').count()) === 0, 'pause 不弹确认对话框');
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '0', 'pause 后 running_count=0');
  await page.getByTestId(`feedback-resume-${crudId}`).click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]');
  await page.getByTestId('feedback-confirm-ok').click();
  await waitFor(async () => (await page.getByTestId(`feedback-worker-${crudId}`).getAttribute('data-status')) === 'running', { label: '再次 resume 后 running', timeout: 12000 });
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '1', '无目标 resume 后 running_count=1');

  // PID 与目标同时变更。拦住第一次成功回执，在原表单读回版本前由另一个客户端提交真实 PID 修改。
  section('3k. PID 成功与目标提交之间版本推进，旧表单不覆盖新任务');
  await page.getByTestId('feedback-edit-' + crudId).click();
  await page.waitForSelector('[data-testid="feedback-edit-form"]');
  const combinedBase = Number(await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision'));
  const apiWorker = '/api/feedback/workers/' + crudId;
  const beforeTargetCount = writeRequestsTo('PUT', apiWorker + '/target').length;
  const beforePidCount = writeRequestsTo('PUT', apiWorker + '/pid').length;
  const concurrentPid = fullPid({ preset_value: 2.5, kp: 0.091, ki: 0.01, window_size: 20 });
  let interleaved = null;
  await page.route('**' + apiWorker + '/pid', async (route) => {
    const first = await route.fetch();
    const response = await page.request.put(base + apiWorker + '/pid', {
      headers: { 'X-Scope-Token': sessionToken, Origin: base },
      data: { pid_config: concurrentPid, expected_pid_revision: combinedBase + 1 },
    });
    interleaved = { first: await first.json(), second: await response.json() };
    await route.fulfill({ response: first });
  }, { times: 1 });
  async function submitCombinedEdit(kp) {
    await page.getByTestId('feedback-edit-kp').fill(String(kp));
    await page.getByTestId('feedback-edit-target-type').selectOption('dac');
    await page.getByTestId('feedback-edit-dac-ip').fill('127.0.0.1');
    await page.getByTestId('feedback-edit-dac-port').fill('9');
    await page.getByTestId('feedback-edit-dac-scale').fill('1.5');
    await page.getByTestId('feedback-submit-edit').click();
    await page.getByTestId('feedback-confirm-ok').click();
  }
  await submitCombinedEdit(0.075);
  await waitPhase('feedback-command-result', 'failed', 15000);
  const partial = await page.getByTestId('feedback-command-result').innerText();
  check(interleaved?.first.ok && interleaved?.second.ok, '两次 PID 修改均成功进入核心', interleaved);
  check(partial.includes('PID 已提交') && partial.includes('目标未提交'), '明确显示前半已提交，后半停止', partial);
  check(!/运行时配置保持原状|未生效\s*\/\s*被拒绝/.test(partial), '全局回执不会把已确认的 PID 说成整次编辑未生效', partial);
  check(await page.getByTestId('feedback-submit-edit').isDisabled() &&
    Number(await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision')) === combinedBase,
    '部分成功时旧目标草稿保持原始版本且无法再次提交');
  await sleep(500);
  check(writeRequestsTo('PUT', apiWorker + '/pid').length === beforePidCount + 1 &&
    writeRequestsTo('PUT', apiWorker + '/target').length === beforeTargetCount, '旧表单仅发送一次 PID，未提交或重试目标');
  const afterConflict = (await fetchState()).feedback.workers.find(w => w.worker_id === crudId);
  check(afterConflict.pid_revision === combinedBase + 2 && afterConflict.kp === concurrentPid.kp &&
    afterConflict.status === 'running', '新版本保留另一个客户端的 PID 和原无目标链路', afterConflict);
  await page.getByTestId('feedback-edit-reload').click();
  await waitAttr('feedback-edit-base-revision', 'data-base-revision', String(combinedBase + 2));
  check(await page.getByTestId('feedback-edit-target-type').inputValue() === 'none', '显式刷新后恢复实际目标');

  // 与 3k 的「未发送」不同，这次目标 PUT 真正到达核心。两种结果都不得自动重试。
  section('3l. PID 已提交后，区分目标被拒绝和目标回执丢失');
  for (const lost of [false, true]) {
    const startRevision = Number(await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision'));
    const pidCount = writeRequestsTo('PUT', apiWorker + '/pid').length;
    const targetCount = writeRequestsTo('PUT', apiWorker + '/target').length;
    let targetResult, raced;
    await page.route('**' + apiWorker + '/target', async route => {
      if (!lost) {
        // 在首次读回 PID 之后、目标请求到达核心之前，另一客户端再次推进版本。
        const response = await page.request.put(base + apiWorker + '/pid', {
          headers: { 'X-Scope-Token': sessionToken, Origin: base },
          data: { pid_config: concurrentPid, expected_pid_revision: startRevision + 1 },
        });
        raced = await response.json();
      }
      const result = await route.fetch();
      targetResult = await result.json();
      if (!lost) return route.fulfill({ response: result });
      // 保留核心已完成的回环目标更新，只替换浏览器所见回执。
      return route.fulfill({ status: 504, json: {
        ...targetResult, ok: false, error_code: 'wait_timeout', message: '等待反馈目标更新结果超时',
      } });
    }, { times: 1 });
    allowInjectedHttpErrors = lost;
    await submitCombinedEdit(lost ? 0.079 : 0.077);
    await waitPhase('feedback-command-result', lost ? 'unknown' : 'failed', 15000);
    const receipt = await page.getByTestId('feedback-command-result').innerText();
    allowInjectedHttpErrors = false;
    check(lost ? targetResult?.ok === true : raced?.ok === true && targetResult?.ok === false,
      lost ? '目标实际已更新，仅浏览器收到超时' : '并发改写发生在目标请求到达核心之前，旧目标被核心拒绝', targetResult);
    check(receipt.includes('PID') && !/运行时配置保持原状|未生效\s*\/\s*被拒绝/.test(receipt) &&
      (lost ? /未知|未确认/.test(receipt) && !/目标链路未更新|目标未提交/.test(receipt) : /拒绝|冲突|版本/.test(receipt)),
      lost ? '目标回执丢失时不将未知当作失败' : '明确区分已提交的 PID 与被拒绝的目标', receipt);
    check(await page.getByTestId('feedback-submit-edit').isDisabled() &&
      Number(await page.getByTestId('feedback-edit-base-revision').getAttribute('data-base-revision')) === startRevision,
      '旧目标和版本基准保留但禁止再次提交');
    await page.getByTestId('feedback-edit-reload').click();
    await waitAttr('feedback-edit-base-revision', 'data-base-revision', String(startRevision + 2));
    check(await page.getByTestId('feedback-edit-target-type').inputValue() === (lost ? 'dac' : 'none') &&
      (await fetchState()).device.output_allowed === false, '显式重读反映目标实际结果，模拟服务仍无输出许可');
    check(writeRequestsTo('PUT', apiWorker + '/pid').length === pidCount + 1 &&
      writeRequestsTo('PUT', apiWorker + '/target').length === targetCount + 1, '两条写请求均只发送一次');
  }
  await page.getByTestId('feedback-edit-cancel').click();

  // 移除 CRUD 任务：确认 → 成功 → 列表/状态更新；保留 w0。
  const removeReqBefore = writeRequestsTo('DELETE', `/api/feedback/workers/${crudId}`).length;
  await page.getByTestId(`feedback-remove-${crudId}`).click();
  await page.waitForSelector('[data-testid="feedback-confirm-dialog"]');
  check((await page.getByTestId('feedback-confirm-title').innerText()).includes('确认移除反馈任务'), '移除 CRUD 任务先确认');
  await page.getByTestId('feedback-confirm-ok').click();
  await page.waitForFunction((workerId) => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'ok' && el?.getAttribute('data-action') === 'remove' && el?.getAttribute('data-worker-id') === workerId;
  }, crudId, { timeout: 15000 });
  await page.waitForFunction((id) => document.querySelector(`[data-testid="feedback-worker-${id}"]`) === null, crudId, { timeout: 8000 });
  await waitFor(async () => (await page.getByTestId('feedback-state-summary').getAttribute('data-total-count')) === '1' && (await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '0', { label: '移除后反馈仅剩 w0 暂停', timeout: 10000 });
  check(writeRequestsTo('DELETE', `/api/feedback/workers/${crudId}`).length === removeReqBefore + 1, '移除仅发送一次 DELETE');
  check((await page.locator('[data-testid="feedback-worker-w0"]').count()) === 1 && (await page.locator('[data-testid="feedback-empty"]').count()) === 0, '移除 CRUD 任务后保留恢复的 w0（不误删）');
  check((await page.getByTestId('feedback-worker-w0').getAttribute('data-status')) === 'paused', 'w0 仍为 paused（未自动恢复/未受 CRUD 影响）');
  const finalFeedbackState = await fetchState();
  check(finalFeedbackState.feedback.total_count === 1 && finalFeedbackState.feedback.running_count === 0, '后端权威反馈状态最终 1 个任务且暂停');
  // 成功回执延迟自动收起（失败/未知保留）；不改变实时状态。
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="feedback-command-result"]');
    return el?.getAttribute('data-phase') === 'idle';
  }, null, { timeout: 20000 });
  check(!(await page.getByTestId('feedback-command-result').isVisible()), '成功回执在延迟后自动收起，不长期占用底部空间');
  check((await page.getByTestId('feedback-worker-w0').getAttribute('data-status')) === 'paused', '自动收起回执不改变任务实时状态');
  await screenshot('07d-feedback-crud-done.png');

  /* ── 4. 配置“另存为…”（浏览器保存对话框）/ 回读 / 保留语义（含未知字段与显式 feedback_workers=[]） ── */
  section('4. 配置“另存为…” / 回读 / 未知字段 / 显式 feedback_workers=[] 语义');
  check(!fs.existsSync(configPath), '另存为前临时配置目录下没有用户配置文件（GET 不写文件）');
  // 注入“另存为”对话框替身：真实 showSaveFilePicker 需用户手势与原生窗口，改为记录写入内容。
  await page.evaluate(() => {
    window.__scopeSave = { calls: 0, name: null, suggestedName: null, text: null };
    window.showSaveFilePicker = async (options) => {
      window.__scopeSave.calls += 1;
      window.__scopeSave.suggestedName = options?.suggestedName ?? null;
      const name = window.__scopeSave.name ?? window.__scopeSave.suggestedName ?? 'config.json';
      window.__scopeSave.name = name;
      return {
        name,
        async createWritable() {
          return {
            async write(data) { window.__scopeSave.text = String(data); },
            async close() {},
          };
        },
      };
    };
  });
  // 改运行中 w0 的 device_id（文件原值是 2113），验证另存为的 feedback_workers 取自当前运行任务。
  const feedbackBeforeSave = await (await fetch(`${base}/api/feedback`)).json();
  const w0BeforeSave = feedbackBeforeSave.workers.find((worker) => worker.worker_id === 'w0');
  const w0Retarget = await page.evaluate(async ({ revision, target }) => {
    const raw = document.cookie.split(';').map((part) => part.trim())
      .find((part) => part.startsWith('scope_session='));
    const token = raw ? decodeURIComponent(raw.slice('scope_session='.length)) : '';
    const response = await fetch('/api/feedback/workers/w0/target', {
      method: 'PUT',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-Scope-Token': token },
      body: JSON.stringify({ expected_pid_revision: revision, target }),
    });
    const body = await response.json();
    return { status: response.status, ok: body.ok === true };
  }, { revision: w0BeforeSave.pid_revision, target: { ...w0BeforeSave.target, device_id: 2114 } });
  check(w0Retarget.status === 200 && w0Retarget.ok === true, '运行中 w0 的 device_id 改为 2114（文件原值 2113）', w0Retarget);
  await sleep(700);
  const writesBeforeSave = writeCount();
  await openTool('config');
  await page.getByTestId('config-save').click();
  await waitPhase('config-status', 'saved', 15000);
  const savedText = await page.getByTestId('config-status').innerText();
  check(savedText.includes('已另存为') && savedText.includes('未应用到设备、测量或反馈'), '另存为回执只导出草稿且明确未应用', savedText);
  check(savedText.includes('未改写服务默认用户配置'), '另存为回执说明未写服务默认用户配置', savedText);
  const saveResult = await page.evaluate(() => window.__scopeSave);
  check(saveResult.calls === 1 && /^config-\d{8}-\d{6}\.json$/.test(saveResult.suggestedName || ''), '另存为只打开一次对话框并给出时间戳默认文件名', saveResult.suggestedName);
  check(saveResult.name === saveResult.suggestedName, '另存为写入对话框确认的文件名', saveResult.name);
  check(fs.existsSync(configPath) === false, '另存为不创建服务默认用户配置（临时配置目录下仍无 config.json）');
  check(writeRequestsTo('PUT', '/api/config').length === 0, '另存为不再发送 PUT /api/config');
  const savePaths = writes().slice(writesBeforeSave).map((r) => `${r.method} ${pathOf(r.url)}`);
  check(JSON.stringify(savePaths) === JSON.stringify(['POST /api/config/load']), '另存为只发送一次文档校验请求（不写盘、不应用）', savePaths);
  check((await page.getByTestId('config-source').getAttribute('data-source')) !== 'user', '另存为不把配置来源改成 user（未写默认用户配置）');
  const projectDefault = JSON.parse(fs.readFileSync(path.join(repoRoot, 'config', 'default_config.json'), 'utf8'));
  const saved = JSON.parse(saveResult.text);
  check(JSON.stringify(saved.channels) === JSON.stringify(projectDefault.channels), '配置 channels 原样保留');
  check(
    JSON.stringify(Object.keys(saved.device).sort()) === JSON.stringify(['config', 'duration', 'params'])
      && Object.keys(saved.device.params).length === 7 && Object.keys(saved.device.config).length === 10,
    'device 写回旧格式 {params,config,duration} 且为 7+10 完整字段',
    { deviceKeys: Object.keys(saved.device), params: Object.keys(saved.device.params), config: Object.keys(saved.device.config) },
  );
  check(saved.device.params.device_name === 'Dev42-Smoke' && saved.device.duration === 0.3 && saved.device.config.record_length === 9000, 'device 草稿值（名称/时长/记录长度）写入正确');
  check(
    JSON.stringify(saved.device.config.vertical_ranges.slice(0, 4)) === JSON.stringify([5, 5, 5, 5])
      && saved.device.config.vertical_ranges.length === 16 && saved.device.config.channel_min_vals.length === 16 && saved.device.config.channel_max_vals.length === 16,
    '原 vertical_ranges 保留并按 16 通道补齐 min/max',
  );
  check(Array.isArray(saved.feedback_workers) && saved.feedback_workers.length === 1 && saved.feedback_workers[0].worker_id === 'w0', '另存文件包含当前运行任务 w0（不沿用文件里的旧列表）', saved.feedback_workers);
  check(Array.isArray(saved.measurements) && saved.measurements.length === 1, 'measurements 草稿写回 1 条');
  const savedRow = saved.measurements[0];
  check(
    savedRow.tag === 'smoke_mean2' && savedRow.name === '烟测整帧' && savedRow.channel === 1 && savedRow.channel_name === 'CH2'
      && savedRow.feature === 'Mean' && savedRow.start_ms === 10 && savedRow.end_ms === 40 && savedRow.semantic === '整帧均值',
    '测量草稿写回保留 name/channel_name/semantic 与字段', savedRow,
  );
  const feedbackAfterSave = await (await fetch(`${base}/api/feedback`)).json();
  const runtimeW0 = feedbackAfterSave.workers.find((worker) => worker.worker_id === 'w0');
  const savedW0 = saved.feedback_workers.find((worker) => worker.worker_id === 'w0');
  check(
    saved.feedback_workers.length === feedbackAfterSave.workers.length && runtimeW0 !== undefined,
    '另存文件 feedback_workers 数量与当前运行任务一致',
    { file: saved.feedback_workers.length, runtime: feedbackAfterSave.workers.length },
  );
  check(
    savedW0 !== undefined && savedW0.target !== null && savedW0.target.device_id === 2114,
    '另存文件写入面板修改后的 worker device_id=2114（不是文件原值 2113）',
    savedW0 ? savedW0.target : null,
  );
  check(
    JSON.stringify(Object.keys(savedW0).sort()) === JSON.stringify(['measurement_key', 'pid_config', 'target', 'worker_id']),
    '另存文件 feedback_workers 只含配置态字段 4 项（不含 status/pid_revision）',
    Object.keys(savedW0),
  );
  check(
    canonicalText(savedW0.pid_config) === canonicalText(runtimeW0.pid_config)
      && canonicalText(savedW0.target) === canonicalText(runtimeW0.target)
      && savedW0.measurement_key === runtimeW0.measurement_key,
    '另存文件 worker 的 pid_config/target/measurement_key 与运行任务一致',
    { file: savedW0, runtime: runtimeW0 },
  );
  const stateAfterSave = await fetchState();
  check(stateAfterSave.device.generation === deviceGeneration2 && stateAfterSave.device.config_revision === cfgRevBeforeReapply + 1, '另存为不应用设备（代次/配置版本不变）');
  check(stateAfterSave.measurement.revision === 7 && stateAfterSave.measurement.specs[0].tag === 'smoke_mean2', '另存为不改变已生效测量');
  check(stateAfterSave.feedback.total_count === 1 && stateAfterSave.feedback.running_count === 0 && stateAfterSave.feedback.workers[0].worker_id === 'w0', '另存为不改变实时反馈任务（仍 w0 paused）');

  // 另存为不写服务默认用户配置：把导出文件显式放到用户配置位置，模拟现场使用导出的配置文件。
  fs.mkdirSync(path.dirname(configPath), { recursive: true });
  fs.writeFileSync(configPath, saveResult.text, 'utf8');

  // 重新读取：只回填草稿，不应用、不写。
  const revisionBeforeReload = await page.getByTestId('active-measurement-revision').innerText();
  const generationBeforeReload = await page.getByTestId('device-generation').innerText();
  const writesBeforeReload = writeCount();
  await page.getByTestId('config-reload').click();
  await waitPhase('config-status', 'reloaded', 15000);
  const reloadText = await page.getByTestId('config-status').innerText();
  check(reloadText.includes('已重新读取') && reloadText.includes('未自动应用'), '重新读取提示只回填草稿、未自动应用', reloadText);
  check(writeCount() === writesBeforeReload, '重新读取不发送任何写请求');
  check(
    (await page.getByTestId('device-generation').innerText()) === generationBeforeReload
      && (await page.getByTestId('active-measurement-revision').innerText()) === revisionBeforeReload,
    '重新读取不改变当前已生效设备代次/测量 revision',
  );
  check((await page.getByTestId('device-name').inputValue()) === 'Dev42-Smoke' && (await page.getByTestId('measurement-tag-0').inputValue()) === 'smoke_mean2', '重新读取回填设备/测量草稿');

  // 外部修改临时用户配置：未知字段 + 显式 feedback_workers=[]。
  saved.x_unknown_top = { keep: [1, 2, 3], nested: { note: '原样保留' } };
  saved.device.params.x_note = 'keep-param';
  saved.device.config.x_extra_cfg = 42;
  saved.measurements[0].x_row_note = 'row-keep';
  saved.feedback_workers = [];
  fs.writeFileSync(configPath, JSON.stringify(saved, null, 2), 'utf8');
  const configGetsBeforeExternalReload = getCount('/api/config');
  await page.getByTestId('config-reload').click();
  await waitFor(() => getCount('/api/config') > configGetsBeforeExternalReload, { label: '外部修改后重新读取 GET /api/config', timeout: 8000 });
  await page.waitForFunction(
    () => (document.querySelector('[data-testid="config-feedback-workers"]')?.textContent || '').includes('显式 []'),
    null,
    { timeout: 8000 },
  );
  check((await page.getByTestId('config-source').getAttribute('data-source')) === 'user', '回读仍为 user 来源');
  const feedbackText = await page.getByTestId('config-feedback-workers').innerText();
  check(feedbackText.includes('显式 []') && feedbackText.includes('另存为时改用当前运行任务'), '回读显示文件为显式 []，并说明另存为改用当前运行任务', feedbackText);
  check((await page.getByTestId('config-restore-target-summary').innerText()).includes('显式 []'), '显式恢复目标摘要显示 feedback_workers 显式 []');
  check((await page.getByTestId('config-extra-keys').innerText()).includes('x_unknown_top'), '未知顶层字段 x_unknown_top 被识别');
  check((await page.getByTestId('config-top-keys-list').innerText()).includes('x_unknown_top'), '配置列表包含未知顶层键');
  check((await page.getByTestId('measurement-tag-0').inputValue()) === 'smoke_mean2', '外部修改后的用户配置仍能回填测量草稿');
  check((await page.getByTestId('feedback-worker-w0').getAttribute('data-status')) === 'paused', '重新读取配置草稿不清除/不恢复实时反馈任务');
  const writesBeforeResave = writeCount();
  await page.evaluate(() => {
    window.__scopeSave.calls = 0;
    window.__scopeSave.name = 'resaved-config.json';
    window.__scopeSave.text = null;
  });
  await page.getByTestId('config-save').click();
  await waitPhase('config-status', 'saved', 15000);
  const resaveResult = await page.evaluate(() => window.__scopeSave);
  check(resaveResult.calls === 1 && resaveResult.name === 'resaved-config.json', '再次另存为使用对话框确认的文件名', resaveResult.name);
  const resavePaths = writes().slice(writesBeforeResave).map((r) => `${r.method} ${pathOf(r.url)}`);
  check(JSON.stringify(resavePaths) === JSON.stringify(['POST /api/config/load']), '再次另存为只发校验请求，不写服务默认用户配置', resavePaths);
  const saved2 = JSON.parse(resaveResult.text);
  check(JSON.stringify(saved2.x_unknown_top) === JSON.stringify(saved.x_unknown_top), '未知顶层字段原样保留');
  check(saved2.device.params.x_note === 'keep-param' && saved2.device.config.x_extra_cfg === 42, 'device.params/config 未知字段原样保留');
  check(saved2.measurements[0].x_row_note === 'row-keep' && saved2.measurements[0].channel_name === 'CH2', 'measurement 行未知字段与显示字段同时保留');
  check(
    Array.isArray(saved2.feedback_workers) && saved2.feedback_workers.some((worker) => worker.worker_id === 'w0' && worker.target && worker.target.device_id === 2114),
    '另存为忽略文件里的显式 []，仍导出当前运行任务（w0 device_id=2114）',
    saved2.feedback_workers,
  );
  const savedConfigAfterResave = JSON.parse(JSON.stringify(saved2));
  await screenshot('08-config-saved.png');

  // 取消另存为：只给回执，不写入任何内容、不改默认用户配置。
  await page.evaluate(() => {
    window.__scopeSave.calls = 0;
    window.__scopeSave.text = null;
    window.__scopeSave.real = window.showSaveFilePicker;
    window.showSaveFilePicker = async () => {
      window.__scopeSave.calls += 1;
      throw new DOMException('用户取消', 'AbortError');
    };
  });
  await page.getByTestId('config-save').click();
  await waitPhase('config-status', 'canceled', 15000);
  const cancelText = await page.getByTestId('config-status').innerText();
  check(cancelText.includes('已取消另存为') && cancelText.includes('未写入任何文件'), '取消另存为只给回执且不写文件', cancelText);
  check((await page.evaluate(() => window.__scopeSave.text)) === null, '取消另存为不向任何文件写入内容');
  check(writeRequestsTo('PUT', '/api/config').length === 0, '取消另存为同样不发 PUT /api/config');
  await page.evaluate(() => { window.showSaveFilePicker = window.__scopeSave.real; });
  // 启动恢复验证需要默认用户配置存在：另存为现在导出当前运行任务，显式 [] 的启动恢复语义
  // 用外部修改后的配置（feedback_workers=[]，含未知字段）落位。
  fs.writeFileSync(configPath, JSON.stringify(saved, null, 2), 'utf8');

  // 从本机 JSON 文件加载并自动应用：校验 → 回填草稿 → 设备 apply → 测量/反馈 restore。
  const importDoc = JSON.parse(JSON.stringify(savedConfigAfterResave));
  delete importDoc.x_unknown_top;
  delete importDoc.device.params.x_note;
  delete importDoc.device.config.x_extra_cfg;
  delete importDoc.measurements[0].x_row_note;
  importDoc.measurements[0].semantic = '导入整帧均值';
  importDoc.feedback_workers = JSON.parse(JSON.stringify(projectDefault.feedback_workers));
  const importPath = path.join(rootDir, 'import-config.json');
  fs.writeFileSync(importPath, JSON.stringify(importDoc, null, 2), 'utf8');
  const userBytesBeforeImport = fs.readFileSync(configPath);
  const writesBeforeImport = writeCount();
  const stateBeforeImport = await fetchState();
  await page.getByTestId('config-import-file').setInputFiles(importPath);
  await waitPhase('config-import-status', 'applied', 60000);
  const importText = await page.getByTestId('config-import-status').innerText();
  check(importText.includes('已应用') && importText.includes('人工放行'), '导入完成提示已应用且真实反馈目标需人工放行', importText);
  check((await page.getByTestId('config-import-file-name').innerText()).includes('import-config.json'), '导入回执显示文件名');
  check((await page.getByTestId('config-source').getAttribute('data-source')) === 'file', '导入后配置来源显示本地文件（未保存）');
  check(fs.readFileSync(configPath).equals(userBytesBeforeImport), '导入不写入用户配置文件（草稿不自动保存）');
  const importPaths = writes().slice(writesBeforeImport).map((r) => `${r.method} ${pathOf(r.url)}`);
  check(
    JSON.stringify(importPaths) === JSON.stringify([
      'POST /api/config/load', 'POST /api/device/apply', 'POST /api/config/restore',
    ]),
    '导入自动应用顺序：校验 → 设备 → 测量与反馈，各一次',
    importPaths,
  );
  const stateAfterImport = await fetchState();
  check(stateAfterImport.device.generation > stateBeforeImport.device.generation, '导入后设备已应用（代次推进）', {
    before: stateBeforeImport.device.generation, after: stateAfterImport.device.generation,
  });
  check(stateAfterImport.device.state === 'simulating', '导入后设备进入模拟采集（mock 下无真实 ART）', stateAfterImport.device.state);
  check(
    stateAfterImport.measurement.revision > stateBeforeImport.measurement.revision
      && stateAfterImport.measurement.specs[0].tag === 'smoke_mean2'
      && stateAfterImport.measurement.specs[0].semantic === '导入整帧均值',
    '导入后测量快照按文件提交并推进版本',
    { revision: stateAfterImport.measurement.revision, spec: stateAfterImport.measurement.specs[0] },
  );
  check(
    stateAfterImport.feedback.total_count === 1 && stateAfterImport.feedback.running_count === 0
      && stateAfterImport.feedback.workers[0].worker_id === 'w0',
    '导入后按文件恢复 1 个反馈任务且保持暂停（无输出）',
    { total: stateAfterImport.feedback.total_count, running: stateAfterImport.feedback.running_count },
  );
  await screenshot('08b-config-imported.png');

  // 文件缺少 device 段：草稿退化为内置默认设备，不得自动 apply 到真实 ART 或清空生效测量。
  const missingDeviceDoc = JSON.parse(JSON.stringify(importDoc));
  delete missingDeviceDoc.device;
  const missingDevicePath = path.join(rootDir, 'import-missing-device.json');
  fs.writeFileSync(missingDevicePath, JSON.stringify(missingDeviceDoc, null, 2), 'utf8');
  const writesBeforeMissing = writeCount();
  const stateBeforeMissing = await fetchState();
  await page.getByTestId('config-import-file').setInputFiles(missingDevicePath);
  await waitPhase('config-import-status', 'failed', 20000);
  const missingDeviceText = await page.getByTestId('config-import-status').innerText();
  check(
    missingDeviceText.includes('缺少 device 段') && missingDeviceText.includes('未自动应用'),
    '缺 device 段的文件只回填草稿并停止自动应用',
    missingDeviceText,
  );
  check(
    writeCount() === writesBeforeMissing + 1,
    '缺 device 段的文件只发送一次校验请求（无 apply/restore）',
    writeCount() - writesBeforeMissing,
  );
  check(
    (await page.getByTestId('config-source').getAttribute('data-source')) === 'file',
    '缺 device 段的文件仍标记来源为本地文件（未保存）',
  );
  const stateAfterMissing = await fetchState();
  check(
    stateAfterMissing.device.generation === stateBeforeMissing.device.generation
      && stateAfterMissing.measurement.revision === stateBeforeMissing.measurement.revision,
    '缺 device 段的文件不推进设备代次/测量版本',
    { device: stateAfterMissing.device.generation, revision: stateAfterMissing.measurement.revision },
  );

  /* ── 5. 重启新实例：启动自动恢复 → 显式 restore（[] / 有效批次 / partial / unknown / cancelled）→ 显式 apply ── */
  section('5. 停止 → 新实例启动恢复（不应用 device）→ 数据/恢复状态回读 → 显式 restore → 显式 apply');
  await switchTab('scope');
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
  await page.waitForFunction(
    () => document.querySelector('[data-testid="connection-status"]')?.getAttribute('data-connection') === 'reconnecting',
    null,
    { timeout: 8000 },
  );
  const reconnectOverlayText = await page.getByTestId('waveform-overlay').innerText();
  check(/连接断开|正在重连/.test(reconnectOverlayText), 'WS 断连时波形区显示重连提示（不推断为设备故障）', reconnectOverlayText);
  check((await page.getByTestId('connection-status').innerText()).includes('重连中'), '状态栏连接状态显示重连中');
  // 每个 Python Web 实例使用新的随机会话令牌；旧页面 cookie 对新实例无效（认证契约），跨重启后刷新页面获取新 cookie。
  server = spawnServer();
  await waitBackendReady();
  const state2 = await waitInitialRestore();
  const config2 = await fetchConfig();
  check(state2.instance_id !== initialInstanceId, '新实例 instance_id 更新', { old: initialInstanceId, next: state2.instance_id });
  check(state2.device.known === true && state2.device.state === 'stopped' && state2.device.active === null, '新实例启动恢复后设备仍 STOPPED（未自动应用保存的 device 草稿）', state2.device);
  check(state2.device.generation === 0 && state2.device.config_revision === 0 && state2.device.output_allowed === false, '新实例不自动应用 device：代次/配置版本 0、无输出许可');
  check(state2.measurement.revision === 1 && state2.measurement.specs.length === 1 && state2.measurement.specs[0].tag === 'smoke_mean2', '新实例启动自动恢复已保存的 1 条测量（revision v1）', {
    revision: state2.measurement.revision, tags: state2.measurement.specs.map((s) => s.tag),
  });
  check(state2.feedback.known === true && state2.feedback.total_count === 0 && state2.feedback.running_count === 0, '新实例恢复显式 feedback_workers=[]：0 个任务（不回退默认 w0）', state2.feedback);
  check(state2.restore.known === true && state2.restore.source === 'startup' && state2.restore.phase === 'applied' && state2.restore.outcome === 'applied', '新实例启动恢复终态 startup/applied', state2.restore);
  check(state2.restore.measurement_revision === 1, '启动恢复记录实际 measurement revision v1');
  check(state2.latest_fitted === null, '重启后尚无帧（恢复不依赖新帧）');
  check(config2.source === 'user' && config2.config.measurements.length === 1 && config2.config.measurements[0].tag === 'smoke_mean2', '新实例 GET /api/config 回读用户草稿测量');
  check(config2.config.measurements[0].x_row_note === 'row-keep' && JSON.stringify(config2.config.x_unknown_top) === JSON.stringify(saved.x_unknown_top), '新实例回读保留未知字段');
  check(Array.isArray(config2.config.feedback_workers) && config2.config.feedback_workers.length === 0, '新实例回读 feedback_workers=[] 保持为空');
  const bytesAfterRestart = fs.readFileSync(configPath, 'utf8');
  check(JSON.parse(bytesAfterRestart).feedback_workers.length === 0 && JSON.parse(bytesAfterRestart).measurements[0].x_row_note === 'row-keep', '启动恢复不写用户配置文件（内容保持 [] 与未知字段）');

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
  await waitAttr('restore-status', 'data-phase', 'applied', 15000);
  await openTool('measurements');
  await page.waitForSelector('[data-testid="active-measurement-smoke_mean2"]', { timeout: 15000 });
  await sleep(900);
  allowTransportErrors = false;
  check(writeCount() === writesBeforeReload2, '重启后刷新页面不发送任何写请求（不自动应用/不自动测试）');
  check((await page.getByTestId('service-instance').innerText()).includes(state2.instance_id), '页面显示新服务实例 id');
  check((await page.getByTestId('config-source').getAttribute('data-source')) === 'user', '刷新后配置来源 user');
  check(
    (await page.getByTestId('device-name').inputValue()) === 'Dev42-Smoke'
      && (await page.getByTestId('duration').inputValue()) === '0.3'
      && (await page.getByTestId('record-length').inputValue()) === '9000',
    '刷新后设备草稿回读为已保存值（名称/时长/记录长度）',
  );
  check(
    (await page.getByTestId('measurement-tag-0').inputValue()) === 'smoke_mean2'
      && (await page.getByTestId('measurement-name-0').inputValue()) === '烟测整帧'
      && (await page.getByTestId('measurement-semantic-0').inputValue()) === '整帧均值',
    '刷新后测量草稿回读为已保存值',
  );
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '重启刷新后启动恢复的 1 条测量已生效可见');
  check((await page.getByTestId('active-measurement-smoke_mean2').innerText()).includes('CH2'), '恢复的 smoke_mean2 通道 CH2 生效');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v1'), '重启后测量 revision 从启动恢复的 v1 开始');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '重启后草稿与已恢复的已生效测量一致');
  check((await page.getByTestId('device-state').getAttribute('data-state')) === 'stopped', '刷新后仍 STOPPED · 等待启动，未自动应用设备配置');
  await openTool('device');
  check(await page.getByTestId('active-device-none').isVisible(), '重启后已生效设备摘要为空（未自动应用）');
  check((await page.getByTestId('waveform-overlay').innerText()).includes('STOPPED'), '重启刷新后波形空态为 STOPPED');
  check((await page.getByTestId('config-feedback-workers').innerText()).includes('显式 []'), '刷新后 feedback_workers=[] 仍保留为空');
  check((await page.getByTestId('config-extra-keys').innerText()).includes('x_unknown_top'), '刷新后未知顶层字段仍显示保留');
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-known')) === 'true' && (await page.getByTestId('feedback-state-summary').getAttribute('data-total-count')) === '0', '重启后反馈实时状态已知且 total 0');
  await openTool('feedback');
  check(await page.locator('[data-testid="feedback-empty"]').isVisible(), '重启后反馈任务为空态（显式 [] 未造默认任务）');
  check((await page.locator('[data-testid="feedback-add-unavailable"]').count()) === 0 && await page.getByTestId('feedback-add-open').isEnabled(), '重启恢复 active 测量后允许新增反馈');
  await openTool('config');
  check((await page.getByTestId('restore-status').getAttribute('data-source')) === 'startup' && (await page.getByTestId('restore-status').getAttribute('data-outcome')) === 'applied', '顶部恢复状态展示启动恢复 applied（非 idle）');
  check((await page.getByTestId('restore-message').innerText()).includes('测量'), '顶部恢复 message 说明启动恢复内容');
  check((await page.getByTestId('restore-applied-note').innerText()).includes('设备配置未被应用'), '启动恢复完成明示未应用设备');
  check((await page.getByTestId('config-restore-status').getAttribute('data-phase')) === 'idle', '显式恢复面板仍为空闲（启动恢复未冒充显式操作）');
  check((await page.getByTestId('config-restore-target-summary').innerText()).includes('显式 []'), '显式恢复摘要显示当前草稿 feedback_workers=[]');
  await screenshot('09-restart-restored.png');

  // 5a) 显式 restore（feedback_workers=[]）：只提交测量、不投递反馈、不应用 device、不写文件。
  const fileBytesBeforeExplicitRestore = fs.readFileSync(configPath, 'utf8');
  const applyReqsBeforeRestore = writeRequestsTo('POST', '/api/device/apply').length;
  const restoreReqBefore1 = writeRequestsTo('POST', '/api/config/restore').length;
  await page.getByTestId('config-restore-draft').click();
  await waitPhase('config-restore-status', 'applied', 20000);
  await waitFor(async () => (await page.getByTestId('config-restore-status').getAttribute('data-measurement-revision')) === '2', { label: '显式 restore([]) 实际 revision v2', timeout: 10000 });
  const restore1Text = await page.getByTestId('config-restore-status').innerText();
  check((await page.getByTestId('config-restore-status').getAttribute('data-outcome')) === 'applied', '显式 restore([]) outcome applied');
  check(restore1Text.includes('恢复完成') && restore1Text.includes('未应用 device'), '显式 restore([]) 明确恢复完成且未应用 device', restore1Text);
  check((await page.getByTestId('config-restore-measurement').innerText()).includes('已生效') && (await page.getByTestId('config-restore-measurement').innerText()).includes('v2'), '显式 restore 测量部分显示已生效 v2');
  const restore1FeedbackText = await page.getByTestId('config-restore-feedback').innerText();
  check(
    restore1FeedbackText.includes('已按当前配置恢复') || restore1FeedbackText.includes('未投递'),
    '显式 restore([]) 反馈部分显示已按空批次处理（未创建任务）',
    restore1FeedbackText,
  );
  const restoreReqs1 = writeRequestsTo('POST', '/api/config/restore');
  check(restoreReqs1.length === restoreReqBefore1 + 1, '显式 restore 仅发送一次 POST /api/config/restore');
  const restoreBody1 = JSON.parse(restoreReqs1.at(-1).postData);
  check(JSON.stringify(Object.keys(restoreBody1).sort()) === JSON.stringify(['config', 'restore_feedback']), 'restore 请求体仅 {config, restore_feedback}');
  check(restoreBody1.restore_feedback === true, 'restore 请求 restore_feedback=true');
  check(restoreBody1.config.measurements.length === 1 && restoreBody1.config.measurements[0].tag === 'smoke_mean2', 'restore 文档 measurements 来自当前测量草稿');
  check(Array.isArray(restoreBody1.config.feedback_workers) && restoreBody1.config.feedback_workers.length === 0, 'restore 文档 feedback_workers 采用草稿显式 []（不回退默认任务）');
  check(restoreBody1.config.device.params.device_name === 'Dev42-Smoke' && restoreBody1.config.device.config.record_length === 9000, 'restore 文档 device 来自当前设备草稿（用于构造完整文档，但不应用）');
  check(JSON.stringify(restoreBody1.config.x_unknown_top) === JSON.stringify(saved.x_unknown_top), 'restore 文档保留未知顶层字段');
  const stateR1 = await fetchState();
  check(stateR1.measurement.revision === 2 && stateR1.measurement.specs.length === 1 && stateR1.measurement.specs[0].tag === 'smoke_mean2', '显式 restore([]) 后测量 revision v2、smoke_mean2 生效');
  check(stateR1.device.state === 'stopped' && stateR1.device.generation === 0 && stateR1.device.config_revision === 0 && stateR1.device.output_allowed === false, '显式 restore 不应用 device（仍 STOPPED/代次0/配置版本0）');
  check(stateR1.feedback.total_count === 0 && stateR1.feedback.running_count === 0, '显式 restore([]) 后反馈仍为空（无默认任务被创建）');
  check(stateR1.restore.source === 'web' && stateR1.restore.phase === 'applied' && stateR1.restore.outcome === 'applied' && stateR1.restore.measurement_revision === 2, 'state.restore 记录 web/applied/revision v2', stateR1.restore);
  check((await page.getByTestId('restore-status').getAttribute('data-source')) === 'web' && (await page.getByTestId('restore-status').getAttribute('data-measurement-revision')) === '2', '顶部恢复状态刷新为 web/applied/rev v2');
  check((await page.getByTestId('restore-title').innerText()).includes('配置恢复完成'), '顶部恢复标题更新为完成');
  check((await activeRevisionNumber()) === 2 && (await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '显式 restore 后已生效测量 v2 / 1 条');
  check(writeRequestsTo('POST', '/api/device/apply').length === applyReqsBeforeRestore, '显式 restore 不发送 apply');
  check(fs.readFileSync(configPath, 'utf8') === fileBytesBeforeExplicitRestore, '显式 restore 不写入/不改写保存文件');
  await openTool('device');
  check(await page.getByTestId('active-device-none').isVisible(), '显式 restore 后已生效设备仍为空摘要');
  await screenshot('09a-envelope-restore-empty.png');

  // 5b) 显式 restore 有效反馈批次：先测量 applied（v3）再投递 wR（无目标 running）。
  const fileWithWorker = JSON.parse(JSON.stringify(saved2));
  fileWithWorker.feedback_workers = [{
    worker_id: 'wR', measurement_key: 'smoke_mean2',
    pid_config: fullPid({ preset_value: 2.2, kp: 0.06, window_size: 15 }), target: null,
  }];
  fs.writeFileSync(configPath, JSON.stringify(fileWithWorker, null, 2), 'utf8');
  const configGetsBeforeWorkerReload = getCount('/api/config');
  await openTool('config');
  await page.getByTestId('config-reload').click();
  await waitFor(() => getCount('/api/config') > configGetsBeforeWorkerReload, { label: '回读含 wR 的配置草稿', timeout: 8000 });
  await page.waitForFunction(() => (document.querySelector('[data-testid="config-feedback-workers"]')?.textContent || '').includes('含 1 个任务'), null, { timeout: 8000 });
  check((await page.getByTestId('config-restore-target-summary').innerText()).includes('1 个任务'), '显式恢复摘要显示反馈草稿 1 个任务');
  const bytesBeforeWorkerRestore = fs.readFileSync(configPath, 'utf8');
  const restoreReqBefore2 = writeRequestsTo('POST', '/api/config/restore').length;
  const applyReqsBeforeWorkerRestore = writeRequestsTo('POST', '/api/device/apply').length;
  await page.getByTestId('config-restore-draft').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="config-restore-status"]');
    return el?.getAttribute('data-phase') === 'applied' && el?.getAttribute('data-measurement-revision') === '3';
  }, null, { timeout: 20000 });
  await openTool('feedback');
  await page.waitForSelector('[data-testid="feedback-worker-wR"]', { timeout: 12000 });
  await waitFor(async () => (await page.getByTestId('feedback-worker-wR').getAttribute('data-status')) === 'running', { label: '恢复的 wR 无目标任务 running', timeout: 12000 });
  const stateR2 = await fetchState();
  check(stateR2.measurement.revision === 3 && stateR2.measurement.specs.length === 1 && stateR2.measurement.specs[0].tag === 'smoke_mean2', '显式 restore(wR) 先提交测量：revision v3 生效');
  check(stateR2.feedback.total_count === 1 && stateR2.feedback.running_count === 1 && stateR2.feedback.workers[0].worker_id === 'wR', '显式 restore(wR) 后反馈 1 个任务运行（wR）');
  check(stateR2.feedback.workers[0].measurement_key === 'smoke_mean2' && stateR2.feedback.workers[0].target_info === '', '恢复的 wR 订阅 smoke_mean2 且无真实目标');
  check(stateR2.restore.source === 'web' && stateR2.restore.phase === 'applied' && stateR2.restore.outcome === 'applied' && stateR2.restore.measurement_revision === 3, 'state.restore 记录 web/applied/rev v3（先测量后反馈）');
  check(stateR2.device.state === 'stopped' && stateR2.device.generation === 0 && stateR2.device.config_revision === 0 && stateR2.device.output_allowed === false, 'restore(wR) 仍不应用 device/无输出许可');
  const restoreReqs2 = writeRequestsTo('POST', '/api/config/restore');
  check(restoreReqs2.length === restoreReqBefore2 + 1, 'restore(wR) 仅发送一次请求');
  const restoreBody2 = JSON.parse(restoreReqs2.at(-1).postData);
  check(JSON.stringify(restoreBody2.config.feedback_workers) === JSON.stringify(fileWithWorker.feedback_workers), 'restore(wR) 请求携带草稿 feedback_workers 原列表（完整 10 项 PID/target=null）', restoreBody2.config.feedback_workers);
  check(writeRequestsTo('POST', '/api/device/apply').length === applyReqsBeforeWorkerRestore, 'restore(wR) 不发送 apply');
  check(fs.readFileSync(configPath, 'utf8') === bytesBeforeWorkerRestore, 'restore(wR) 不写入保存文件');
  check((await page.getByTestId('config-restore-feedback').innerText()).includes('已按当前配置恢复'), 'restore(wR) 反馈部分显示已按配置恢复');
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-total-count')) === '1' && (await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '1', '反馈面板实时状态 running 1/1');
  check((await page.getByTestId('feedback-worker-wR').getAttribute('data-target-real')) === 'false', 'wR 为无真实目标（不创建 sender）');
  check((await page.getByTestId('restore-status').getAttribute('data-source')) === 'web' && (await page.getByTestId('restore-status').getAttribute('data-measurement-revision')) === '3', '顶部恢复状态 web/rev v3');
  await screenshot('09b-explicit-restore-feedback.png');

  // 5c) 显式 restore 反馈失败（窗口 0）：测量先 applied v4，反馈整批失败；旧 wR 保留，无 wBad。
  const fileWithBad = JSON.parse(JSON.stringify(fileWithWorker));
  fileWithBad.feedback_workers = [{
    worker_id: 'wBad', measurement_key: 'smoke_mean2',
    pid_config: fullPid({ preset_value: 2.2, kp: 0.06, window_size: 0 }), target: null,
  }];
  fs.writeFileSync(configPath, JSON.stringify(fileWithBad, null, 2), 'utf8');
  const configGetsBeforeBadReload = getCount('/api/config');
  await openTool('config');
  await page.getByTestId('config-reload').click();
  await waitFor(() => getCount('/api/config') > configGetsBeforeBadReload, { label: '回读含 wBad 的配置草稿', timeout: 8000 });
  await page.waitForFunction(() => (document.querySelector('[data-testid="config-feedback-workers"]')?.textContent || '').includes('含 1 个任务'), null, { timeout: 8000 });
  check((await page.getByTestId('config-feedback-workers').innerText()).includes('含 1 个任务'), '非法反馈草稿仍按 1 个任务回读（业务由核心裁决）');
  const bytesBeforeBadRestore = fs.readFileSync(configPath, 'utf8');
  const restoreReqBefore3 = writeRequestsTo('POST', '/api/config/restore').length;
  await page.getByTestId('config-restore-draft').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="config-restore-status"]');
    return el?.getAttribute('data-phase') === 'partial';
  }, null, { timeout: 20000 });
  const partialStatus = await page.getByTestId('config-restore-status');
  check((await partialStatus.getAttribute('data-outcome')) === 'feedback_failed', '反馈失败回执 outcome=feedback_failed');
  check((await partialStatus.getAttribute('data-measurement-revision')) === '4', '反馈失败时测量已先 applied 到 revision v4');
  const partialText = await partialStatus.innerText();
  check(partialText.includes('测量已生效') && partialText.includes('反馈未恢复'), 'partial 回执分开显示测量已生效/反馈未恢复', partialText);
  check((await page.getByTestId('config-restore-measurement').innerText()).includes('已生效') && (await page.getByTestId('config-restore-measurement').innerText()).includes('v4'), 'partial 测量部分显示已生效 v4');
  const partialFeedbackText = await page.getByTestId('config-restore-feedback').innerText();
  check(partialFeedbackText.includes('未恢复') && partialFeedbackText.includes('既有反馈任务保留'), 'partial 反馈部分显示未恢复且保留既有任务', partialFeedbackText);
  const stateR3 = await fetchState();
  check(stateR3.measurement.revision === 4 && stateR3.measurement.specs.length === 1 && stateR3.measurement.specs[0].tag === 'smoke_mean2', '反馈失败时测量 revision v4 已生效并保留');
  check(stateR3.feedback.total_count === 1 && stateR3.feedback.running_count === 1 && stateR3.feedback.workers[0].worker_id === 'wR', '反馈整批失败后原 wR 完整保留并继续 running（无 wBad）');
  check(stateR3.restore.source === 'web' && stateR3.restore.phase === 'failed' && stateR3.restore.outcome === 'feedback_failed' && stateR3.restore.measurement_revision === 4, 'state.restore failed/feedback_failed/revision v4', stateR3.restore);
  check(stateR3.device.state === 'stopped' && stateR3.device.generation === 0 && stateR3.device.config_revision === 0, '反馈失败 restore 仍不应用 device');
  check(writeRequestsTo('POST', '/api/config/restore').length === restoreReqBefore3 + 1, 'partial restore 仅发送一次请求（不自动重试）');
  check(fs.readFileSync(configPath, 'utf8') === bytesBeforeBadRestore, 'partial restore 不写入保存文件（非法草稿仍保留供修正）');
  check((await page.locator('[data-testid="feedback-worker-wBad"]').count()) === 0 && (await page.locator('[data-testid="feedback-worker-wR"]').count()) === 1, '反馈列表仍为 wR，无非法 wBad');
  check((await page.getByTestId('restore-status').getAttribute('data-source')) === 'web' && (await page.getByTestId('restore-status').getAttribute('data-phase')) === 'failed' && (await page.getByTestId('restore-status').getAttribute('data-outcome')) === 'feedback_failed', '顶部恢复状态更新为 web/failed/feedback_failed');
  check(await page.getByTestId('restore-failed-note').isVisible(), '顶部恢复失败说明可见（失败/取消不清空已有数据）');
  check((await page.locator('[data-testid="active-measurement-revision"]').innerText()).includes('v4'), 'partial 后已生效测量显示 v4');
  check((await page.getByTestId('feedback-state-summary').getAttribute('data-running-count')) === '1', 'partial 后反馈面板仍显示 wR running 1/1');
  await screenshot('09c-restore-partial.png');

  // 5d) 显式 restore 未知（504 注入）：不假成功、不自动重试、只读重读状态。
  let interceptRestoreUnknownOnce = true;
  await page.route('**/api/config/restore', async (route) => {
    if (interceptRestoreUnknownOnce && route.request().method() === 'POST') {
      interceptRestoreUnknownOnce = false;
      await route.fulfill({
        status: 504,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: false, restore_id: 9001, outcome: 'unknown', error_code: 'wait_timeout',
          message: '烟测注入：等待恢复回执超时（核心可能仍在执行）',
          measurement_revision: null, measurement: null, feedback: null,
        }),
      });
    } else {
      await route.continue();
    }
  });
  allowInjectedHttpErrors = true;
  const restoreReqBefore4 = writeRequestsTo('POST', '/api/config/restore').length;
  const stateGetsBeforeUnknownRestore = getCount('/api/state');
  await page.getByTestId('config-restore-draft').click();
  await waitPhase('config-restore-status', 'unknown', 20000);
  const unknownRestoreStatus = await page.getByTestId('config-restore-status');
  check((await unknownRestoreStatus.getAttribute('data-outcome')) === 'unknown', '显式 restore 504 显示 outcome unknown');
  const unknownRestoreText = await unknownRestoreStatus.innerText();
  check(unknownRestoreText.includes('结果未知') && unknownRestoreText.includes('未自动重试'), '显式 restore 504 明示结果未知/未自动重试', unknownRestoreText);
  check((await page.getByTestId('config-restore-measurement').innerText()).includes('结果未知'), '恢复测量部分显示结果未知（不假成功）');
  check((await page.getByTestId('config-restore-feedback').innerText()).includes('结果未知'), '恢复反馈部分显示结果未知');
  await waitFor(() => getCount('/api/state') > stateGetsBeforeUnknownRestore, { label: '未知 restore 后自动重读 GET /api/state', timeout: 8000 });
  await sleep(900);
  check(writeRequestsTo('POST', '/api/config/restore').length === restoreReqBefore4 + 1, '未知 restore 后无自动重试（仅 1 次 POST）');
  const stateR4 = await fetchState();
  check(stateR4.measurement.revision === 4 && stateR4.feedback.workers[0].worker_id === 'wR' && stateR4.feedback.running_count === 1, '未知 restore 不改变真实已生效测量/反馈');
  check(stateR4.device.state === 'stopped' && stateR4.device.generation === 0 && stateR4.device.config_revision === 0, '未知 restore 不应用 device');
  check((await activeRevisionNumber()) === 4, '未知 restore 后页面已生效测量仍为 v4');
  await page.unroute('**/api/config/restore');
  allowInjectedHttpErrors = false;
  await screenshot('09d-restore-unknown.png');

  // 5e) 显式 restore 被取消（注入 cancelled 回执）：不假成功、不自动重试、旧状态保留。
  let interceptRestoreCancelledOnce = true;
  await page.route('**/api/config/restore', async (route) => {
    if (interceptRestoreCancelledOnce && route.request().method() === 'POST') {
      interceptRestoreCancelledOnce = false;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: false, restore_id: 9002, outcome: 'cancelled',
          message: '烟测注入：恢复被新的操作取消；旧反馈批次未投递',
          measurement_revision: null, measurement: null, feedback: null,
        }),
      });
    } else {
      await route.continue();
    }
  });
  const restoreReqBefore5 = writeRequestsTo('POST', '/api/config/restore').length;
  await page.getByTestId('config-restore-draft').click();
  await waitPhase('config-restore-status', 'cancelled', 20000);
  const cancelledStatus = await page.getByTestId('config-restore-status');
  check((await cancelledStatus.getAttribute('data-outcome')) === 'cancelled', '显式 restore 取消回执 outcome cancelled');
  const cancelledText = await cancelledStatus.innerText();
  check(cancelledText.includes('已取消') && cancelledText.includes('旧反馈批次未投递'), 'cancelled 回执说明旧反馈批次未投递', cancelledText);
  check((await page.getByTestId('config-restore-measurement').innerText()).includes('恢复已取消'), 'cancelled 测量部分显示未确认生效/已取消');
  check((await page.getByTestId('config-restore-feedback').innerText()).includes('未投递'), 'cancelled 反馈部分显示未投递');
  await sleep(800);
  check(writeRequestsTo('POST', '/api/config/restore').length === restoreReqBefore5 + 1, 'cancelled restore 后无自动重试');
  const stateR5 = await fetchState();
  check(stateR5.measurement.revision === 4 && stateR5.feedback.workers[0].worker_id === 'wR' && stateR5.feedback.running_count === 1, 'cancelled restore 不改变真实已生效测量/反馈');
  check(stateR5.device.state === 'stopped' && stateR5.device.generation === 0, 'cancelled restore 不应用 device');
  await page.unroute('**/api/config/restore');
  await screenshot('09e-restore-cancelled.png');

  // 5f) 显式应用设备：恢复的测量直接产生匹配读数/趋势；反馈 wR 保持运行；配置/保存文件不被改写。
  const bytesBeforeFinalApply = fs.readFileSync(configPath, 'utf8');
  const writesBeforeFinalApply = writeCount();
  const applyReqsBeforeFinal = writeRequestsTo('POST', '/api/device/apply').length;
  await openTool('device');
  await page.getByTestId('apply-device').click();
  await waitPhase('apply-result', 'applied', 25000);
  await waitFor(async () => Number(await page.getByTestId('device-generation').innerText()) > 0, { label: '重启后显式 apply 产生设备代次', timeout: 15000 });
  const deviceGeneration3 = Number(await page.getByTestId('device-generation').innerText());
  await page.waitForFunction(
    (gen) => Number(document.querySelector('[data-testid="waveform-meta"] [data-meta="generation"] .meta-val')?.textContent) === gen,
    deviceGeneration3,
    { timeout: 15000 },
  );
  await waitReadingValue('smoke_mean2');
  await page.waitForSelector('[data-testid="trend-legend-smoke_mean2"]', { state: 'attached', timeout: 12000 });
  await waitFor(async () => Number(await page.getByTestId('trend-legend-smoke_mean2').getAttribute('data-points')) >= 1, { label: '重启 apply 后趋势累积', timeout: 12000 });
  const stateFinal = await fetchState();
  check(stateFinal.device.state === 'simulating' && stateFinal.device.generation === deviceGeneration3 && stateFinal.device.config_revision === 1, '显式 apply 设备成功：simulating / 代次>0 / config_revision=1', {
    state: stateFinal.device.state, generation: stateFinal.device.generation, config_revision: stateFinal.device.config_revision,
  });
  check(stateFinal.device.output_allowed === false, '最终模拟采集仍无真实输出许可');
  check(stateFinal.measurement.revision === 4 && stateFinal.measurement.specs.length === 1 && stateFinal.measurement.specs[0].tag === 'smoke_mean2', '显式 apply 不改变启动/显式恢复的测量 revision v4');
  check(stateFinal.feedback.total_count === 1 && stateFinal.feedback.running_count === 1 && stateFinal.feedback.workers[0].worker_id === 'wR', '显式 apply 后恢复的无目标反馈 wR 仍 running 1/1');
  check(stateFinal.latest_fitted !== null && stateFinal.latest_fitted.measurement_revision === 4 && 'smoke_mean2' in stateFinal.latest_fitted.measurements, '恢复的 smoke_mean2 在显式 apply 后产生匹配代次+revision v4 的读数');
  check((await page.getByTestId('device-state').getAttribute('data-state')) === 'simulating', '页面设备状态 simulating');
  check((await page.getByTestId('active-measurement-revision').innerText()).includes('v4'), '页面已生效测量仍为 v4（无需再次提交草稿）');
  check((await page.getByTestId('measurement-draft-state').innerText()).includes('一致'), '显式 apply 后测量草稿与已生效仍一致');
  const readingMetaFinal = await page.getByTestId('reading-meta').innerText();
  check(readingMetaFinal.includes('代次') && readingMetaFinal.includes('测量 v4') && /读数帧 #\d+/.test(readingMetaFinal), '最终读数元数据配对当前设备代次与 revision v4', readingMetaFinal);
  check((await page.getByTestId('waveform-overlay').count()) === 0 && (await page.locator('[data-testid="trend-empty"]').count()) === 0, '最终波形/趋势均有当前代次数据');
  check((await page.locator('[data-testid="active-measurements"] tbody tr').count()) === 1, '最终已生效测量仅 1 条（smoke_mean2）');
  check(writeCount() === writesBeforeFinalApply + 1 && writeRequestsTo('POST', '/api/device/apply').length === applyReqsBeforeFinal + 1, '最终显式 apply 仅新增 1 个写请求');
  check(fs.readFileSync(configPath, 'utf8') === bytesBeforeFinalApply, '显式 apply/恢复不改写已保存配置（wBad 草稿与未知字段仍在）');
  await switchTab('scope');
  await screenshot('09f-final-applied.png');

  /* ── 6. 桌面 / 无障碍基础 / 无控制台错误 ─────────────── */
  section('6. 桌面布局、无障碍基础、控制台错误');
  check((await page.locator('h1').count()) === 1 && (await page.locator('h2').count()) >= 6, '页面具备 h1 与各面板 h2 标题层级', {
    h1: await page.locator('h1').count(), h2: await page.locator('h2').count(),
  });
  check((await page.locator('label').count()) >= 12, '表单控件具备 label 关联', await page.locator('label').count());
  check((await page.locator('[aria-live]').count()) >= 4, '结果/状态区域具备 aria-live');
  await page.setViewportSize({ width: 1366, height: 768 });
  await sleep(700);
  const overflow = await page.evaluate(() => ({ scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth }));
  check(overflow.scrollWidth <= overflow.innerWidth + 1, '1366px 桌面无页面级横向溢出', overflow);
  const desktopCanvas = await page.getByTestId('waveform-canvas').boundingBox();
  check(desktopCanvas && desktopCanvas.width > 700 && desktopCanvas.height >= 200, '桌面下波形画布仍可用', desktopCanvas);
  await screenshot('10-desktop.png');
  check(pageErrors.length === 0, '无未捕获页面异常（pageerror）', pageErrors);
  check(consoleErrors.length === 0, '无浏览器控制台错误（忽略关闭/重启服务期间的连接日志与注入 504 日志）', consoleErrors);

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
