"""The System health page's numbers (Phase 22; PRD FR-OPS1, FR-OPS2).
    GET /admin/system-health   every queue: ready, unacked, consumers, in and acked per second, retrying, dead
                               letters, state; the totals; the warnings on now; the click queue's last hour
Only the admins of the company that runs Snip (OPS_COMPANY_DOMAIN): the numbers are every company's traffic
together. Other admins get 403 NOT_SNIP_OPERATOR; everyone else 403 FORBIDDEN_ROLE. Counts only, never what a
message says. How it's measured: services/admin/system_health.py.
"""

from fastapi import APIRouter, Depends

from database.models import User
from middleware.errors import AppError
from middleware.permissions import Action, require, sees_system_health
from services.admin import system_health

router = APIRouter(prefix="/admin/system-health", tags=["system health"])


@router.get("")
async def system_health_page(me: User = Depends(require(Action.SEE_SYSTEM_HEALTH))):
    if not sees_system_health(me):
        raise AppError(403, "NOT_SNIP_OPERATOR", "Only the admins of the company that runs Snip see System health.")
    return await system_health.page()
