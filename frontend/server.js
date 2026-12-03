const http = require("http");
const fs = require("fs");
const path = require("path");

const PORT = Number(process.env.PORT || 3000);
const API_HOST = process.env.API_HOST || "127.0.0.1";
const API_PORT = Number(process.env.API_PORT || 8000);
const ROOT = path.resolve(__dirname);
const NOT_FOUND_PAGE = path.join(ROOT, "404.html");

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".map": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".webp": "image/webp",
  ".ico": "image/x-icon",
  ".txt": "text/plain; charset=utf-8",
  ".csv": "text/csv; charset=utf-8",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
};

const ASSET_EXTENSIONS = new Set([
  ".js",
  ".mjs",
  ".css",
  ".json",
  ".map",
  ".svg",
  ".png",
  ".jpg",
  ".jpeg",
  ".gif",
  ".webp",
  ".ico",
  ".woff",
  ".woff2",
  ".ttf",
  ".eot",
  ".pdf",
  ".txt",
  ".csv",
  ".xml",
]);

function sendNotFound(req, res, requestPath) {
  const ext = path.extname(requestPath).toLowerCase();
  const isHead = req.method === "HEAD";

  if (ASSET_EXTENSIONS.has(ext)) {
    if (ext === ".json") {
      res.writeHead(404, { "Content-Type": "application/json; charset=utf-8" });
      res.end(isHead ? undefined : JSON.stringify({ detail: "Not found" }));
      return;
    }
    res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
    res.end(isHead ? undefined : "Not found");
    return;
  }

  fs.readFile(NOT_FOUND_PAGE, (err, html) => {
    if (err) {
      res.writeHead(404, { "Content-Type": "text/html; charset=utf-8" });
      res.end(isHead ? undefined : "<!DOCTYPE html><html><body><h1>404 - Page Not Found</h1><p><a href=\"/\">Return to Abhaya</a></p></body></html>");
      return;
    }
    res.writeHead(404, { "Content-Type": "text/html; charset=utf-8" });
    res.end(isHead ? undefined : html);
  });
}

const server = http.createServer((req, res) => {
  const rawUrlPath = (req.url || "/").split("?")[0];
  let urlPath;
  try {
    urlPath = decodeURIComponent(rawUrlPath);
  } catch (_) {
    res.writeHead(400, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Bad Request");
    return;
  }

  if (urlPath.includes("\0")) {
    res.writeHead(400, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Bad Request");
    return;
  }

  // Proxy /api/* and /health to FastAPI backend
  if (urlPath.startsWith("/api/") || urlPath === "/api" || urlPath === "/health") {
    const proxyReq = http.request(
      {
        hostname: API_HOST,
        port: API_PORT,
        path: req.url,
        method: req.method,
        headers: req.headers,
      },
      (proxyRes) => {
        res.writeHead(proxyRes.statusCode || 502, proxyRes.headers);
        proxyRes.pipe(res, { end: true });
      }
    );
    proxyReq.on("error", (err) => {
      if (!res.headersSent) {
        res.writeHead(502, { "Content-Type": "application/json; charset=utf-8" });
        res.end(JSON.stringify({ detail: `Backend unavailable: ${err.message}` }));
      } else {
        res.destroy(err);
      }
    });
    req.pipe(proxyReq, { end: true });
    return;
  }

  // Serve static frontend files
  const safePath = urlPath === "/" ? "/index.html" : urlPath;
  const relativePath = safePath.replace(/^[/\\]+/, "");
  const fullPath = path.resolve(ROOT, relativePath);

  if (fullPath !== ROOT && !fullPath.startsWith(ROOT + path.sep)) {
    res.writeHead(403, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Forbidden");
    return;
  }

  if (fullPath === ROOT) {
    sendNotFound(req, res, urlPath);
    return;
  }

  fs.readFile(fullPath, (err, data) => {
    if (err) {
      if (err.code === "ENOENT" || err.code === "EISDIR" || err.code === "ENOTDIR") {
        sendNotFound(req, res, urlPath);
        return;
      }
      res.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" });
      res.end("Internal Server Error");
      return;
    }
    const ext = path.extname(fullPath).toLowerCase();
    res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
    res.end(req.method === "HEAD" ? undefined : data);
  });
});

server.listen(PORT, () => {
  console.log(`Abhaya frontend running at http://127.0.0.1:${PORT} (proxying /api -> http://${API_HOST}:${API_PORT})`);
});
