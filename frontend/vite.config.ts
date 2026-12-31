/// <reference types="vitest/config" />
import { createHash } from 'node:crypto'
import { resolve } from 'node:path'
import { existsSync, readFileSync } from 'node:fs'
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

const backend = process.env.SW_PROXY_TARGET || 'http://127.0.0.1:8000'

function translationVersion() {
  const server = resolve(__dirname, '../backend/config/version.py')
  if (existsSync(server)) {
    const version = readFileSync(server, 'utf8').match(/^APP_VERSION\s*=\s*["'](\d+\.\d+\.\d+)["']\s*$/m)
    if (!version) throw new Error('Expected APP_VERSION in backend/config/version.py (X.Y.Z)')
    return version[1]
  }
  // A standalone frontend checkout has no backend release metadata.
  const hash = createHash('sha256')
  for (const language of ['en', 'ro']) {
    hash.update(readFileSync(resolve(__dirname, `public/locales/${language}/translation.json`)))
  }
  return hash.digest('hex')
}

export default defineConfig({
  define: { __APP_VERSION__: JSON.stringify(translationVersion()) },
  plugins: [react(), {
    name: 'local-api-docs',
    generateBundle() {
      const files = ['swagger-ui-bundle.js', 'swagger-ui.css', 'swagger-ui-bundle.js.LICENSE.txt', 'LICENSE', 'NOTICE']
      for (const file of [...files, 'init.js']) {
        const source = file === 'init.js' ? 'swagger-init.js' : `node_modules/swagger-ui-dist/${file}`
        this.emitFile({ type: 'asset', fileName: `assets/swagger/${file}`, source: readFileSync(source) })
      }
    },
  }],
  test: {
    // happy-dom gives us `navigator`/`window` for the util tests without a full browser.
    environment: 'happy-dom',
    globals: true,
    include: ['src/**/*.{test,spec}.{ts,tsx}'],
  },
  server: {
    host: '127.0.0.1',
    port: 3000,
    strictPort: true,
    proxy: {
      // Preserve the browser's Host so proxied login and CSRF checks see the UI origin.
      '/api': { target: backend },
      '/media': { target: backend },
    },
  },
  build: {
    outDir: 'dist',
    rollupOptions: {
      output: {
        manualChunks: {
          vendor: ['react', 'react-dom', 'react-router-dom'],
          mui: ['@mui/material', '@mui/icons-material'],
        },
      },
    },
  },
  // Ensure service worker is copied to dist
  publicDir: 'public',
})
