"""Test-only preview sign-in handoff.

The Freebuff preview proxy bootstraps the panel with a plain path and can drop a
query string on the way through, which stranded a signed-in preview on the
sign-in page when the harness handed off ``/auth/callback?token=...``.

This route replaces that transport without moving the session boundary: the
browser opens the marker-less ``/auth/callback`` path and exchanges it for a
session over a same-origin POST, so no credential ever travels in a URL, a log
or a workspace file. It is deliberately inert in a real deployment: it answers
exactly like an absent route unless the harness opts in *and* the call arrives
from the loopback proxy that fronts the local API.
"""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.auth import create_token, session_version_for_user, user_is_active
from app.database import db
from app.services.activity import log_activity
from app.services.runtime_config import is_production

router = APIRouter()

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
# An IPv4 loopback reached over an IPv6 socket (``localhost`` resolving to
# ``::1`` on a dual-stack host) is reported in mapped form.
MAPPED_LOOPBACK_PREFIX = "::ffff:"


def preview_bootstrap_enabled() -> bool:
    """Return whether this process is an opted-in, non-production test runtime.

    Both halves are required. A production runtime must never mint a session
    from an environment flag alone, and an unset flag must leave the route
    indistinguishable from one that was never registered.
    """
    if is_production():
        return False
    return str(os.environ.get("NEXUS_PREVIEW_BOOTSTRAP") or "").strip().lower() in _TRUE_VALUES


def _is_loopback_client(request: Request) -> bool:
    """Trust only the socket peer, never a forwarding header.

    The CRA dev server proxies ``/api`` to the local API, so the harness's
    browser request arrives from loopback. ``X-Forwarded-For`` is attacker
    controlled and is deliberately ignored here.
    """
    client = request.client
    host = str(getattr(client, "host", "") or "").strip().lower()
    if host.startswith(MAPPED_LOOPBACK_PREFIX):
        host = host[len(MAPPED_LOOPBACK_PREFIX):]
    return host in LOOPBACK_HOSTS


async def _record_issuance(request: Request, user: dict, email: str) -> None:
    """Record preview sign-in evidence without making issuance depend on it."""
    metadata = {
        "ip_address": request.client.host if request.client else None,
        "user_agent": request.headers.get("user-agent", "")[:256],
        "bootstrap": "preview",
    }
    try:
        await log_activity(
            user,
            "auth.preview_session_issued",
            "authentication",
            email,
            email,
            "Issued a test-only preview session through the local harness handoff.",
            metadata=metadata,
        )
    except Exception:
        # Audit storage availability must not break the preview handoff.
        pass


async def _find_preview_user(email: str) -> dict | None:
    """Resolve the configured preview account without creating or changing it."""
    for candidate in dict.fromkeys((email, email.lower())):
        user = await db.users.find_one(
            {"email": candidate},
            {"_id": 0, "password_hash": 0},
        )
        if user:
            return user
    return None


@router.post("/auth/preview-session")
async def issue_preview_session(request: Request):
    """Exchange the local preview handoff for a session, or explain why not."""
    if not preview_bootstrap_enabled():
        # Same response as a route this deployment does not serve.
        raise HTTPException(status_code=404, detail="Not Found")

    if not _is_loopback_client(request):
        raise HTTPException(
            status_code=403,
            detail="Preview sign-in is only available through the local preview proxy.",
        )

    email = str(os.environ.get("NEXUS_PREVIEW_EMAIL") or "").strip()
    if not email:
        raise HTTPException(status_code=409, detail="No preview account is configured.")

    user = await _find_preview_user(email)
    if not user or not user_is_active(user):
        raise HTTPException(
            status_code=409,
            detail="The configured preview account does not exist in this database.",
        )

    token = create_token(
        user["id"],
        user["email"],
        user["role"],
        session_version=session_version_for_user(user),
    )
    await _record_issuance(request, user, str(user.get("email") or email))
    return JSONResponse(
        {"token": token},
        headers={"Cache-Control": "no-store"},
    )
