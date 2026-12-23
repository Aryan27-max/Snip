# Security guardrails

_Checked against commit `121692a` on 2026-12-24._

Rules that keep accounts, secrets and companies safe. The details are in [`../security.md`](../security.md).

### S1. Secrets never go in git, in logs or in chat

- **Why:** `.env` holds `JWT_SECRET` and the database and broker passwords; `keys/` holds the private key that
  signs every ID token.
- **If broken:** whoever reads the repository or the logs can sign ID tokens, forge CSRF values, open sealed
  emails or use a waiting invite.
- **Safe way:** `.env`, `keys/`, `backups/` and `report_files/` stay in `.gitignore`; stage files by name. A log
  line says who, what and why, never a password, code, token or secret (`middleware/logs.py`): Snip's own lines
  record the method and the path, not the query string or the body. Show emails masked in answers (`mask_email`).
- **Known gap:** uvicorn's access log, on by default in the dev command and the Docker image, writes each request's
  full address with its query string. The web app's set-password page checks its link with
  `GET /auth/link?purpose=…&token=…`, so every invite or reset link that's opened leaves its one-time token in the
  API's log (the API's older `GET /auth/reset-password?token=…` page does the same). Until it's fixed, treat the
  API's logs as secret, or run uvicorn with `--no-access-log` ([`../known-limits.md`](../known-limits.md)).
- **Test:** none reads the logs. `test_invites_resets_and_admin_actions_publish_events_without_any_secret`
  (events), `test_the_code_and_links_are_sealed_inside_the_message` (emails),
  `test_jwks_has_the_public_key_and_never_the_private_parts` and `test_private_key_file_is_readable_only_by_its_owner`
  (the key).

### S2. Store secrets only as hashes

- **Why:** a copy of the database (a backup, a dump, a leak) must not open any account.
- **If broken:** every session, link, code or client secret in the copy works for whoever has it.
- **Safe way:** sessions, invite and reset links, Login with Snip codes and client secrets as SHA-256; sign-in codes
  and click IPs as an HMAC with `JWT_SECRET`; passwords as SHA-256, then bcrypt. Compare with
  `hmac.compare_digest`. Show a client secret once, when it's made.
