import { loadEnv } from 'vite'
import { configDefaults, defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', '')

  return {
    plugins: [react()],
    // Vitest reads this same file; the Playwright specs under e2e/ are a
    // separate runner and must not be collected as unit tests.
    test: {
      exclude: [...configDefaults.exclude, 'e2e/**'],
    },
    server: {
      port: 5173,
      proxy: {
        '/api': {
          // A launcher (see playwright.config.ts) points a test run at its own
          // isolated backend through LOCAL_API_URL.
          target: env.LOCAL_API_URL || 'http://127.0.0.1:8000',
          changeOrigin: true,
        },
      },
    },
  }
})
