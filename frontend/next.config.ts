import type { NextConfig } from "next";

// Where the FastAPI backend runs. Change it with:  API_URL=http://127.0.0.1:8001 npm run dev
const API_URL = process.env.API_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  // `next dev` only answers pages opened on localhost. This lets it answer through an ngrok tunnel too
  // (needed for Sign in with Google, whose redirect URL is the ngrok address). Has no effect on `next start`.
  allowedDevOrigins: ["*.ngrok-free.app", "*.ngrok-free.dev", "*.ngrok.app"],
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    root: __dirname, // the frontend folder (there's another package-lock.json higher up)
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },

  // The glue: the browser calls /api/... on this Next.js server, which forwards it to FastAPI.
  //   /api/auth/login  →  http://127.0.0.1:8000/auth/login
  // Same origin for the browser, so no CORS setup is needed on the backend.
  // The Login with Snip pages must never load inside another site's frame: a hidden frame could trick
  // someone into clicking "Allow" (clickjacking).
  async headers() {
    return [
      {
        source: "/oauth/:path*",
        headers: [
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
        ],
      },
    ];
  },

  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/:path*` }];
  },
};

export default nextConfig;
