"""Routes for testing roles. Higher roles can also enter lower areas:
admin > coordinator > member > viewer."""

from fastapi import APIRouter, Depends

from database.models import User
from middleware.auth import require_roles
from middleware.errors import AppError, unexpected
from middleware.logs import get_logger

router = APIRouter(prefix="/rbac", tags=["rbac"])
log = get_logger("routes.org.rbac")


@router.get("/admin")
async def admin_area(user: User = Depends(require_roles("admin"))):
    try:
        return {"message": f"Hi {user.full_name}, welcome to the admin area."}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(None, "opening the admin area", exc) from exc


@router.get("/coordinator")
async def coordinator_area(user: User = Depends(require_roles("admin", "coordinator"))):
    try:
        return {"message": f"Hi {user.full_name}, welcome to the coordinator area."}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(None, "opening the coordinator area", exc) from exc


@router.get("/member")
async def member_area(user: User = Depends(require_roles("admin", "coordinator", "member"))):
    try:
        return {"message": f"Hi {user.full_name}, welcome to the member area."}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(None, "opening the member area", exc) from exc


@router.get("/viewer")
async def viewer_area(user: User = Depends(require_roles("admin", "coordinator", "member", "viewer"))):
    try:
        return {"message": f"Hi {user.full_name}, welcome to the viewer area."}
    except AppError:
        raise  # our own error: it already has the right status and message
    except Exception as exc:  # anything unplanned: log it, undo unsaved changes, answer clearly
        raise await unexpected(None, "opening the viewer area", exc) from exc
