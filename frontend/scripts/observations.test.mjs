/** 离线运行生产用的统计和探针函数。每例说明失效条件、可观察结果和覆盖边界。 */
import assert from 'node:assert/strict';
import test from 'node:test';
import { HOUR, MINUTE, WatchHistory, intervalStart, summarize, timeTicks } from '../src/watchHistory.ts';
import { nearestSample, sampleRange } from '../src/voltageProbe.ts';

const aligned = intervalStart(2 * MINUTE, MINUTE);

test('空窗和孤立点不能冒充稳定，波动采用有效显示点的总体标准差', () => {
  assert.equal(summarize([], 0), null);
  const pts = [0, 1, 2, 3].map((t, i) => ({ t, v: [-99, 2, NaN, 4][i] }));
  assert.deepEqual(summarize(pts, 1), { first: 1, last: 3, count: 2, mean: 3, sigma: 1 });
  assert.equal(summarize(pts, 3).sigma, null);
  assert.equal(summarize(pts, 4), null);
});

test('一分钟内变化用所有有效显示点计权，保留极值和秒间断点', () => {
  const h = new WatchHistory('a', 1);
  h.append(aligned + 10, 4, 3);
  h.append(aligned + 820, 2, 3);
  h.append(aligned + 5700, 9, 3);
  assert.deepEqual(h.seconds(aligned, aligned + MINUTE), [
    { t: aligned, v: 3, low: 2, high: 4, target: 3 },
    { t: aligned + 5000, v: 9, low: 9, high: 9, target: 3 },
  ]);
  assert.equal(h.minutes[0].v, 5);
  assert.equal(h.minutes[0].low, 2);
  assert.equal(h.minutes[0].high, 9);
  assert.equal(h.minutes[0].count, 3);
  assert.equal(h.seconds(aligned + 1000, aligned + 4999).length, 0);
});

test('秒内改目标后不沿用旧短窗，混合目标的秒、分钟不画单一设定值', () => {
  const h = new WatchHistory('b', 4);
  const points = [1, 2, 2].map((v, i) => ({ v, t: aligned + [100, 800, 1300][i] }));
  h.append(points[0].t, 1, 1);
  h.setTarget(2);
  assert.equal(h.recent(points.slice(0, 1), aligned + 500), null);
  for (const p of points.slice(1)) h.append(p.t, p.v, 2);
  assert.equal(h.minutes[0].target, null);
  assert.deepEqual(h.seconds(aligned, aligned + MINUTE).map(p => p.target), [null, 2]);
  assert.deepEqual(h.recent(points, aligned + 2000), { first: aligned + 800, last: aligned + 1300,
    count: 2, mean: 2, sigma: 0 });
});

test('断流或无效后保留已有长期记录，新短窗从下一次有效值重新累计', () => {
  const h = new WatchHistory('a', 1);
  const points = [{ t: aligned, v: 9 }, { t: aligned + 10500, v: 1 }];
  h.append(aligned, 9, 1);
  h.interrupt();
  assert.equal(h.recent(points, aligned + 1500), null);
  h.append(points[1].t, points[1].v, 1);
  assert.equal(h.recent(points, aligned + 11000).count, 1);
  assert.equal(h.minutes[0].count, 2);
  assert.equal(h.recent(points, points[1].t + MINUTE + 1), null);
});

test('长场实验 10 小时仿真，只保留最近 8 小时范围与边界分钟', () => {
  const h = new WatchHistory('a', 1);
  for (let s = 0; s <= 36000; s++) h.append(aligned + s * 1000, s, 1);
  assert.equal(h.minutes.length, 481);
  assert.equal(h.minutes[0].t, aligned + 2 * HOUR);
  assert.equal(h.seconds(0, aligned + HOUR).length, 0);
  assert.equal(h.seconds(aligned + 7 * HOUR, aligned + 7 * HOUR + MINUTE - 1).length, 60);
  assert.equal(h.minutes.at(-1).high, 36000);
});

test('非整分启动时按本机时刻对齐，八小时图使用整点刻度', () => {
  assert.equal(intervalStart(20_000, MINUTE, 55000.5), 5000);
  const ticks = timeTicks(0, 8 * HOUR, 805);
  assert(ticks.length >= 7);
  for (let i = 1; i < ticks.length; ++i) assert.equal(ticks[i] - ticks[i - 1], HOUR);
  assert(ticks.every(t => (t + Math.trunc(performance.timeOrigin)) % HOUR === 0));
});

test('不等距显示点按实际时间取最近值，空缺与无采样区间不补零', () => {
  const times = [0, .03, 1.8, 24.9, 25, 30];
  const values = [8, 9, null, -2, 3, 10];
  assert.equal(nearestSample([], 3), -1);
  assert.equal(nearestSample(times, 24.92), 3);
  assert.equal(values[nearestSample(times, 1.79)], null);
  assert.equal(sampleRange(times, values, 1, 20), null);
  assert.deepEqual(sampleRange(times, values, 1, 25), { low: -2, high: 3 });
  assert.deepEqual(sampleRange(times, values, 25, 25), { low: 3, high: 3 });
});
