"""Who's using the config page, and who may.

Cloudflare Access is the gate: only emails it allows reach the server at all.
The page's People list decides the rest. You (OWNER_EMAIL) and admins get
everything; a guest gets only the Characters tab, to make heads of their own
(up to GUEST_CHARACTERS) and put them on the stage. Adding or removing someone
there updates Cloudflare's policy too, with CLOUDFLARE_API_TOKEN.

Settings, in server/.env:
    OWNER_EMAIL=you@example.com        always an admin; can't be removed
    CF_ACCESS_TEAM=yourteam            from yourteam.cloudflareaccess.com
    CF_ACCESS_APP_DOMAIN=robohead.example.com   the page's Access application
    CLOUDFLARE_API_TOKEN=...           Account > Access: Apps and Policies > Edit
    CF_ACCOUNT_ID=...                  the account (the tunnel's credentials file has it as AccountTag)
    CF_ACCESS_AUD=...                  optional: the app's AUD tag, found with the token otherwise

Until OWNER_EMAIL, CF_ACCESS_TEAM and the AUD tag are known, everyone who gets
in is an admin, as before.

Who a request is comes from the Cf-Access-Jwt-Assertion header Cloudflare adds,
checked against the team's signing keys and this app's AUD tag. A request with
no such header came from the LAN or this machine, not through the tunnel: it's
treated as an admin, as before.
"""

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import jwt

log = logging.getLogger("robo-stub")

API = "https://api.cloudflare.com/client/v4"
# The Access policy this page manages: a reusable one, attached to the page's app
# next to its own (yours stays as it is). Keep SSH and anything else that isn't
# this page in Access apps of their own, or invited people get in there too.
POLICY = "Medusa people (from the config page)"
GUEST_CHARACTERS = 2
ROLES = ("admin", "guest")
EMAIL = re.compile(r"^[^@\s]{1,100}@[^@\s]{1,100}\.[^@\s]{2,}$")


class Cloudflare:
    """Just enough of the Cloudflare API to keep one Access policy's emails in step."""

    def __init__(self, token: str, domain: str, account: str = "", owner: str = ""):
        self.token, self.domain, self._account, self._app = token, domain, account, None
        self.owner = owner

    def _call(self, method: str, path: str, body: dict | None = None):
        req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as res:
                data = json.load(res)
        except urllib.error.HTTPError as e:
            try:
                data = json.load(e)
            except ValueError:
                raise ValueError(f"Cloudflare said {e.code}") from None
        if not data.get("success"):
            errors = "; ".join(str(err.get("message", err)) for err in data.get("errors", [])) or "failed"
            raise ValueError(f"Cloudflare: {errors}")
        return data.get("result")

    def account(self) -> str:
        if not self._account:
            accounts = self._call("GET", "/accounts")
            if not accounts:
                raise ValueError("Cloudflare: the token can't see any account")
            self._account = accounts[0]["id"]
        return self._account

    def app(self, fresh: bool = False) -> dict:
        """The page's Access app; `fresh` asks Cloudflare again (it may have been remade)."""
        if not self._app or fresh:
            apps = self._call("GET", f"/accounts/{self.account()}/access/apps") or []
            self._app = next((a for a in apps if self.domain in (a.get("domain"), *a.get("self_hosted_domains", []))),
                             None)
            if not self._app:
                raise ValueError(f"Cloudflare: no Access application for {self.domain}")
        return self._app

    def policy(self) -> str:
        """Our reusable policy's ID, made and attached to the app (next to its own
        policies) the first time."""
        base = f"/accounts/{self.account()}/access"
        mine = next((p for p in self._call("GET", f"{base}/policies?per_page=100") or [] if p.get("name") == POLICY),
                    None)
        if not mine:
            # Cloudflare won't have a policy that lets nobody in: it starts with whoever's first.
            mine = self._call("POST", f"{base}/policies", {"name": POLICY, "decision": "allow",
                                                           "include": [{"email": {"email": self.owner}}]})
        app = self._call("GET", f"{base}/apps/{self.app()['id']}")
        attached = app.get("policies", [])
        if not any(p["id"] == mine["id"] for p in attached):
            body = {k: v for k, v in app.items() if k not in ("id", "aud", "uid", "created_at", "updated_at")}
            body["policies"] = ([{"id": p["id"], "precedence": p["precedence"]} for p in attached]
                                + [{"id": mine["id"], "precedence": max((p["precedence"] for p in attached), default=0) + 1}])
            self._call("PUT", f"{base}/apps/{app['id']}", body)
            log.info("Cloudflare: added the %r policy to the %s app", POLICY, self.domain)
        return mine["id"]

    def sync(self, emails: list[str]):
        """Our policy lets in exactly `emails`, and the owner (it can't be empty)."""
        everyone = sorted(set(emails) | {self.owner})
        self._call("PUT", f"/accounts/{self.account()}/access/policies/{self.policy()}",
                   {"name": POLICY, "decision": "allow", "include": [{"email": {"email": e}} for e in everyone]})

    def revoke(self, email: str):
        """Ends their current login now, not when the session runs out."""
        self._call("POST", f"/accounts/{self.account()}/access/organizations/revoke_user", {"email": email})


