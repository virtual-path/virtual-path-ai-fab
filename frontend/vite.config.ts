import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Vite dev server proxies API + generated files to the FastAPI backend.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      '/files': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    target: 'es2022',
    sourcemap: false,
    // three.js dominates the bundle (~0.9 MB raw / ~0.24 MB gzip); keep the build log clean
    // (round 7: the bundle is ~1.20 MB raw after the saved-models UI + boot guard).
    chunkSizeWarningLimit: 1300,
  },
});
