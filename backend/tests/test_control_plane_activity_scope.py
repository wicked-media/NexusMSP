"""Control Plane overview activity must be useful without leaving client scope."""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

from app.routers import control_plane

RESTRICTED = {
    "id": "tech-a",
    "name": "Client A technician",
    "role": "technician",
    "client_scope_mode": "restricted",
    "client_scope_ids": ["client-a"],
}
UNASSIGNED = {
    "id": "tech-none",
    "name": "Unassigned technician",
    "role": "technician",
    "client_scope_mode": "restricted",
    "client_scope_ids": [],
}
ADMIN = {"id": "admin-1", "name": "Administrator", "role": "admin"}
ALLOWED_OPERATORS = {"$in", "$exists", "$ne", "$regex", "$nin"}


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
        self.rows.sort(
            key=lambda row: str(_value(row, field) or ""),
            reverse=direction < 0,
        )
        return self

    async def to_list(self, limit):
        return [dict(row) for row in self.rows[:limit]]


class _Collection:
    def __init__(self, rows=None):
        self.rows = rows or []

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query)])

    async def count_documents(self, query):
        return sum(1 for row in self.rows if _matches(row, query))


class _Settings:
    async def find_one(self, _query, _projection):
        return None


ACTIVITY_ROWS = [
    {"id": "log-a", "client_id": "client-a", "action": "client_note_added", "created_at": "2026-12-11T04:00:00+00:00"},
    {"id": "log-a-timestamp", "client_id": "client-a", "action": "client_note_added", "timestamp": "2026-12-11T04:30:00+00:00"},
    {"id": "log-b", "client_id": "client-b", "action": "client_note_added", "created_at": "2026-12-11T05:00:00+00:00"},
    {"id": "log-tenant", "action": "core_relationships_rebuilt", "created_at": "2026-12-11T06:00:00+00:00"},
    {"id": "log-client-entity", "entity_type": "client", "entity_id": "client-a", "action": "client_alert_acknowledged", "created_at": "2026-12-11T03:30:00+00:00"},
    {"id": "log-metadata", "metadata": {"client_id": "client-a"}, "action": "backup_verification_requested", "created_at": "2026-12-11T02:00:00+00:00"},
    {"id": "log-ticket", "entity_type": "ticket", "entity_id": "t1", "action": "ticket_updated", "created_at": "2026-12-11T03:00:00+00:00"},
    {"id": "log-ticket-other", "entity_type": "ticket", "entity_id": "t2", "action": "ticket_updated", "timestamp": "2026-12-11T05:15:00+00:00"},
    {"id": "log-device-own", "entity_type": "device", "entity_id": "d1", "action": "device_renamed", "created_at": "2026-12-11T01:00:00+00:00"},
    {"id": "log-device-other", "entity_type": "device", "entity_id": "d2", "action": "device_renamed", "timestamp": "2026-12-11T05:30:00+00:00"},
    # Contract billing work names a contract, which proves the client.
    {"id": "log-contract-a", "entity_type": "contract", "entity_id": "contract-a", "action": "recurring_invoice_synced", "created_at": "2026-12-11T09:00:00+00:00"},
    {"id": "log-contract-b", "entity_type": "contract", "entity_id": "contract-b", "action": "recurring_invoice_created", "timestamp": "2026-12-11T09:10:00+00:00"},
    # Routine rows are the newest, so they would lead the feed.  A row that
    # names a client proves the filter, not the attribution rule.
    {"id": "log-signin", "client_id": "client-a", "action": "auth.login_success", "created_at": "2026-12-11T07:00:00+00:00"},
    {"id": "log-signin-tenant", "action": "auth.login_success", "timestamp": "2026-12-11T07:30:00+00:00"},
    {"id": "log-mfa-challenge", "client_id": "client-a", "action": "auth.mfa_challenge", "created_at": "2026-12-11T07:15:00+00:00"},
    {"id": "log-preview-session", "client_id": "client-a", "action": "auth.preview_session_issued", "created_at": "2026-12-11T07:40:00+00:00"},
    {"id": "log-remote-authorised", "entity_type": "device", "entity_id": "d1", "action": "remote_authorised", "created_at": "2026-12-11T07:45:00+00:00"},
    {"id": "log-remote-disconnect", "entity_type": "device", "entity_id": "d1", "action": "remote_disconnect", "created_at": "2026-12-11T07:50:00+00:00"},
    {"id": "log-agent-check-in", "entity_type": "device", "entity_id": "d1", "action": "agent_check_in", "created_at": "2026-12-11T07:55:00+00:00"},
    {"id": "log-proxmox-synced", "client_id": "client-a", "action": "proxmox_inventory_synced", "created_at": "2026-12-11T08:00:00+00:00"},
    {"id": "log-portal-signin", "entity_type": "client_portal", "entity_id": "client-a", "action": "portal_login_succeeded", "created_at": "2026-12-11T08:20:00+00:00"},
    # A remote session is one row; a failed sync and a failed sign-in stay.
    {"id": "log-remote-connected", "entity_type": "device", "entity_id": "d1", "action": "remote_connected", "created_at": "2026-12-11T08:05:00+00:00"},
    {"id": "log-sync-failed", "client_id": "client-a", "action": "proxmox_inventory_sync_failed", "created_at": "2026-12-11T08:10:00+00:00"},
    {"id": "log-login-failed", "action": "auth.login_failed", "created_at": "2026-12-11T08:15:00+00:00"},
]

