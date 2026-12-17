import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  build: {
    // Generate hidden source maps only when CI uploads them to Sentry; never expose publicly.
    sourcemap: process.env.SENTRY_AUTH_TOKEN ? 'hidden' : false,
  },
  server: {
    port: 5173,
    host: true,
  },
});
