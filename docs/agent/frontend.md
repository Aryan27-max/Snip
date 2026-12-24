# The web app

_Checked against commit `121692a` on 2026-12-24._

The web app in `frontend/` is what people use: sign-in, the admin console, workspaces, links, reports and Snip
Cloud. It's Next.js 16 (App Router) with React 19, Tailwind CSS 4 and a few shadcn-style building blocks. Every
screen is a client component that calls the API. The web app keeps no data of its own.

```bash
cd frontend && npm run dev        # http://localhost:3000, API at API_URL (default http://127.0.0.1:8000)
cd frontend && npm run build      # production build; npm start serves it
cd frontend && npm run lint       # ESLint
```

## How it talks to the API

- **One origin.** The browser only ever calls `/api/...` on the web app. `next.config.ts` rewrites that to
  `API_URL` (`/api/auth/login` → `http://127.0.0.1:8000/auth/login`). Cookies are then first-party and no CORS
  setup is needed. In Docker, `API_URL` is a build argument (`http://api:8000`).
- **One function**, `api()` in `src/lib/api.ts`, makes every call:
  - sends JSON, and the browser adds the HttpOnly session cookie by itself;
  - adds `X-CSRF-Token`, copied from the readable `snip_csrf` cookie, to everything that isn't a GET;
  - turns every error answer (`{status_code, error, message}`) into an `ApiError` with the same three parts. A
    network failure is `NETWORK_ERROR`;
  - for signed-in calls (`auth: true`), forgets the saved session when the answer is `SESSION_MISSING`,
    `SESSION_ENDED` or `ACCOUNT_NOT_ACTIVE`.
- **Idempotency keys.** "Create link" (`NewLinkForm.tsx`), "Generate report" (`app/reports/page.tsx`) and "Export
  CSV" (`ExportToReports.tsx`) send an `Idempotency-Key` (`crypto.randomUUID()`). The same request sent again (a
  second click, a lost answer) keeps its key, so the API answers it once ([`api.md`](api.md)).
- **Shapes.** `src/lib/links.ts`, `workspaces.ts`, `reports.ts`, `notifications.ts` and `cloud.ts` hold the types
  the API sends back for each area, plus the input rules the forms show as you type.

## Who is signed in

- The proof is the HttpOnly `snip_session` cookie, which page JavaScript can't read
  ([`security.md`](security.md)).
- `src/lib/session.ts` keeps a **copy** of who you are and when the session ends in `localStorage`, so pages can
  draw at once and every tab agrees: signing out in one tab signs out the others. The copy is no key to anything.
  The API checks the cookie on every call.
- **`useSession()`** (`src/lib/useSession.ts`) guards each signed-in page:
  - no saved copy: it asks `GET /auth/me` (the cookie may still be good, in a tab opened later);
  - no session: it sends you to `/login`; the wrong role: to `/home`;
  - at the session's hard end (`SESSION_HOURS`), it sends you to `/login`.
- Guards in use: `useSession()` (anyone signed in), `useSession({ adminOnly: true })` (the admin console) and
  `useSession({ roles: rolesFor("<action>") })` (the roles of one action).

## The permission table

`src/lib/permissions.ts` is a copy of the backend's action table (`middleware/permissions.py`), used only to
**hide** what a role can't do: `can(role, action)` and `rolesFor(action)`. Hiding is a convenience; the API refuses
with 403 anyway. `tests/org/test_roles.py` fails if the two tables differ, so change both together. The matrix is
in [`api.md`](api.md), "Who may call what".

The sidebar (`AppShell.tsx`) shows what the role may use:

| Who | Sidebar |
|---|---|
| Admin, in the console | Users, Invite user, Company, Email log, Audit log, System health (only for the company that runs Snip: `user.system_health`), Notifications, Snip Cloud →, Open the app → |
| Admin, in the app (`/home`) | Home, Notifications, Account, Snip Cloud →, Admin console → |
| Coordinator | Home, Notifications, Workspaces, Links, Trash, Reports, Account, Snip Cloud → |
| Member | Home, Notifications, Workspaces, Links, Trash, Reports, Account |
| Viewer | Home, Notifications, Workspaces, Links, Shared with me, Reports, Account |

`AppShell` has three variants: `admin` (the console), `member` (the app) and `cloud` (Snip Cloud). The unread
count beside Notifications is read once when a page opens: nothing is pushed live.

## Every page

