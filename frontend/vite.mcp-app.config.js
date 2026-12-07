import { defineConfig } from "vite"

// One self-contained script for the MCP App, inlined into its HTML by the server.
export default defineConfig({
  publicDir: false,
  build: {
    outDir: "dist/mcp-app",
    emptyOutDir: true,
    lib: { entry: "mcp-app/chart-app.js", name: "ChartFlowChartApp", formats: ["iife"], fileName: () => "chart-app.js" },
  },
})
