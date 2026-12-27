"""요청의 가드에서 확인한 Actor를 재사용하며 역할 판정은 동결 코어에 위임합니다."""

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials

from core.authorization import Actor, http_bearer
from core.authorization import require_roles as core_require_roles
from core.exceptions import AppException, ErrorCode


async def get_plan_actor(
    request: Request,
    _credentials: HTTPAuthorizationCredentials | None = Depends(http_bearer),
) -> Actor:
    actor = getattr(request.state, "volunteer_actor", None)
    if not isinstance(actor, Actor):
        raise AppException(ErrorCode.UNAUTHORIZED)
    return actor


def require_roles(*roles: str | int):
    check = core_require_roles(*roles)

    async def role_dependency(actor: Actor = Depends(get_plan_actor)) -> Actor:
        return await check(actor=actor)

    return role_dependency
