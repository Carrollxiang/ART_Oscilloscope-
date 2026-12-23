import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';

// 生产构建由 Python 服务同源挂载（base "/"），所有 API/WS 使用相对路径。
// `npm run dev` 仅作为开发便利：/api 代理到本机 8000 端口；
// 但 GET / 的 scope_session cookie 由真实 Python 服务下发，开发时写请求需要
// 先从同源服务取得 cookie（推荐直接由 Python 服务托管 frontend/dist）。
//
// 多入口：实时控制台 index.html 保持不变；独立只读回放入口 history.html 由
// scope.history_viewer 托管（GET / 返回 history.html）。两个入口不共享运行时状态，
// 仅共用 Vite/Rollup 生成的基础 chunk。
const indexHtml = fileURLToPath(new URL('./index.html', import.meta.url));
const historyHtml = fileURLToPath(new URL('./history.html', import.meta.url));

export default defineConfig({
  plugins: [vue()],
  base: '/',
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: false,
        ws: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2020',
    sourcemap: false,
    assetsDir: 'assets',
    rollupOptions: {
      input: {
        index: indexHtml,
        history: historyHtml,
      },
      output: {
        // 既有实时入口与共享 chunk 仍使用 index-* 前缀，保持 scripts/desktop.mjs 等
        // 既有浏览器脚本的 /assets/index-* 路由/断言可用；历史入口单独命名为 history-*。
        entryFileNames: (chunk) =>
          chunk.name === 'history' ? 'assets/history-[hash].js' : 'assets/index-[hash].js',
        chunkFileNames: 'assets/index-[hash].js',
        assetFileNames: (assetInfo) => {
          const names =
            assetInfo.names && assetInfo.names.length
              ? assetInfo.names
              : [assetInfo.name ?? ''];
          const name = names.join(' ');
          const isHistoryCss = /(^|[\\/])history[.-]/.test(name) || name.startsWith('history');
          return isHistoryCss ? 'assets/history-[hash][extname]' : 'assets/index-[hash][extname]';
        },
      },
    },
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
  },
});
