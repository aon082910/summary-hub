"""Web sign-in on the AoN Sign-In Spec 2.1.0 (vendored module in ./aon_signin).

One account. Its name comes from AUTH_USERNAME (default aon0829); it is the admin (S-ACCT-1, S-ACCT-3).
No password ships with the app (S-ACCT-2): the first password is set with a one-time setup code that
is printed to the server log only (S-SETUP-2, S-SETUP-3), and only from a local address (S-SETUP-6).

<data_dir>/auth.json holds the argon2id password hash (`pw_hash`) and the SHA-256 of each session token
(S-SESS-3), never a password or a token. Hashes from Summary-Hub 0.5.x (scrypt, hex `salt` and `hash`)
still work: they are read in the module's `$scrypt$` form and replaced with argon2id at the next
sign-in (S-PASS-2, S-PASS-3).

auth.json also holds `security`: the optional second step (authenticator secret sealed with the key in
<data_dir>/signin.key, backup code hashes) and the single sign-on link. That logic is in aon_signin/one_account.py; here
is only its storage (FileStore) and the password check around it.

`summary-hub reset-password` clears the password, the second step, the SSO link and every session. The
running server notices on its next sign-in page, setup page or health check and prints a new setup code
(S-SETUP-7).
"""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .aon_signin import (
    Limiter,
    SetupBusyError,
    SetupCode,
    check_policy,
    hash_password,
    hash_token,
    limit_key,
    new_token,
    verify,
    verify_dummy,
)
from .aon_signin.passwords import MIN_PASSWORD_LEN
from .aon_signin.one_account import Security, SignIn2
from .aon_signin.seal import Sealer
from .aon_signin.sso import SSO, SSOSettings

DEFAULT_USER = "aon0829"
MIN_PASSWORD = MIN_PASSWORD_LEN     # 12 (S-PASS-4)
SESSION_DAYS = 14                   # at most 30 (S-SESS-4)
SESSION_SECONDS = SESSION_DAYS * 86400
STEP = "step"                       # login(): the password is right and the second step is on
_LEGACY_SCRYPT_LN = 14              # Summary-Hub 0.5.x: scrypt n=2**14, r=8, p=1, 32-byte key, hex


def username() -> str:
    """The account name (S-ACCT-1)."""
    return (os.environ.get("AUTH_USERNAME") or "").strip() or DEFAULT_USER


def log(msg: str) -> None:
    """Sign-in log line with the time (S-LOG-1). Never pass a password, token or cookie here."""
    print(f"{datetime.now().isoformat(timespec='seconds')} auth: {msg}", file=sys.stderr, flush=True)


def announce_code(code: str) -> None:
    """Setup code to the log only (S-SETUP-3); never to a page."""
    log(f"FIRST LOGIN: open the web UI from your local network and enter setup code {code} "
        f"to choose the password for user {username()}")


def legacy_to_phc(salt_hex: str, key_hex: str) -> str:
    """0.5.x hash (hex salt and hex scrypt key) in the module's `$scrypt$` PHC form (S-PASS-2)."""
    b64 = lambda h: base64.b64encode(bytes.fromhex(h)).decode("ascii").rstrip("=")
    return f"$scrypt$ln={_LEGACY_SCRYPT_LN},r=8,p=1${b64(salt_hex)}${b64(key_hex)}"


class ClaimError(Exception):
    """The new password was refused; the setup code stays valid (S-SETUP-9)."""


class FileStore:
    """one_account.Store for the "security" key of auth.json: compare-and-swap under the Auth lock, with a fresh
    read of the file each time, so one code or one backup code works once (S-2FA-1)."""

    def __init__(self, auth: "Auth"):
        self.auth = auth

    def load(self) -> str | None:
        return self.auth._load().get("security")

    def swap(self, old: str | None, new: str | None) -> bool:
        with self.auth._lock:
            data = self.auth._load()
            if data.get("security") != old:
                return False
            if new is None:
                data.pop("security", None)
            else:
                data["security"] = new
            self.auth._save(data)
            return True


