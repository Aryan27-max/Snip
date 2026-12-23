# API

_Checked against commit `121692a` on 2026-12-23: the routes and bodies below were read from the app itself
(`main.app` and its OpenAPI document), and the error codes from every `AppError` in the code._

Snip's API is one FastAPI app (`main.py`): 100 method and path pairs, 98 of them in the OpenAPI
document (the public redirect is left out on purpose). For the exact shape of every request and answer, open the
running API's `/docs` (Swagger UI), `/redoc` or `/openapi.json`. This page is the map: what each route is for, who
may call it, and what every error means.

## Calling it

- **Where.** The API listens on port 8000. The web app (port 3000) calls it as `/api/…`: Next.js forwards
  `/api/:path*` to `API_URL` (`frontend/next.config.ts`), so the browser sees one origin and the API needs no CORS
  set-up. Apps that use Login with Snip find their addresses in the discovery document.
- **JSON in and out**, except the HTML pages, CSV files, QR images, report files, the redirect, and
  `POST /oauth/token`, which takes a form-encoded body as OAuth requires.
- **Signed in** means the `snip_session` cookie (HttpOnly, `SameSite=Lax`, `Path=/`, `Secure` when `APP_BASE_URL`
  is https, at most `SESSION_HOURS`). There are no bearer tokens for Snip's own API. No cookie → 401
  `SESSION_MISSING`; an ended session → 401 `SESSION_ENDED`.
- **CSRF.** With a session, every POST, PUT, PATCH and DELETE must also send the header `X-CSRF-Token` with the
  readable `snip_csrf` cookie's value, or get 403 `CSRF_FAILED`. Another site can't read the cookie, so it can't
  send the header. `frontend/src/lib/api.ts` adds it to every call.
- **Rate limits.** An answer whose limit was checked carries `RateLimit-Limit` and `RateLimit-Remaining`; a 429
  `TOO_MANY_REQUESTS` also carries `Retry-After`. The rules: [`redis.md`](redis.md).
- **Idempotency** (FR-ID2, AC23). `POST /links` and `POST /reports` take an `Idempotency-Key` header: 1 to 255
  visible characters, a new UUID per thing you mean to make. The same key and body again within
  `IDEMPOTENCY_HOURS` (24) → the first answer again, with `Idempotent-Replayed: true`. The same key with another
  body → 422 `IDEMPOTENCY_KEY_REUSED`. Keys are per person and per route; a request that fails leaves no key.
- **Caching.** Every answer says `Cache-Control: no-store` unless its route chose otherwise: the redirect
  `private, max-age=90`, the discovery document a day, the signing keys an hour.
- **Paging.** Notifications, the email log and the audit log take `before` (an id: older than it) and `limit`.
  The links list takes `limit` and `offset`.
- **Time zones.** Stats take `tz` and reports `time_zone`: an IANA name such as `Asia/Kolkata`; UTC by default.
- **Another company's row** answers 404, as if it didn't exist: row-level security hides it before the route can
  look ([`database.md`](database.md)).
- **Logs** get one line per request, with the path but never the query string (tokens travel there).

## Who may call what

A route's guard is `require(Action.X)` (`middleware/permissions.py`): the person must be signed in and their
company role must be in the action's row, or they get 403 `FORBIDDEN_ROLE`.

| Action | Roles |
|---|---|
| `manage_users` | admin |
| `see_system_health` | admin, and only in the company whose domain is `OPS_COMPANY_DOMAIN` |
| `use_snip_cloud` | admin, coordinator |
| `create_workspace`, `manage_workspace_people` | coordinator |
| `edit_any_link`, `share_any_link`, `restore_any_link`, `short_alias` | coordinator |
| `create_link`, `edit_own_link`, `share_own_link`, `restore_own_link` | coordinator, member |
| `see_workspaces`, `see_links`, `see_stats`, `make_reports` | coordinator, member, viewer |

- The guard is the first check only. For a link, the route then goes by the person's role **in the link's workspace**
  (`may_change` in `routes/links/links.py`): a coordinator there may change any link, a member only their own, and
  nobody may in an archived workspace. A custom code under 4 characters needs `short_alias` and the workspace's
  coordinator role.
- Six actions are in the matrix but no route checks them: `edit_any_link`, `edit_own_link`, `share_any_link`,
  `restore_any_link`, `restore_own_link` and `manage_workspace_people`. The workspace role decides those cases. If
  you change who may do them, change the routes and the matrix together.
- Admins manage people and Login with Snip projects. They don't see workspaces or links.
- `require_roles(...)` is used only by the `/rbac/*` role tests, where higher roles also pass.
- Every person-facing route goes through row-level security as well, so a guard that's too loose still can't show
  another company's rows.

## Every route

"Needs" is the route's guard; "Answers" is its usual status. The admin of a Login with Snip project is a tag on
the allowlist (`admin` or `viewer`), not a Snip role.

