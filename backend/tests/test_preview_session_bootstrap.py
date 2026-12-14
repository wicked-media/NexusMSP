"""Preview sign-in handoff tests.

The handoff exists because the preview proxy can drop the ``/auth/callback``
query string. These tests pin what makes that acceptable: the route is inert
unless a non-production runtime opts in *and* the peer it reports is loopback
(a topology check, not caller authentication), it never creates or elevates an
account, the session it issues is an ordinary generation-bound Nexus token, and
the response is never cached.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET", "test-only-secret-that-is-long-and-random-enough")
os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "nexusops-tests")

from app import auth as auth_module  # noqa: E402
from app.auth import get_current_user  # noqa: E402
from app.routers import audit_trail  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402
from app.routers import preview_session  # noqa: E402
from app.services import activity as activity_module  # noqa: E402
from test_studio_fleet import _mounted_operation  # noqa: E402

PREVIEW_PATH = "/api/auth/preview-session"
PREVIEW_EMAIL = "avery@nexus.preview"
ACCOUNT = {
    "id": "user-preview",
    "name": "Avery Chen",
    "email": PREVIEW_EMAIL,
    "role": "admin",
    "session_version": 3,
    "status": "active",
}


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_args):
        return self

    async def to_list(self, limit):
        return self.rows[:limit]


class _Collection:
    def __init__(self, rows=None):
        self.rows = [dict(row) for row in (rows or [])]

    async def find_one(self, query=None, projection=None):
        for row in self.rows:
            if all(row.get(key) == value for key, value in (query or {}).items()):
                return dict(row)
        return None

    async def insert_one(self, row):
        self.rows.append(dict(row))

    def find(self, query=None, projection=None):
        return _Cursor([
            dict(row) for row in self.rows
            if all(row.get(key) == value for key, value in (query or {}).items())
        ])


@pytest.fixture
def database(monkeypatch):
    fake = types.SimpleNamespace(
        users=_Collection([ACCOUNT]),
        activity_logs=_Collection(),
        device_events=_Collection(),
    )
    monkeypatch.setattr(preview_session, "db", fake)
    # The canonical token resolver and the /auth/me route read accounts through
    # app.auth's own binding, so both must see the same preview database.
    monkeypatch.setattr(auth_module, "db", fake)
    # log_activity writes through its own binding as well.
    monkeypatch.setattr(activity_module, "db", fake)
    monkeypatch.setenv("NEXUS_PREVIEW_BOOTSTRAP", "1")
    monkeypatch.setenv("NEXUS_PREVIEW_EMAIL", PREVIEW_EMAIL)
    monkeypatch.delenv("APP_ENV", raising=False)
    return fake


def _request(host: str = "127.0.0.1", headers=()) -> Request:
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": PREVIEW_PATH,
        "raw_path": PREVIEW_PATH.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in headers
        ],
        "client": (host, 52814),
        "server": ("127.0.0.1", 8000),
    })


def _body(response) -> dict:
    return json.loads(response.body)


# ============== MOUNTING AND MARKERS ==============

def test_the_handoff_route_is_mounted_but_deliberately_marker_less():
    route = _mounted_operation("POST", PREVIEW_PATH)
    assert route is not None, f"POST {PREVIEW_PATH} is not mounted"
    assert route.endpoint is preview_session.issue_preview_session, "shadowed by another route"
    dependency_calls = [dependency.call for dependency in route.dependant.dependencies]
    # The route takes no browser credential by design: its gate is the runtime
    # flag, the non-production check and the loopback peer. The pilot matrix
    # records it in the manual-review triage table for exactly this reason.
    assert get_current_user not in dependency_calls


# ============== GATES ==============

def test_without_the_opt_in_the_route_looks_absent(database, monkeypatch):
    monkeypatch.delenv("NEXUS_PREVIEW_BOOTSTRAP")
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(preview_session.issue_preview_session(_request()))
    assert excinfo.value.status_code == 404


def test_a_production_runtime_refuses_even_with_the_flag_set(database, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(preview_session.issue_preview_session(_request()))
    assert excinfo.value.status_code == 404


def test_the_peer_check_ignores_the_forwarded_header(database):
    request = _request(host="203.0.113.10", headers=(("x-forwarded-for", "127.0.0.1"),))
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(preview_session.issue_preview_session(request))
    assert excinfo.value.status_code == 403


def test_the_mapped_ipv6_loopback_peer_is_accepted(database):
    response = asyncio.run(preview_session.issue_preview_session(_request(host="::ffff:127.0.0.1")))
    assert "token" in _body(response)


def test_an_unknown_preview_account_is_a_conflict_and_is_never_created(database, monkeypatch):
    monkeypatch.setenv("NEXUS_PREVIEW_EMAIL", "nobody@nexus.preview")
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(preview_session.issue_preview_session(_request()))
    assert excinfo.value.status_code == 409
    assert [row["email"] for row in database.users.rows] == [PREVIEW_EMAIL]


def test_a_disabled_preview_account_is_refused(database):
    database.users.rows[0]["status"] = "disabled"
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(preview_session.issue_preview_session(_request()))
    assert excinfo.value.status_code == 409


def test_an_unconfigured_preview_account_is_a_conflict(database, monkeypatch):
    monkeypatch.delenv("NEXUS_PREVIEW_EMAIL")
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(preview_session.issue_preview_session(_request()))
    assert excinfo.value.status_code == 409


# ============== THE ISSUED SESSION ==============

def test_the_issued_session_is_a_normal_token_for_the_configured_account(database):
    response = asyncio.run(preview_session.issue_preview_session(_request()))
    assert set(_body(response)) == {"token"}
    assert response.headers["cache-control"] == "no-store"

    token = _body(response)["token"]
    user = asyncio.run(auth_module.get_active_user_from_token(token))
    assert user["id"] == ACCOUNT["id"]
    me = asyncio.run(auth_router.get_me(current_user=user))
    assert me["email"] == PREVIEW_EMAIL
    # No credential is echoed outside the single token field, and no other
    # account field is minted or changed by the handoff.
    assert database.users.rows[0]["session_version"] == ACCOUNT["session_version"]


def test_issuance_is_recorded_for_review(database):
    asyncio.run(preview_session.issue_preview_session(_request()))
    assert [row["action"] for row in database.activity_logs.rows] == ["auth.preview_session_issued"]
    entry = database.activity_logs.rows[0]
    assert entry["user_id"] == ACCOUNT["id"]
    assert entry["entity_id"] == PREVIEW_EMAIL


def test_the_issued_entry_is_visible_in_the_admin_audit_trail(database, monkeypatch):
    asyncio.run(preview_session.issue_preview_session(_request()))
    monkeypatch.setattr(audit_trail, "db", database)

    events = asyncio.run(audit_trail.get_events(
        category=None,
        severity=None,
        user=None,
        search="auth.preview_session_issued",
        days=30,
        limit=500,
        current_user={"id": ACCOUNT["id"], "role": "admin", "email": PREVIEW_EMAIL},
    ))

    assert len(events) == 1
    event = events[0]
    assert event["action"] == "auth.preview_session_issued"
    assert event["category"] == "auth"
    assert event["severity"] == "info"
    assert event["user"] == ACCOUNT["name"]
    assert event["target"] == PREVIEW_EMAIL
    assert event["ip_address"] == "127.0.0.1"
    assert event["source"] == "activity_log"


def test_an_audit_outage_does_not_break_the_handoff(database, monkeypatch, caplog):
    async def explode(*_args, **_kwargs):
        raise RuntimeError("activity storage unavailable")

    monkeypatch.setattr(database.activity_logs, "insert_one", explode)
    response = asyncio.run(preview_session.issue_preview_session(_request()))
    assert "token" in _body(response)
    # The handoff survives a storage outage, but the outage is not silent and
    # names the evidence that was lost at operator-visible severity.
    warnings = [
        record for record in caplog.records
        if record.name == "app.services.activity" and record.levelname == "WARNING"
    ]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "auth.preview_session_issued" in message
    assert ACCOUNT["id"] in message
    assert "RuntimeError" in message
