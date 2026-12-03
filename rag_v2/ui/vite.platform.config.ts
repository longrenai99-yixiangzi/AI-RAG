import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { catalogAlias } from './vite.catalog'

export default defineConfig({
  plugins: [react()],
  resolve: { alias: catalogAlias },
  build: { rollupOptions: { input: 'platform.html' } },
})
