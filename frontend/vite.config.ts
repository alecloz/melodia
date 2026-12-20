import { defineConfig } from 'vitest/config'
import { createLogger } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const logger = createLogger()
const logError = logger.error.bind(logger)
logger.error = (message, options) => logError(
  message.replace(/(\/api\/auth\/google\/callback)\?[^\s]*/g, '$1'),
  options,
)

export default defineConfig({
  customLogger: logger,
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
        configure(proxy) {
          proxy.on('proxyReq', (upstream, request, response) => {
            if (!/^\/api\/research\/(?:classical\/)?stream(?:\?|$)/.test(request.url ?? '')) return
            // Also stop the upstream request if the tab leaves before proxyRes receives headers.
            if (response.destroyed) upstream.destroy()
            else response.once('close', () => {
              if (!response.writableEnded) upstream.destroy()
            })
          })
        },
      },
    },
  },
  build: { rollupOptions: { output: { manualChunks: { geography: ['./src/geography.json'] } } } },
  test: { environment: 'jsdom', include: ['src/**/*.test.{ts,tsx}'] },
})
