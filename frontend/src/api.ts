/**
 * 同源 HTTP 客户端。
 *  - 固定相对路径 /api/...（不硬编码后端端口/主机）。
 *  - 读取由 GET / 下发的可读 cookie scope_session；所有写请求带 X-Scope-Token。
 *  - 不抛出网络异常：由调用方区分“业务拒绝 / 超时 / 网络异常 / 响应无法解析”，
 *    写请求永不自动重试。
 */

import type {
  ApplyDevicePayload,
  HttpResult,
  PutConfigPayload,
  SubmitMeasurementsPayload,
} from './types';
import { errorMessage } from './format';

export const SESSION_COOKIE = 'scope_session';
const WRITE_TIMEOUT_MS = 20000;
const READ_TIMEOUT_MS = 10000;

export function readCookie(name: string): string | null {
  if (typeof document === 'undefined' || !document.cookie) return null;
  const parts = document.cookie.split(';');
  for (const part of parts) {
    const trimmed = part.trim();
    const eq = trimmed.indexOf('=');
    if (eq < 0) continue;
    if (trimmed.slice(0, eq) !== name) continue;
    const raw = trimmed.slice(eq + 1);
    try {
      return decodeURIComponent(raw);
    } catch {
      return raw;
    }
  }
  return null;
}

/** 可读本地会话令牌；缺失时返回 null（写请求将不带令牌，由服务端拒绝）。 */
export function readSessionToken(): string | null {
  const token = readCookie(SESSION_COOKIE);
  return token && token.trim() ? token.trim() : null;
}

function pickMessage(data: Record<string, unknown> | null): string {
  if (!data) return '';
  const candidates: unknown[] = [data.message, data.detail, data.error];
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) return candidate.trim();
    if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
      const nested = (candidate as Record<string, unknown>).message;
      if (typeof nested === 'string' && nested.trim()) return nested.trim();
    }
  }
  return '';
}

interface RequestOptions {
  write?: boolean;
  timeoutMs?: number;
}

async function requestJson(
  method: 'GET' | 'POST' | 'PUT',
  path: string,
  body?: unknown,
  options: RequestOptions = {},
): Promise<HttpResult> {
  const write = options.write === true;
  const timeoutMs = options.timeoutMs ?? (write ? WRITE_TIMEOUT_MS : READ_TIMEOUT_MS);
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  const headers: Record<string, string> = { Accept: 'application/json' };
  let serialized: string | undefined;
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    try {
      serialized = JSON.stringify(body);
    } catch (error) {
      clearTimeout(timer);
      return {
        ok: false,
        httpStatus: null,
        data: null,
        networkError: false,
        timedOut: false,
        parseError: true,
        message: `请求体无法序列化为 JSON：${errorMessage(error)}`,
      };
    }
  }
  if (write) {
    const token = readSessionToken();
    if (token) headers['X-Scope-Token'] = token;
  }

  try {
    const response = await fetch(path, {
      method,
      headers,
      body: serialized,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: controller.signal,
    });
    const text = await response.text();
    let data: Record<string, unknown> | null = null;
    let parseError = false;
    if (text.trim() === '') {
      parseError = true;
    } else {
      try {
        const parsed: unknown = JSON.parse(text);
        if (parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)) {
          data = parsed as Record<string, unknown>;
        } else {
          parseError = true;
        }
      } catch {
        parseError = true;
      }
    }
    const httpOk = response.status >= 200 && response.status < 300;
    const ok = httpOk && data !== null;
    return {
      ok,
      httpStatus: response.status,
      data,
      networkError: false,
      timedOut: false,
      parseError,
      message: pickMessage(data) || `HTTP ${response.status}`,
    };
  } catch (error) {
    if (timedOut) {
      return {
        ok: false,
        httpStatus: null,
        data: null,
        networkError: false,
        timedOut: true,
        parseError: false,
        message: `等待超过 ${Math.round(timeoutMs / 1000)} 秒，客户端停止等待（不代表服务端未执行）。`,
      };
    }
    return {
      ok: false,
      httpStatus: null,
      data: null,
      networkError: true,
      timedOut: false,
      parseError: false,
      message: `网络异常：${errorMessage(error)}`,
    };
  } finally {
    clearTimeout(timer);
  }
}

export function getState(): Promise<HttpResult> {
  return requestJson('GET', '/api/state');
}

export function getConfig(): Promise<HttpResult> {
  return requestJson('GET', '/api/config');
}

export function postDeviceApply(payload: ApplyDevicePayload): Promise<HttpResult> {
  return requestJson('POST', '/api/device/apply', payload, { write: true });
}

export function putMeasurements(payload: SubmitMeasurementsPayload): Promise<HttpResult> {
  return requestJson('PUT', '/api/measurements', payload, { write: true });
}

export function putConfig(payload: PutConfigPayload): Promise<HttpResult> {
  return requestJson('PUT', '/api/config', payload, { write: true });
}

/** 从响应对象中取出字段（供 store 的 DTO 解释使用）。 */
export function strField(data: Record<string, unknown> | null, key: string): string | null {
  const value = data?.[key];
  return typeof value === 'string' && value.trim() ? value : null;
}

export function numField(data: Record<string, unknown> | null, key: string): number | null {
  const value = data?.[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}
