// deploy-ui's page, built into dist/ (build.sh) and served by deploy-ui's server from there. Tailwind (v4, its Vite
// plugin) and `@/` for src/, as the shadcn components copied in take them.
import { fileURLToPath } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  build: { assetsInlineLimit: 0 },  // every asset a file of its own: the server's policy lets in none inline
});
