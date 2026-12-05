import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // Local dev only: forward /api to the FastAPI server, so the browser sees one origin
    // (like CloudFront in prod) and no CORS preflight is needed for the custom headers.
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
});
