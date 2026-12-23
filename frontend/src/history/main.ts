/**
 * 测量历史回放独立入口。只挂载 history/App.vue 与独立样式，
 * 不导入实时 store/api/types，不建立 WebSocket，不发送任何写请求。
 */
import { createApp } from 'vue';
import App from './App.vue';
import './style.css';

createApp(App).mount('#app');