### Sign-up, sign-in and passwords

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| POST | `/auth/signup` | anyone | 202 | `SignupIn` |  | Start a company: company name, your name, work email, password. Makes the company from the email's domain and an inactive admin, and emails a 6-digit code |
| POST | `/auth/signup/verify` | anyone | 200 | `CodeIn` |  | The code → the admin is active and signed in |
| POST | `/auth/signup/resend` | anyone | 200 | `EmailIn` |  | A new sign-up code; the old one stops working |
| GET | `/auth/link` | anyone | 200 |  | `token`, `purpose` | Who an invite or reset link is for, so the page can greet them. Doesn't use the link up |
| GET | `/auth/activate` | anyone | 200 HTML |  | `token?` | The backend's own HTML page for an invite link (the web app has its own) |
| POST | `/auth/activate` | anyone | 200 | `ActivateIn` |  | The invite `token` and a password → the account is active |
| POST | `/auth/login` | anyone | 200 | `LoginIn` |  | Email and password. Admins get an emailed code next; everyone else is signed in |
| POST | `/auth/login/verify` | anyone | 200 | `SecondStepIn` |  | An admin's second step: the emailed code (`step`: `password` or `google`) |
| POST | `/auth/login/resend` | anyone | 200 | `ResendIn` |  | A new second-step code, only while a sign-in is waiting for one |
| POST | `/auth/code` | anyone | 200 | `EmailIn` |  | Sign in with an emailed code instead of a password (not for admins). The same answer whether or not the account exists |
| POST | `/auth/code/verify` | anyone | 200 | `CodeIn` |  | The code → signed in |
| GET | `/auth/me` | signed in | 200 |  |  | Who you are, your company and your session |
| POST | `/auth/logout` | anyone | 200 |  |  | Sign this browser out. Works even if the session already ended |
| POST | `/auth/logout-everywhere` | signed in | 200 |  |  | End every session you have |
| GET | `/auth/google/start` | anyone | 200 |  |  | Google's sign-in address (`authorization_url`); sets the `snip_google_login` cookie |
| POST | `/auth/google/callback` | anyone | 200 | `CallbackIn` |  | Google's `code` and `state` → signed in (admins: a code first). Matches the work email the first time, then the Google id |
| POST | `/auth/forgot-password` | anyone | 200 | `ForgotIn` |  | Emails a 6-digit reset code. The same answer whether or not the account exists |
| POST | `/auth/forgot-password/reset` | anyone | 200 | `ResetByCodeIn` |  | The code and a new password. Ends every session and emails "password changed" |
| GET | `/auth/reset-password` | anyone | 200 HTML |  | `token?` | The backend's own HTML page for an admin's reset link (the web app has its own) |
| POST | `/auth/reset-password` | anyone | 200 | `ResetByLinkIn` |  | The admin's link (`token`) and a new password. Same effects as above |

### Company and people

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| GET | `/companies/me` | signed in | 200 |  |  | Your company, with how many people are active and still invited |
| GET | `/companies/lookup` | anyone | 200 |  | `email` | While the sign-in page is typed in: which company an email's domain belongs to. Only the domain is used |
| GET | `/companies/{name}/exists` | anyone | 200 |  |  | `{"company", "exists"}`: is this company name taken? |
| POST | `/invites` | `manage_users` | 201 | `InviteIn` |  | Invite a person: name, work email, role, link valid 24, 48 or 168 hours, a note. Emails the link |
| POST | `/invites/preview` | `manage_users` | 200 | `PreviewIn` |  | The invite email as it would be sent. Sends and saves nothing |
| GET | `/users` | `manage_users` | 200 |  |  | Everyone in the company, with their status (active, invite sent, invite expired, invite revoked, disabled) |
| POST | `/users/{user_id}/resend` | `manage_users` | 200 |  |  | Send the invite again: a new link replaces the old one (5 a day) |
| POST | `/users/{user_id}/revoke` | `manage_users` | 200 |  |  | Cancel an invite |
| POST | `/users/{user_id}/invite-again` | `manage_users` | 200 | `InviteAgainIn` |  | A new invite after one expired or was revoked |
| POST | `/users/{user_id}/disable` | `manage_users` | 200 | `DisableIn` |  | Disable a person, with a reason: their sessions end |
| POST | `/users/{user_id}/enable` | `manage_users` | 200 |  |  | Enable them again |
| POST | `/users/{user_id}/role` | `manage_users` | 200 | `RoleIn` |  | Change their company role (`coordinator`, `member`, `viewer`) |
| POST | `/users/{user_id}/reset-link` | `manage_users` | 200 |  |  | Email them a "choose a new password" link, valid 30 minutes |
| GET | `/rbac/admin` | role admin | 200 |  |  | A role test: admins only |
| GET | `/rbac/coordinator` | role admin, coordinator | 200 |  |  | A role test: coordinators and up |
| GET | `/rbac/member` | role admin, coordinator, member | 200 |  |  | A role test: members and up |
| GET | `/rbac/viewer` | role admin, coordinator, member, viewer | 200 |  |  | A role test: every role |

### Workspaces

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| GET | `/workspaces` | `see_workspaces` | 200 |  |  | Your workspaces; coordinators see every one |
| GET | `/workspaces/people` | `create_workspace` | 200 |  |  | Who a workspace could take, with the roles each may have there |
| POST | `/workspaces` | `create_workspace` | 201 | `WorkspaceIn` |  | Make a workspace with its first members |
| GET | `/workspaces/{workspace_id}` | `see_workspaces` | 200 |  |  | One workspace and its members |
| PATCH | `/workspaces/{workspace_id}` | `create_workspace` | 200 | `WorkspaceEditIn` |  | Rename it or change its description |
| POST | `/workspaces/{workspace_id}/archive` | `create_workspace` | 200 |  |  | Archive it: no new links, edits or shares until it's restored |
| POST | `/workspaces/{workspace_id}/restore` | `create_workspace` | 200 |  |  | Restore it |
| POST | `/workspaces/{workspace_id}/take-over` | `create_workspace` | 200 |  |  | Become the coordinator of a workspace left without one |
| POST | `/workspaces/{workspace_id}/members` | `create_workspace` | 201 | `MemberIn` (workspaces) |  | Add a person, with a workspace role |
| PATCH | `/workspaces/{workspace_id}/members/{user_id}` | `create_workspace` | 200 | `RoleIn` |  | Change their workspace role |
| DELETE | `/workspaces/{workspace_id}/members/{user_id}` | `create_workspace` | 200 |  |  | Take them out of the workspace |

