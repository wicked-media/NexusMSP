"""Client-attributable activity reads shared by scoped dashboards.

Most legacy ``activity_logs`` rows carry no top-level ``client_id``.  A plain
``client_id`` filter therefore hides nearly every row from a restricted
technician.  This module holds the one attribution rule used by the NOC
wallboard and the Control Plane overview, so the two views cannot drift.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from app.services.scope_permissions import (
    effective_scope,
    scoped_query,
    tenant_scoped_query,
)


ACTIVITY_TIME_FIELDS = ("created_at", "timestamp")
TICKET_ID_LIMIT = 1000
DEVICE_ID_LIMIT = 2000
CONTRACT_ID_LIMIT = 1000
# Routine rows are machine or sign-in evidence, not operational work.  A
# short feed fills with them and real work drops out of view, so the dashboard
# feeds hide them.  The Audit Trail reads ``activity_logs`` on its own path and
# keeps every one of them.  A failed action is never routine: a failed sync or
# a failed, throttled or blocked sign-in stays in the feed.
ROUTINE_ACTIVITY_ACTIONS = (
    # A successful sign-in writes one row per session; MFA is a step in it.
    "auth.login_success",
    "auth.mfa_challenge",
    # The preview harness mints a session every time it boots.
    "auth.preview_session_issued",
    # The client portal writes a row on every customer sign-in and sign-out.
    "portal_login_succeeded",
    "portal_login_mfa_challenge",
    "secure_link_login_succeeded",
    "portal_logout",
    # One remote session writes authorise, connect and disconnect rows; the
    # connect row is the one that tells an operator a session happened.
    "remote_authorised",
    "remote_disconnect",
    # The agent reports device inventory at most once an hour per device.
    "agent_check_in",
    # The core index rebuild is platform maintenance, not client work.
    "core_relationships_rebuilt",
    # A provider sync that succeeds is expected; the failed sync stays.
    "proxmox_inventory_synced",
)


def _as_utc(value: Any) -> datetime | None:
    """Return a timezone-aware timestamp for a persisted value, or None."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def activity_time(row: dict) -> datetime:
    """Return the newest known timestamp of an activity row."""
    for field in ACTIVITY_TIME_FIELDS:
        stamp = _as_utc(row.get(field))
        if stamp:
            return stamp
    return datetime.min.replace(tzinfo=timezone.utc)


def routine_activity_filter() -> dict:
    """Exclude routine, non-operational rows from a dashboard activity feed."""
    return {"action": {"$nin": list(ROUTINE_ACTIVITY_ACTIONS)}}


def activity_scope_query(
    user: dict,
    ticket_ids: list[str],
    device_ids: list[str],
    contract_ids: list[str],
) -> dict:
    """Scope activity evidence to records the caller can attribute to a client.

    A row counts as in scope when its client is provable from ``client_id``,
    ``metadata.client_id``, a ``client`` entity reference, or a ticket, device
    or contract reference the caller may already read.  A row with no provable
    client stays hidden from a restricted technician.  A site-limited viewer
    also needs a provable site.  Routine rows such as sign-ins, agent
    check-ins and successful syncs are hidden for every viewer because they
    would push real work out of the short feed.
    """
    scope = effective_scope(user)
    if scope["mode"] == "all":
        return tenant_scoped_query(user, routine_activity_filter())

    client_ids = scope["client_ids"]
    branches: list[dict] = [
        {"client_id": {"$in": client_ids}},
        {"metadata.client_id": {"$in": client_ids}},
        {"entity_type": "client", "entity_id": {"$in": client_ids}},
    ]
    if ticket_ids:
        branches.append({"entity_type": "ticket", "entity_id": {"$in": ticket_ids}})
    if device_ids:
        branches.append({"entity_type": "device", "entity_id": {"$in": device_ids}})
    if contract_ids:
        # Billing work names a contract and no client.  A contract reference
        # proves the client the work belongs to, whether the row points at the
        # contract itself or at one of its billing inclusions.
        branches.append({"entity_type": "contract", "entity_id": {"$in": contract_ids}})
        branches.append({"metadata.contract_id": {"$in": contract_ids}})

    clauses: list[dict] = [{"$or": branches}, routine_activity_filter()]
    if scope["site_ids"]:
        # An activity row with no provable site stays hidden from a
        # site-limited technician, matching every other scoped read.
        clauses.append(
            {
                "$or": [
                    {"site_id": {"$in": scope["site_ids"]}},
                    {"metadata.site_id": {"$in": scope["site_ids"]}},
                ]
            }
        )
    return tenant_scoped_query(
        user,
        clauses[0] if len(clauses) == 1 else {"$and": clauses},
    )


async def visible_reference_ids(
    database: Any,
    user: dict,
) -> tuple[list[str], list[str], list[str]]:
    """Return the ticket, device and contract IDs inside the caller's access.

    A global viewer reads every activity row, so the extra ID read is only
    needed to attribute the legacy rows of a restricted technician.
    """
    if effective_scope(user)["mode"] == "all":
        return [], [], []
    query = tenant_scoped_query(user, scoped_query(user, {}))
    ticket_rows, device_rows, contract_rows = await asyncio.gather(
        database.tickets.find(query, {"_id": 0, "id": 1}).to_list(TICKET_ID_LIMIT),
        database.devices.find(query, {"_id": 0, "id": 1}).to_list(DEVICE_ID_LIMIT),
        database.contracts.find(query, {"_id": 0, "id": 1}).to_list(CONTRACT_ID_LIMIT),
    )
    return (
        [row.get("id") for row in ticket_rows if row.get("id")],
        [row.get("id") for row in device_rows if row.get("id")],
        [row.get("id") for row in contract_rows if row.get("id")],
    )


async def recent_scoped_activity(
    database: Any,
    user: dict,
    *,
    limit: int,
    projection: dict | None = None,
) -> list[dict]:
    """Return the newest activity rows the caller can attribute to a client."""
    ticket_ids, device_ids, contract_ids = await visible_reference_ids(database, user)
    query = activity_scope_query(user, ticket_ids, device_ids, contract_ids)
    fields = projection if projection is not None else {"_id": 0}
    rows: dict[str, dict] = {}
    for field in ACTIVITY_TIME_FIELDS:
        batch = await database.activity_logs.find(query, fields).sort(field, -1).to_list(limit)
        for row in batch:
            rows.setdefault(row.get("id") or f"{row.get('action')}:{row.get(field)}", row)
    return sorted(rows.values(), key=activity_time, reverse=True)[:limit]
