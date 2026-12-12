from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Response

from app.auth import get_current_user
from app.database import db
from app.services.activity_scope import recent_scoped_activity
from app.services.scope_permissions import effective_scope, scoped_query, tenant_scoped_query


router = APIRouter()

OPEN_TICKET_STATUSES = ["open", "pending", "in_progress", "on_hold", "waiting", "waiting_on_client"]
DEVICE_PROJECTION = {
    "_id": 0,
    "id": 1,
    "status": 1,
    "last_heartbeat": 1,
    "agent_version": 1,
    "trmm_agent_id": 1,
    "has_agent": 1,
}


def _as_utc(value):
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


def _wallboard_query(user: dict, query: dict | None = None) -> dict:
    """Apply the signed-in technician's tenant, client and site boundary.

    The wallboard aggregates several collections.  Every read uses this same
    boundary so a restricted technician cannot see another client's ticket,
    device, alert or activity evidence through a count or the queue.
    """
    return scoped_query(user, tenant_scoped_query(user, query), field="client_id", site_field="site_id")





def _enrolled_devices(rows: list[dict]) -> list[dict]:
    return [
        device
        for device in rows
        if device.get("last_heartbeat") or device.get("agent_version") or device.get("trmm_agent_id") or device.get("has_agent")
    ]


def _availability_pct(enrolled: list[dict]) -> float | None:
    if not enrolled:
        return None
    online = sum(1 for device in enrolled if device.get("status") == "online")
    return round((online / len(enrolled)) * 100, 1)


async def _device_snapshot(user: dict) -> tuple[list[dict], list[dict], int]:
    """Return the caller's visible device rows, enrolled rows and online count."""
    rows = await db.devices.find(_wallboard_query(user), DEVICE_PROJECTION).to_list(5000)
    enrolled = _enrolled_devices(rows)
    online = sum(1 for device in enrolled if device.get("status") == "online")
    return rows, enrolled, online


def _ticket_sla(ticket: dict, now: datetime) -> dict:
    """Expose only a stored SLA target; never infer one from ticket priority."""
    due = _as_utc(ticket.get("sla_due") or ticket.get("sla_due_at"))
    if due is None:
        return {
            "sla_state": "not_assessed",
            "sla_remaining_seconds": None,
            "sla_breached": False,
        }
    remaining = int((due - now).total_seconds())
    return {
        "sla_state": "breached" if remaining < 0 else "measured",
        "sla_remaining_seconds": max(0, remaining),
        "sla_breached": remaining < 0,
        "sla_due": due.isoformat(),
    }


def _presence_from_record(record: dict | None, now: datetime) -> dict:
    """Use the same heartbeat semantics as Team Chat, while retaining the source."""
    if not record:
        return {"presence": "not_reported", "seconds_since_heartbeat": None, "work_item": None}

    seconds = None
    heartbeat = _as_utc(record.get("last_heartbeat"))
    if heartbeat:
        seconds = max(0, int((now - heartbeat).total_seconds()))

    manual_state = record.get("manual_state")
    if seconds is None or seconds > 300:
        state = "offline"
    elif manual_state in {"dnd", "break", "away"}:
        state = manual_state
    elif record.get("busy_state"):
        state = "busy"
    elif seconds > 45:
        state = "away"
    else:
        state = "active"
    return {
        "presence": state,
        "seconds_since_heartbeat": seconds,
        "work_item": record.get("busy_state"),
    }


