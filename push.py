"""Dugout web push (VAPID). Payloads carry only team · task · kind — never code or titles."""
import base64
import json
import os
import tomllib

from scorebook import HOME, connect, log_event

SECRETS = HOME / ".secrets"


def vapid():
    """Return (private key path, public key b64url). Generated once, kept in .secrets/ (0600)."""
    from py_vapid import Vapid
    from cryptography.hazmat.primitives import serialization
    SECRETS.mkdir(mode=0o700, exist_ok=True)
    pem = SECRETS / "vapid_private.pem"
    if not pem.exists():
        v = Vapid()
        v.generate_keys()
        v.save_key(str(pem))
        os.chmod(pem, 0o600)
    v = Vapid.from_file(str(pem))
    raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return str(pem), base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _claim():
    with open(HOME / "board.toml", "rb") as f:
        return (tomllib.load(f).get("dugout") or {}).get("vapid_sub", "mailto:dugout@vccpm.example.com")


def send_all(payload):
    from pywebpush import WebPushException, webpush
    pem, _ = vapid()
    with connect() as con:
        subs = [dict(r) for r in con.execute("select id, json from push_subs")]
    sent = 0
    for row in subs:
        try:
            webpush(json.loads(row["json"]), json.dumps(payload), vapid_private_key=pem,
                    vapid_claims={"sub": _claim()}, ttl=6 * 3600, timeout=20)
            sent += 1
            log_event(payload.get("team"), payload.get("task"), "dugout", None, "push_sent", payload.get("title", "")[:120])
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            if code in (404, 410):                      # phone unsubscribed / app removed
                with connect() as con:
                    con.execute("delete from push_subs where id=?", (row["id"],))
            log_event(payload.get("team"), payload.get("task"), "dugout", None, "push_error", f"{code}: {e}"[:300])
        except Exception as e:      # network etc. — record it instead of losing it silently
            log_event(payload.get("team"), payload.get("task"), "dugout", None, "push_error", f"{type(e).__name__}: {e}"[:300])
    return sent
