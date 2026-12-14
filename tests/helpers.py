"""Small tools the tests share: run SQL, the seeded world, sign someone in, get a code, swap it.

The seeded world (refilled before every test by conftest.py):

    Snip Test Co (sniptest.in)                         Other Co (otherco.in)
      1 Riya Kapoor   admin       XYZ: admin             4 Olga Ortiz  admin   Other: admin
      2 Meera Shah    maintainer  XYZ: viewer
      3 Dev Mehta     user        not on XYZ's list
      5 Ina Lal       user        inactive (never activated her invite)

    Project XYZ    (client_id XYZ)    redirects: http://localhost:3002/login/snip
                                                 http://localhost:3002/cb?from=snip
    Project Other  (client_id OTHER)  redirect:  https://other.example.com/cb
"""

import asyncio
import base64
import hashlib
import hmac
import secrets
import time

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import config
import database.db as db
from main import app

# Every request and every helper below opens its own connection (NullPool), so nothing is shared between
# the app (which TestClient runs on its own event loop) and the helpers (which run on another).
db.engine = create_async_engine(config.DATABASE_URL, poolclass=NullPool)
db.SessionLocal.configure(bind=db.engine)

ISSUER = config.OAUTH_ISSUER  # http://localhost:3000/api
XYZ = "snip_aaaaaaaaaaaaaaaaaaaaaaaa"
OTHER = "snip_bbbbbbbbbbbbbbbbbbbbbbbb"
XYZ_REDIRECT = "http://localhost:3002/login/snip"
XYZ_REDIRECT_2 = "http://localhost:3002/cb?from=snip"
OTHER_REDIRECT = "https://other.example.com/cb"
XYZ_SECRET = secrets.token_urlsafe(32)  # made up for this run; only its hash goes in the database
OTHER_SECRET = secrets.token_urlsafe(32)
LOGIN_CODE = "123456"  # the emailed 6-digit code, put straight into login_otps


# ---------- SQL ----------
async def _run(statements: list[tuple[str, dict]]):
    async with db.SessionLocal() as session:
        result = None
        for query, params in statements:
            result = await session.execute(text(query), params)
        rows = result.all() if result is not None and result.returns_rows else []
        await session.commit()
        return rows


def sql(query: str, **params) -> list:
    """Runs one SQL statement on the test database and returns its rows."""
    return asyncio.run(_run([(query, params)]))


def one(query: str, **params):
    """The first value of the first row (or None)."""
    rows = sql(query, **params)
    return rows[0][0] if rows else None


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def reset_and_seed() -> None:
    """Empties every table except roles, then puts the world above back."""
    statements = [
        ("TRUNCATE companies, users, login_otps, magic_links, oauth_clients, oauth_redirect_uris, project_members, "
         "oauth_codes, oauth_consents RESTART IDENTITY CASCADE", {}),
        ("INSERT INTO companies(tenant_id, name, domain) VALUES "
         "(gen_random_uuid(), 'Snip Test Co', 'sniptest.in'), (gen_random_uuid(), 'Other Co', 'otherco.in')", {}),
        ("INSERT INTO users(company_id, role_id, full_name, username, personal_email, company_email, is_active) VALUES "
         "(1, 1, 'Riya Kapoor', 'riya_k', 'riya@gmail.com', 'riya@sniptest.in', true), "
         "(1, 2, 'Meera Shah', 'meera_s', 'meera@gmail.com', 'meera@sniptest.in', true), "
         "(1, 3, 'Dev Mehta', 'dev_m', 'dev@gmail.com', 'dev@sniptest.in', true), "
         "(2, 1, 'Olga Ortiz', 'olga_o', 'olga@gmail.com', 'olga@otherco.in', true), "
         "(1, 3, 'Ina Lal', 'ina_l', 'ina@gmail.com', 'ina@sniptest.in', false)", {}),
        ("INSERT INTO oauth_clients(company_id, created_by, name, client_id, client_secret_hash) VALUES "
         "(1, 1, 'XYZ', :xyz, :xyz_hash), (2, 4, 'Other', :other, :other_hash)",
         {"xyz": XYZ, "xyz_hash": sha256(XYZ_SECRET), "other": OTHER, "other_hash": sha256(OTHER_SECRET)}),
        ("INSERT INTO oauth_redirect_uris(oauth_client_id, uri) VALUES (1, :a), (1, :b), (2, :c)",
         {"a": XYZ_REDIRECT, "b": XYZ_REDIRECT_2, "c": OTHER_REDIRECT}),
        ("INSERT INTO project_members(oauth_client_id, user_id, role) VALUES (1, 1, 'admin'), (1, 2, 'viewer'), (2, 4, 'admin')", {}),
    ]
    asyncio.run(_run(statements))


