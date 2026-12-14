// One function for every call to the backend.
//   const data = await api("/auth/login", { method: "POST", body: { email, password } });
// It goes to /api/... which next.config.ts forwards to FastAPI.
// Every backend error has the same shape, { status_code, error, message }, so it becomes an ApiError.

import { clearSession, getSession } from "./session";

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
  method?: "GET" | "POST" | "DELETE";
  body?: unknown;
  auth?: boolean; // send the saved token as "Authorization: Bearer ..."
};

// Errors that mean "your session is no good any more".
const SESSION_ERRORS = ["TOKEN_EXPIRED", "TOKEN_INVALID", "TOKEN_MISSING", "ACCOUNT_NOT_ACTIVE"];

export async function api<T>(path: string, { method = "GET", body, auth = false }: Options = {}): Promise<T> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (auth) {
    const session = getSession();
    if (session) headers["Authorization"] = `Bearer ${session.token}`;
  }

  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers,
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

  // A logged-in request whose token stopped working: sign out.
  // useSession() on the page notices and sends the person back to sign in.
  if (auth && SESSION_ERRORS.includes(error.error)) clearSession();
  throw error;
}
