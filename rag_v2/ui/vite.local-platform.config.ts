import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { catalogAlias } from './vite.catalog'

export default defineConfig({
  plugins: [react()],
  resolve: { alias: catalogAlias },
  define: { __LOCAL_PLATFORM__: 'true' },
  build: { rollupOptions: { input: { index: 'index.html', platform: 'platform.html' } } },
})
