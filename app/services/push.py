import json
import os

from app.config import BASE_DIR, VAPID_PRIVATE_KEY, VAPID_CLAIM_EMAIL

PUSH_SUBSCRIPTIONS_FILE = os.path.abspath(os.path.join(BASE_DIR, 'push_subscriptions.json'))


def load_push_subscriptions():
    if os.path.exists(PUSH_SUBSCRIPTIONS_FILE):
        try:
            with open(PUSH_SUBSCRIPTIONS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return []
    return []


def save_push_subscriptions(subscriptions):
    try:
        with open(PUSH_SUBSCRIPTIONS_FILE, 'w', encoding='utf-8') as f:
            json.dump(subscriptions, f, indent=2)
    except Exception:
        pass


def send_web_push_notifications(title, message, target_url="/download"):
    try:
        from pywebpush import webpush, WebPushException
    except ImportError as e:
        print(f"[Push Fehler] {e}", flush=True)
        return

    subscriptions = load_push_subscriptions()
    if not subscriptions:
        return

    priv_key = VAPID_PRIVATE_KEY
    if not os.path.isabs(priv_key):
        priv_key = os.path.join(BASE_DIR, priv_key)

    if not os.path.exists(priv_key):
        return

    payload = json.dumps({
        "title": title,
        "body": message,
        "url": target_url
    })

    remaining_subscriptions = []
    has_changes = False

    for sub in subscriptions:
        try:
            webpush(
                subscription_info=sub,
                data=payload,
                vapid_private_key=priv_key,
                vapid_claims={"sub": VAPID_CLAIM_EMAIL}
            )
            remaining_subscriptions.append(sub)
        except WebPushException as ex:
            if ex.response is not None and ex.response.status_code in (404, 410):
                has_changes = True
            else:
                remaining_subscriptions.append(sub)
        except Exception:
            remaining_subscriptions.append(sub)

    if has_changes:
        save_push_subscriptions(remaining_subscriptions)
