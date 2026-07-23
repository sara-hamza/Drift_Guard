"""The role model and hierarchy.

Pure domain logic, deliberately free of FastAPI and database imports so it can be
reasoned about (and tested) on its own. `app.api.deps` builds the request-time
dependencies on top of this.

Roles are hierarchical: `admin` implies `operator` implies `viewer`. A route therefore
declares only the *minimum* role it needs instead of enumerating everything above it.
"""

from __future__ import annotations

import enum


class Role(str, enum.Enum):
    """The three roles from the design, ordered least to most privileged."""

    viewer = "viewer"
    operator = "operator"
    admin = "admin"


#: Higher rank implies every lower-ranked role.
RANK: dict[Role, int] = {Role.viewer: 1, Role.operator: 2, Role.admin: 3}


def role_rank(names: list[str]) -> int:
    """Highest privilege level among the given role names (0 if none are recognised)."""
    best = 0
    for name in names:
        try:
            best = max(best, RANK[Role(name)])
        except ValueError:
            continue  # an unknown role name grants nothing
    return best


def satisfies(names: list[str], minimum: Role) -> bool:
    """True when the given roles meet or exceed `minimum`."""
    return role_rank(names) >= RANK[minimum]
