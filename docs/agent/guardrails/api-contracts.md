# API contract guardrails

_Checked against commit `121692a` on 2026-12-24._

What the web app, XYZ and every app using Login with Snip rely on. The details are in [`../api.md`](../api.md),
[`../frontend.md`](../frontend.md) and [`../xyz.md`](../xyz.md).

### A1. Every error has the same shape

- **Why:** the web app's `api()` turns `{"status_code", "error", "message"}` into an `ApiError`, shows `message`, and
  acts on some codes: `SESSION_MISSING`, `SESSION_ENDED` and `ACCOUNT_NOT_ACTIVE` sign the browser out;
  `CODE_LOCKED`, `SIGN_IN_NOT_STARTED`, `ACCOUNT_DISABLED` and the `GOOGLE_…` codes change what the sign-in and
  set-password pages show.
- **If broken:** pages show "Something went wrong" instead of the reason; a renamed session code leaves a
  signed-out browser looking signed in.
- **Safe way:** raise `AppError(status, "NEW_CODE", "A plain sentence.")`, with a new code for a new case. Never
  rename or reuse a code: search `frontend/src/` for it first.
- **Test:** `test_every_failed_password_sign_in_looks_the_same` (`tests/auth/test_sessions.py`) checks a whole error
  body; most tests check the code.

### A2. Answers keep their shape: add fields, never rename or remove one

- **Why:** the web app reads `/auth/me` (`{"user": …}`), the lists and the sign-in answers; apps read Snip's
  discovery document, its keys (`/.well-known/jwks.json`), the token answer (`id_token`, `expires_in`, `scope`) and
  the ID token's claims (`iss`, `sub`, `aud`, `iat`, `exp`, `nonce`, `role` as `admin` or `viewer`, and by scope
  `email`, `email_verified`, `name`).
- **If broken:** pages break, and XYZ, like any app, can't sign anyone in.
- **Safe way:** change the API, the web app (`frontend/src/lib/`, the page) and XYZ (`xyz/src/lib/`) in the same
  change, and update [`../api.md`](../api.md).
- **Test:** `test_code_becomes_a_signed_id_token`, `test_viewers_get_role_viewer`, `test_claims_follow_the_scopes`
  (`tests/auth/test_token.py`), `test_discovery_lists_the_right_addresses_and_only_safe_options`; XYZ's own tests
  (`cd xyz && npm test`).

### A3. The redirect's route stays last, and API paths stay reserved

- **Why:** short links live at the root, and the redirect's `/{code}` matches any single path segment.
- **If broken:** a one-segment route added after it is answered by the redirect instead (a "link not found"
  page); a short link could take an API path, or a word that looks official.
- **Safe way:** include new routers in `main.py` before `redirects.router`; add every new top-level path word to
  `RESERVED` in `services/links/links.py`.
- **Test:** `test_api_paths_still_work_and_can_never_be_short_links` (`tests/links/test_redirects.py`),
  `test_every_api_path_is_a_reserved_word` (`tests/links/test_links.py`).

### A4. A short link answers 302, never 301

- **Why:** browsers keep a 301 forever, and an edited link must send the very next visitor to its new destination
  (AC8). The 302 says `Cache-Control: private, max-age=90`: a browser may reuse it briefly, a shared cache never.
- **If broken:** people who visited once keep going to the old destination, and their clicks are never counted.
- **Safe way:** keep the status and the header in `routes/links/redirects.py`. An unknown code's 404 page is
  never cached either, so a code made after someone tried it works at once.
- **Test:** `test_a_short_link_answers_302_with_its_destination`,
  `test_after_an_edit_the_very_next_request_gets_the_new_destination`,
  `test_an_unknown_code_gets_a_404_page_that_is_never_cached` (`tests/links/test_redirects.py`).

### A5. API answers aren't cached unless the route says so

- **Why:** answers are about the person asking. Without a header, Chrome kept a 410 and showed one person's
  "report expired" to the next person signed in on the same browser.
- **If broken:** one person's data or errors appear for another.
- **Safe way:** `main.py` sets `Cache-Control: no-store` on every answer that doesn't set its own (the redirect's
  90 seconds, the discovery document's day).
- **Test:** `test_health_reports_database_and_redis` (`tests/admin/test_health.py`), the report download tests in
  `tests/admin/test_reports.py`, `test_code_becomes_a_signed_id_token` (`no-store` on the token).

### A6. The permission table exists twice: change both

- **Why:** the API checks `MATRIX` in `middleware/permissions.py`; the web app copies it in
  `frontend/src/lib/permissions.ts` to show or hide pages and buttons.
- **If broken:** the web app offers what the API refuses (403s), or hides what people may do.
- **Safe way:** change both files in one change. Six actions in the table are decided by the workspace role
  instead, so check which code really decides before relying on a row ([`../known-limits.md`](../known-limits.md)).
- **Test:** `test_frontend_matrix_is_the_same_as_the_backend`, `test_matrix_matches_the_prd_table`
  (`tests/org/test_roles.py`).

### A7. Making a link or a report takes an `Idempotency-Key`

- **Why:** a double click, or a retry after a timeout, must not make two links or two reports (AC23).
- **If broken:** duplicates, and a retried report request queues a second build.
- **Safe way:** `POST /links` and `POST /reports` keep the header; the web app sends a new key per action
  (`NewLinkForm`, the reports page, `ExportToReports`). The same key with another body is refused (422
  `IDEMPOTENCY_KEY_REUSED`).
- **Test:** `tests/test_idempotency.py`, `test_the_same_idempotency_key_gives_the_same_report_not_a_second_one`
  (`tests/admin/test_reports.py`).
