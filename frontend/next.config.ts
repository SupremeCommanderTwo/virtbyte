import type { NextConfig } from "next";

const backendUrl = process.env.VIRTBYTE_BACKEND_URL ?? "http://127.0.0.1:8000";
const isDev = process.env.NEXT_DEV === "1";
const customDevServer = process.env.VIRTBYTE_CUSTOM_DEV_SERVER === "1";

const nextConfig: NextConfig = {
  ...(isDev
    ? {
        allowedDevOrigins: ["127.0.0.1", "localhost"],
        async rewrites() {
          return {
            // The custom server owns backend HTTP and WebSocket traffic. Next's
            // automatic upgrade listener must leave those routes untouched.
            beforeFiles: customDevServer
              ? []
              : [
                  { source: "/auth/:path*", destination: `${backendUrl}/auth/:path*` },
                  { source: "/api/v1/:path*", destination: `${backendUrl}/api/v1/:path*` },
                ],
            afterFiles: [],
            fallback: [
              { source: customDevServer ? "/:path((?!api/v1/|auth/).*)" : "/:path*", destination: "/" },
            ],
          };
        },
      }
    : {
        output: "export",
      }),
  images: {
    unoptimized: true,
  },
};

export default nextConfig;
