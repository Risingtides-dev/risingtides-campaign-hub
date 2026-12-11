import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      // Keep changeOrigin off. Vite's string shorthand turns it on and rewrites
      // Host to 127.0.0.1:5055, so Flask's Origin == http(s)://Host check fails.
      // Origin is forwarded as the browser sent it.
      '^/api/sound-assignments(?:/|\\?|$)': {
        target: 'http://127.0.0.1:5055',
        changeOrigin: false,
      },
    },
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  build: {
    rollupOptions: {
      output: {
        // Split heavy vendors into their own chunks so the initial payload
        // doesn't carry recharts (only 2 of 19 routes use it) on first paint.
        manualChunks: {
          recharts: ['recharts'],
          react: ['react', 'react-dom', 'react-router-dom'],
          query: ['@tanstack/react-query', '@tanstack/react-table'],
        },
      },
    },
  },
})
