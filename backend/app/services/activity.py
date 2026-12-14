from datetime import datetime, timezone
import logging
import uuid

from starlette.requests import Request

from app.database import db
from app.services.scope_permissions import platform_tenant_id

# Re-exported for legacy importers; the canonical list lives in
# app.services.achievement_catalog so every surface shares one source.
from app.services.achievement_catalog import ACHIEVEMENT_DEFINITIONS  # noqa: F401


async def log_activity(user: dict, action: str, entity_type: str, entity_id: str, entity_name: str = "", details: str = "", changes: dict = None, metadata: dict = None):
    """Log activity for cross-entity audit trail. Admin-visible only."""
    entry = {
        "id": str(uuid.uuid4()),
        "user_id": user.get("id", "system"),
        "user_name": user.get("name", "System"),
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "entity_name": entity_name,
        "details": details,
        "changes": changes or {},
        "metadata": metadata or {},
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.activity_logs.insert_one(entry)


logger = logging.getLogger(__name__)


async def log_auth_activity(request: Request, action: str, email: str, *, user: dict | None = None, details: str = "") -> None:
    """Record authentication evidence without ever disrupting sign-in.

    Audit storage availability must not create an authentication outage, but a
    failed write is logged so the missing evidence is visible to operators.
    """
    actor = user or {"id": "anonymous", "name": "Unauthenticated user"}
    metadata = {
        "ip_address": request.client.host if request.client else None,
        "user_agent": request.headers.get("user-agent", "")[:256],
    }
    try:
        await log_activity(
            actor,
            action,
            "authentication",
            email.lower(),
            email.lower(),
            details,
            metadata=metadata,
        )
    except Exception as error:
        logger.warning(
            "Authentication audit write failed for %s (actor %s): %s",
            action,
            actor.get("id") or "unknown",
            type(error).__name__,
        )
        # Full provider detail (validator dumps, connection specifics) stays out
        # of the operator warning but is available when debugging.
        logger.debug("Authentication audit write error detail", exc_info=True)


async def ticket_audit(ticket_id: str, user: dict, action: str, details: str = ""):
    entry = {
        "id": str(uuid.uuid4()),
        "ticket_id": ticket_id,
        "tenant_id": platform_tenant_id(user),
        "user_id": user.get("id", ""),
        "user_name": user.get("name", ""),
        "action": action,
        "details": details,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.ticket_audit_log.insert_one(entry)
