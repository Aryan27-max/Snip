"""Routes for testing roles. Higher roles can also enter lower areas:
admin > maintainer > user > viewer."""

from fastapi import APIRouter, Depends

from database.models import User
from middleware.auth import require_roles

router = APIRouter(prefix="/rbac", tags=["rbac"])


@router.get("/admin")
async def admin_area(user: User = Depends(require_roles("admin"))):
    return {"message": f"Hi {user.username}, welcome to the admin area."}


@router.get("/maintainer")
async def maintainer_area(user: User = Depends(require_roles("admin", "maintainer"))):
    return {"message": f"Hi {user.username}, welcome to the maintainer area."}


@router.get("/user")
async def user_area(user: User = Depends(require_roles("admin", "maintainer", "user"))):
    return {"message": f"Hi {user.username}, welcome to the user area."}


@router.get("/viewer")
async def viewer_area(user: User = Depends(require_roles("admin", "maintainer", "user", "viewer"))):
    return {"message": f"Hi {user.username}, welcome to the viewer area."}
