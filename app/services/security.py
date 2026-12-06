import requests

from app.config import TURNSTILE_SECRET_KEY


def verify_turnstile(token, remote_ip):
    """Verify a Cloudflare Turnstile token (always passes if no secret is set)."""
    if not TURNSTILE_SECRET_KEY:
        return True
    try:
        res = requests.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={
                "secret": TURNSTILE_SECRET_KEY,
                "response": token,
                "remoteip": remote_ip
            },
            timeout=5
        )
        outcome = res.json()
        return outcome.get("success", False)
    except Exception as e:
        print(f"[Turnstile Fehler] {e}", flush=True)
        return False
