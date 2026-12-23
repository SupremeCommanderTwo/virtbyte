import http from "node:http";
import https from "node:https";
import net from "node:net";
import tls from "node:tls";
import next from "next";

const hostname = process.env.HOSTNAME || "0.0.0.0";
const port = Number.parseInt(process.env.PORT || "3000", 10);
const backendUrl = new URL(process.env.VIRTBYTE_BACKEND_URL || "http://127.0.0.1:8000");
const UPLOAD_PROXY_TIMEOUT_MS = 15 * 60_000;

function isBackendPath(url) {
  if (!url) return false;
  return url.startsWith("/api/v1/") || url.startsWith("/auth/");
}

function buildProxyHeaders(req) {
  const headers = { ...req.headers };
  if (req.headers.host) {
    headers["x-forwarded-host"] = req.headers.host;
  }
  headers["x-forwarded-proto"] = req.socket?.encrypted ? "https" : "http";
  return headers;
}

function transportFor(url) {
  return url.protocol === "https:" ? https : http;
}

function proxyHttp(req, res) {
  const target = new URL(req.url || "/", backendUrl);
  const proxyReq = transportFor(target).request(
    target,
    {
      method: req.method,
      headers: buildProxyHeaders(req),
      timeout: UPLOAD_PROXY_TIMEOUT_MS,
    },
    (proxyRes) => {
      if (res.destroyed) {
        proxyRes.destroy();
        return;
      }
      res.writeHead(proxyRes.statusCode ?? 502, proxyRes.statusMessage, proxyRes.headers);
      proxyRes.pipe(res);
    }
  );

  proxyReq.on("timeout", () => {
    proxyReq.destroy(new Error("Upstream request timed out"));
  });

  proxyReq.on("error", (err) => {
    console.error(`Failed to proxy ${req.method} ${target.href}`, err);
    if (res.headersSent || res.destroyed) {
      res.destroy();
      return;
    }
    res.writeHead(502, { "content-type": "application/json" });
    res.end(JSON.stringify({ detail: `Backend proxy error: ${err.message}` }));
  });

  res.on("close", () => {
    if (!proxyReq.destroyed && !res.writableEnded) {
      proxyReq.destroy();
    }
  });

  req.on("aborted", () => proxyReq.destroy());
  req.pipe(proxyReq);
}

function proxyUpgrade(req, socket, head) {
  const targetPort = Number(backendUrl.port || (backendUrl.protocol === "https:" ? 443 : 80));
  const upstream =
    backendUrl.protocol === "https:"
      ? tls.connect({ host: backendUrl.hostname, port: targetPort, servername: backendUrl.hostname })
      : net.connect({ host: backendUrl.hostname, port: targetPort });

  socket.setTimeout(0);
  socket.setNoDelay(true);
  upstream.setTimeout(0);
  upstream.setNoDelay(true);

  const teardown = () => {
    if (!socket.destroyed) socket.destroy();
    if (!upstream.destroyed) upstream.destroy();
  };

  upstream.on("error", teardown);
  socket.on("error", teardown);
  upstream.on("close", teardown);
  socket.on("close", teardown);

  const startTunnel = () => {
    const forwarded = buildProxyHeaders(req);
    console.info(
      `[proxy-upgrade] ${req.url} origin=${req.headers.origin ?? "-"} cookies=${req.headers.cookie ? "yes" : "no"}`
    );
    const lines = [`${req.method || "GET"} ${req.url || "/"} HTTP/${req.httpVersion || "1.1"}`];
    for (let i = 0; i < req.rawHeaders.length; i += 2) {
      const name = req.rawHeaders[i];
      const value = req.rawHeaders[i + 1];
      if (!name.toLowerCase().startsWith("x-forwarded-")) {
        lines.push(`${name}: ${value}`);
      }
    }
    if (forwarded["x-forwarded-host"]) {
      lines.push(`X-Forwarded-Host: ${forwarded["x-forwarded-host"]}`);
    }
    lines.push(`X-Forwarded-Proto: ${forwarded["x-forwarded-proto"]}`);
    upstream.write(`${lines.join("\r\n")}\r\n\r\n`);
    if (head?.length) upstream.write(head);

    let loggedResponse = false;
    upstream.on("data", (chunk) => {
      if (loggedResponse) return;
      loggedResponse = true;
      const headEnd = chunk.indexOf("\r\n");
      const statusLine = headEnd === -1 ? "" : chunk.subarray(0, headEnd).toString("latin1");
      console.info(`[proxy-upgrade-res] ${req.url} status=${statusLine}`);
    });

    upstream.pipe(socket);
    socket.pipe(upstream);
  };

  if (backendUrl.protocol === "https:") {
    upstream.on("secureConnect", startTunnel);
  } else {
    upstream.on("connect", startTunnel);
  }
}

process.env.VIRTBYTE_CUSTOM_DEV_SERVER = "1";
const app = next({ dev: true, hostname, port });
await app.prepare();

const handle = app.getRequestHandler();

const server = http.createServer((req, res) => {
  if (isBackendPath(req.url)) {
    proxyHttp(req, res);
    return;
  }
  void handle(req, res);
});

server.requestTimeout = 0;
// Next registers its own upgrade listener for HMR on the first page request.
server.on("upgrade", (req, socket, head) => {
  if (isBackendPath(req.url)) {
    proxyUpgrade(req, socket, head);
  }
});

server.listen(port, hostname, () => {
  console.log(`> Virtbyte dev server listening on http://${hostname}:${port} (backend: ${backendUrl.origin})`);
});