### Links

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| GET | `/links/{link_id}/qr.png` | `see_links` | 200 PNG |  | `download?` | The QR code as PNG (`download=true` to save it as a file) |
| GET | `/links/{link_id}/qr.svg` | `see_links` | 200 SVG |  | `download?` | The QR code as SVG (`download=true` to save it as a file) |
| POST | `/links/{link_id}/test-redirect` | `see_links` | 200 |  |  | Snip's server follows the link and says what a visitor would get (10 a minute) |
| GET | `/links/shared` | `see_links` | 200 |  |  | Links shared with me (a Viewer's list) |
| GET | `/links/shared.csv` | `see_links` | 200 CSV |  |  | The same list as CSV |
| GET | `/links/{link_id}/share-candidates` | `share_own_link` | 200 |  | `q?` | The Viewers this link could be shared with (`q` searches) |
| POST | `/links/{link_id}/shares` | `share_own_link` | 200 | `ShareIn` |  | Share it with a Viewer for some `days` or until `expires_at` |
| DELETE | `/links/{link_id}/shares/{user_id}` | `share_own_link` | 200 |  |  | Stop sharing it with them (allowed in Trash and archived workspaces too) |
| GET | `/links/alerts` | `see_stats` | 200 |  |  | Recent "link too busy" alerts, for the coordinators of the link's workspace |
| GET | `/links/export.csv` | `see_stats` | 200 CSV |  | `workspace_id?`, `view?`, `q?`, `tag?`, `sort?` | The links list as CSV, with the list's filters |
| GET | `/links/{link_id}/stats` | `see_stats` | 200 |  | `days?`, `tz?` | Clicks over `days` in time zone `tz`: per day, sources, devices, countries, unique visitors, bots |
| GET | `/links/{link_id}/clicks.csv` | `see_stats` | 200 CSV |  | `days?`, `tz?` | Every click in that range, as CSV |
| GET | `/links` | `see_links` | 200 |  | `workspace_id?`, `view?`, `q?`, `tag?`, `sort?`, `limit?`, `offset?` | The links you may see. Filter by workspace, `view` (`all`, `mine`, `owner_disabled`, `trash`), search, tag; sort; page with `limit` and `offset` |
| GET | `/links/alias-check` | `create_link` | 200 |  | `alias`, `workspace_id` | `{"available", …}`: is this custom code free and allowed for you? (4 to 40 characters; under 4: coordinators) |
| POST | `/links` | `create_link` | 201 | `LinkIn` |  | Make a short link: workspace, destination, optional custom code, title, tags. Honours `Idempotency-Key` |
| GET | `/links/{link_id}` | `see_links` | 200 |  |  | One link, with its shares and its history |
| PATCH | `/links/{link_id}` | `create_link` | 200 | `LinkEditIn` |  | Change the destination, title or tags. The very next redirect uses it; the code never changes |
| POST | `/links/{link_id}/owner` | `create_link` | 200 | `OwnerIn` |  | Give the link to someone else (coordinators; for a link whose owner was disabled) |
| DELETE | `/links/{link_id}` | `create_link` | 200 |  |  | Move it to Trash: it stops redirecting now and is erased after `TRASH_DAYS` |
| POST | `/links/{link_id}/restore` | `create_link` | 200 |  |  | Bring it back from Trash |

### Notifications

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| GET | `/notifications` | signed in | 200 |  | `before?`, `limit?` | Your notices, newest first, with the unread count (`before` and `limit` page it) |
| POST | `/notifications/read-all` | signed in | 204 |  |  | Mark every notice read |
| POST | `/notifications/{notification_id}/read` | signed in | 204 |  |  | Mark one read |
| GET | `/notifications/prefs` | signed in | 200 |  |  | Your in-app and email choice for each kind you can get |
| PUT | `/notifications/prefs` | signed in | 200 | `PrefIn` |  | Change one choice. Sign-in codes and resets can't be turned off (422) |

### Reports

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| POST | `/reports` | `make_reports` | 202 | `ReportIn` |  | Ask for a report: kind, format, workspace, dates, time zone, email me, repeat weekly. Answers at once; honours `Idempotency-Key` |
| GET | `/reports` | `make_reports` | 200 |  |  | Your reports with their progress, your weekly schedules, and the limits |
| GET | `/reports/{report_id}/download` | `make_reports` | 200 file |  |  | The file: only yours, only while ready (410 after `REPORT_LINK_DAYS`) |
| POST | `/reports/{report_id}/cancel` | `make_reports` | 204 |  |  | Cancel a report that is waiting or being built |
| DELETE | `/reports/schedules/{schedule_id}` | `make_reports` | 204 |  |  | Stop a weekly schedule; its reports so far stay |

### Admin pages

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| GET | `/admin/emails` | `manage_users` | 200 |  | `status?`, `before?`, `limit?` | The email log, newest first; filter by `status`; `before` and `limit` page it |
| POST | `/admin/emails/retry-failed` | `manage_users` | 202 |  |  | Put every failed email of the company back in the queue |
| POST | `/admin/emails/{email_id}/retry` | `manage_users` | 202 |  |  | Put one failed email back in the queue |
| GET | `/admin/audit` | `manage_users` | 200 |  | `event?`, `before?`, `limit?` | The audit log, newest first; filter by `event`; `before` and `limit` page it |
| GET | `/admin/system-health` | `see_system_health` | 200 |  |  | Every queue's numbers and the warnings. Only the operator company's admins (else 403 `NOT_SNIP_OPERATOR`) |

### Login with Snip

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| GET | `/.well-known/openid-configuration` | anyone | 200 |  |  | The OpenID Connect discovery document |
| GET | `/.well-known/jwks.json` | anyone | 200 |  |  | The public keys that check an ID token's signature |
| GET | `/cloud/projects` | `use_snip_cloud` | 200 |  |  | The company's projects (apps that offer Login with Snip) |
| POST | `/cloud/projects` | `use_snip_cloud` | 201 | `ProjectIn` |  | Make one. The answer holds the client secret, the only time it's shown |
| GET | `/cloud/projects/{client_id}` | `use_snip_cloud` | 200 |  |  | One project, with its addresses and members |
| DELETE | `/cloud/projects/{client_id}` | `use_snip_cloud` | 200 |  |  | Delete it: its app can't sign anyone in again |
| POST | `/cloud/projects/{client_id}/secret` | `use_snip_cloud` | 200 |  |  | A new client secret; the old one stops working at once |
| POST | `/cloud/projects/{client_id}/redirect-uris` | `use_snip_cloud` | 201 | `RedirectUriIn` |  | Add an address Snip may send people back to |
| DELETE | `/cloud/projects/{client_id}/redirect-uris/{uri_id}` | `use_snip_cloud` | 200 |  |  | Remove one (never the last) |
| POST | `/cloud/projects/{client_id}/members` | `use_snip_cloud` | 201 | `MemberIn` (projects) |  | Allow a Snip person in, tagged `admin` or `viewer` |
| DELETE | `/cloud/projects/{client_id}/members/{member_id}` | `use_snip_cloud` | 200 |  |  | Take them off the allowlist |
| GET | `/oauth/authorize/check` | anyone (reads the session if any) | 200 |  | `response_type?`, `client_id?`, `redirect_uri?`, `scope?`, `state?`, `nonce?`, `code_challenge?`, `code_challenge_method?` | For the authorize page: which app, who's signed in, are they allowed, did they say Allow before |
| POST | `/oauth/authorize` | anyone (checks the session itself) | 200 | `DecisionIn` |  | Allow or deny → where to send the browser: `redirect_uri?code=…&state=…` or `?error=access_denied`. Needs the session and `X-CSRF-Token` |
| POST | `/oauth/token` | the app's client secret | 200 |  |  | Form-encoded: the code, the PKCE verifier and the client secret → an ID token. OAuth's own error shape (below) |

### The redirect and health

| Method | Path | Needs | Answers | Body | Query | What it does |
|---|---|---|---|---|---|---|
| GET | `/health` | anyone | 200; 503 if Postgres or Redis is down |  |  | Is everything up: the database, Redis, the worker, the brokers, and what waits in the queues |
| GET | `/{code}` | anyone | 302 |  |  | The public redirect: 302 to the destination; a 404 page, a 410 page (Trash), or 429 |
| HEAD | `/{code}` | anyone | 302 |  |  | The same answer without a body; not counted as a click |

## Request bodies

From the OpenAPI document. Rules the document can't show (password strength, the email's domain, a destination's
scheme, an alias's shape) are checked by the body's validators and the services, and the error names the field.

| Body | Fields (`*` = required) |
|---|---|
| `ActivateIn` | `token`* string; `password`* string; `confirm_password`* string |
| `CallbackIn` | `code`* string; `state`* string |
| `CodeIn` | `email`* email; `otp`* string |
| `DecisionIn` | `response_type` string; `client_id` string; `redirect_uri` string; `scope` string; `state` string; `nonce` string; `code_challenge` string; `code_challenge_method` string; `approve`* boolean |
| `DisableIn` | `reason` string |
| `EmailIn` | `email`* email |
| `ForgotIn` | `email`* email |
| `InviteAgainIn` | `expires_hours` 24/48/168; `note` string |
| `InviteIn` | `full_name`* string; `email`* email; `role` coordinator/member/viewer; `expires_hours` 24/48/168; `note` string |
| `LinkEditIn` | `destination` string; `title` string; `tags` array |
| `LinkIn` | `workspace_id`* integer; `destination`* string; `alias` string; `title` string; `tags` array |
| `ListFilters` | `view` all/mine/owner_disabled/trash; `q` string; `tag` string; `sort` newest/oldest/title |
| `LoginIn` | `email`* email; `password`* string |
| `OwnerIn` | `user_id`* integer |
| `PrefIn` | `event_type`* string; `in_app`* boolean; `email`* boolean |
| `PreviewIn` | `full_name` string; `role` coordinator/member/viewer; `expires_hours` 24/48/168; `note` string |
| `ProjectIn` | `name`* string; `redirect_uri`* string; `member`* MemberIn |
| `RedirectUriIn` | `uri`* string |
| `ReportIn` | `kind` clicks/links/shared; `format` pdf/csv; `workspace_id` integer; `starts_on` date; `ends_on` date; `time_zone` string; `email_me` boolean; `repeat_weekly` boolean; `filters` ListFilters |
| `ResendIn` | `email`* email; `step` password/google |
| `ResetByCodeIn` | `new_password`* string; `confirm_password`* string; `email`* email; `otp`* string |
| `ResetByLinkIn` | `new_password`* string; `confirm_password`* string; `token`* string |
| `RoleIn` | `role`* coordinator/member/viewer |
| `SecondStepIn` | `email`* email; `otp`* string; `step` password/google |
| `ShareIn` | `user_id`* integer; `days` integer; `expires_at` date-time |
| `SignupIn` | `company_name`* string; `full_name`* string; `email`* email; `password`* string; `confirm_password`* string |
| `WorkspaceEditIn` | `name` string; `description` string |
| `WorkspaceIn` | `name`* string; `description` string; `members` array |
| `MemberIn (projects)` | `email`* string; `role` admin/viewer |
| `MemberIn (workspaces)` | `user_id`* integer; `role` coordinator/member/viewer |

## Errors

Every error from Snip's own routes has one shape (`middleware/errors.py`):

```json
{"status_code": 404, "error": "LINK_NOT_FOUND", "message": "There's no such link, or you can't see it."}
```

`error` is fixed: test against it. `message` is for people and may change.

The general ones, for any route:

| Answer | When |
|---|---|
| 400 `VALIDATION_ERROR` | the body or query failed its checks: `"field: what's wrong"`, never the value. FastAPI's usual 422 is not used |
| 400 `WEAK_PASSWORD` | the same, for the new password on `/auth/activate` and `/auth/reset-password` |
| 401 `SESSION_MISSING`, `SESSION_ENDED`; 403 `CSRF_FAILED`, `FORBIDDEN_ROLE` | see "Calling it" and "Who may call what" |
| 404 `ROUTE_NOT_FOUND`, 405 `METHOD_NOT_ALLOWED` | no such route, or not with this method |
| 409 `ALREADY_EXISTS` | a unique key in Postgres said no: two requests saved the same thing at once |
| 429 `TOO_MANY_REQUESTS` | a rate limit, with `Retry-After` |
| 503 `DB_NOT_ACTIVE` | Postgres can't be reached |
| 503 `RATE_LIMIT_UNAVAILABLE` | the sign-in limits can't be checked, so sign-in is refused |
| 500 `DB_ERROR`, `INTERNAL_ERROR` | something unplanned; nothing was saved, and the log has the details |

Routes catch what they didn't plan for with `unexpected()`, which rolls back first, so a half-done change is
never saved.

### Login with Snip's token endpoint

`POST /oauth/token` answers errors in OAuth's own shape (RFC 6749, section 5.2), because OAuth libraries read
`error`:

```json
{"error": "invalid_grant", "error_description": "…"}
```

`error` is one of `invalid_request`, `invalid_client` (401, with `WWW-Authenticate`), `invalid_grant` or
`unsupported_grant_type`. Every answer says `Cache-Control: no-store`.

### Every code

130 codes. "Raised in" is where the code is written. Statuses with two values depend on the case (for
example, `ACCOUNT_DISABLED` is 403 when signing in and 410 on an invite link).

| Code | Status | Raised in | What it says |
|---|---|---|---|
| `ACCOUNT_DISABLED` | 403, 410 | `routes/auth/auth.py`, `routes/auth/google_auth.py`, `services/auth/magic_link.py` | Your account has been disabled. Ask your company admin. |
| `ACCOUNT_NOT_ACTIVE` | 403 | `routes/auth/google_auth.py` | This account isn't activated yet. Open the invite link in your email first. |
| `ADMIN_NOT_IN_WORKSPACES` | 400 | `routes/org/workspaces.py` | … is an admin: admins use the admin console, not workspaces. |
| `ADMIN_ROLE_FIXED` | 400 | `routes/org/users.py` | An admin's role can't be changed here. |
| `ALIAS_INVALID` | 400 | `services/links/links.py` | Use letters, numbers and hyphens (not at the start or end), up to … characters. |
| `ALIAS_RESERVED` | 400 | `services/links/links.py` | '…' is reserved by Snip. Pick another. |
| `ALIAS_TAKEN` | 409 | `routes/links/links.py` | '…' is already taken. Try another. |
| `ALREADY_EXISTS` | 409 | `middleware/errors.py` | Something with these details was saved at the same moment while …. Refresh and try again. |
| `ALREADY_IN_WORKSPACE` | 409 | `routes/links/link_sharing.py`, `routes/org/workspaces.py` | … is already in this workspace. |
| `ALREADY_MEMBER` | 409 | `routes/org/cloud.py` | … is already on this project. |
| `ALWAYS_ON` | 422 | `routes/notify/notifications.py` | … are always emailed: they keep your account safe. |
| `BAD_TIME_ZONE` | 400 | `services/links/stats.py` | Unknown time zone. Use a name like Asia/Kolkata or UTC. |
| `CANT_CHANGE_LINK` | 403 | `routes/links/links.py` | Only this workspace's coordinators and the link's owner can change it. |
| `CANT_CREATE_HERE` | 403 | `routes/links/links.py` | Only this workspace's coordinators and members can create links in it. |
| `CANT_SHARE_LINK` | 403 | `routes/links/link_sharing.py` | Only this workspace's coordinators and the link's owner can share it. |
| `CODE_INVALID` | 400 | `services/auth/otp.py` | That code is wrong or has expired. Check it, or ask for a new one. |
| `CODE_LOCKED` | 429 | `services/auth/otp.py` | Too many wrong codes. Ask for a new one. |
| `CODE_NOT_DELIVERED` | 400 | `services/auth/otp.py` | We couldn't email you the code. Ask for a new one. |
| `CODE_UNAVAILABLE` | 503 | `routes/links/links.py` | Couldn't find a free short code. Please try again. |
| `COMPANY_ALREADY_EXISTS` | 409 | `routes/auth/signup.py` | A company called '…' is already on Snip. |
| `COORDINATOR_FIXED` | 409 | `routes/org/workspaces.py` | Coordinators stay in their workspaces. An admin changes this by changing their company role. |
| `CSRF_FAILED` | 403 | `middleware/auth.py`, `routes/auth/oauth.py` | This request didn't come from a Snip page. Reload the page and try again. |
| `DB_ERROR` | 500 | `middleware/errors.py` | A database error happened while …. Nothing was saved. Please try again. |
| `DB_NOT_ACTIVE` | 503 | `middleware/errors.py` | The database is not reachable. Please try again later. |
| `DESTINATION_INVALID` | 400 | `services/links/links.py` | Enter the address the short link should open. |
| `DOMAIN_TAKEN` | 409 | `routes/auth/signup.py` | A company already uses this email domain |
| `DUPLICATE_MEMBER` | 400 | `routes/org/workspaces.py` | Each person can be added once. |
| `EMAIL_NOT_FAILED` | 409 | `routes/notify/emails.py` | Only failed emails can be retried; this one is …. |
| `EMAIL_NOT_FOUND` | 404 | `routes/notify/emails.py` | No email with that id in your company. |
| `EMAIL_NOT_IN_DLQ` | 409 | `routes/notify/emails.py` | This email can't be retried: it's no longer in the dead-letter queue. |
| `EMAIL_NOT_SENT` | 503 | `services/notify/mailer.py` | We couldn't send the email. Please try again later. |
| `EMAIL_TAKEN` | 409 | `services/org/users.py` | That email already belongs to an account. |
| `FORBIDDEN_ROLE` | 403 | `middleware/auth.py`, `middleware/permissions.py` | Role '…' can't access this. Allowed: …. |
| `GOOGLE_ACCOUNT_MISMATCH` | 409 | `routes/auth/google_auth.py` | This Snip account is linked to a different Google account. |
| `GOOGLE_ACCOUNT_NOT_FOUND` | 404 | `routes/auth/google_auth.py` | No Snip account uses …. Sign in with Google using your work email's Google account. |
| `GOOGLE_BAD_RESPONSE` | 502 | `services/auth/google_oidc.py` | Google sent an answer Snip doesn't understand. Try again. |
| `GOOGLE_CODE_REJECTED` | 400 | `services/auth/google_oidc.py` | Google refused the code: …. Start the Google sign-in again. |
| `GOOGLE_EMAIL_NOT_VERIFIED` | 403 | `services/auth/google_id_token.py` | Google hasn't verified …, so Snip can't trust it. |
| `GOOGLE_LOGIN_EXPIRED` | 400 | `services/auth/google_login_cookie.py` | No Google sign-in is in progress in this browser (the snip_google_login cookie is missing). Start again. |
| `GOOGLE_NOT_CONFIGURED` | 503 | `services/auth/google_oidc.py` | Google sign-in isn't set up: add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to .env, then restart uvicorn. |
| `GOOGLE_NO_EMAIL` | 400 | `services/auth/google_id_token.py` | Google didn't share an email address. Allow email access and try again. |
| `GOOGLE_STATE_MISMATCH` | 400 | `routes/auth/google_auth.py` | This Google sign-in wasn't started in this browser (state doesn't match). Start again. |
| `GOOGLE_TOKEN_INVALID` | 401 | `routes/auth/google_auth.py`, `services/auth/google_id_token.py` | Google's ID token is missing who you are (sub or email). |
| `GOOGLE_UNREACHABLE` | 502 | `services/auth/google_oidc.py` | Couldn't reach Google (…). Try again. |
| `HTTP_ERROR` | 4xx | `middleware/errors.py` | Any other HTTP error from FastAPI |
| `IDEMPOTENCY_KEY_INVALID` | 400 | `services/idempotency.py` | … must be 1–255 visible characters, without spaces. |
| `IDEMPOTENCY_KEY_IN_USE` | 409 | `services/idempotency.py` | A request with this key is still being handled. Try again in a moment. |
| `IDEMPOTENCY_KEY_REUSED` | 422 | `services/idempotency.py` | This … was already used for a different request. Use a new key for a new request. |
| `INTERNAL_ERROR` | 500 | `main.py`, `middleware/errors.py` | Something went wrong while …. Nothing was saved. Please try again. |
| `INVALID_CREDENTIALS` | 401 | `routes/auth/auth.py` | Email or password is incorrect (the same for every wrong case) |
| `INVITE_LINK_EXPIRED` | 410 | `services/auth/magic_link.py` | This invite link has expired: ask for it to be resent |
| `INVITE_LINK_INVALID` | 400 | `services/auth/magic_link.py` | This link isn't valid. It may have been replaced by a newer one |
| `INVITE_LINK_REVOKED` | 410 | `services/auth/magic_link.py` | The admin cancelled this invite |
| `INVITE_LINK_USED` | 410 | `services/auth/magic_link.py` | This invite link was already used: sign in instead |
| `INVITE_RESEND_LIMIT` | 429 | `routes/org/users.py` | You've resent this invite … times in 24 hours. Try again after …. |
| `INVITE_RESEND_TOO_SOON` | 429 | `routes/org/users.py` | An invite was just sent. Wait … seconds before sending another. |
| `LAST_REDIRECT_URI` | 400 | `routes/org/cloud.py` | A project needs at least one address. Add the new one first. |
| `LINK_ERASED` | 410 | `routes/links/links.py` | This link was deleted more than … days ago and can't come back. |
| `LINK_IN_TRASH` | 409 | `routes/links/link_qr.py`, `routes/links/link_sharing.py`, `routes/links/links.py` | This link is in Trash. Restore it before sharing it. |
| `LINK_NOT_FOUND` | 404 | `routes/links/links.py` | There's no such link, or you can't see it. |
| `LINK_NOT_IN_TRASH` | 409 | `routes/links/links.py` | This link isn't in Trash. |
| `LINK_RESEND_TOO_SOON` | 429 | `routes/org/users.py` | A link was just sent. Wait … seconds before sending another. |
| `MEMBER_NOT_FOUND` | 404 | `routes/org/cloud.py` | That person isn't on this project. |
| `METHOD_NOT_ALLOWED` | 405 | `middleware/errors.py` | The route exists, not with this method |
| `NOTIFICATION_NOT_FOUND` | 404 | `routes/notify/notifications.py` | There's no such notification. |
| `NOT_ACTIVE_VIEWER` | 422 | `routes/links/link_sharing.py` | Links can only be shared with an active Viewer of your company. |
| `NOT_ALLOWED` | 403 | `routes/auth/oauth.py` | You're not on …'s list in Snip Cloud. Ask its owner to add you. |
| `NOT_IN_WORKSPACE` | 404 | `routes/org/workspaces.py` | That person isn't in this workspace. |
| `NOT_LINK_OWNER` | 403 | `routes/links/link_sharing.py`, `routes/links/links.py` | You can only share links you created. Ask a coordinator of this workspace. |
| `NOT_SNIP_OPERATOR` | 403 | `routes/admin/system_health.py` | Only the admins of the company that runs Snip see System health. |
| `NOT_WORKSPACE_COORDINATOR` | 403 | `routes/links/links.py`, `routes/org/workspaces.py` | Only this workspace's coordinators can do this. |
| `NOT_YOURSELF` | 400 | `routes/org/users.py` | You can't … yourself. |
| `OAUTH_CLIENT_INVALID` | 400 | `services/auth/oauth_authorize.py` | This app isn't registered with Snip (unknown client_id). |
| `OAUTH_REQUEST_INVALID` | 400 | `services/auth/oauth_authorize.py` | The authorize link's values are wrong (which one is in the message) |
| `OTP_RESEND_TOO_SOON` | 429 | `services/auth/otp.py` | A code was just sent. Wait … seconds before asking again. |
| `OWNER_NOT_IN_WORKSPACE` | 400 | `routes/links/links.py` | The new owner must be a coordinator or member of this workspace. |
| `PASSWORDS_DONT_MATCH` | 400 | `routes/auth/password.py`, `routes/auth/signup.py`, `routes/org/invites.py` | Password and confirm password are not the same. |
| `PASSWORD_CHECK_FAILED` | 500 | `middleware/auth.py` | We couldn't check the password. Reset it with 'Forgot password'. |
| `PASSWORD_HASH_FAILED` | 500 | `middleware/auth.py` | We couldn't save the password. Please try again. |
| `PASSWORD_PWNED` | 400 | `services/auth/passwords.py` | This password has appeared in a data breach. Choose a different one. |
| `PASSWORD_TOO_PERSONAL` | 400 | `services/auth/passwords.py` | Your password can't contain your name, your email or your company's name. |
| `PROJECT_EXISTS` | 409 | `routes/org/cloud.py` | … already has a project called '…'. |
| `PROJECT_NOT_FOUND` | 404 | `services/org/cloud_projects.py` | No project with that client ID in your company. |
| `RATE_LIMIT_UNAVAILABLE` | 503 | `services/rate_limit.py` | We can't check sign-in limits right now. Please try again in a minute. |
| `REDIRECT_URI_EXISTS` | 409 | `routes/org/cloud.py` | That address is already on this project. |
| `REDIRECT_URI_MISMATCH` | 400 | `services/auth/oauth_authorize.py` | The redirect address isn't one of …'s addresses in Snip Cloud, so Snip won't send you there. |
| `REDIRECT_URI_NOT_FOUND` | 404 | `routes/org/cloud.py` | That address isn't on this project. |
| `REDIS_NOT_ACTIVE` | 503 | `main.py` | Redis is not reachable. Please try again later. |
| `REPORT_EXPIRED` | 410 | `routes/admin/reports.py` | Reports can be downloaded for … days. Ask for it again. |
| `REPORT_FORMAT_INVALID` | 422 | `routes/admin/reports.py` | The Links and Shared lists are made as CSV files only. |
| `REPORT_NOT_FOUND` | 404 | `routes/admin/reports.py` | There's no such report. |
| `REPORT_NOT_READY` | 409 | `routes/admin/reports.py` | The report is still waiting, being built, failed or cancelled |
| `REPORT_NOT_WAITING` | 409 | `routes/admin/reports.py` | It's …: there's nothing to cancel. |
| `REPORT_RANGE_INVALID` | 422 | `routes/admin/reports.py` | Pick the first and the last day. |
| `RESET_LINK_EXPIRED` | 410 | `services/auth/magic_link.py` | This reset link has expired (30 minutes) |
| `RESET_LINK_INVALID` | 400 | `services/auth/magic_link.py` | The same, for a reset link |
| `RESET_LINK_REVOKED` | 410 | `services/auth/magic_link.py` | This reset link was cancelled |
| `RESET_LINK_USED` | 410 | `services/auth/magic_link.py` | This reset link was already used |
| `ROLE_TOO_HIGH` | 400 | `routes/org/workspaces.py` | … is a … in the company, so they can't be a … here. |
| `ROUTE_NOT_FOUND` | 404 | `middleware/errors.py` | No such route |
| `SAME_AS_OLD_PASSWORD` | 400 | `routes/auth/password.py` | Choose a password different from your current one. |
| `SCHEDULE_NOT_FOUND` | 404 | `routes/admin/reports.py` | There's no such weekly report. |
| `SESSION_ENDED` | 401 | `middleware/auth.py`, `routes/auth/oauth.py` | Your Snip session ended. Sign in again. |
| `SESSION_MISSING` | 401 | `middleware/auth.py` | You're not signed in. Sign in first. |
| `SHARE_CHANGED` | 409 | `routes/links/link_sharing.py` | Someone changed this share at the same time. Please try again. |
| `SHARE_END_INVALID` | 422 | `routes/links/link_sharing.py` | The end date must be in the future. |
| `SHARE_NOT_FOUND` | 404 | `routes/links/link_sharing.py` | This link isn't shared with that person. |
| `SHORT_ALIAS_COORDINATOR_ONLY` | 403 | `services/links/links.py` | Custom aliases need at least … characters. Shorter ones are for coordinators. |
| `SIGNING_KEY_UNAVAILABLE` | 500 | `services/auth/signing_keys.py` | Snip's signing key isn't an RSA key. |
| `SIGNUP_NOT_FOUND` | 400 | `routes/auth/signup.py` | No sign-up is waiting for this email. Please sign up again. |
| `SIGN_IN_NOT_STARTED` | 400 | `routes/auth/auth.py` | Your sign-in timed out. Start again. |
| `TAG_INVALID` | 400 | `services/links/links.py` | A link can have at most … tags. |
| `TITLE_INVALID` | 400 | `services/links/links.py` | The title can be at most … characters. |
| `TOO_MANY_CLICKS` | 422 | `services/links/stats.py` | More than … clicks in that period. Pick fewer days. |
| `TOO_MANY_LINKS` | 422 | `routes/links/link_stats.py` | More than … links. Pick one workspace or search first. |
| `TOO_MANY_REPORTS` | 429 | `routes/admin/reports.py` | You already have … reports waiting. Wait for one to finish, or cancel one. |
| `TOO_MANY_REQUESTS` | 429 | `services/rate_limit.py` | Too many attempts. Please wait … and try again. |
| `UNKNOWN_NOTIFICATION` | 422 | `routes/notify/notifications.py` | There's no such kind of notification for you. |
| `USER_NOT_ACTIVE` | 409 | `routes/links/links.py`, `routes/org/workspaces.py` | … …. Only active people can be added. |
| `USER_NOT_FOUND` | 404 | `routes/org/users.py`, `routes/org/workspaces.py`, `services/org/cloud_projects.py` | No one with that id in your company. |
| `USE_FORGOT_PASSWORD` | 400 | `routes/org/users.py` | To change your own password, sign out and use 'Forgot password'. |
| `VALIDATION_ERROR` | 400 | `routes/org/companies.py` | email: is too long |
| `WEAK_PASSWORD` | 400 | `middleware/errors.py` | A password field failed the rules, on `/auth/activate` (`password`) or `/auth/reset-password` (`new_password`) |
| `WORKSPACE_ARCHIVED` | 409 | `routes/links/link_sharing.py`, `routes/links/links.py`, `routes/org/workspaces.py` | This workspace is archived. Restore it first. |
| `WORKSPACE_HAS_COORDINATOR` | 409 | `routes/org/workspaces.py` | This workspace already has a coordinator. Ask them to add you. |
| `WORKSPACE_NAME_TAKEN` | 409 | `routes/org/workspaces.py` | There's already a workspace called '…'. |
| `WORKSPACE_NOT_ARCHIVED` | 409 | `routes/org/workspaces.py` | This workspace isn't archived. |
| `WORKSPACE_NOT_FOUND` | 404 | `routes/admin/reports.py`, `routes/links/links.py`, `routes/org/workspaces.py` | There's no such workspace, or you're not in it. |
| `WRONG_DOMAIN` | 400 | `services/org/users.py` | Invite people with an @… email address. |
| `WRONG_STATUS` | 409 | `routes/org/users.py` | You can't … someone who is …. |

