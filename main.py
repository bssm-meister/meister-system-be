"""
main.py - 부산소프트웨어마이스터고등학교 마이스터 역량인증제 V2 FastAPI 엔트리포인트.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Any, Dict

from fastapi import FastAPI

from core.config import get_settings
from core.database import close_pools, init_pools
from core.middleware import register_exception_handlers, register_middlewares
from routers import auth_router, system_router, uploads_router
from schemas.common import SrFormat, now_kst_iso


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """애플리케이션 기동/종료 시 환경 검증 및 DB/Redis 풀을 관리합니다."""
    cfg = get_settings()
    cfg.validate_production_secrets()
    if os.getenv("TESTING", "").strip().lower() not in ("1", "true", "yes"):
        await init_pools()
    try:
        yield
    finally:
        if os.getenv("TESTING", "").strip().lower() not in ("1", "true", "yes"):
            await close_pools()


app = FastAPI(
    title="부산소프트웨어마이스터고 역량인증제 V2 백엔드 API",
    version="2.0.0",
    docs_url="/api/v2/docs",
    redoc_url="/api/v2/redoc",
    openapi_url="/api/v2/openapi.json",
    lifespan=lifespan,
)

register_middlewares(app)
register_exception_handlers(app)


@app.get("/health", tags=["Platform"])
async def health_check() -> Dict[str, Any]:
    """컨테이너 헬스체크 엔드포인트."""
    return SrFormat.ok(
        data={"status": "UP", "version": "2.0.0"},
        message="서버가 정상 동작 중입니다.",
        metadata={"server_time": now_kst_iso()},
    ).model_dump()


app.include_router(auth_router, prefix="/api/v2")
app.include_router(uploads_router, prefix="/api/v2")
app.include_router(system_router, prefix="/api/v2")
