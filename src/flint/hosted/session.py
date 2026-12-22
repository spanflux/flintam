"""Signing in: an email code, then the session kept in the OS keychain.
For CI, a per-system token in the FLINT_TOKEN environment variable instead."""

from __future__ import annotations

import json
import os
import time
import urllib.parse

from flint.hosted.client import Hosted, HostedError

SERVICE = "flintam"
ACCOUNT = "session"


class SignInExpired(HostedError):
    """The saved sign-in can't be renewed: run flint login again."""


def _keyring():
    try:
        import keyring
    except ImportError:
        raise HostedError("signing in needs the keyring package: pip install 'flint-am[hosted]'") from None
    return keyring


def send_code(hosted: Hosted, email: str) -> None:
    hosted.request("POST", "/auth/v1/otp", {"email": email, "create_user": True}, signed=False)


def verify(hosted: Hosted, email: str, code: str) -> dict:
    """Sign in with the code from the email, or with the sign-in link itself
    (copied, not clicked: clicking it uses it up)."""
    code = code.strip()
    if code.startswith(("http://", "https://")):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(code).query)
        token, kind = q.get("token", [""])[0], q.get("type", ["magiclink"])[0]
        if not token or kind not in ("magiclink", "signup", "email", "invite"):
            raise HostedError("that link isn't a FlintAM sign-in link")
        body = {"type": kind, "token_hash": token}
    else:
        body = {"type": "email", "email": email, "token": code}
    return _session(hosted.request("POST", "/auth/v1/verify", body, signed=False))


def _session(out) -> dict:
    if not isinstance(out, dict) or not out.get("access_token") or not out.get("refresh_token"):
        raise HostedError("sign-in failed")
    return {"access": out["access_token"], "refresh": out["refresh_token"],
            "expires": int(time.time()) + int(out.get("expires_in", 3600))}


def save(session: dict) -> None:
    _keyring().set_password(SERVICE, ACCOUNT, json.dumps(session))


def forget() -> None:
    kr = _keyring()
    try:
        kr.delete_password(SERVICE, ACCOUNT)
    except Exception:  # nothing stored
        pass


def load(hosted: Hosted) -> Hosted | None:
    """`hosted` with a fresh session, or None when not signed in."""
    try:
        raw = _keyring().get_password(SERVICE, ACCOUNT)
    except HostedError:
        return None
    except Exception as e:  # a keychain that can't be read (locked, refused, no backend): signed out
        if type(e).__module__.split(".")[0] != "keyring":
            raise
        return None
    if not raw:
        return None
    try:
        s = json.loads(raw)
        if not isinstance(s.get("access"), str) or not isinstance(s.get("refresh"), str):
            return None
        expires = float(s["expires"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None  # not a session this Flint wrote: as if signed out
    if expires - 60 < time.time():
        try:
            out = hosted.request("POST", "/auth/v1/token", {"refresh_token": s["refresh"]},
                                 query={"grant_type": "refresh_token"}, signed=False)
        except HostedError as e:
            if "refresh token" in str(e).lower():
                raise SignInExpired(str(e)) from None
            raise
        s = _session(out)
        save(s)
    hosted.access = s["access"]
    return hosted


def ci_token() -> str | None:
    t = os.environ.get("FLINT_TOKEN", "").strip()
    return t or None