## Changing the API

1. Put the route in its area's `routes/<area>/` file ([`codebase.md`](codebase.md)). Guard it with
   `Depends(require(Action.X))`, or `Depends(get_current_user)` when any signed-in person may call it.
2. Follow the house style: `try:` … `except AppError: raise` … `except Exception as exc: raise await
   unexpected(db, "doing what", exc) from exc`. Raise `AppError(status, "NEW_CODE", "A plain sentence.")` with
   a new UPPER_SNAKE code for each new case.
3. A new router is included in `main.py` **before** `redirects.router`: the redirect's `/{code}` matches any
   single path segment. A new top-level path segment also goes in `RESERVED` in `services/links/links.py`, so no
   short link can take it (`tests/links/test_links.py` checks the list against the app).
4. A route that creates something a client might send twice takes `Idempotency-Key` (`services/idempotency.py`).
5. Write its tests, and update the web app's calls (`frontend/src/lib/api.ts` and the page) and this page.

To see what the app has now, list it from the app itself:

```bash
.venv/bin/python - <<'EOF'
import main
for path, operations in main.app.openapi()["paths"].items():
    for method in operations:
        print(method.upper(), path)
EOF
```

This prints the 98 routes in the OpenAPI document; the redirect's `GET` and `HEAD /{code}` are the two it
leaves out.
