import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';

// 生产构建由 Python 服务同源挂载（base "/"），所有 API/WS 使用相对路径。
// `npm run dev` 仅作为开发便利：/api 代理到本机 8000 端口；
// 但 GET / 的 scope_session cookie 由真实 Python 服务下发，开发时写请求需要
// 先从同源服务取得 cookie（推荐直接由 Python 服务托管 frontend/dist）。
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
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
  },
});