HIDDEN_ACTIONS = (
    "auth.login_success",
    "auth.mfa_challenge",
    "auth.preview_session_issued",
    "portal_login_succeeded",
    "portal_login_mfa_challenge",
    "secure_link_login_succeeded",
    "portal_logout",
    "remote_authorised",
    "remote_disconnect",
    "agent_check_in",
    "core_relationships_rebuilt",
    "proxmox_inventory_synced",
)

HIDDEN_IDS = {
    "log-tenant",
    "log-signin",
    "log-signin-tenant",
    "log-mfa-challenge",
    "log-preview-session",
    "log-remote-authorised",
    "log-remote-disconnect",
    "log-agent-check-in",
    "log-proxmox-synced",
    "log-portal-signin",
}


def _database():
    return SimpleNamespace(
        settings=_Settings(),
        clients=_Collection([{"id": "client-a", "name": "Client A"}]),
        tickets=_Collection([
            {"id": "t1", "client_id": "client-a", "status": "open"},
            {"id": "t2", "client_id": "client-b", "status": "open"},
        ]),
        devices=_Collection([
            {"id": "d1", "client_id": "client-a", "status": "online"},
            {"id": "d2", "client_id": "client-b", "status": "online"},
        ]),
        contracts=_Collection([
            {"id": "contract-a", "client_id": "client-a"},
            {"id": "contract-b", "client_id": "client-b"},
        ]),
        invoices=_Collection(),
        m365_tenants=_Collection(),
        m365_users=_Collection(),
        m365_tenant_connections=_Collection(),
        yeastar_pbxs=_Collection(),
        backup_jobs=_Collection(),
        activity_logs=_Collection(ACTIVITY_ROWS),
    )


def test_restricted_technician_sees_activity_they_can_attribute_to_their_clients(monkeypatch):
    """Legacy rows without a top-level client_id must still reach the overview.

    The client is provable from metadata, a client entity, or a ticket,
    device or contract reference in scope.  Rows with no provable client stay
    hidden.
    """
    monkeypatch.setattr(control_plane, "db", _database())

    result = asyncio.run(control_plane.control_plane_overview(RESTRICTED))

    ids = [entry["id"] for entry in result["recent_activity"]]
    assert ids == [
        "log-contract-a",
        "log-sync-failed",
        "log-remote-connected",
        "log-a-timestamp",
        "log-a",
        "log-client-entity",
        "log-ticket",
        "log-metadata",
        "log-device-own",
    ]
    assert "log-contract-b" not in ids
    assert HIDDEN_IDS.isdisjoint(ids)
    assert "log-b" not in ids
    assert "log-ticket-other" not in ids
    assert "log-device-other" not in ids
    # Both legacy time fields are normalised into one sortable value.
    assert all(entry["timestamp"] for entry in result["recent_activity"])


