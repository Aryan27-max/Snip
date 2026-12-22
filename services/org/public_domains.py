"""Free email providers. Nobody can start a company with them (PRD FR-T2): a company is identified by its
own email domain, and anyone can get an address at gmail.com.

The list covers the big providers and the ones common in India. It's checked against the exact domain,
so subdomains of a company (mail.acme.in) are fine.
"""

PUBLIC_EMAIL_DOMAINS = frozenset(
    {
        # Google, Microsoft, Yahoo, Apple
        "gmail.com", "googlemail.com",
        "outlook.com", "outlook.in", "hotmail.com", "hotmail.co.in", "live.com", "live.in", "msn.com",
        "yahoo.com", "yahoo.co.in", "yahoo.in", "ymail.com", "rocketmail.com",
        "icloud.com", "me.com", "mac.com",
        # Other big free providers
        "aol.com", "proton.me", "protonmail.com", "pm.me", "zoho.com", "zohomail.in", "zohomail.com",
        "gmx.com", "gmx.net", "mail.com", "yandex.com", "yandex.ru", "tutanota.com", "tuta.io", "fastmail.com",
        "hey.com", "qq.com", "163.com", "126.com",
        # India
        "rediffmail.com", "rediff.com", "sify.com", "indiatimes.com",
    }
)


def email_domain(email: str) -> str:
    """riya@Acme.in → acme.in"""
    return email.strip().lower().rpartition("@")[2]


def is_public_domain(domain: str) -> bool:
    return domain.strip().lower() in PUBLIC_EMAIL_DOMAINS