| Page | Who | What it does | API it calls |
|---|---|---|---|
| `/` | anyone | sends you on: home if signed in, else sign-in | `GET /auth/me` |
| `/signup` | anyone | a new company: name, your name, work email, password, then the emailed code | `/auth/signup`, `/auth/signup/verify`, `/auth/signup/resend` |
| `/login` | anyone | sign in: password, emailed code, or Google (`LoginFlow.tsx`) | `/auth/login`, `/auth/code`, … |
| `/admin/login` | anyone | the admins' sign-in: the same routes, password then code | as `/login` |
| `/login/google` | anyone | Google sends the browser back here (`GoogleCallback.tsx`) | `/auth/google/callback`, `/auth/login/verify` |
| `/forgot-password` | anyone | a reset code by email, then a new password | `/auth/forgot-password`, `/auth/forgot-password/reset` |
| `/auth/activate` | anyone with an invite link | choose a password and activate (`SetPasswordFlow.tsx`) | `/auth/link`, `/auth/activate` |
| `/auth/reset-password` | anyone with a reset link | choose a new password | `/auth/link`, `/auth/reset-password` |
| `/oauth/authorize` | anyone | Login with Snip's sign-in and "Allow" page (`OAuthAuthorize.tsx`) | `/oauth/authorize/check`, `/oauth/authorize` |
| `/home` | signed in | "Your access": what your role can reach | `GET /rbac/<role>` |
| `/account` | signed in | who you are, your session, "Sign out everywhere" | `/auth/me`, `/auth/logout-everywhere` |
| `/notifications` | signed in | your notices, newest first, and how to hear about each kind | `/notifications`, `/notifications/prefs`, … |
| `/workspaces`, `/workspaces/[id]`, `/workspaces/new` | `see_workspaces` (new: `create_workspace`) | the workspaces, one workspace and its people, a new one | `/workspaces`, `/workspaces/people`, … |
| `/links`, `/links/[id]` | `see_links` | links (search, filter, create), one link: stats, QR, sharing, history | `/links`, `/links/{id}`, `/links/{id}/stats`, … |
| `/trash` | `see_links` (menu: `create_link`) | deleted links, restorable for 30 days (`LinksTable.tsx`, trash view) | `/links?…` |
| `/shared` | `see_links` (menu: viewers) | single links shared with you | `/links/shared` |
| `/reports` | `make_reports` | click reports as PDF or CSV, built in the background; weekly schedules | `/reports`, `/reports/schedules/{id}`, … |
| `/cloud`, `/cloud/new`, `/cloud/projects/[clientId]` | `use_snip_cloud` | Snip Cloud: apps that use Login with Snip, their secret, addresses and people | `/cloud/projects`, … |
| `/admin/users`, `/admin/users/new` | admins | people, invites, roles, disable, reset links | `/users`, `/invites`, `/invites/preview` |
| `/admin/company` | admins | the company | `/companies/me` |
| `/admin/emails` | admins | the Email log, with Retry | `/admin/emails`, `/admin/emails/{id}/retry`, `/admin/emails/retry-failed` |
| `/admin/audit` | admins | the Audit log | `/admin/audit` |
| `/admin/system` | admins of the company that runs Snip | System health | `/admin/system-health` |

Pages that read the URL (`/links/[id]`, `/login?email=…`, …) wrap their content in `<Suspense>`, as Next.js asks.

## Components

| File | What it is |
|---|---|
| `AppShell.tsx` | the signed-in layout: sidebar, page, sign out |
| `AuthCard.tsx`, `DialScene.tsx`, `ui/auth-ui.tsx`, `ui/typewriter.tsx`, `ui/theme-toggle.tsx` | the sign-in screens: the card, the 3D picture beside it (three.js through React Three Fiber), form parts, the typing line, the day/night switch |
| `LoginFlow.tsx`, `GoogleButton.tsx`, `GoogleCallback.tsx`, `SetPasswordFlow.tsx`, `WorkspaceHint.tsx` | the sign-in steps; "Continue with Google"; Google's return; the page an emailed link opens; "Workspace found from your email domain" |
| `LinksTable.tsx`, `NewLinkForm.tsx`, `LinkDetailView.tsx`, `LinkStats.tsx`, `LinkQr.tsx`, `LinkSharing.tsx`, `SharedWithMe.tsx`, `ExportToReports.tsx` | links: the table (and Trash), the create form, one link, its stats, its QR code and "Test the redirect", who can see it, shared links, CSV export |
| `WorkspaceDetail.tsx`, `PeoplePicker.tsx` | one workspace and its people, and picking people |
| `OAuthAuthorize.tsx`, `CloudProject.tsx`, `CopyValue.tsx` | the Login with Snip page, one Snip Cloud project, a value with a Copy button |
| `ui/index.tsx` | small parts every screen uses: the logo, buttons, fields, `PageLoading`, … |

`src/lib/rules.ts` copies the backend's password and domain rules so forms can show them as you type. The backend
checks everything again. `theme.ts` remembers day or night, `useReducedMotion.ts` follows media queries (motion is
turned down for people who ask), and `utils.ts` has `cn()` for class names.

## Headers and the dev server

- The `/oauth/*` pages send `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors 'none'`, so no
  other site can frame "Allow" ([`security.md`](security.md)).
- `allowedDevOrigins` lets `npm run dev` answer through an https tunnel, which Sign in with Google needs for its
  return address. It has no effect on `npm start`.
- `turbopack.root` is the `frontend/` folder: there's another `package-lock.json` higher up.

## Docker

`frontend/Dockerfile` builds in `node:24-alpine` (`npm ci`, `npm run build`, dev dependencies dropped), then runs
`next start` on port 3000 as the `node` user. In `docker-compose.yml` the `web` container has a fixed address,
the only one the API trusts for `X-Forwarded-For` ([`config.md`](config.md)).

## Tests

The web app has no unit tests of its own. The Playwright tests in `e2e/` drive it in a real browser against a
running stack, and `tests/org/test_roles.py` keeps its permission table in step with the backend's
([`testing.md`](testing.md)). CI runs `npm ci`, `npm run lint` and `npm run build` on Node 24 on every push to
`main` and every pull request ([`testing.md`](testing.md), "CI").

## Changing it

- **A new page:** `src/app/<path>/page.tsx`, a client component, guarded with `useSession(...)` and wrapped in
  `AppShell`. Call the API with `api()`, add the menu item in `AppShell.tsx` (behind `can(...)`), and add an e2e
  test if it's a main flow. Add a new top-level path word to the backend's `RESERVED` list too
  (`services/links/links.py`), so nobody can take it as a custom alias that looks official
  ([`playbooks.md`](playbooks.md)).
- **A new permission:** change `middleware/permissions.py` and `src/lib/permissions.ts` together.
- **Read the Next.js docs in `frontend/node_modules/next/dist/docs/`** (there after `npm install`) before relying
  on an API you know from an older version: Next.js 16 changed a lot.
