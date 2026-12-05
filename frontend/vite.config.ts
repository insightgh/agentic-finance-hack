import { defineConfig, type ProxyOptions } from 'vite';
import react from '@vitejs/plugin-react';

const BACKEND = process.env.REWIND_BACKEND_URL ?? 'http://localhost:8000';

// The SSE route is listed first so it wins over the generic '/api' rule: it asks the
// backend for an uncompressed stream and disables proxy timeouts so the stream stays open.
const proxy: Record<string, ProxyOptions> = {
  '/api/events/stream': {
    target: BACKEND,
    changeOrigin: true,
    headers: { 'Accept-Encoding': 'identity' },
    timeout: 0,
    proxyTimeout: 0,
  },
  '/api': {
    target: BACKEND,
    changeOrigin: true,
  },
};

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy,
  },
  preview: {
    port: 4173,
    strictPort: true,
    proxy,
  },
  build: {
    chunkSizeWarningLimit: 1500,
  },
});
