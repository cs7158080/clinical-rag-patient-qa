import { resolve } from "node:path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vitest/config"

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": resolve(import.meta.dirname, "./src"),
    },
  },
  // The build is committed: client machines have no Node.
  build: { outDir: "../app/ui/web", emptyOutDir: true },
  // The Host header is left as is: the server compares it with Origin.
  server: { proxy: { "/api": "http://127.0.0.1:7860" } },
  test: { environment: "jsdom", include: ["tests/*.test.tsx"] },
})