@router.get("/wallboard/data")
async def get_wallboard_data(response: Response, current_user: dict = Depends(get_current_user)):
    """Operational wallboard scoped to the signed-in technician's client access."""
    response.headers["Cache-Control"] = "private, no-store"
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    include_work_item = effective_scope(current_user)["mode"] == "all"

    open_tickets = await db.tickets.find(
        _wallboard_query(current_user, {"status": {"$in": OPEN_TICKET_STATUSES}}),
        {
            "_id": 0,
            "id": 1,
            "title": 1,
            "status": 1,
            "priority": 1,
            "client_name": 1,
            "assigned_to": 1,
            "assigned_to_name": 1,
            "assignee_id": 1,
            "assignee_name": 1,
            "created_at": 1,
            "ticket_number": 1,
            "sla_due": 1,
            "sla_due_at": 1,
        },
    ).sort("created_at", -1).to_list(100)

    for ticket in open_tickets:
        ticket.update(_ticket_sla(ticket, now))
        ticket["assigned_to_name"] = ticket.get("assigned_to_name") or ticket.get("assignee_name")

    critical = sum(1 for ticket in open_tickets if ticket.get("priority") in {"critical", "urgent", "p1"})
    high = sum(1 for ticket in open_tickets if ticket.get("priority") == "high")
    measured_slas = sum(1 for ticket in open_tickets if ticket.get("sla_state") != "not_assessed")
    breached_slas = sum(1 for ticket in open_tickets if ticket.get("sla_breached"))

    techs = await db.users.find(
        tenant_scoped_query(current_user, {"role": {"$in": ["technician", "admin"]}}),
        {"_id": 0, "id": 1, "name": 1},
    ).to_list(100)
    tech_ids = [tech.get("id") for tech in techs if tech.get("id")]
    presence_rows = await db.presence_state.find(
        {"user_id": {"$in": tech_ids}},
        {"_id": 0, "user_id": 1, "last_heartbeat": 1, "manual_state": 1, "busy_state": 1},
    ).to_list(200)
    presence_by_user = {row.get("user_id"): row for row in presence_rows}

    tech_status = []
    for tech in techs:
        tech_id = tech.get("id")
        active = await db.tickets.count_documents(
            _wallboard_query(
                current_user,
                {
                    "$or": [{"assigned_to": tech_id}, {"assignee_id": tech_id}],
                    "status": "in_progress",
                },
            )
        )
        total = await db.tickets.count_documents(
            _wallboard_query(
                current_user,
                {
                    "$or": [{"assigned_to": tech_id}, {"assignee_id": tech_id}],
                    "status": {"$in": OPEN_TICKET_STATUSES},
                },
            )
        )
        workload = "at_capacity" if active >= 3 else "active" if active else "queued" if total else "clear"
        presence = _presence_from_record(presence_by_user.get(tech_id), now)
        if not include_work_item:
            # A busy state can name another client's ticket. Restricted viewers
            # still see availability, but never that ticket reference.
            presence["work_item"] = None
        tech_status.append(
            {
                "id": tech_id,
                "name": tech.get("name") or "Unnamed technician",
                "active_tickets": active,
                "total_open": total,
                "workload_state": workload,
                **presence,
            }
        )

    device_rows, enrolled_devices, online = await _device_snapshot(current_user)
    offline = sum(1 for device in enrolled_devices if device.get("status") == "offline")
    # Predictive alerts carry a device binding, not a client field. Counting
    # only alerts for visible devices keeps the same client and site boundary.
    visible_device_ids = [device.get("id") for device in device_rows if device.get("id")]
    alerts = await db.predictive_alerts.count_documents(
        {"status": "active", "device_id": {"$in": visible_device_ids}}
    )

    resolved_today = await db.tickets.count_documents(
        _wallboard_query(current_user, {"resolved_at": {"$regex": f"^{today}"}})
    )
    recent_activity = await recent_scoped_activity(db, current_user, limit=8)

    return {
        "timestamp": now.isoformat(),
        "data_sources": {
            "tickets": "Persisted service records in your client scope",
            "sla": "Stored ticket SLA due dates only",
            "technicians": "Team Chat heartbeat and scoped ticket workload",
            "devices": "Enrolled agent or linked RMM device records in your client scope",
        },
        "tickets": {
            "open": len(open_tickets),
            "critical": critical,
            "high": high,
            "resolved_today": resolved_today,
            "sla_measured": measured_slas,
            "sla_breached": breached_slas,
            "queue": open_tickets[:20],
        },
        "technicians": tech_status,
        "devices": {
            "inventory_total": len(device_rows),
            "enrolled": len(enrolled_devices),
            "unmonitored": len(device_rows) - len(enrolled_devices),
            "online": online,
            "offline": offline,
            "availability_pct": _availability_pct(enrolled_devices),
            "active_alerts": alerts,
        },
        "recent_activity": recent_activity,
    }


@router.get("/wallboard/public")
async def get_public_wallboard(response: Response, current_user: dict = Depends(get_current_user)):
    """Compact TV wallboard for a signed-in technician, scoped to their client access."""
    response.headers["Cache-Control"] = "private, no-store"
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    open_count = await db.tickets.count_documents(
        _wallboard_query(current_user, {"status": {"$in": OPEN_TICKET_STATUSES}})
    )
    critical = await db.tickets.count_documents(
        _wallboard_query(
            current_user,
            {
                "priority": {"$in": ["critical", "urgent", "p1"]},
                "status": {"$in": OPEN_TICKET_STATUSES},
            },
        )
    )
    device_rows, enrolled, online = await _device_snapshot(current_user)
    resolved_today = await db.tickets.count_documents(
        _wallboard_query(current_user, {"resolved_at": {"$regex": f"^{today}"}})
    )

    return {
        "timestamp": now.isoformat(),
        "open_tickets": open_count,
        "critical_tickets": critical,
        "resolved_today": resolved_today,
        "devices_total": len(device_rows),
        "devices_enrolled": len(enrolled),
        "devices_online": online,
        "availability_pct": _availability_pct(enrolled),
    }
