"""Web login: one user (aon0829). The password is chosen at the first login.

First login ("claim") needs all three:
- the request comes from a LAN or loopback address,
- the one-time setup code printed in the server log at start,
- a new password (at least MIN_PASSWORD characters).

The password hash (scrypt) and the session secret live in <data_dir>/auth.json, never in the repo.
`summary-hub reset-password` clears the hash, so the first-login flow starts again.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

USER = "aon0829"
MIN_PASSWORD = 10
SESSION_HOURS = 24 * 14
MAX_FAILS = 5
LOCK_SECONDS = 300
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


def is_lan(host: str | None) -> bool:
    """True for private, loopback and link-local addresses (IPv4 and IPv6)."""
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT, dklen=32).hex()


@dataclass
class Auth:
    path: Path                                 # <data_dir>/auth.json
    setup_code: str | None = None
    _fails: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = self._load()
        if not data.get("secret"):
            data["secret"] = secrets.token_hex(32)
            data.setdefault("epoch", 1)
            self._save(data)
        if not self.has_password():
            self.setup_code = secrets.token_urlsafe(9)

    # -- storage --
    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.path)

    def has_password(self) -> bool:
        return bool(self._load().get("hash"))

    # -- password --
    def claim(self, code: str, password: str, client: str | None) -> str | None:
        """First login. Returns an error message, or None when the password was set."""
        if self.has_password():
            return "the password is already set; log in instead"
        if not is_lan(client):
            return "the first login is allowed only from the local network"
        if not self.setup_code or not hmac.compare_digest(code.strip(), self.setup_code):
            self._fail(client)
            return "wrong setup code (it is printed in the server log)"
        if err := self._weak(password):
            return err
        self._set_password(password)
        self.setup_code = None
        return None

    def change_password(self, old: str, new: str) -> str | None:
        if not self.check_password(old):
            return "the current password is wrong"
        if err := self._weak(new):
            return err
        self._set_password(new)
        return None

    @staticmethod
    def _weak(password: str) -> str | None:
        if len(password) < MIN_PASSWORD:
            return f"use at least {MIN_PASSWORD} characters"
        return None

    def _set_password(self, password: str) -> None:
        data = self._load()
        salt = secrets.token_bytes(16)
        data.update(user=USER, salt=salt.hex(), hash=_hash(password, salt), epoch=int(data.get("epoch", 1)) + 1)
        self._save(data)          # a new epoch ends every old session

    def check_password(self, password: str) -> bool:
        data = self._load()
        if not data.get("hash"):
            return False
        return hmac.compare_digest(_hash(password, bytes.fromhex(data["salt"])), data["hash"])

    def reset(self) -> None:
        """Forget the password (CLI only). The next start prints a new setup code."""
        data = self._load()
        for k in ("hash", "salt"):
            data.pop(k, None)
        data["epoch"] = int(data.get("epoch", 1)) + 1
        self._save(data)
        self.setup_code = secrets.token_urlsafe(9)

    # -- login throttle --
    def locked(self, client: str | None) -> bool:
        with self._lock:
            fails, until = self._fails.get(client or "?", (0, 0.0))
            return until > time.time()

    def _fail(self, client: str | None) -> None:
        with self._lock:
            fails, _ = self._fails.get(client or "?", (0, 0.0))
            fails += 1
            self._fails[client or "?"] = (fails, time.time() + LOCK_SECONDS if fails >= MAX_FAILS else 0.0)

    def login(self, user: str, password: str, client: str | None) -> str | None:
        """Returns a session token, or None."""
        if self.locked(client):
            return None
        if user.strip() == USER and self.check_password(password):
            with self._lock:
                self._fails.pop(client or "?", None)
            return self.make_session()
        self._fail(client)
        return None

    # -- sessions (signed cookie: user|expiry|epoch|mac) --
    def make_session(self) -> str:
        data = self._load()
        body = f"{USER}|{int(time.time()) + SESSION_HOURS * 3600}|{data.get('epoch', 1)}"
        mac = hmac.new(bytes.fromhex(data["secret"]), body.encode(), hashlib.sha256).hexdigest()
        return f"{body}|{mac}"

    def check_session(self, token: str | None) -> bool:
        if not token or token.count("|") != 3:
            return False
        data = self._load()
        if not data.get("hash"):
            return False
        body, mac = token.rsplit("|", 1)
        want = hmac.new(bytes.fromhex(data["secret"]), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, want):
            return False
        user, expiry, epoch = body.split("|")
        return user == USER and int(expiry) > time.time() and int(epoch) == int(data.get("epoch", 1))
