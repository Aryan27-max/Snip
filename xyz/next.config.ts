import type { NextConfig } from "next";

// XYZ: a separate app that signs people in with Snip ("Login with Snip"). Runs on port 3002.
const nextConfig: NextConfig = {
  turbopack: {
    root: __dirname, // this folder (there's another package-lock.json higher up)
  },
};

export default nextConfig;
