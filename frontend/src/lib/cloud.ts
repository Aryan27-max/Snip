// Snip Cloud: the shapes the /cloud/projects API sends back (routes/org/cloud.py on the backend).

export type ProjectTag = "admin" | "viewer";

export type ProjectSummary = {
  client_id: string;
  name: string;
  created_at: string | null;
  members: number; // how many people may sign in
  redirect_uris: number;
};

export type Project = {
  client_id: string;
  name: string;
  created_by: string | null;
  created_at: string | null;
  redirect_uris: { id: number; uri: string }[];
  members: { id: number; full_name: string; email: string; role: ProjectTag; added_at: string | null }[];
};

export const TAG_INFO: Record<ProjectTag, string> = {
  admin: "Signs in to the app as an admin. The app decides what that allows.",
  viewer: "Signs in to the app as a viewer. Usually read-only.",
};

// Same rule as the backend (check_redirect_uri): https, or http only for this computer. No # part.
export function redirectUriProblem(uri: string): string | null {
  const value = uri.trim();
  if (!value) return null;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return "Must be a full address, like https://xyz.com/login/snip";
  }
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (url.protocol !== "https:" && !(url.protocol === "http:" && local)) return "Must use https:// (plain http only for localhost)";
  if (value.includes("#")) return "Can't contain a # part";
  if (url.username || url.password) return "Can't contain a user name or password";
  return null;
}
