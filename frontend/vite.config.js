var _a;
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
// The backend runs on :8000. We proxy both REST (/api) and the WebSocket
// (/api/ws/...) through Vite's dev server so the browser talks same-origin and
// we avoid any CORS configuration on the FastAPI side.
var BACKEND = (_a = process.env.VITE_BACKEND_URL) !== null && _a !== void 0 ? _a : "http://127.0.0.1:8000";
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
            },
        },
    },
});
