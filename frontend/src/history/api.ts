/**
 * 只读历史接口封装：仅 GET `/api/history/meta|items|series|summary|export.csv`。
 * 没有任何写函数、没有 cookie/token 写入、没有 WebSocket、没有实时接口。
 */
import type {
  HistoryMeta,
  ItemsResponse,
  SeriesResponse,
  SummaryResponse,
} from './types';

export class HistoryApiError extends Error {
  readonly status: number;
  readonly errorCode: string;

  constructor(message: string, status = 0, errorCode = '') {
    super(message);
    this.name = 'HistoryApiError';
    this.status = status;
    this.errorCode = errorCode;
  }
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === 'AbortError') ||
    (error instanceof Error && error.name === 'AbortError')
  );
}

export function errorText(error: unknown): string {
  if (error instanceof HistoryApiError) {
    const code = error.errorCode ? `（${error.errorCode}）` : '';
    const status = error.status ? ` · HTTP ${error.status}` : '';
    return `${error.message}${code}${status}`;
  }
  if (error instanceof Error) return error.message;
  return String(error);
}

function tagsParam(tags: string[]): string {
  return tags.map((tag) => encodeURIComponent(tag)).join(',');
}

function rangeQuery(from: string, to: string, tags?: string[], extra?: string[]): string {
  const parts = [`from=${encodeURIComponent(from)}`, `to=${encodeURIComponent(to)}`];
  if (tags) parts.push(`tags=${tagsParam(tags)}`);
  if (extra) parts.push(...extra);
  return parts.join('&');
}

async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
      signal,
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new HistoryApiError('无法连接只读回放服务，请确认历史查看器仍在运行。');
  }
  let text = '';
  try {
    text = await response.text();
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new HistoryApiError(`读取响应失败（HTTP ${response.status}）`, response.status);
  }
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    throw new HistoryApiError(`服务返回了无法解析的响应（HTTP ${response.status}）`, response.status);
  }
  const record = body && typeof body === 'object' ? (body as Record<string, unknown>) : {};
  if (!response.ok || record.ok !== true) {
    const message =
      typeof record.message === 'string' && record.message.trim()
        ? record.message
        : `历史回放接口返回错误（HTTP ${response.status}）`;
    const code = typeof record.error_code === 'string' ? record.error_code : '';
    throw new HistoryApiError(message, response.status, code);
  }
  return body as T;
}

export function fetchMeta(signal?: AbortSignal): Promise<HistoryMeta> {
  return getJson<HistoryMeta>('/api/history/meta', signal);
}

export function fetchItems(from: string, to: string, signal?: AbortSignal): Promise<ItemsResponse> {
  return getJson<ItemsResponse>(`/api/history/items?${rangeQuery(from, to)}`, signal);
}

export const MAX_POINTS = 1200;

export function fetchSeries(
  from: string,
  to: string,
  tags: string[],
  maxPoints: number = MAX_POINTS,
  signal?: AbortSignal,
): Promise<SeriesResponse> {
  const query = rangeQuery(from, to, tags, [`max_points=${maxPoints}`]);
  return getJson<SeriesResponse>(`/api/history/series?${query}`, signal);
}

export function fetchSummary(
  from: string,
  to: string,
  tags: string[],
  signal?: AbortSignal,
): Promise<SummaryResponse> {
  return getJson<SummaryResponse>(`/api/history/summary?${rangeQuery(from, to, tags)}`, signal);
}

/** CSV 导出链接：只导出所选路与当前范围（选区存在时为选区，否则为查询范围）。 */
export function csvUrl(from: string, to: string, tags: string[]): string {
  return `/api/history/export.csv?${rangeQuery(from, to, tags)}`;
}

export interface CsvDownload {
  blob: Blob;
  filename: string;
}

/** 从 CSV 接口读取附件（GET）。超限（413）等错误转为可展示的中文提示。 */
export async function fetchCsv(url: string, signal?: AbortSignal): Promise<CsvDownload> {
  let response: Response;
  try {
    response = await fetch(url, {
      method: 'GET',
      headers: { Accept: 'text/csv, application/json' },
      cache: 'no-store',
      signal,
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new HistoryApiError('无法连接只读回放服务，CSV 未下载。');
  }
  if (!response.ok) {
    const text = await response.text().catch(() => '');
    let message = `CSV 导出失败（HTTP ${response.status}），请缩小时间范围或减少测量项后重试。`;
    let code = '';
    try {
      const body = JSON.parse(text) as Record<string, unknown>;
      if (typeof body.message === 'string' && body.message.trim()) message = body.message;
      if (typeof body.error_code === 'string') code = body.error_code;
    } catch {
      /* 非 JSON 错误响应，使用通用提示 */
    }
    throw new HistoryApiError(message, response.status, code);
  }
  const blob = await response.blob();
  const disposition = response.headers.get('Content-Disposition') ?? '';
  let filename = '';
  const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  if (star && star[1]) {
    try {
      filename = decodeURIComponent(star[1].trim());
    } catch {
      filename = '';
    }
  }
  if (!filename) {
    const plain = /filename="?([^";]+)"?/i.exec(disposition);
    if (plain && plain[1]) filename = plain[1].trim();
  }
  return { blob, filename: filename || 'history.csv' };
}
