/**
 * 只读桌面验收。浏览器中截获全部请求并注入合成 DTO，不启动服务、采集或写操作。
 * 8 小时使用可控单调时钟，验证显示窗口、重采样和索引，不代表连续实机运行。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
import { findBrowser, findFreePort } from './browser.mjs';

const root = path.dirname(fileURLToPath(import.meta.url));
const dist = process.argv[2] ? path.resolve(process.argv[2]) : path.resolve(root, '../dist');
const shots = fs.mkdtempSync(path.join(os.tmpdir(), 'scope-desktop-'));
const base = 'http://127.0.0.1:' + await findFreePort();
console.log('截图目录', shots);

const inputs = [
  [18, 5, 96, 103, '780 X− Local Raman'], [5, 5, 31, 39, '780 X− EIT Cooling'],
  [12, 9, 31, 39, '795 X+ SP Depump'], [4, 5, 21, 29, '780 X− Det Cooling'],
  [3, 2, 21, 29, '780 X+ Det Cooling'], [6, 5, 41, 49, '780 X− Det Repump'],
  [7, 5, 51, 59, '780 X− Pushout'], [8, 5, 61, 69, '780 X− MOT Cooling'],
  [9, 5, 71, 79, '780 X− MOT Repump'], [10, 7, 10, 200, '780 Cooling TA'],
  [11, 9, 21, 29, '795 X+ GM Depump'], [14, 9, 41, 49, '795 X+ SP Repump'],
  [13, 9, 51, 58, '795 X+ GM Repump'], [15, 15, 61, 69, '795 X− GM Depump'],
  [16, 15, 71, 79, '795 Clock SP'], [17, 15, 81, 89, '795 X− Repump'],
  ...Array.from({ length: 14 }, (_, i) => [
    i + 19, [7, 9, 15][i % 3], 110 + i * 5, 114 + i * 5,
    ['Raman', 'MOT', 'Probe', 'Lattice', 'Cooling', 'Repump', 'Imaging'][i % 7] + (i < 7 ? ' A' : ' B'),
  ]),
];
const specs = inputs.map(([id, ch, start_ms, end_ms]) =>
  ({ tag: 'm' + id, channel: ch - 1, start_ms, end_ms, feature: 'Mean' }));
const goals = specs.map((_, i) => i === 0 ? 1.6 : +(0.41 + i * .271 % 2).toFixed(3));
const pidFor = value => ({ preset_value: value, kp: 0.03, ki: 0.005, kd: 0, deadband: 0.001,
  i_limit: 0.1, output_limit: 0.1, window_size: 10, max_error_ratio: 0.3, trend_window: 5 });
const workers = specs.map((m, i) => ({
  worker_id: 'w' + i, status: i === 7 ? 'paused' : 'running', measurement_key: m.tag,
  last_value: goals[i], last_error: 0, ...pidFor(goals[i]), chain_type: i === 7 ? 'ad9910' : 'none',
  pid_revision: 0, stop_reason: i === 7 ? '手动暂停' : '', errors_count: 70, frames_processed: 800,
  frames_skipped: 0, frames_coalesced: 2, errors_std: .0018,
}));
const state = {
  ok: true, instance_id: 'desktop-test', mock: true, running: true,
  device: { known: true, generation: 1, source: 'simulator', state: 'simulating',
    message: '30 路合成测量 · 离线布局验证', config_revision: 1, output_allowed: false,
    active: { device_name: '模拟器', ai_channels: 'ai0:15', acquisition_mode: 'continuous',
      record_length: 6000, sample_rate: 30000 } },
  measurement: { known: true, revision: 1, specs, tag_versions: Object.fromEntries(specs.map(m => [m.tag, 1])) },
  feedback: { known: true, workers, total_count: 30, running_count: 29 },
  restore: { known: true, phase: 'applied', source: 'startup', outcome: 'applied', restore_id: 1,
    measurement_revision: 1, message: '已恢复 30 项测量与 30 个反馈任务' },
};
const edits = workers.map((w, index) => ({ ...w, target: index === 7 ?
  { type: 'Ad9910Target', ip: '127.0.0.1', port: 9, device_id: 3345, profile: 0 } : null,
  pid_config: pidFor(w.preset_value) }));
const config = {
  measurements: specs.map((m, i) => ({ ...m, name: inputs[i][4] })),
  feedback_workers: edits.map(({ worker_id, measurement_key, pid_config, target }) =>
    ({ worker_id, measurement_key, pid_config, target })),
  device: { params: { device_name: 'Dev42', ai_channels: 'ai0:15' }, config: { record_length: 6000, sample_rate: 30000 } },
  channels: Array.from({ length: 16 }, (_, index) => ({ channel: index })),
};
const browserPath = findBrowser();
assert(browserPath, '请安装 Edge / Chrome 或指定 SCOPE_BROWSER');
const browser = await chromium.launch({ executablePath: browserPath, headless: true, args: ['--disable-gpu'] });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN', timezoneId: 'Asia/Shanghai' });
const errors = [];
page.on('pageerror', err => errors.push(err.stack));
page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
page.setDefaultTimeout(5000);
await page.route('**/*', route => {
  const request = route.request();
  const url = new URL(request.url());
  if (url.origin === base && request.method() === 'GET') {
    const name = url.pathname;
    if (name === '/') return route.fulfill({ path: path.join(dist, 'index.html'), contentType: 'text/html; charset=utf-8' });
    if (/^\/assets\/index-[\w-]+\.(?:css|js)$/.test(name)) return route.fulfill({ path: path.join(dist, name) });
    if (name === '/api/state') return route.fulfill({ json: state });
    if (name === '/api/config') return route.fulfill({ json: { ok: true, config, source: 'default', feedback_source: 'default' } });
    if (name === '/api/feedback') return route.fulfill({ json: { ok: true, workers: edits } });
  }
  errors.push(request.method() + ' ' + request.url());
  return route.abort();
});
await page.context().addCookies([{ name: 'scope_session', value: 'desktop-test', url: base }]);
await page.addInitScript(() => {
  window.testTime = 0;
  Object.defineProperty(performance, 'now', { value: () => window.testTime });
  Object.defineProperty(performance, 'timeOrigin', { value: Date.parse('2026-01-03T08:00:00+08:00') });
  window.WebSocket = class {
    constructor(url) {
      this.url = url;
      window.testSocket = this;
      setTimeout(() => this.onopen?.({}), 0);
    }
    close() { this.onclose?.({ code: 1000 }); }
    push(type, data) { this.onmessage?.({ data: JSON.stringify({ type, data }) }); }
  };
});
const byId = id => page.getByTestId(id);
const click = id => byId(id).click();
const check = (val, msg) => { assert(val, msg); console.log('  ✓ ' + msg); };
const shot = async name => {
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await page.screenshot({ path: path.join(shots, name + '.png') });
};
const screen = async (width, height) => {
  await page.setViewportSize({ width, height });
  await page.waitForTimeout(100);
  const dimensions = await page.evaluate(() => {
    const el = document.scrollingElement;
    const clipped = [...document.querySelectorAll('button.watch-row :is(.watch-number, strong, .watch-id), .detail-head button, button.index-row > strong')]
      .filter(n => n.clientWidth && n.scrollWidth > n.clientWidth + 1).map(n => n.textContent.trim());
    return { width: el.scrollWidth, height: el.scrollHeight, clipped };
  });
  const caption = width + '×' + height;
  check(dimensions.width <= width && dimensions.height <= height + 1 && !dimensions.clipped.length,
    caption + ' 同屏显示，数字未截断 ' + JSON.stringify(dimensions));
};
async function toolScreens(name) {
  const issues = [];
  for (const [width, height] of [[1440, 900], [1280, 720], [1366, 768], [1920, 1080]]) {
    await page.setViewportSize({ width, height });
    await page.waitForTimeout(100);
    const clipped = await page.evaluate(() => {
      const bad = [];
      const el = document.scrollingElement;
      if (el.scrollWidth > innerWidth || el.scrollHeight > innerHeight + 1) {
        bad.push('page ' + el.scrollWidth + '×' + el.scrollHeight);
      }
      for (const node of document.querySelectorAll('.instrument-bar, .pane-foot, .tool-pane, .spec-line, .pid-fields, .target-editor, .sampling-grid, .active-measures table, .stat-strip > div, .measure-entries, .probe-bar')) {
        if (node.clientWidth && node.scrollWidth > node.clientWidth + 2) {
          bad.push(node.className + ' ' + node.scrollWidth + '/' + node.clientWidth);
        }
      }
      const selected = document.querySelector('.task-index button.is-linked');
      if (selected?.clientHeight) {
        const list = selected.closest('.task-index').getBoundingClientRect();
        const box = selected.getBoundingClientRect();
        if (box.bottom > list.bottom + 1 || box.top < list.top - 1) bad.push('选中任务在列表外');
      }
      return [...new Set(bad)];
    });
    if (clipped.length) issues.push([width, clipped]);
    if (width === 1440 || width === 1280) await shot(name + '-' + width);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await click('theme-switch');
  await shot(name + '-dark');
  await click('theme-switch');
  if (issues.length) layoutProblems.push([name, issues]);
  console.log('  桌面 ' + name, JSON.stringify(issues));
}

const layoutProblems = [];

async function inspectTools() {
  check(await page.locator('.task-index button').count() === 30, '反馈任务管理列出 30 路，以一份详情显示当前任务');
  await click('feedback-worker-w0');
  await toolScreens('workers');
  await byId('worker-search').fill('127.0.0.1');
  check(await page.locator('.task-index button').count() === 1, '按输出地址筛选任务');
  await click('feedback-worker-w7');
  await click('feedback-resume-w7');
  check(await byId('feedback-confirm-dialog').isVisible() && (await byId('feedback-confirm-message').innerText()).includes('127.0.0.1'),
    '真实目标恢复前确认目标地址');
  await page.keyboard.press('Escape');
  await byId('feedback-confirm-dialog').waitFor({ state: 'detached' });
  await click('feedback-resume-w7');
  await page.evaluate(() => window.testSocket.push('state', { ...window.testState, feedback: { known: false } }));
  await byId('feedback-unknown').waitFor();
  check(!await byId('feedback-confirm-dialog').count() && !await byId('feedback-worker-w7').count() &&
    await byId('feedback-add-open').isDisabled(), '实时反馈未知时撤销放行确认，已读参数不冒充运行任务');
  await page.evaluate(() => window.testSocket.push('state', window.testState));
  await byId('feedback-worker-w7').waitFor();
  check(!await byId('feedback-confirm-dialog').count(), '状态恢复后不自动恢复旧的放行确认');
  await byId('worker-search').fill('w29');
  await click('feedback-worker-w29');
  await byId('worker-search').fill('');
  check(await byId('feedback-worker-w29').evaluate(row => {
    const list = row.closest('.task-index').getBoundingClientRect();
    const box = row.getBoundingClientRect();
    return box.bottom <= list.bottom + 1 && box.top >= list.top - 1;
  }), '清空筛选后仍能看到当前任务');
  await click('feedback-edit-w29');
  await byId('feedback-edit-kp').fill('0.075');
  await byId('feedback-edit-target-type').selectOption('dac');
  await byId('feedback-edit-dac-ip').fill('127.0.0.1');
  await byId('feedback-edit-dac-port').fill('9');
  await byId('feedback-edit-dac-port').blur();
  await toolScreens('worker-edit');
  await click('feedback-worker-w0');
  check(!await byId('feedback-edit-form').count() && await byId('feedback-edit-w0').isDisabled(),
    '浏览其他任务时，原任务草稿不会误绑定到新任务');
  await page.locator('.draft-jump').click();
  check(await byId('feedback-edit-form').getAttribute('data-worker-id') === 'w29' &&
    await byId('feedback-edit-kp').inputValue() === '0.075', '切回第 30 路可继续编辑 PID');
  await click('open-device');
  await toolScreens('device');
  check(await page.locator('[data-testid="channel-ranges"] tbody tr').count() === 16 &&
    await byId('sample-rate').isVisible(), '设备草稿与 16 路量程可同时核对');
  await byId('duration').fill('0.25');
  await byId('duration').blur();
  check(await byId('record-length').inputValue() === '7500', '草稿采样时长与点数联动');
  await click('open-config');
  await toolScreens('config');
  check(await page.locator('[data-testid="config-worker-preview"] tbody tr').count() === 30 &&
    (await byId('config-draft-summary').innerText()).includes('7500'), '文件页列出待恢复反馈与未保存设备草稿');
  await click('open-status');
  // 显示流的新测量可以先于状态快照到达，两页应看见同一帧。
  const latest = await page.evaluate(() => {
    const frame = { ...window.testState.latest_fitted };
    ++frame.sequence_num;
    window.testTime += 50;
    window.testSocket.push('measurement', frame);
    return '#' + frame.sequence_num;
  });
  check((await byId('latest-frame-summary').innerText()).includes(latest), '运行详情及时显示比状态快照更新的测量帧');
  await toolScreens('status');
  check((await byId('reported-output').innerText()) === '禁止' && (await byId('feedback-summary').innerText()).includes('29 / 30'),
    '设备输出许可与任务运行数分别读取');
  await click('open-feedback');
  check(await byId('feedback-edit-kp').inputValue() === '0.075' &&
    await byId('feedback-edit-dac-port').inputValue() === '9', '跨设置页返回保留未提交的 PID 和输出草稿');
  await click('feedback-edit-cancel');
  await click('feedback-add-open');
  await byId('feedback-add-target-type').selectOption('rtmq');
  check(await byId('feedback-add-rtmq-card').isVisible() && await byId('feedback-add-risk').isVisible(), 'RTMQ 新增单独提示真实目标风险');
  await byId('feedback-add-target-type').selectOption('ad9910');
  await toolScreens('worker-new');
  await click('feedback-add-cancel');
  await click('feedback-worker-w1');
  await click('worker-measurement');
  check((await byId('reading-meta').innerText()).includes(latest), '测量页与运行详情的帧号一致');
  check(await byId('active-measurement-m5').getAttribute('data-selected') === 'true', '从任务直接打开对应生效测量');
  await byId('measurement-search').fill('w29');
  await click('active-measurement-m32');
  check(await byId('measurement-row-29').getAttribute('data-selected') === 'true' &&
    await byId('measurement-row-29').evaluate(row => {
      const view = row.closest('.scroll-pane').getBoundingClientRect();
      return row.getBoundingClientRect().bottom <= view.bottom + 1;
    }), '查找最后一项生效测量时同步定位草稿');
  await page.locator('[data-testid="measurement-row-1"] .mrow-index').click();
  check(!await byId('measurement-search').inputValue() && await byId('active-measurement-m5').isVisible(),
    '点选其他草稿时解除遮住目标的测量筛选');
  await click('measurement-worker-m5');
  check(await byId('feedback-worker-w1').getAttribute('aria-pressed') === 'true', '由测量直接定位订阅任务');
  await click('worker-measurement');
  await byId('measurement-plateau-check-1').check();
  await toolScreens('measurement');
  await click('measurement-add-ratio');
  check(await byId('measurement-numerator-30').isVisible() && !await byId('measurement-channel-30').count(),
    'Ratio 草稿使用两个引用选择器');
  await shot('ratio');
  await click('measurement-delete-30');
  await click('tool-back');
  check(await byId('tab-watch').getAttribute('aria-pressed') === 'true', '跨多页后返回原来的总览');
  await click('tab-scope');
  await click('open-trends');
  await toolScreens('trends');
  await click('trend-only-m5');
  check((await byId('trend-visible-count').innerText()).includes('1/30'), '趋势可单独观察某一路');
  const box = await byId('trend-canvas').boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await byId('trend-frame').waitFor();
  await page.mouse.wheel(0, -180);
  await page.waitForFunction(() => document.querySelector('[data-testid="trend-view-meta"]').textContent.includes('视野'));
  await shot('trend-one');
  await click('trend-reset-view');
  await click('trend-show-all');
  check((await byId('trend-visible-count').innerText()).includes('30/30'), '恢复全部曲线不清空本页数据');
  await click('trend-locate-m5');
  check(await byId('index-m5').getAttribute('aria-pressed') === 'true', '趋势定位关联主波形和已生效测量');
  await click('diagnosis-task-w1');
  check(await byId('watch-detail').getAttribute('data-worker') === 'w1', '多页操作返回原任务');
}

async function checkProbeStability() {
  // 同一查询跨帧保留，显示点的时间、正负号、尾零和缺测都可能变化。
  await page.mouse.move(10, 8);
  for (const [mode, query] of [['单点', 'CH5 98.367'], ['区间', 'CH5 97-101 ms']]) {
    await byId('wave-lookup').fill(query);
    await byId('wave-lookup').press('Enter');
    const readings = await page.evaluate(async firstFrame => {
      const channels = new URL(window.testSocket.url).searchParams.get('channels').split(',').map(Number);
      const samples = [
        [98.367, -.7503, 1.052], [98.36, .75, 1], [98, 0, 0],
        [98.4, .000123, .000124], [98.367, -1e-8, 1e-7], [98.367, null, null],
      ];
      const rows = [];
      for (const [i, [time, low, high]] of samples.entries()) {
        window.testSocket.push('waveform', {
          device_generation: 1, source: 'simulator', sequence_num: firstFrame + i, age_s: 0, n_samples: 6000,
          sample_rate: 30000, time_ms: [0, time, 99, 199.9],
          channels: channels.map(channel => ({ channel, values: [0, low, high, 0] })),
        });
        await new Promise(resolve => requestAnimationFrame(resolve));
        const probe = document.querySelector('[data-testid="probe-reading"]');
        const matches = document.querySelectorAll('[data-testid="probe-matches"] button');
        const clear = probe.querySelector('[aria-label="清除读数"]');
        const boxes = [probe, clear, ...matches, document.querySelector('[data-testid="frame-details"]')].map(el => {
          const { x, y, width, height } = el.getBoundingClientRect();
          return [x, y, width, height];
        });
        rows.push({ text: probe.innerText, boxes });
      }
      return rows;
    }, mode === '单点' ? 9 : 99);
    const texts = readings.map(row => row.text);
    check(texts[0].includes('-0.7503') && texts[1].includes('0.7500') && texts[2].includes('0.0000') &&
      (mode === '区间' || texts[3].includes('0.000123')) && texts[4].includes('e-8') &&
      texts[5].includes(mode === '单点' ? '—' : '无有效显示点'), mode + '读数随帧更新，保留小电压和缺测提示');
    assert.ok(readings[0].boxes.length >= 5, '至少应有两个重叠窗口可供选择');
    for (const row of readings.slice(1)) {
      assert.deepEqual(row.boxes, readings[0].boxes, mode + '读数变化使按钮移位 ' + row.text);
    }
    await click('probe-reading');
    check(await byId('probe-matches').isHidden(), mode + '读数变化时按钮位置及尺寸不变，单击可清除');
  }
}

async function checkNavigation() {
  // 全部任务暂停时，宽屏仍能在主视图旁找到四个工具。计数是定位入口，点击不提交命令。
  await page.evaluate(snapshot => {
    snapshot.feedback.running_count = 0;
    for (const w of snapshot.feedback.workers) w.status = 'paused';
    window.testSocket.push('state', snapshot);
  }, state);
  const links = page.locator('.workbar nav button');
  const positions = () => links.evaluateAll(items => items.map(el => {
    const box = el.getBoundingClientRect();
    return { left: box.left, right: box.right, center: box.top + box.height / 2 };
  }));
  await page.setViewportSize({ width: 2524, height: 1080 });
  const wide = await positions();
  check(wide.length === 6 && wide.every((item, i) => Math.abs(item.center - wide[0].center) < 1 &&
    (!i || (item.left >= wide[i - 1].right && item.left - wide[i - 1].right < 48))),
    '超宽桌面上六个入口在同一行紧邻排列');
  await page.locator('.workbar').screenshot({ path: path.join(shots, 'header-wide.png') });
  const hint = await byId('issue-paused').getAttribute('title');
  await click('issue-paused');
  check(hint.includes('w1') && !hint.includes('w2') && await byId('watch-detail').getAttribute('data-worker') === 'w1',
    '状态提示只预告下一项，从默认显示的任务继续定位');
  await click('watch-row-w29');
  await click('issue-paused');
  check(/30\s*项已暂停/.test(await byId('issue-paused').innerText()) &&
    await byId('watch-detail').getAttribute('data-worker') === 'w0', '暂停计数显示任务状态，点击从末项循环定位到首项');
  await page.setViewportSize({ width: 1440, height: 900 });
  const before = await positions();
  await click('open-feedback');
  check((await page.locator('.tool-rail strong').innerText()) === (await byId('open-feedback').innerText()) &&
    (await byId('tool-back').innerText()).includes(await byId('tab-watch').innerText()), '管理页标题与入口一致，返回键标明原视图');
  await click('tool-back');
  await page.evaluate(snapshot => window.testSocket.push('state', snapshot), state);
  await byId('issue-missing').waitFor();
  assert.deepEqual(await positions(), before, '反馈状态计数变化不得挤动导航入口');
}

async function run() {
  await page.goto(base);
  await byId('watch-row-w0').waitFor();
  await page.waitForFunction(() => document.querySelector('[data-testid="connection-status"]').dataset.connection === 'open');
  check(await page.locator('button.watch-row').count() === 30 && await page.locator('.watch-bank').count() === 2,
    '默认打开反馈监控，30 路按固定顺序分两列');
  await checkNavigation();
  await page.evaluate(({ state, goals }) => {
    const samples = state.measurement.specs;
    const push = (type, data) => window.testSocket.push(type, data);
    let seq = 0;
    function frame(ms) {
      window.testTime = ms;
      const measurements = {};
      for (let i = 0; i < samples.length; ++i) {
        const t = ms / 60000;
        const ripple = .0013 * Math.sin(seq * 1.7 + i) + .0007 * Math.cos(seq * 2.3 - i);
        const drift = (.0015 + i % 4 * .0008) * Math.sin(t / (12 + i) + i) + .0013 * Math.cos(t / 4 + i);
        const bias = i === 0 ? -.018 * Math.min(1, Math.max(0, t - 365) / 75) :
          i === 19 && t > 320 ? .015 : 0;
        const noise = i === 11 || i === 25 ? .012 * Math.sin(seq * .9) : 0;
        const v = goals[i] + ripple + drift + bias + noise;
        measurements[samples[i].tag] = v;
        state.feedback.workers[i].last_value = v;
        state.feedback.workers[i].last_error = goals[i] - v;
      }
      const payload = { pipeline_latency_ms: 2.71, source: 'simulator', device_generation: 1, measurement_revision: 1,
        sequence_num: ++seq, measurements, invalid_reasons: {}, age_s: 0 };
      push('measurement', payload);
      return payload;
    }
    for (let minute = 0; minute < 479; ++minute) {
      for (let s = 0; s < 60; s += minute === 240 ? 1 : 15) frame((minute * 60 + s) * 1000);
    }
    for (let i = 0; i < 300; i++) state.latest_fitted = frame(479 * 60000 + i * 200);
    window.testState = state;
    push('state', state);
  }, { state, goals });
  await page.waitForFunction(() => Number(document.querySelector('.history-long')?.dataset.points) === 480);
  check(await byId('watch-row-w0').getAttribute('data-bias') === 'true' &&
    await byId('watch-row-w11').getAttribute('data-noise') === 'true' &&
    await byId('watch-row-w7').getAttribute('data-status') === 'paused', '均值偏离、波动与暂停区分显示');
  for (const [w, h] of [[1440, 900], [1366, 768], [1280, 720], [1920, 1080]]) {
    await screen(w, h);
    await shot('watch-' + w);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await click('theme-switch');
  await shot('watch-dark');
  await click('theme-switch');
  await byId('watch-search').fill('w29');
  await byId('watch-search').press('Enter');
  check(await byId('watch-detail').getAttribute('data-worker') === 'w29' &&
    await page.locator('button.watch-row').count() === 30, '总览检索定位末行且保持完整排列');
  await byId('watch-search').press('Escape');
  await click('issue-noisy');
  check(await byId('watch-detail').getAttribute('data-worker') === 'w11', '异常导航按表序定位');
  await click('watch-guides');
  await byId('sigma-guide').fill('0');
  await byId('sigma-guide').press('Tab');
  check(!await byId('issue-noisy').count(), '关闭波动提示不修改目标和运行状态');
  await byId('sigma-guide').fill('3');
  await click('watch-guides');
  await click('watch-row-w0');
  const long = page.locator('canvas.history-long');
  const box = await long.boundingBox();
  await long.click({ position: { x: 57 + (box.width - 63) / 2, y: box.height / 2 } });
  await byId('watch-now').waitFor();
  await page.mouse.move(20, 10);
  check(await page.locator('canvas.history-short').getAttribute('data-points') === '60', '点选长图固定历史分钟，读取 60 个秒均值');
  await shot('watch-minute');
  await click('watch-now');
  await click('watch-hours-1');
  check(await long.getAttribute('data-points') === '60', '切换到近一小时只展示有效历史');
  await click('watch-hours-8');
  await click('watch-diagnose');
  await byId('waveform-canvas').waitFor();
  check(await byId('measurement-selection-indicator').getAttribute('data-selected-tag') === 'm18' &&
    await byId('index-m18').getAttribute('aria-pressed') === 'true' &&
    await byId('monitor-m18').getAttribute('aria-pressed') === 'true' &&
    await byId('diagnosis-task-w0').isVisible(), 'w0 关联 m18、CH5 时间窗、监视屏和反馈订阅');
  const view = await byId('waveform-canvas').getAttribute('data-view-tmin');
  check(Number(view) > 0, '总览定位显式缩放到测量窗');
  await click('waveform-reset-view');
  await checkProbeStability();
  await page.evaluate(() => {
    const t = Array.from({ length: 1001 }, (_, i) => i / 5);
    const channels = new URL(window.testSocket.url).searchParams.get('channels').split(',').map(Number);
    const specs = window.testState.measurement.specs;
    const read = window.testState.latest_fitted.measurements;
    const wave = ch => t.map((ms, j) => {
      const match = specs.find(m => m.channel === ch && m.start_ms - .8 <= ms && m.end_ms + .8 >= ms);
      return (match ? read[match.tag] : .07 + .05 * Math.sin(ms / (7 + ch))) + .008 * Math.cos(j * 5 + ch);
    });
    window.testSocket.push('waveform', {
      device_generation: 1, source: 'simulator', sequence_num: 2294, age_s: 0, n_samples: 6000,
      sample_rate: 30000, time_ms: t, channels: channels.map(channel => ({ channel, values: wave(channel) })),
    });
  });
  await shot('diagnostic-initial');
  await byId('wave-lookup').fill('CH5 31-39 ms');
  await byId('wave-lookup').press('Enter');
  const probe = await byId('probe-reading').innerText();
  check(probe.includes('CH5') && probe.includes('31') && probe.includes('39') && probe.includes('≈') &&
    await byId('index-m5').getAttribute('aria-pressed') === 'true', '区间查询关联到所选通道和相交测量窗');
  const hits = await byId('probe-matches').innerText();
  check(['CH5 m5', 'CH7 m10', 'CH9 m12'].every(v => hits.includes(v)), '重叠时窗列出全部对应通道与标签');
  const geom = await byId('waveform-canvas').evaluate(c => {
    const b = c.getBoundingClientRect();
    const [l, r, t, u] = ['padLeft', 'padRight', 'padTop', 'padBottom'].map(k => Number(c.dataset[k]));
    return { x: b.left + l, y: b.top + t + (b.height - t - u) / 8, width: b.width - l - r };
  });
  await page.mouse.move(geom.x + 98 / 200 * geom.width, geom.y);
  await page.mouse.down();
  await page.mouse.move(geom.x + 101 / 200 * geom.width, geom.y, { steps: 4 });
  await page.mouse.up();
  await page.mouse.move(12, 12);
  check(await byId('index-m18').getAttribute('aria-pressed') === 'true' &&
    (await byId('probe-reading').innerText()).includes('≈'), '锁定时拖动区间只读电压，按所在轨道选中 m18');
  await byId('wave-lookup').fill('CH5 31-39 ms');
  await byId('wave-lookup').press('Enter');
  await byId('wave-lookup').blur();
  await page.mouse.move(15, 15);
  for (const [w, h] of [[1440, 900], [1366, 768], [1280, 720], [1920, 1080]]) {
    await screen(w, h);
    await shot('diagnostic-' + w);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await click('theme-switch');
  await shot('diagnostic-dark');
  await click('theme-switch');
  await click('index-m6');
  check(await byId('monitor-m6').isVisible() && await byId('monitor-m18').isVisible(), '选择新通道更换预览，固定屏不变');
  await click('pin-2');
  await page.locator('.replace-pin button').first().click();
  check(await page.locator('[data-slot="A"] [data-testid="monitor-m6"]').count() === 1, '可选择替换固定屏');
  await click('monitor-m5');
  await click('diagnosis-task-w1');
  check(await byId('watch-detail').getAttribute('data-worker') === 'w1', '从小屏经订阅返回对应长期趋势');
  await click('watch-manage');
  await byId('feedback-worker-w1').waitFor();
  check(await byId('feedback-worker-w1').evaluate(el => el.classList.contains('is-linked')), '反馈任务管理高亮对应任务');
  await inspectTools();
  await page.evaluate(() => {
    window.testState.measurement.revision++;
    window.testState.measurement.tag_versions.m5++;
    window.testState.latest_fitted = null;
    window.testSocket.push('state', window.testState);
  });
  await byId('watch-awaiting').waitFor();
  check(!await page.locator('.history-long').count(), '同名测量换版后即时切回等待读数');
  check(await page.locator('[data-testid="watch-row-w0"] canvas').getAttribute('data-points') === '480',
    '同名测量换版清空该路历史，无关测量保留');
  // 多个任务订阅同一测量，不能因一对多关系跳回第一个任务。
  await page.evaluate(() => {
    const s = window.testState;
    const [a, b, ratio] = s.feedback.workers;
    b.measurement_key = 'm18';
    ratio.measurement_key = 'relative';
    s.measurement.revision++;
    s.measurement.specs.push({ tag: 'relative', feature: 'Ratio', numerator_tag: 'm3', denominator_tag: 'm18' });
    s.measurement.tag_versions.relative = 1;
    s.feedback = { known: true, workers: [a, b, ratio], total_count: 3, running_count: 3 };
    window.testSocket.push('state', s);
  });
  await click('watch-diagnose');
  check(await byId('diagnosis-task-w1').isVisible(), '同一测量的多个订阅保留选中 Worker');
  await page.locator('[data-testid="diagnosis-worker"] .related-list').getByRole('button', { name: 'w0' }).click();
  await click('diagnosis-task-w0');
  check(await byId('watch-detail').getAttribute('data-worker') === 'w0', '同一测量可切换到另一个任务并返回');
  check(!(await page.locator('.watch-heading').first().innerText()).includes('mV') &&
    (await page.locator('.feedback-board .desk-foot').innerText()).includes('比值项无单位'),
    '混合列表不把比值标为电压');
  await click('open-measurements');
  await byId('measurement-workers-m18').selectOption('w1');
  check(await byId('feedback-worker-w1').getAttribute('aria-pressed') === 'true' &&
    await page.locator('.task-index button').count() === 3, '多个订阅可精确选中任务，参数接口的已移除任务不会再次列出');
  await click('tool-back');
  await click('watch-row-w2');
  await click('watch-diagnose');
  const channels = () => page.evaluate(() => new URL(window.testSocket.url).searchParams.get('channels').split(',').map(Number));
  const sources = await channels();
  check(sources.length === 4 && sources.includes(1) && sources.includes(4) &&
    await byId('index-relative').getAttribute('aria-pressed') === 'true' &&
    !await byId('measurement-window-chip-relative').count(), '比值项显示两个来源通道，不伪造独立时间窗');
  await click('measurement-selection-clear');
  check(JSON.stringify(await channels()) === JSON.stringify([4, 6, 8, 14]), '清除比值选择恢复原来四路');
  await click('tab-watch');
  await page.evaluate(() => {
    const s = window.testState;
    const delayed = { source: s.device.source, device_generation: s.device.generation,
      measurement_revision: s.measurement.revision, sequence_num: 3001,
      measurements: { m18: 1.53 }, invalid_reasons: {}, age_s: .01 };
    s.device.generation++;
    s.device.state = 'stopped';
    s.feedback = { known: true, running_count: 0, total_count: 1,
      workers: [{ ...s.feedback.workers[0], status: 'paused', last_value: null, stop_reason: '等待有效测量' }] };
    window.testSocket.push('state', s);
    window.testSocket.push('measurement', delayed);
  });
  await click('open-status');
  check((await byId('latest-frame-summary').innerText()).includes('尚无匹配'), '换代后迟到的测量帧不进入运行详情');
  await click('tool-back');
  await screen(1366, 768);
  check(await byId('watch-facts').isVisible() && await byId('watch-awaiting').isVisible() &&
    !await page.locator('.history-long').count(), '设备换代清空图表，单路暂停仍能核对订阅与控制参数');
  await shot('watch-idle');
  await page.evaluate(() => window.testSocket.onclose({ code: 1008 }));
  check(await byId('watch-row-w0').innerText().then(s => s.includes('待连')) &&
    await byId('watch-awaiting').innerText().then(s => s.includes('等待状态流连接')), '断线时不将上次状态当作实时状态');
  check(!layoutProblems.length, '工具页 4 组桌面尺寸无横向溢出或整页滚动 ' + JSON.stringify(layoutProblems));
  assert.deepEqual(errors, [], '浏览器无异常、外部请求或写入');
}

try {
  await run();
  console.log('桌面验收通过');
} catch (error) {
  console.error(errors.slice(0, 5));
  await shot('error').catch(() => undefined);
  throw error;
} finally {
  await browser.close();
}
