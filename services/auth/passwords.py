"""What makes a password acceptable (PRD v1.1 section 03, following NIST SP 800-63B).

    length        12 to 128 characters. Length matters far more than "one capital, one symbol":
                  any characters are allowed, spaces too, so a passphrase works well
    common        not a well-known or breached password, and not one with a few digits or symbols
                  stuck on (Password123!, iloveyou2024, qwerty@12345)
    patterns      not one character over and over (aaaaaaaaaaaa), not a run like 123456789012
    personal      not containing your email name, your own name or your company's name
    pwned         optional (PWNED_PASSWORDS_CHECK=true): not in Have I Been Pwned's list of leaked
                  passwords. Only the first 5 characters of the SHA-1 hash leave the server

The first three run in the request models (check_password_strength), the last two in the route,
because they need to know who the person is (ensure_password_allowed).
Passwords are never logged or stored as typed: middleware/auth.py hashes them with bcrypt.
"""

import hashlib
import re

import httpx

import config
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("services.auth.passwords")

MIN_LENGTH = 12
MAX_LENGTH = 128

# Words that top every breach list. A password that is one of these, or one of these repeated, with
# digits and symbols around it, is refused: attackers try exactly those first.
COMMON_WORDS = {
    "password", "passw0rd", "qwerty", "qwertyuiop", "asdfgh", "asdfghjkl", "zxcvbnm", "azerty",
    "iloveyou", "welcome", "admin", "administrator", "letmein", "login", "monkey", "dragon",
    "sunshine", "princess", "football", "baseball", "soccer", "cricket", "starwars", "superman",
    "batman", "trustno", "whatever", "shadow", "master", "michael", "jennifer", "computer",
    "freedom", "secret", "changeme", "default", "abc", "abcd", "abcdef", "test", "testing",
    "hello", "hellothere", "charlie", "flower", "summer", "winter", "spring", "autumn", "india",
    "snip", "snipapp", "company", "office", "work", "user", "guest", "root", "love", "lovely",
    "pokemon", "naruto", "liverpool", "chelsea", "arsenal", "manchester", "jesus", "god",
}
# Exact passwords of 12+ characters that show up again and again in breaches.
COMMON_PASSWORDS = {
    "123456789012", "1234567890123", "12345678901234", "1q2w3e4r5t6y", "1q2w3e4r5t6y7u", "q1w2e3r4t5y6",
    "zaq12wsxcde3", "zaq1zaq1zaq1", "1qaz2wsx3edc", "qazwsxedcrfv", "qwertyuiopas", "qwerty123456",
    "asdfghjkl123", "abcdefghijkl", "abc123abc123", "password1234", "passwordpassword", "iloveyou1234",
    "000000000000", "111111111111", "123123123123", "121212121212", "987654321098", "qwer1234qwer",
}
LEET = str.maketrans("@4310$5!7", "aaeiossit")


def _core(password: str) -> str:
    """'P@ssw0rd2024!' → 'password': lowercase, drop the digits and symbols stuck on the ends,
    undo look-alike swaps inside (@→a, 0→o, 3→e…), then keep only the letters."""
    middle = re.sub(r"^[^a-z]+|[^a-z]+$", "", password.lower())
    return re.sub(r"[^a-z]", "", middle.translate(LEET))


def _is_run(password: str) -> bool:
    """True for 123456789012, abcdefghijkl, 987654321…: each character one step from the last."""
    steps = {ord(b) - ord(a) for a, b in zip(password, password[1:])}
    return len(steps) == 1 and steps <= {1, -1}


def _repeats(text: str) -> bool:
    """True when the text is one short piece over and over: 'abcabcabcabc', 'Ab1!Ab1!Ab1!'."""
    return any(len(text) % n == 0 and text == text[:n] * (len(text) // n) for n in range(1, len(text) // 2 + 1))


def _is_common(lowered: str, core: str) -> bool:
    """A listed password, a common word with extras ('Password123!'), or a common word repeated."""
    if lowered in COMMON_PASSWORDS or core in COMMON_WORDS:
        return True
    return any(len(core) % len(word) == 0 and core == word * (len(core) // len(word)) for word in COMMON_WORDS if core)


def check_password_strength(password: str) -> str:
    """For request models (Pydantic): raises ValueError with the reason, or returns the password."""
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise ValueError(f"must be {MIN_LENGTH} to {MAX_LENGTH} characters")
    lowered = password.lower()
    if _repeats(lowered) or _is_run(lowered):
        raise ValueError("is too easy to guess (a repeat or a run). Try a few unrelated words")
    if _is_common(lowered, _core(password)):
        raise ValueError("is a common password that attackers try first. Try a few unrelated words")
    return password


def _personal_parts(email: str, full_name: str = "", company: str = "") -> set[str]:
    """Bits of who you are that shouldn't be in your password (4+ letters, so 'Dev' doesn't block 'device')."""
    local, _, domain = email.lower().partition("@")
    parts = set(re.split(r"[^a-z]+", local)) | {re.sub(r"[^a-z]", "", local)}
    parts |= set(re.split(r"[^a-z]+", full_name.lower())) | set(re.split(r"[^a-z]+", company.lower()))
    parts.add(domain.split(".")[0])
    return {part for part in parts if len(part) >= 4}


async def is_pwned(password: str) -> bool:
    """Asks Have I Been Pwned (k-anonymity: only 5 hex characters of the SHA-1 are sent).
    If the service can't be reached the password is allowed, and that is logged."""
    digest = hashlib.sha1(password.encode()).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            response = await client.get(f"https://api.pwnedpasswords.com/range/{prefix}", headers={"Add-Padding": "true"})
            response.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("Have I Been Pwned check skipped: %s", exc.__class__.__name__)
        return False
    for line in response.text.splitlines():
        found, _, count = line.partition(":")
        if found == suffix and count.strip() != "0":  # padding lines have a count of 0
            return True
    return False


async def ensure_password_allowed(password: str, email: str, full_name: str = "", company: str = "") -> None:
    """For routes: the checks that need to know who the person is. Raises a 400 AppError."""
    core = _core(password)
    lowered = password.lower()
    for part in _personal_parts(email, full_name, company):
        if part in lowered or part in core:
            raise AppError(400, "PASSWORD_TOO_PERSONAL", "Your password can't contain your name, your email or your company's name.")
    if config.PWNED_PASSWORDS_CHECK and await is_pwned(password):
        raise AppError(400, "PASSWORD_PWNED", "This password has appeared in a data breach. Choose a different one.")
