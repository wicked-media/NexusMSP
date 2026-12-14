"""Wallboard reads must stay inside the signed-in technician's client scope."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import Response

from app.routers import wallboard

RESTRICTED = {
    "id": "tech-a",
    "name": "Client A technician",
    "role": "technician",
    "client_scope_mode": "restricted",
    "client_scope_ids": ["client-a"],
}
SITE_RESTRICTED = {**RESTRICTED, "site_scope_ids": ["site-1"]}
ADMIN = {"id": "admin-1", "name": "Administrator", "role": "admin"}
ALLOWED_OPERATORS = {"$in", "$exists", "$ne", "$regex", "$nin"}
# The resolved-today count compares against the current date, so the fixture
# must name today rather than a fixed calendar day.
TODAY = datetime.now(timezone.utc).date().isoformat()


def _value(row: dict, path: str):
    current = row
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _matches(row: dict, query: dict | None) -> bool:
    for key, expected in (query or {}).items():
        if key == "$and":
            if not all(_matches(row, clause) for clause in expected):
                return False
            continue
        if key == "$or":
            if not any(_matches(row, clause) for clause in expected):
                return False
            continue
        if key.startswith("$"):
            # An unsupported top-level operator must fail closed, not match.
            return False
        actual = _value(row, key)
        if isinstance(expected, dict):
            operators = {operator for operator in expected if operator.startswith("$")}
            if operators - ALLOWED_OPERATORS:
                return False
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$nin" in expected and actual in expected["$nin"]:
                return False
            if "$exists" in expected and (_value(row, key) is not None) != bool(expected["$exists"]):
                return False
            if "$ne" in expected and actual == expected["$ne"]:
                return False
            if "$regex" in expected and not re.match(expected["$regex"], str(actual or "")):
                return False
            continue
        if actual != expected:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def sort(self, field, direction=1):
        self.rows.sort(key=lambda row: str(_value(row, field) or ""), reverse=direction < 0)
        return self

    async def to_list(self, limit):
        return [dict(row) for row in self.rows[:limit]]


class _Collection:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query)])

    async def count_documents(self, query):
        return sum(1 for row in self.rows if _matches(row, query))


def _database():
    return SimpleNamespace(
        tickets=_Collection([
            {"id": "t1", "title": "Client A outage", "status": "open", "priority": "critical", "client_id": "client-a", "site_id": "site-1", "assigned_to": "tech-a", "created_at": "2026-12-11T01:00:00+00:00"},
            {"id": "t2", "title": "Client B outage", "status": "open", "priority": "critical", "client_id": "client-b", "site_id": "site-2", "assigned_to": "tech-b", "created_at": "2026-12-11T02:00:00+00:00"},
            {"id": "t3", "title": "Client A fix", "status": "resolved", "priority": "low", "client_id": "client-a", "site_id": "site-1", "resolved_at": f"{TODAY}T03:00:00+00:00"},
            {"id": "t4", "title": "Client B fix", "status": "resolved", "priority": "low", "client_id": "client-b", "site_id": "site-2", "resolved_at": f"{TODAY}T03:30:00+00:00"},
            {"id": "t5", "title": "Client A branch", "status": "open", "priority": "high", "client_id": "client-a", "site_id": "site-2", "assigned_to": "tech-a", "created_at": "2026-12-11T02:30:00+00:00"},
        ]),
        users=_Collection([
            {"id": "tech-a", "name": "Client A technician", "role": "technician"},
            {"id": "tech-b", "name": "Client B technician", "role": "technician"},
        ]),
        presence_state=_Collection([
            {"user_id": "tech-a", "last_heartbeat": "2026-12-11T06:00:00+00:00", "busy_state": "ticket:t-999"},
        ]),
        devices=_Collection([
            {"id": "d1", "client_id": "client-a", "site_id": "site-1", "status": "online", "agent_version": "2.0"},
            {"id": "d2", "client_id": "client-b", "site_id": "site-2", "status": "online", "agent_version": "2.0"},
            {"id": "d3", "client_id": "client-a", "site_id": "site-2", "status": "offline", "agent_version": "2.0"},
        ]),
        # A contract carries a client, not a site.  Site-limited viewers stay
        # without contract rows because the site is not provable.
        contracts=_Collection([
            {"id": "contract-a", "client_id": "client-a"},
            {"id": "contract-b", "client_id": "client-b"},
        ]),
        predictive_alerts=_Collection([
            {"id": "a1", "device_id": "d1", "status": "active"},
            {"id": "a2", "device_id": "d2", "status": "active"},
            {"id": "a3", "device_id": "d3", "status": "active"},
            {"id": "a4", "device_id": "d-unknown", "status": "active"},
        ]),
        activity_logs=_Collection([
            {"id": "log-a", "client_id": "client-a", "site_id": "site-1", "action": "client_note_added", "created_at": "2026-12-11T04:00:00+00:00"},
            {"id": "log-a2", "client_id": "client-a", "site_id": "site-2", "action": "client_note_added", "timestamp": "2026-12-11T04:30:00+00:00"},
            {"id": "log-b", "client_id": "client-b", "site_id": "site-2", "action": "client_note_added", "created_at": "2026-12-11T05:00:00+00:00"},
            {"id": "log-tenant", "action": "core_relationships_rebuilt", "created_at": "2026-12-11T06:00:00+00:00"},
            {"id": "log-client-entity", "entity_type": "client", "entity_id": "client-a", "action": "client_alert_acknowledged", "created_at": "2026-12-11T03:30:00+00:00"},
            {"id": "log-metadata", "metadata": {"client_id": "client-a", "site_id": "site-1"}, "action": "backup_verification_requested", "created_at": "2026-12-11T02:00:00+00:00"},
            {"id": "log-ticket", "entity_type": "ticket", "entity_id": "t1", "action": "ticket_updated", "created_at": "2026-12-11T03:00:00+00:00"},
            {"id": "log-ticket-other", "entity_type": "ticket", "entity_id": "t2", "action": "ticket_updated", "timestamp": "2026-12-11T05:15:00+00:00"},
            {"id": "log-device-own", "entity_type": "device", "entity_id": "d1", "action": "device_renamed", "created_at": "2026-12-11T01:00:00+00:00"},
            {"id": "log-device-other", "entity_type": "device", "entity_id": "d2", "action": "device_renamed", "timestamp": "2026-12-11T05:30:00+00:00"},
            # Contract billing work names a contract, which proves the client.
            {"id": "log-contract-a", "entity_type": "contract", "entity_id": "contract-a", "action": "recurring_invoice_synced", "created_at": "2026-12-11T09:00:00+00:00"},
            {"id": "log-contract-b", "entity_type": "contract", "entity_id": "contract-b", "action": "recurring_invoice_created", "timestamp": "2026-12-11T09:10:00+00:00"},
            # Routine rows are the newest, so they would lead the feed.
            {"id": "log-signin", "client_id": "client-a", "site_id": "site-1", "action": "auth.login_success", "created_at": "2026-12-11T07:00:00+00:00"},
            {"id": "log-signin-tenant", "action": "auth.login_success", "timestamp": "2026-12-11T07:30:00+00:00"},
            {"id": "log-preview-session", "client_id": "client-a", "site_id": "site-1", "action": "auth.preview_session_issued", "created_at": "2026-12-11T07:40:00+00:00"},
            {"id": "log-remote-authorised", "entity_type": "device", "entity_id": "d1", "action": "remote_authorised", "created_at": "2026-12-11T07:45:00+00:00"},
            {"id": "log-remote-disconnect", "entity_type": "device", "entity_id": "d1", "action": "remote_disconnect", "created_at": "2026-12-11T07:50:00+00:00"},
            {"id": "log-agent-check-in", "entity_type": "device", "entity_id": "d1", "action": "agent_check_in", "created_at": "2026-12-11T07:55:00+00:00"},
            {"id": "log-proxmox-synced", "client_id": "client-a", "action": "proxmox_inventory_synced", "created_at": "2026-12-11T08:00:00+00:00"},
            {"id": "log-portal-signin", "entity_type": "client_portal", "entity_id": "client-a", "action": "portal_login_succeeded", "created_at": "2026-12-11T08:20:00+00:00"},
            # A remote session is one row; a failed sync and a failed sign-in stay.
            {"id": "log-remote-connected", "entity_type": "device", "entity_id": "d1", "action": "remote_connected", "created_at": "2026-12-11T08:05:00+00:00"},
            {"id": "log-sync-failed", "client_id": "client-a", "action": "proxmox_inventory_sync_failed", "created_at": "2026-12-11T08:10:00+00:00"},
            {"id": "log-login-failed", "action": "auth.login_failed", "created_at": "2026-12-11T08:15:00+00:00"},
        ]),
    )


def test_restricted_technician_sees_only_their_client_wallboard(monkeypatch):
    monkeypatch.setattr(wallboard, "db", _database())
    response = Response()

    data = asyncio.run(wallboard.get_wallboard_data(response, RESTRICTED))

    assert response.headers["cache-control"] == "private, no-store"
    assert data["tickets"]["open"] == 2
    assert data["tickets"]["critical"] == 1
    assert data["tickets"]["high"] == 1
    assert data["tickets"]["resolved_today"] == 1
    assert [ticket["id"] for ticket in data["tickets"]["queue"]] == ["t5", "t1"]
    assert data["devices"]["enrolled"] == 2
    assert data["devices"]["online"] == 1
    assert data["devices"]["offline"] == 1
    assert data["devices"]["availability_pct"] == 50.0
    assert data["devices"]["active_alerts"] == 2

    technicians = {tech["id"]: tech for tech in data["technicians"]}
    assert technicians["tech-a"]["total_open"] == 2
    assert technicians["tech-b"]["total_open"] == 0
    assert technicians["tech-a"]["work_item"] is None


def test_restricted_technician_sees_activity_they_can_attribute_to_their_clients(monkeypatch):
    """Legacy rows without a top-level client_id must still reach the panel.

    The client is provable from metadata, a client entity, or a ticket,
    device or contract reference in scope.  Rows with no provable client stay
    hidden.
    """
    monkeypatch.setattr(wallboard, "db", _database())

    data = asyncio.run(wallboard.get_wallboard_data(Response(), RESTRICTED))

    ids = [entry["id"] for entry in data["recent_activity"]]
    assert ids == [
        "log-contract-a",
        "log-sync-failed",
        "log-remote-connected",
        "log-a2",
        "log-a",
        "log-client-entity",
        "log-ticket",
        "log-metadata",
    ]
    assert "log-contract-b" not in ids
    assert "log-b" not in ids
    assert "log-ticket-other" not in ids
    assert "log-device-other" not in ids
    # Routine rows must not push real work out of the panel.
    for hidden in (
        "log-tenant",
        "log-signin",
        "log-signin-tenant",
        "log-preview-session",
        "log-remote-authorised",
        "log-remote-disconnect",
        "log-agent-check-in",
        "log-proxmox-synced",
        "log-portal-signin",
    ):
        assert hidden not in ids


def test_site_limited_technician_sees_only_their_site(monkeypatch):
    monkeypatch.setattr(wallboard, "db", _database())

    data = asyncio.run(wallboard.get_wallboard_data(Response(), SITE_RESTRICTED))

    assert data["tickets"]["open"] == 1
    assert [ticket["id"] for ticket in data["tickets"]["queue"]] == ["t1"]
    assert data["tickets"]["resolved_today"] == 1
    assert data["devices"]["enrolled"] == 1
    assert data["devices"]["active_alerts"] == 1
    # Only activity that names the allowed site can be shown.  A client the
    # technician may see at another site, and rows with no site at all, stay out.
    assert [entry["id"] for entry in data["recent_activity"]] == ["log-a", "log-metadata"]
    assert data["technicians"][0]["work_item"] is None


def test_global_administrator_sees_every_client(monkeypatch):
    monkeypatch.setattr(wallboard, "db", _database())

    data = asyncio.run(wallboard.get_wallboard_data(Response(), ADMIN))

    assert data["tickets"]["open"] == 3
    assert data["tickets"]["resolved_today"] == 2
    assert data["devices"]["enrolled"] == 3
    assert data["devices"]["active_alerts"] == 3
    ids = [entry["id"] for entry in data["recent_activity"]]
    assert ids == [
        "log-contract-b",
        "log-contract-a",
        "log-login-failed",
        "log-sync-failed",
        "log-remote-connected",
        "log-device-other",
        "log-ticket-other",
        "log-b",
    ]
    assert data["technicians"][0]["work_item"] == "ticket:t-999"


def test_public_wallboard_is_authenticated_and_client_scoped(monkeypatch):
    monkeypatch.setattr(wallboard, "db", _database())
    response = Response()

    data = asyncio.run(wallboard.get_public_wallboard(response, RESTRICTED))

    assert response.headers["cache-control"] == "private, no-store"
    assert data["open_tickets"] == 2
    assert data["critical_tickets"] == 1
    assert data["resolved_today"] == 1
    assert data["devices_enrolled"] == 2
    assert data["devices_online"] == 1
    assert data["availability_pct"] == 50.0


def test_both_wallboard_routes_require_a_signed_in_user():
    routes = {route.path: route for route in wallboard.router.routes}
    for path in ("/wallboard/data", "/wallboard/public"):
        dependencies = {dependency.call.__name__ for dependency in routes[path].dependant.dependencies}
        assert "get_current_user" in dependencies
