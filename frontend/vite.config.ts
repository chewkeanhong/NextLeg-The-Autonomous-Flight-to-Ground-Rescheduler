import type { IncomingMessage } from "node:http";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The backend runs on :8000. We proxy both REST (/api) and the WebSocket
// (/api/ws/...) through Vite's dev server so the browser talks same-origin and
// we avoid any CORS configuration on the FastAPI side.
const BACKEND = process.env.VITE_BACKEND_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: BACKEND,
        changeOrigin: true,
        // Enable WebSocket proxying for /api/ws/trip-stream/{trip_id}.
        ws: true,
        // http-proxy (which this uses under the hood) emits an unhandled
        // 'error' event whenever a proxied connection aborts mid-stream -
        // e.g. a WebSocket client disconnecting while the backend is
        // restarting. With no listener, that crashes the entire Vite dev
        // server process (useAgentStream reconnects constantly by design,
        // so this WILL happen during normal use, not just as an edge
        // case). Log and swallow it instead of taking the dev server down.
        configure: (proxy) => {
          proxy.on("error", (err: Error, _req: IncomingMessage) => {
            console.warn("[vite proxy] swallowed error:", err.message);
          });
        },
      },
    },
  },
});