def test_global_administrator_sees_every_activity_row(monkeypatch):
    monkeypatch.setattr(control_plane, "db", _database())

    result = asyncio.run(control_plane.control_plane_overview(ADMIN))

    ids = [entry["id"] for entry in result["recent_activity"]]
    assert ids == [
        "log-contract-b",
        "log-contract-a",
        "log-login-failed",
        "log-sync-failed",
        "log-remote-connected",
        "log-device-other",
        "log-ticket-other",
        "log-b",
        "log-a-timestamp",
        "log-a",
        "log-client-entity",
        "log-ticket",
    ]
    # Routine rows must not push real work out of the feed.
    assert HIDDEN_IDS.isdisjoint(ids)


def test_only_routine_rows_are_hidden_and_failures_stay_visible():
    """The hidden list must name routine rows only, never a failure."""
    from app.services.activity_scope import ROUTINE_ACTIVITY_ACTIONS

    assert set(ROUTINE_ACTIVITY_ACTIONS) == set(HIDDEN_ACTIONS)
    for kept in (
        "auth.login_failed",
        "auth.login_blocked",
        "auth.login_throttled",
        "auth.mfa_failed",
        "auth.sessions_revoked",
        "remote_connected",
        "proxmox_inventory_sync_failed",
        # A failed or blocked portal sign-in is evidence, not noise.
        "portal_login_failed",
        "portal_login_blocked",
        # A person runs the contract billing sync from the Contracts page.
        "recurring_invoice_synced",
        "ticket_updated",
    ):
        assert kept not in ROUTINE_ACTIVITY_ACTIONS


def test_contract_work_reaches_a_technician_who_can_read_the_contract():
    """Contract billing work names a contract, and the contract proves the client.

    ``log_activity`` writes the sync row with a contract reference and no
    client; a billing inclusion points at its contract in metadata.  A
    technician who can read that contract sees both; another client's
    contract, and a contract the caller cannot read, stay hidden.
    """
    from app.services.activity_scope import recent_scoped_activity

    database = SimpleNamespace(
        tickets=_Collection([]),
        devices=_Collection([]),
        contracts=_Collection([
            {"id": "contract-a", "client_id": "client-a"},
            {"id": "contract-b", "client_id": "client-b"},
        ]),
        activity_logs=_Collection([
            {
                "id": "log-recurring-synced-own",
                "entity_type": "contract",
                "entity_id": "contract-a",
                "action": "recurring_invoice_synced",
                "metadata": {"recurring_invoice_id": "ri-1"},
                "created_at": "2026-12-11T09:00:00+00:00",
            },
            {
                "id": "log-line-item-own",
                "entity_type": "contract_line_item",
                "entity_id": "line-a",
                "action": "created",
                "metadata": {"contract_id": "contract-a", "asset_id": "asset-a"},
                "created_at": "2026-12-11T08:50:00+00:00",
            },
            {
                "id": "log-line-item-other",
                "entity_type": "contract_line_item",
                "entity_id": "line-b",
                "action": "created",
                "metadata": {"contract_id": "contract-b"},
                "created_at": "2026-12-11T08:45:00+00:00",
            },
            {
                "id": "log-recurring-synced-other",
                "entity_type": "contract",
                "entity_id": "contract-b",
                "action": "recurring_invoice_created",
                "created_at": "2026-12-11T09:10:00+00:00",
            },
            {
                "id": "log-recurring-synced-unreadable",
                "entity_type": "contract",
                "entity_id": "contract-missing",
                "action": "recurring_invoice_synced",
                "created_at": "2026-12-11T09:20:00+00:00",
            },
            {"id": "log-signin", "action": "auth.login_success", "created_at": "2026-12-11T09:25:00+00:00"},
        ]),
    )

    rows = asyncio.run(recent_scoped_activity(database, RESTRICTED, limit=8))

    assert [row["id"] for row in rows] == ["log-recurring-synced-own", "log-line-item-own"]


def test_unassigned_technician_sees_no_activity(monkeypatch):
    monkeypatch.setattr(control_plane, "db", _database())

    result = asyncio.run(control_plane.control_plane_overview(UNASSIGNED))

    assert result["recent_activity"] == []
