import { networkInterfaces } from "node:os";
import type { NextConfig } from "next";

// `next dev` blocks its JS/HMR assets for any origin other than localhost, which
// leaves pages un-hydrated (buttons stay disabled) when opened via the LAN IP from
// another device. Allow this machine's own addresses plus SITEOPS_DEV_ORIGINS.
const lanAddresses = Object.values(networkInterfaces())
  .flat()
  .filter((iface) => iface && !iface.internal)
  .map((iface) => iface!.address);
const extraOrigins = (process.env.SITEOPS_DEV_ORIGINS ?? "").split(",").filter(Boolean);

const nextConfig: NextConfig = {
  // Self-contained server bundle (.next/standalone) for the production Docker image.
  output: "standalone",
  poweredByHeader: false,
  allowedDevOrigins: [...lanAddresses, ...extraOrigins],
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
