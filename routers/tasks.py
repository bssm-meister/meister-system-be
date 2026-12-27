from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Path, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials

from core.authorization import Actor, get_current_user_with_query_token, http_bearer
from core.database import get_redis
from core.exceptions import AppException, ErrorCode
from core.security import get_client_ip
from schemas import tasks as views
from schemas.common import SrFormat
from schemas.tasks import Task
from services import streams, tasks
from services.operations import get_current_operator, require_school_staff, throttle
from services.partd_sessions import alive
from services.volunteer_db import plan_database

router = APIRouter(tags=["Part D - Admin Ops & AI"])
TaskID = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,36}$")]
SSE = {200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}}


async def get_current_stream_actor(
    request: Request,
    ticket: str | None = None,
    credentials: HTTPAuthorizationCredentials | None = Depends(http_bearer),
    redis: Any = Depends(get_redis),
) -> Actor:
    if not ticket and not credentials:
        raise AppException(ErrorCode.UNAUTHORIZED)
    async with plan_database() as conn:
        actor = await get_current_user_with_query_token(
            request=request, ticket=ticket, token=None, credentials=credentials, conn=conn, redis=redis
        )
    if not await alive(actor, redis, request):
        raise AppException(ErrorCode.UNAUTHORIZED)
    return actor


@router.post("/batch/tasks", status_code=202)
async def create_batch(
    request: Request,
    body: Task,
    background: BackgroundTasks,
    actor: Actor = Depends(require_school_staff),
    redis: Any = Depends(get_redis),
) -> SrFormat[views.CreatedTask]:
    await throttle(request, actor, redis, 6)
    data = await tasks.enqueue(actor, redis, get_client_ip(request), body, background, request=request)
    return SrFormat.ok(data=data, message="배치 작업을 등록했습니다.", status_code=202)


@router.get("/batch/tasks/{task_id}")
async def batch_status(
    request: Request, task_id: TaskID, actor: Actor = Depends(get_current_operator), redis: Any = Depends(get_redis)
) -> SrFormat[views.TaskInfo]:
    await throttle(request, actor, redis, 120)
    return SrFormat.ok(data=await tasks.status(actor, redis, task_id), message="배치 작업 상태를 조회했습니다.")


@router.get("/batch/tasks/{task_id}/progress", response_class=StreamingResponse, responses=SSE)
async def batch_progress(
    request: Request, task_id: TaskID, actor: Actor = Depends(get_current_stream_actor), redis: Any = Depends(get_redis)
):
    await throttle(request, actor, redis)
    row = await tasks.status(actor, redis, task_id)
    return streams.LimitedStream(streams.progress_events(request, actor, redis, row), actor, redis)


@router.get("/notifications/stream", response_class=StreamingResponse, responses=SSE)
async def notification_stream(
    request: Request,
    last_event_id: Annotated[int | None, Header(ge=0, le=9223372036854775807)] = None,
    actor: Actor = Depends(get_current_stream_actor),
    redis: Any = Depends(get_redis),
):
    await throttle(request, actor, redis)
    rows = await streams.notifications(actor, last_event_id)
    return streams.LimitedStream(
        streams.notification_events(request, actor, redis, last_event_id, rows),
        actor,
        redis,
    )