- **Test:** `test_signup_creates_the_company_from_the_email_domain_and_waits_for_the_code` (bcrypt, the code's hash),
  `test_a_member_signs_in_with_just_a_password` (the session's hash),
  `test_create_shows_the_secret_once_and_stores_only_its_hash`,
  `test_allow_sends_a_hashed_60_second_code_back_with_the_same_state`,
  `test_a_click_holds_where_from_and_what_device_and_never_the_ip`.

### S3. Keep the session and CSRF cookies and the CSRF header as they are

- **Why:** `snip_session` is `HttpOnly`, so a script can't steal it. The web app's `api()` reads `snip_csrf` and
  sends it back as `X-CSRF-Token` on every change; the API refuses a change without it.
- **If broken:** renaming one side makes every change fail with 403 `CSRF_FAILED`. Dropping the check, `HttpOnly` or
  `SameSite=Lax` opens the door to stolen sessions or forged requests.
- **Safe way:** change `services/auth/sessions.py`, `middleware/auth.py`, `frontend/src/lib/api.ts` and
  `tests/helpers.py` together.
- **Test:** `test_a_member_signs_in_with_just_a_password` (the cookies' flags),
  `test_changes_need_the_csrf_header_made_for_this_session`, `test_allow_needs_the_csrf_header`.

### S4. Admins never sign in with one step

- **Why:** an admin can disable people, reset passwords and read the audit log.
- **If broken:** a stolen inbox, or a stolen password, is enough to take a company over.
- **Safe way:** admins always need a password and an emailed code, or Google and a code (`routes/auth/auth.py`,
  `routes/auth/google_auth.py`). A code alone never signs an admin in.
- **Test:** `test_an_admin_needs_the_password_and_then_a_code`, `test_an_admin_cant_sign_in_with_a_code_alone`
  (`tests/auth/test_sessions.py`), `test_an_admin_needs_an_emailed_code_after_google` (`tests/auth/test_google.py`).

### S5. Sign-in gives nothing away and is never unguarded

- **Why:** an attacker must not learn which emails have accounts, or guess without limit.
- **If broken:** different answers or timings list a company's people; a limiter that lets sign-ins through when
  Redis is down allows unlimited guessing.
- **Safe way:** the same answer and the same time (bcrypt against a decoy) for a known and an unknown email; the
  sign-in limits count every try and refuse with 503 when they can't count (`fail_open=False` in
  `services/rate_limit.py`).
- **Test:** `test_every_failed_password_sign_in_looks_the_same`,
  `test_asking_for_a_code_always_gets_the_same_answer_but_admins_and_strangers_get_no_code`,
  `test_sign_in_fails_closed`, `test_every_try_is_counted_even_refused_ones`.

### S6. Login with Snip keeps every check

- **Why:** an app trusts Snip's ID token to say who someone is.
- **If broken:** a code or a token can be sent to an attacker's address, replayed, or used by another app.
- **Safe way:** the client and its exact redirect address are checked before any redirect; `response_type=code`,
  `state`, `nonce` and PKCE with `S256` only; the person must be on the app's list; codes last 60 seconds and work
  once; the token endpoint checks the secret, the same redirect address and the PKCE verifier. Only add checks,
  each with a test.
- **Test:** `tests/auth/test_authorize.py` and `tests/auth/test_token.py`, for example
  `test_an_unlisted_address_never_gets_a_redirect_even_on_deny` and
  `test_wrong_secret_is_invalid_client_and_leaves_the_code`.

### S7. Change the issuer or the signing key only on purpose

- **Why:** every app checks that a token's `iss` equals Snip's `OAUTH_ISSUER`, and its signature against the key in
  `/.well-known/jwks.json`. XYZ refuses a token from another issuer, and stops with a setup error when its own
  `SNIP_ISSUER` isn't what Snip's discovery document says.
- **If broken:** a new issuer makes every app's sign-in fail until each one is updated. Deleting
  `keys/snip_signing_key.pem` makes a new key, and every ID token signed with the old one stops verifying.
- **Safe way:** change `OAUTH_ISSUER` together with each app's setting (XYZ's `SNIP_ISSUER`). Rotate the key knowingly:
  XYZ fetches the new one when it meets an unknown `kid`; other apps must do the same. The key file stays readable by
  its owner only, and out of git.
- **Test:** `test_discovery_lists_the_right_addresses_and_only_safe_options`, `test_key_id_is_the_rfc7638_thumbprint`
  (`tests/auth/test_discovery.py`); XYZ's `xyz/tests/id-token.test.ts` (another issuer, a wrong `SNIP_ISSUER`, a rotated
  key).

### S8. Change `JWT_SECRET` only on purpose

- **Why:** it keys the CSRF values, the sign-in codes' hashes, the sealed emails, the Google sign-in cookie and the
  click IP hashes.
- **If broken:** every signed-in browser fails its next change, codes already sent stop working, queued emails
  fail for good, and returning visitors count as new.
- **Safe way:** change it with the API and the worker together, at a quiet time
  ([`../config.md`](../config.md), "What `JWT_SECRET` protects").
- **Test:** none; each use is tested with the tests' own secret.

### S9. Snip never opens a private address for anyone

- **Why:** "Test the redirect" follows a link's destination from Snip's server. An address inside the network
  would let anyone probe it.
- **If broken:** the server can be used to reach `localhost`, private networks or a cloud's metadata address.
- **Safe way:** destinations are `http` or `https` with a host, no `user:password@`, and not a Snip link; the
  check refuses private, local and reserved addresses for every name and every redirect hop
  (`services/links/destination_check.py`).
- **Test:** `test_private_local_and_reserved_addresses_are_never_opened`,
  `test_a_name_with_any_private_address_is_refused`, `test_every_redirect_hop_is_checked_again`
  (`tests/links/test_qr_and_redirect_test.py`).

### S10. Believe forwarded headers only from Snip's own proxy

- **Why:** the client IP keys the per-IP limits and the click's IP hash; the country header fills the stats.
- **If broken:** a visitor who sends their own `X-Forwarded-For` gets around every per-IP limit.
- **Safe way:** only requests from `TRUSTED_PROXIES` have `X-Forwarded-For` or `COUNTRY_HEADER` read; uvicorn runs
  with `--no-proxy-headers`. In production, put a proxy that appends the real address in front.
- **Test:** `test_x_forwarded_for_is_believed_only_from_our_own_proxy` (`tests/test_rate_limits.py`),
  `test_the_country_is_believed_only_from_our_proxy` (`tests/links/test_redirects.py`).
