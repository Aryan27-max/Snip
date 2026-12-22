"""Who may do what: the permission matrix from the product requirements (PRD v1.1, section 02).

This file is the ONE place the rules live. Routes ask:

    user: User = Depends(require(Action.MANAGE_USERS))      # 403 FORBIDDEN_ROLE if the role can't
    if can(user, Action.EDIT_ANY_LINK): ...                 # inside a route

The frontend has the same table in frontend/src/lib/permissions.ts (to hide what a role can't do);
tests/org/test_roles.py fails if the two ever differ. The UI hiding a button is only a convenience: the API
check here is what protects the data (and from Phase 6, Postgres row-level security checks it a third time).

"Own" vs "any": a Member may edit only links they own. The matrix says what a ROLE may do at all; the
route still checks ownership (Phase 8) before acting on a specific link.
"""

from enum import StrEnum

from fastapi import Depends

import config
from database.models import User
from middleware.auth import get_current_user
from middleware.errors import AppError
from middleware.logs import get_logger

log = get_logger("permissions")

ADMIN, COORDINATOR, MEMBER, VIEWER = "admin", "coordinator", "member", "viewer"
ROLES = (ADMIN, COORDINATOR, MEMBER, VIEWER)
INVITABLE_ROLES = (COORDINATOR, MEMBER, VIEWER)  # an admin invites these; admins are the company's founders


class Action(StrEnum):
    # People (admin console)
    MANAGE_USERS = "manage_users"  # invite, resend, revoke, disable, enable, set company role
    # Snip Cloud ("Login with Snip" projects) — our addition, not in the PRD
    USE_SNIP_CLOUD = "use_snip_cloud"
    # Workspaces (Phase 7)
    SEE_WORKSPACES = "see_workspaces"  # the ones they're in (coordinators: every one in the company)
    CREATE_WORKSPACE = "create_workspace"  # create and archive
    MANAGE_WORKSPACE_PEOPLE = "manage_workspace_people"  # add/remove people in their workspaces
    # Links (Phase 8)
    SEE_LINKS = "see_links"  # in workspaces they belong to
    CREATE_LINK = "create_link"
    EDIT_ANY_LINK = "edit_any_link"  # edit/delete any link in their workspaces
    EDIT_OWN_LINK = "edit_own_link"  # edit/delete links they own
    SHORT_ALIAS = "short_alias"  # aliases of 3 characters or fewer
    SHARE_ANY_LINK = "share_any_link"  # share one link with a Viewer (Option B)
    SHARE_OWN_LINK = "share_own_link"
    RESTORE_ANY_LINK = "restore_any_link"  # from Trash
    RESTORE_OWN_LINK = "restore_own_link"
    SEE_STATS = "see_stats"  # click stats and CSV export
    # Reports (Phase 21)
    MAKE_REPORTS = "make_reports"  # PDF / CSV reports built in the background, of what they can see
    # System health (Phase 22): admins, and only those of the company that runs Snip (services/admin/system_health.py)
    SEE_SYSTEM_HEALTH = "see_system_health"


MATRIX: dict[Action, frozenset[str]] = {
    Action.MANAGE_USERS: frozenset({ADMIN}),
    Action.USE_SNIP_CLOUD: frozenset({ADMIN, COORDINATOR}),
    Action.SEE_WORKSPACES: frozenset({COORDINATOR, MEMBER, VIEWER}),
    Action.CREATE_WORKSPACE: frozenset({COORDINATOR}),
    Action.MANAGE_WORKSPACE_PEOPLE: frozenset({COORDINATOR}),
    Action.SEE_LINKS: frozenset({COORDINATOR, MEMBER, VIEWER}),
    Action.CREATE_LINK: frozenset({COORDINATOR, MEMBER}),
    Action.EDIT_ANY_LINK: frozenset({COORDINATOR}),
    Action.EDIT_OWN_LINK: frozenset({COORDINATOR, MEMBER}),
    Action.SHORT_ALIAS: frozenset({COORDINATOR}),
    Action.SHARE_ANY_LINK: frozenset({COORDINATOR}),
    Action.SHARE_OWN_LINK: frozenset({COORDINATOR, MEMBER}),
    Action.RESTORE_ANY_LINK: frozenset({COORDINATOR}),
    Action.RESTORE_OWN_LINK: frozenset({COORDINATOR, MEMBER}),
    Action.SEE_STATS: frozenset({COORDINATOR, MEMBER, VIEWER}),
    Action.MAKE_REPORTS: frozenset({COORDINATOR, MEMBER, VIEWER}),
    Action.SEE_SYSTEM_HEALTH: frozenset({ADMIN}),
}
assert set(MATRIX) == set(Action), "every action needs a row in MATRIX"


def can(user: User, action: Action) -> bool:
    """True if the user's role may do this action. Unknown roles may do nothing."""
    return user.role.name in MATRIX[action]


def sees_system_health(user: User) -> bool:
    """System health (Phase 22) shows every company's traffic together: only the admins of the company that runs
    Snip see it, the one whose domain is OPS_COMPANY_DOMAIN. Not set: nobody."""
    return bool(config.OPS_COMPANY_DOMAIN) and can(user, Action.SEE_SYSTEM_HEALTH) and user.company.domain == config.OPS_COMPANY_DOMAIN


def require(action: Action):
    """A route dependency: the signed-in user, or 403 FORBIDDEN_ROLE if their role can't do this."""

    async def check(user: User = Depends(get_current_user)) -> User:
        if not can(user, action):
            log.info("User %s (%s) refused: %s", user.id, user.role.name, action.value)
            raise AppError(403, "FORBIDDEN_ROLE", f"Your role ({user.role.name}) can't do this.")
        return user

    return check
