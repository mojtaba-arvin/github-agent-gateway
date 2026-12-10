import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  base: '/github-agent-gateway/',
  plugins: [tailwindcss(), react()],
  build: { outDir: 'dist', emptyOutDir: true },
})