# ---------- People ----------
def api() -> TestClient:
    """A fresh 'browser' talking to the app: its own cookie jar."""
    return TestClient(app)


def bearer(user_id: int) -> dict:
    """The Authorization header Snip's normal sign-in would give this user (a 5-minute JWT)."""
    role, tenant = sql("SELECT r.name, c.tenant_id FROM users u JOIN roles r ON r.id = u.role_id "
                       "JOIN companies c ON c.id = u.company_id WHERE u.id = :id", id=user_id)[0]
    token = jwt.encode({"sub": str(user_id), "role": role, "tenant_id": str(tenant), "exp": int(time.time()) + 300}, config.JWT_SECRET, "HS256")
    return {"Authorization": f"Bearer {token}"}


def put_login_code(user_id: int, code: str = LOGIN_CODE) -> None:
    """As if Snip had just emailed this user a sign-in code (saved as an HMAC, like services/otp.py does)."""
    code_hash = hmac.new(config.JWT_SECRET.encode(), code.encode(), hashlib.sha256).hexdigest()
    asyncio.run(_run([
        ("DELETE FROM login_otps WHERE user_id = :id", {"id": user_id}),
        ("INSERT INTO login_otps(user_id, code_hash, attempts, created_at, expires_at) "
         "VALUES (:id, :h, 0, now(), now() + interval '5 minutes')", {"id": user_id, "h": code_hash}),
    ]))


def signed_in(email: str) -> TestClient:
    """A browser that has signed in on Snip's authorize page: it holds the snip_session cookie."""
    browser = api()
    put_login_code(one("SELECT id FROM users WHERE company_email = :e", e=email))
    response = browser.post("/oauth/session", json={"email": email, "otp": LOGIN_CODE})
    assert response.status_code == 200, response.text
    return browser


# ---------- Login with Snip, the app's half ----------
def pkce() -> tuple[str, str]:
    """A PKCE verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_request(client_id=XYZ, redirect_uri=XYZ_REDIRECT, scope="openid email profile", state="state-1", nonce="nonce-1"):
    """What an app puts in the link to Snip's authorize page. Returns (the parameters, the verifier it keeps)."""
    verifier, challenge = pkce()
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "scope": scope,
              "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
    return params, verifier


def get_code(browser: TestClient, **request) -> tuple[str, str]:
    """Signed-in browser clicks Allow. Returns (the one-time code, the app's verifier)."""
    from urllib.parse import parse_qs, urlsplit

    params, verifier = authorize_request(**request)
    response = browser.post("/oauth/authorize", json={**params, "approve": True})
    assert response.status_code == 200, response.text
    return parse_qs(urlsplit(response.json()["redirect"]).query)["code"][0], verifier


def swap(code: str, verifier: str, client_id=XYZ, secret=XYZ_SECRET, redirect_uri=XYZ_REDIRECT, **extra):
    """The app's server swaps the code at the token endpoint (form-encoded, client_secret_post)."""
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "client_id": client_id,
            "client_secret": secret, "code_verifier": verifier, **extra}
    return api().post("/oauth/token", data=form)


def snip_public_key():
    """Snip's public key, read from its JWKS, as an app would."""
    return jwt.PyJWK(api().get("/.well-known/jwks.json").json()["keys"][0]).key
