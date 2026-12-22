import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const local = 'http://127.0.0.1:8765'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    proxy: { '/api': local, '/media': local },
  },
})
