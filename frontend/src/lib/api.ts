// One function for every call to the backend.
//   const data = await api("/auth/login", { method: "POST", body: { email, password } });
// It goes to /api/... which next.config.ts forwards to FastAPI.
// Every backend error has the same shape, { status_code, error, message }, so it becomes an ApiError.
//
// Signed in? The browser sends the httpOnly session cookie by itself. For anything that changes data
// (POST, DELETE) we also send X-CSRF-Token, copied from the snip_csrf cookie: another website can't
// read that cookie, so it can't make this header, so it can't act as you (backend: services/auth/sessions.py).

import { clearSession, csrfToken } from "./session";

export class ApiError extends Error {
  constructor(
    public status: number,
    public error: string, // e.g. "WRONG_PASSWORD"
    message: string,
  ) {
    super(message);
  }
}

type Options = {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  auth?: boolean; // a signed-in call: if the backend says the session has ended, forget it here too
  headers?: Record<string, string>; // extra headers, e.g. Idempotency-Key
};

// Errors that mean "your session is no good any more".
const SESSION_ERRORS = ["SESSION_MISSING", "SESSION_ENDED", "ACCOUNT_NOT_ACTIVE"];

export async function api<T>(path: string, { method = "GET", body, auth = false, headers: extra = {} }: Options = {}): Promise<T> {
  const headers: Record<string, string> = { ...extra };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["X-CSRF-Token"] = csrfToken();

  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers,
      credentials: "same-origin", // send the session cookie (the default, written out to be clear)
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", "Can't reach the server. Is it running?");
  }

  const data = await response.json().catch(() => null);
  if (response.ok) return data as T;

  const error = new ApiError(
    response.status,
    data?.error ?? "HTTP_ERROR",
    data?.message ?? (response.status >= 500 ? "The API isn't answering. Is uvicorn running?" : "Something went wrong."),
  );

  // A signed-in request whose session has ended (timed out, signed out elsewhere, password changed): forget it.
  // useSession() on the page notices and sends the person back to sign in.
  if (auth && SESSION_ERRORS.includes(error.error)) clearSession();
  throw error;
}
