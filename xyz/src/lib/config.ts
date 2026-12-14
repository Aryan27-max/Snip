// XYZ's settings, read from .env.local (see .env.example). Server-side only: never imported by the browser.

export type Settings = {
  issuer: string; // Snip's issuer, e.g. http://localhost:3000/api
  clientId: string;
  clientSecret: string;
  baseUrl: string; // where XYZ runs
  redirectUri: string; // baseUrl + /login/snip: must be listed on the Snip Cloud project
  sessionSecret: string;
  secureCookies: boolean; // true when XYZ runs on https
};

export class NotConfigured extends Error {}

export function settings(): Settings {
  const missing = ["SNIP_ISSUER", "SNIP_CLIENT_ID", "SNIP_CLIENT_SECRET", "XYZ_SESSION_SECRET"].filter(
    (name) => !process.env[name] || process.env[name]!.endsWith("..."),
  );
  if (missing.length) throw new NotConfigured(`Add ${missing.join(", ")} to xyz/.env.local (see .env.example).`);
  const baseUrl = (process.env.XYZ_BASE_URL ?? "http://localhost:3002").replace(/\/$/, "");
  return {
    issuer: process.env.SNIP_ISSUER!.replace(/\/$/, ""),
    clientId: process.env.SNIP_CLIENT_ID!,
    clientSecret: process.env.SNIP_CLIENT_SECRET!,
    baseUrl,
    redirectUri: `${baseUrl}/login/snip`,
    sessionSecret: process.env.XYZ_SESSION_SECRET!,
    secureCookies: baseUrl.startsWith("https://"),
  };
}
