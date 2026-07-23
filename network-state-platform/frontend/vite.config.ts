import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In `npm run dev` the API runs in Docker on 8081; in production nginx proxies /api.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": { target: "http://localhost:8081", changeOrigin: true } },
  },
});
