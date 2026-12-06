"""Security regression tests for the operator dashboard login."""
from unittest.mock import patch

import pytest

from app import create_app
from app.services import dashboard_auth, uploads
from app.services.database import db
import app.routes.ops as ops


@pytest.fixture
def login_client(monkeypatch):
    ops._LOGIN_ATTEMPTS.clear()
    monkeypatch.setattr(ops, "TURNSTILE_SITEKEY", "test-site-key")
    monkeypatch.setattr(ops, "TURNSTILE_SECRET_KEY", "test-secret")
    monkeypatch.setattr(ops, "verify_turnstile", lambda token, remote_ip: token == "valid-token")
    monkeypatch.setattr(ops, "verify_dashboard_password", lambda password: password == "correct-password")
    monkeypatch.setattr(dashboard_auth, "read_password_hash", lambda: "test-password-hash")

    # The app factory normally initializes persistent directories and the DB.
    # Keep this test isolated from the host filesystem.
    with (
        patch.object(db, "create_all"),
        patch.object(uploads, "ensure_upload_dirs"),
        patch.object(uploads, "start_scheduled_cleanup"),
    ):
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-session-secret",
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        })
    client = app.test_client()
    yield client
    ops._LOGIN_ATTEMPTS.clear()


def _csrf_token(client):
    client.get("/ops/login")
    with client.session_transaction() as stored_session:
        return stored_session["ops_login_csrf"]


def _post_login(client, password="correct-password", token="valid-token", csrf=True, headers=None):
    data = {"password": password}
    if token is not None:
        data["cf-turnstile-response"] = token
    if csrf:
        data["csrf_token"] = _csrf_token(client)
    return client.post("/ops/login", data=data, headers=headers or {})


def _session(client):
    with client.session_transaction() as stored_session:
        return dict(stored_session)


def test_login_page_renders_turnstile_and_removes_old_notice(login_client):
    response = login_client.get("/ops/login")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "https://challenges.cloudflare.com/turnstile/v0/api.js" in html
    assert 'data-sitekey="test-site-key"' in html
    assert "Der Zugang ist getrennt vom VPN- und Multimedia-Login." not in html


def test_missing_turnstile_token_is_rejected_and_counted(login_client):
    response = _post_login(login_client, token=None)

    assert response.status_code == 200
    assert "Sicherheitsüberprüfung fehlgeschlagen" in response.get_data(as_text=True)
    assert "ops_authenticated" not in _session(login_client)
    assert len(ops._LOGIN_ATTEMPTS["127.0.0.1"]) == 1


@pytest.mark.parametrize("token", ["invalid-token", "expired-token"])
def test_invalid_or_expired_turnstile_token_is_rejected(login_client, token):
    response = _post_login(login_client, token=token)

    assert response.status_code == 200
    assert "Sicherheitsüberprüfung fehlgeschlagen" in response.get_data(as_text=True)
    assert "ops_authenticated" not in _session(login_client)
    assert len(ops._LOGIN_ATTEMPTS["127.0.0.1"]) == 1


def test_valid_turnstile_and_password_authenticate(login_client, monkeypatch):
    calls = []

    def verify(token, remote_ip):
        calls.append((token, remote_ip))
        return token == "valid-token"

    monkeypatch.setattr(ops, "verify_turnstile", verify)
    response = _post_login(
        login_client,
        headers={"CF-Connecting-IP": "198.51.100.23"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/ops/system")
    assert calls == [("valid-token", "198.51.100.23")]
    assert _session(login_client)["ops_authenticated"] is True
    assert not ops._LOGIN_ATTEMPTS["127.0.0.1"]


def test_five_failed_password_attempts_trigger_429_on_next_attempt(login_client):
    for _ in range(5):
        response = _post_login(login_client, password="wrong-password")
        assert response.status_code == 200
        assert "Anmeldung fehlgeschlagen." in response.get_data(as_text=True)

    limited = _post_login(login_client, password="wrong-password")

    assert limited.status_code == 429
    assert "Zu viele Anmeldeversuche" in limited.get_data(as_text=True)
    assert len(ops._LOGIN_ATTEMPTS["127.0.0.1"]) == 5


def test_csrf_failure_does_not_consume_password_attempt(login_client):
    response = login_client.post(
        "/ops/login",
        data={"password": "correct-password", "cf-turnstile-response": "valid-token"},
    )

    assert response.status_code == 200
    assert "Sitzung ist abgelaufen" in response.get_data(as_text=True)
    assert len(ops._LOGIN_ATTEMPTS["127.0.0.1"]) == 0


def test_partial_turnstile_configuration_fails_closed(login_client, monkeypatch):
    monkeypatch.setattr(ops, "TURNSTILE_SITEKEY", "")

    response = login_client.get("/ops/login")
    html = response.get_data(as_text=True)

    assert response.status_code == 503
    assert "TURNSTILE_SITEKEY und TURNSTILE_SECRET_KEY" in html
    assert "cf-turnstile" not in html


def test_turnstile_can_be_disabled_only_when_both_keys_are_unset(login_client, monkeypatch):
    monkeypatch.setattr(ops, "TURNSTILE_SITEKEY", "")
    monkeypatch.setattr(ops, "TURNSTILE_SECRET_KEY", "")

    response = _post_login(login_client, token=None)

    assert response.status_code == 302
    assert _session(login_client)["ops_authenticated"] is True
