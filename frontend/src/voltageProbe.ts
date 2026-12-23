/** The transport retains extrema at irregular time coordinates. Never interpolate a missing voltage. */
export function nearestSample(times: readonly number[], t: number): number {
  let index = -1, distance = Infinity;
  for (let i = 0; i < times.length; i++) {
    const d = Math.abs(times[i] - t);
    if (d < distance) { distance = d; index = i; }
  }
  return index;
}

/** Read the displayed samples only. This never updates any measurement definition or result. */
export function sampleRange(times: readonly number[], values: readonly (number | null)[], start: number, end: number) {
  let low = Infinity, high = -Infinity;
  for (let i = 0; i < times.length; i++) {
    const v = values[i];
    if (times[i] >= start && times[i] <= end && typeof v === 'number' && Number.isFinite(v)) {
      low = Math.min(low, v);
      high = Math.max(high, v);
    }
  }
  return low <= high ? { low, high } : null;
}
