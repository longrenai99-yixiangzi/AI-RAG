import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { catalogAlias } from './vite.catalog'

export default defineConfig({
  plugins: [react()],
  resolve: { alias: catalogAlias },
  server: {
    host: '127.0.0.1',
    port: 5173,
  },
  preview: { host: '127.0.0.1', proxy: { '/api': 'http://127.0.0.1:8010' } },
})
