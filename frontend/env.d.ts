/// <reference types="vite/client" />

/* File System Access API 的最小声明：另存为弹窗（Chromium/Edge 提供，TS 标准库未包含）。 */
interface ScopeFileWritable {
  write(data: string | Blob): Promise<void>;
  close(): Promise<void>;
}

interface ScopeSaveFileHandle {
  readonly name: string;
  createWritable(): Promise<ScopeFileWritable>;
}

interface Window {
  showSaveFilePicker?: (options?: {
    suggestedName?: string;
    types?: { description?: string; accept: Record<string, string[]> }[];
  }) => Promise<ScopeSaveFileHandle>;
}
