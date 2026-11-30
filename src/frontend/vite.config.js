import { defineConfig, loadEnv } from 'vite';
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const target = env.API_UPSTREAM || 'http://127.0.0.1:8080';
  return {
    server: {
      proxy: {
        '/api/v1': { target, changeOrigin: false },
        '/health': { target, changeOrigin: false },
      },
    },
  };
});