@dataclass
class Auth:
    path: Path                                          # <data_dir>/auth.json
    announce: Callable[[str], None] | None = announce_code
    limiter: Limiter = field(default_factory=Limiter)   # 10 failures / 15 minutes (S-RATE-1)
    _lock: threading.RLock = field(default_factory=threading.RLock)
    key_file: Path | None = None                        # signin.key next to auth.json when None
    sso: SSOSettings | None = None
    sso_http: Any = None                                # tests replace the provider requests

    def __post_init__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.setup = SetupCode(self.announce, start=False)
        self.sealer = Sealer(self.key_file or self.path.with_name("signin.key"))
        self.security = Security(FileStore(self), self.sealer, self.user, "Summary-Hub")
        self.two = SignIn2(self.security, self.limiter, SSO(self.sso or SSOSettings(), self.sso_http), log)

    @property
    def user(self) -> str:
        return username()

    # -- storage (one lock around each read-change-write) --
    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save(self, data: dict) -> None:
        now = time.time()
        sessions = data.get("sessions") or {}
        data["sessions"] = {k: v for k, v in sessions.items() if v.get("exp", 0) > now}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        _keep_owner(tmp, self.path)
        tmp.replace(self.path)

    @staticmethod
    def _stored_hash(data: dict) -> str:
        if data.get("pw_hash"):
            return data["pw_hash"]
        if data.get("hash") and data.get("salt"):     # 0.5.x
            try:
                return legacy_to_phc(data["salt"], data["hash"])
            except ValueError:
                return "invalid"                        # never matches; the account still counts as claimed
        return ""

    def has_password(self) -> bool:
        """Read from storage every time, never cached (S-SETUP-7)."""
        return bool(self._stored_hash(self._load()))

    def _put_hash(self, data: dict, pw_hash: str) -> None:
        data["pw_hash"] = pw_hash
        data["user"] = self.user
        data.pop("hash", None)      # 0.5.x keys: without them 0.5.x sees "no password" instead of failing
        data.pop("salt", None)

    # -- first login (S-SETUP-*) --
    def ensure_setup(self) -> None:
        """Print a new setup code if the account has no password and none is waiting."""
        if not self.has_password():
            self.setup.ensure()

    def claim(self, code: str, password: str, password2: str, client: str, local: bool) -> str | None:
        """First login. Returns an error message, or None when the password was set."""
        if self.has_password():
            return "the password is already set; log in instead"
        if not local:
            return "the first login is allowed only from the local network"
        key = limit_key(client, self.user)
        if self.limiter.blocked(key):
            return "too many tries; wait 15 minutes"

        def save():
            if password != password2:
                raise ClaimError("the two passwords are not the same")
            if err := check_policy(password):
                raise ClaimError(err)
            pw_hash = hash_password(password)
            with self._lock:
                data = self._load()
                if self._stored_hash(data):
                    raise ClaimError("the password is already set; log in instead")
                self._put_hash(data, pw_hash)
                data["sessions"] = {}
                self._save(data)

        try:
            ok = self.setup.use(code, save)
        except ClaimError as e:
            return str(e)
        except SetupBusyError:
            return "another first login is running; try again in a moment"
        if not ok:
            self.limiter.fail(key)
            log(f"setup failed user={self.user} client={client} reason=wrong setup code")
            self.ensure_setup()
            return "wrong setup code (it is printed in the server log)"
        self.limiter.success(key)
        log(f"password set user={self.user} client={client}")
        return None

    # -- sign-in (S-PASS-3, S-PASS-5, S-RATE-*) --
    def login(self, user: str, password: str, client: str) -> tuple[str | None, str]:
        """Returns (session token, "") or (None, message). The message never says whether the user exists.
        With the second step on, a right password returns (None, STEP) and makes no session: the try stays
        counted until the code is right (S-2FA-5); call self.two.begin_step next."""
        name = user.strip()
        key = limit_key(client, name)
        if self.limiter.blocked(key):
            log(f"login refused user={name!r} client={client} reason=rate limit")
            return None, "too many tries; wait 15 minutes"
        stored = self._stored_hash(self._load())
        if name.lower() != self.user.lower() or not stored:
            verify_dummy(password)
            ok, rehash = False, False
            reason = "unknown user" if stored else "no password set"
        else:
            ok, rehash = verify(password, stored)
            reason = "wrong password"
        if not ok:
            self.limiter.fail(key)
            log(f"login failed user={name!r} client={client} reason={reason}")
            return None, "wrong user or password"
        if rehash:
            new_hash = hash_password(password)
            with self._lock:
                data = self._load()
                if self._stored_hash(data) == stored:
                    self._put_hash(data, new_hash)
                    self._save(data)
            log(f"password hash upgraded to argon2id user={self.user}")
        if self.security.is_on():
            return None, STEP
        self.limiter.success(key)
        log(f"login ok user={self.user} client={client}")
        return self.make_session(), ""

    def confirm_owner(self, client: str, password: str, code: str, backup_ok: bool = True) -> str | None:
        """Password plus a current code (or a backup code when backup_ok) for a change to the second step or
        the SSO link. Returns an error message, or None when both are right. Wrong tries count in the limiter."""
        key = limit_key(client, self.user)
        if self.limiter.blocked(key):
            return "too many tries; wait 15 minutes"
        stored = self._stored_hash(self._load())
        if not stored or not verify(password, stored)[0]:
            self.limiter.fail(key)
            log(f"security change refused user={self.user} client={client} reason=wrong password")
            return "the password is wrong"
        if self.security.is_on():
            kind = self.security.check(code, backup_ok=backup_ok)
            if not kind:
                self.limiter.fail(key)
                log(f"security change refused user={self.user} client={client} reason=wrong code")
                return ("that code is not right" if backup_ok
                        else "that authenticator code is not right (a backup code does not work here)")
            if kind == "backup code":
                log(f"backup code used user={self.user} client={client}")
        return None

    def change_password(self, old: str, new: str, keep_token: str | None = None) -> str | None:
        """Ends every other session of the account (S-SESS-4)."""
        stored = self._stored_hash(self._load())
        if not stored or not verify(old, stored)[0]:
            return "the current password is wrong"
        if err := check_policy(new):
            return err
        new_hash = hash_password(new)
        keep = hash_token(keep_token) if keep_token else None
        with self._lock:
            data = self._load()
            self._put_hash(data, new_hash)
            data["sessions"] = {k: v for k, v in (data.get("sessions") or {}).items() if k == keep}
            self._save(data)
        log(f"password changed user={self.user}")
        return None

    def reset(self) -> None:
        """Forget the password, the second step and the SSO link, and end every session (CLI only, S-SETUP-7)."""
        with self._lock:
            data = self._load()
            for k in ("pw_hash", "hash", "salt", "security"):
                data.pop(k, None)
            data["sessions"] = {}
            self._save(data)

    # -- sessions (S-SESS-1..6) --
    def make_session(self, method: str = "password") -> str:
        """New random token at each sign-in (S-SESS-5); only its SHA-256 is stored (S-SESS-3). method says how
        it was made (password or sso): only a password session may link single sign-on (S-OIDC-8)."""
        token = new_token()
        now = int(time.time())
        with self._lock:
            data = self._load()
            data.setdefault("sessions", {})[hash_token(token)] = {"created": now, "exp": now + SESSION_SECONDS,
                                                                  "method": method}
            self._save(data)
        return token

    def check_session(self, token: str | None) -> bool:
        return self.session_method(token) is not None

    def session_method(self, token: str | None) -> str | None:
        """How a valid session was made ("password" or "sso"), or None when the cookie is not a valid session.
        Sessions from 0.6.x and older have no method: they were made by a password."""
        if not token or len(token) > 200:
            return None
        data = self._load()
        if not self._stored_hash(data):
            return None
        s = (data.get("sessions") or {}).get(hash_token(token))
        if not s or s.get("exp", 0) <= time.time():
            return None
        return s.get("method") or "password"

    def end_session(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            data = self._load()
            if (data.get("sessions") or {}).pop(hash_token(token), None) is not None:
                self._save(data)


def _keep_owner(tmp: Path, target: Path) -> None:
    """`docker exec ... reset-password` runs as root: give the new file the owner of the old one (or
    PUID:PGID), so the server, running as PUID, can still read it."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    try:
        st = target.stat()
        uid, gid = st.st_uid, st.st_gid
    except FileNotFoundError:
        try:
            uid, gid = int(os.environ["PUID"]), int(os.environ["PGID"])
        except (KeyError, ValueError):
            return
    try:
        os.chown(tmp, uid, gid)
    except OSError:
        pass
