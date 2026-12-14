"""Test-only preview sign-in handoff.

The Freebuff preview proxy bootstraps the panel with a plain path and can drop a
query string on the way through, which stranded a signed-in preview on the
sign-in page when the harness handed off ``/auth/callback?token=...``.

This route replaces that transport without moving the session boundary: the
browser opens the marker-less ``/auth/callback`` path and exchanges it for a
session over a same-origin POST, so no credential ever travels in a URL, a log
or a workspace file. It is deliberately inert in a real deployment: it answers exactly like an
absent route unless the harness opts in in a non-production runtime and the
peer the process reports is loopback. That peer test is a harness topology
check, not an authorisation boundary: a process started with proxy headers
enabled derives the peer from ``X-Forwarded-For``, so the production gates are
the absent flag and the production ``APP_ENV``.
"""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.auth import create_token, session_version_for_user, user_is_active
from app.database import db
from app.services.activity import log_auth_activity
from app.services.runtime_config import environment_flag_enabled, is_production

router = APIRouter()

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
    return environment_flag_enabled("NEXUS_PREVIEW_BOOTSTRAP")


def _is_loopback_client(request: Request) -> bool:
    """Check the peer the process reports, ignoring forwarding headers here.

    The CRA dev server proxies ``/api`` to the local API, so the harness's
    browser request arrives from loopback. This is a topology check, not caller
    authentication: when the process itself is started with proxy headers
    enabled, the reported peer is already the forwarded value.
    """
    client = request.client
    host = str(getattr(client, "host", "") or "").strip().lower()
    if host.startswith(MAPPED_LOOPBACK_PREFIX):
        host = host[len(MAPPED_LOOPBACK_PREFIX):]
    return host in LOOPBACK_HOSTS


@router.post("/auth/preview-session")
async def issue_preview_session(request: Request):
    """Exchange the local preview handoff for a session, or explain why not."""
    if not preview_bootstrap_enabled():
        # Same response as a route this deployment does not serve.
        raise HTTPException(status_code=404, detail="Not Found")

    if not _is_loopback_client(request):
        raise HTTPException(
            status_code=403,
            detail="Preview sign-in is only available from the local harness peer.",
        )

    email = str(os.environ.get("NEXUS_PREVIEW_EMAIL") or "").strip()
    if not email:
        raise HTTPException(status_code=409, detail="No preview account is configured.")

    # Exact address match, like /auth/login: the harness configures the address
    # it registered, and no other account is ever considered.
    user = await db.users.find_one(
        {"email": email},
        {"_id": 0, "password_hash": 0},
    )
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
    await log_auth_activity(
        request,
        "auth.preview_session_issued",
        user["email"],
        user=user,
        details="Issued a test-only preview session through the local harness handoff.",
    )
    return JSONResponse(
        {"token": token},
        headers={"Cache-Control": "no-store"},
    )