class Access:
    """Who's who: the People list (people.json, gitignored: it's emails) and
    how to tell who a request is from."""

    def __init__(self, base: Path):
        self.file = base / "people.json"
        # email -> {"role": "admin" | "guest"}
        self.people: dict[str, dict] = json.loads(self.file.read_text(encoding="utf-8")) \
            if self.file.exists() else {}
        self.owner = os.getenv("OWNER_EMAIL", "").strip().lower()
        self.team = os.getenv("CF_ACCESS_TEAM", "").strip()
        token, domain = os.getenv("CLOUDFLARE_API_TOKEN", "").strip(), os.getenv("CF_ACCESS_APP_DOMAIN", "").strip()
        self.cloudflare = Cloudflare(token, domain, os.getenv("CF_ACCOUNT_ID", "").strip(), self.owner) \
            if token and domain and self.owner else None
        self._aud = os.getenv("CF_ACCESS_AUD", "").strip()
        self._keys = jwt.PyJWKClient(f"https://{self.team}.cloudflareaccess.com/cdn-cgi/access/certs",
                                     cache_keys=True) if self.team else None
        self._lock = threading.Lock()
        self._retry_at = 0.0
        # Looked up again when a login's audience doesn't match (at most once a minute):
        # a remade Access app has a new tag, and the old one refused everyone until a restart.
        self._aud_fixed = bool(self._aud)
        self._refresh_at = 0.0
        # Refusals are logged at most once a minute: a page polling with a bad
        # login wrote 15,000 lines in an hour and a half.
        self._refused_at, self._refused_quiet = 0.0, 0

    def aud(self) -> str:
        with self._lock:
            # Asked on every request: after a failed lookup, wait a minute before the next.
            if not self._aud and self.cloudflare and time.monotonic() >= self._retry_at:
                try:
                    self._aud = self.cloudflare.app()["aud"]
                except Exception as e:
                    self._retry_at = time.monotonic() + 60
                    log.warning("couldn't look up the Access app's AUD tag (%s); trying again in a minute", e)
            return self._aud

    def _refresh_aud(self) -> bool:
        """Whether a fresh look at the Access app gave a new AUD tag."""
        with self._lock:
            if self._aud_fixed or not self.cloudflare or time.monotonic() < self._refresh_at:
                return False
            self._refresh_at = time.monotonic() + 60
            old = self._aud
            try:
                self._aud = self.cloudflare.app(fresh=True)["aud"]
            except Exception as e:
                log.warning("couldn't look up the Access app's AUD tag again (%s)", e)
                return False
        if self._aud != old:
            log.info("the Access app's AUD tag changed (the app was remade?); using the new one")
        return self._aud != old

    def _refuse(self, why: Exception) -> None:
        now = time.monotonic()
        if now - self._refused_at < 60:
            self._refused_quiet += 1
            return None
        more = f"; {self._refused_quiet} more in the last minute" if self._refused_quiet else ""
        self._refused_at, self._refused_quiet = now, 0
        log.warning("refused a Cloudflare login that didn't check out (%s%s)", why, more)
        return None

    def enabled(self) -> bool:
        return bool(self.owner and self._keys and self.aud())

    def email(self, headers) -> str | None:
        """The verified email of whoever sent `headers`; "" for no Cloudflare
        login (from the LAN or this machine); None if it doesn't check out."""
        token = headers.get("Cf-Access-Jwt-Assertion")
        if not token or not self.enabled():
            return ""  # until it's set up, nobody is told apart (everyone's an admin)
        for attempt in range(2):
            try:
                key = self._keys.get_signing_key_from_jwt(token).key
                claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.aud(),
                                    issuer=f"https://{self.team}.cloudflareaccess.com")
                break
            except jwt.InvalidAudienceError as e:
                if attempt or not self._refresh_aud():
                    return self._refuse(e)
            except Exception as e:
                return self._refuse(e)
        return str(claims.get("email", "")).lower() or None

    def role(self, email: str | None) -> str | None:
        """"admin", "guest", or None (no way in)."""
        if not self.enabled() or email == "":
            return "admin"
        if not email:
            return None
        if email == self.owner:
            return "admin"
        return (self.people.get(email) or {}).get("role")

    def listing(self) -> list[dict]:
        """For the People section: the owner first, then everyone else."""
        others = [{"email": e, "role": p["role"]} for e, p in sorted(self.people.items())]
        return ([{"email": self.owner, "role": "admin", "owner": True}] if self.owner else []) + others

    def set(self, email: str, role: str):
        email = email.strip().lower()
        if not EMAIL.match(email):
            raise ValueError("that doesn't look like an email address")
        if role not in ROLES:
            raise ValueError("role: admin or guest")
        if email == self.owner:
            raise ValueError("that's the owner: always an admin")
        self._change({**self.people, email: {"role": role}})
        log.info("%s can now use the page as %s", email, "an admin" if role == "admin" else "a guest")

    def remove(self, email: str):
        email = email.strip().lower()
        if email not in self.people:
            raise ValueError("they aren't on the list")
        self._change({k: v for k, v in self.people.items() if k != email})
        if self.cloudflare:
            try:
                self.cloudflare.revoke(email)
            except Exception as e:
                log.warning("couldn't end %s's login now (%s); it ends when their session does", email, e)
        log.info("%s can no longer use the page", email)

    def _change(self, people: dict):
        """Cloudflare's policy first: if that fails, nothing changes here either."""
        with self._lock:
            if self.cloudflare:
                self.cloudflare.sync(list(people))
            self.people = people
            self.file.write_text(json.dumps(people, indent=2) + "\n", encoding="utf-8")
