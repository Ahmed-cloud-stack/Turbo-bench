import path from "node:path";
import express from "express";
import app from "./app";
import { logger } from "./lib/logger";

const port = Number(process.env["APP_PORT"] || "3000");

const repoRoot = path.resolve(import.meta.dirname, "..", "..", "..");
const frontendDir = path.resolve(repoRoot, "artifacts", "benchmark-factory");

async function startServer() {
  let closeVite: (() => Promise<void>) | null = null;

  if (process.env.NODE_ENV !== "production") {
    const { createServer: createViteServer } = await import("vite");
    const vite = await createViteServer({
      configFile: path.resolve(frontendDir, "vite.config.ts"),
      server: {
        middlewareMode: true,
        allowedHosts: true,
        hmr: false,
        ws: false,
      },
      appType: "spa",
    });
    closeVite = () => vite.close();
    const viteClientShim = `const sheetsMap = new Map();
if (typeof document !== "undefined") {
  document.querySelectorAll("style[data-vite-dev-id]").forEach((el) => {
    sheetsMap.set(el.getAttribute("data-vite-dev-id"), el);
  });
}
export function updateStyle(id, content) {
  let style = sheetsMap.get(id);
  if (!style) {
    style = document.createElement("style");
    style.setAttribute("type", "text/css");
    style.setAttribute("data-vite-dev-id", id);
    style.textContent = content;
    document.head.appendChild(style);
    sheetsMap.set(id, style);
  } else {
    style.textContent = content;
  }
}
export function removeStyle(id) {
  const style = sheetsMap.get(id);
  if (style) {
    style.remove();
    sheetsMap.delete(id);
  }
}
export function createHotContext() {
  return {
    data: {},
    accept() {},
    acceptExports() {},
    dispose() {},
    prune() {},
    decline() {},
    invalidate() {},
    on() {},
    off() {},
    send() {},
  };
}
export function injectQuery(url, queryToInject) {
  if (url[0] !== "." && url[0] !== "/") return url;
  const pathname = url.replace(/[?#].*$/, "");
  const { search, hash } = new URL(url, "http://vite.dev");
  return \`\${pathname}?\${queryToInject}\${search ? "&" + search.slice(1) : ""}\${hash || ""}\`;
}
export class ErrorOverlay {}
`;
    app.get("/@vite/client", (_req, res) => {
      res.type("application/javascript").send(viteClientShim);
    });
    app.use(vite.middlewares);
  } else {
    const distPublicDir = path.resolve(frontendDir, "dist", "public");
    app.use(express.static(distPublicDir));
    app.use((_req, res) => {
      res.sendFile(path.join(distPublicDir, "index.html"));
    });
  }

  const httpServer = app.listen(port, "0.0.0.0", (err) => {
    if (err) {
      logger.error({ err }, "Error listening on port");
      process.exit(1);
    }

    logger.info({ port }, "Server listening on http://0.0.0.0:" + port);
  });

  const shutdown = async () => {
    httpServer.close(() => {
      process.exit(0);
    });
    if (closeVite) {
      await closeVite().catch(() => {});
    }
    setTimeout(() => process.exit(0), 1000).unref();
  };

  process.once("SIGTERM", shutdown);
  process.once("SIGINT", shutdown);
}

startServer().catch((err) => {
  logger.error({ err }, "Failed to start server");
  process.exit(1);
});
