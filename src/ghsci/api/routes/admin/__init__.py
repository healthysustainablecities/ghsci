"""``/api/v1/admin`` — invites, users, transfers and the access-request queue.

Every route requires an active, TOTP-confirmed administrator (``AdminDep``).
Sensitive mutations — role/status changes, deletion, issuing recovery invites
— additionally require **recent** MFA (§4.9): a fresh password or TOTP
verification within the configured window, so a walk-away session cannot be
used to take the whole application over.

One module per resource, mounted on one prefixed router. The shared guards and
cursors live in ``_shared`` rather than being copied: two administrators
hitting two admin routes must get the same refusal for the same reason, and a
second copy of ``require_recent_mfa`` is how one of them stops requiring it.
"""

from __future__ import annotations

from fastapi import APIRouter

from ghsci.api.routes.admin import access_requests, invites, transfers, users

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
router.include_router(invites.router)
router.include_router(users.router)
router.include_router(transfers.router)
router.include_router(access_requests.router)

__all__ = ["router"]
