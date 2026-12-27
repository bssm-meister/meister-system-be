"""실제 Redis 7의 Lua 원자성·단회 환급·버킷 만료를 검증합니다."""

import asyncio
import io
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import UploadFile
from redis.asyncio import Redis

from core.authorization import Actor
from core.circuit_breaker import CircuitBreaker, StrictRedisWrapper
from core.config import get_settings
from core.exceptions import AppException, ErrorCode
from services.volunteer_uploads import (
    _CONSUME_BYTES,
    _REFUND_BYTES,
    discard_plan_attachment,
    save_plan_attachment,
)


@pytest.mark.integration
@pytest.mark.security
async def test_real_redis_upload_quota_receipts_and_expiry(tmp_path, monkeypatch):
    path = os.environ.get("PARTC_REDIS_CONFIG")
    if not path:
        pytest.skip("PARTC_REDIS_CONFIG is required for isolated Redis tests")
    cfg = json.loads(Path(path).read_text())
    if cfg.get("host") != "127.0.0.1":
        pytest.fail("Only isolated loopback Redis is supported")
    raw = Redis(**cfg)
    redis = StrictRedisWrapper(raw, breaker=CircuitBreaker("partc-quota"), timeout_seconds=2)
    actor = Actor(uuid=str(uuid4()), id="test", name="Test", role="student", role_code=0, student_id=1)
    settings = get_settings()
    monkeypatch.setattr(settings, "UPLOAD_ROOT", str(tmp_path))
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    key = "quota:upload:bytes:" + actor.uuid
    files = []

    def upload():
        file = UploadFile(io.BytesIO(b"12345678"), filename="plan.txt")
        files.append(file)
        return file

    try:
        saved = await save_plan_attachment(upload(), actor, redis)
        assert int(await raw.get(key)) == 8
        await raw.incrby(key, 100)  # 동시 일반 업로드의 바이트를 환급하면 안 됩니다.
        await discard_plan_attachment(saved, actor, redis)
        await discard_plan_attachment(saved, actor, redis)  # 재시도는 멱등적이어야 합니다.
        assert int(await raw.get(key)) == 100
        assert await raw.ttl(key) > 0
        assert not [p for p in tmp_path.rglob("*") if p.is_file()]

        limit = 500 * 1024 * 1024
        await raw.set(key, limit - 10, ex=60)
        results = await asyncio.gather(
            save_plan_attachment(upload(), actor, redis),
            save_plan_attachment(upload(), actor, redis),
            return_exceptions=True,
        )
        accepted = [r for r in results if isinstance(r, dict)]
        rejected = [r for r in results if isinstance(r, AppException)]
        assert len(accepted) == len(rejected) == 1
        assert rejected[0].error_code == ErrorCode.RATE_LIMIT_EXCEEDED
        assert int(await raw.get(key)) == limit - 2
        assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 1
        await discard_plan_attachment(accepted[0], actor, redis)
        assert int(await raw.get(key)) == limit - 10

        # 이전 날짜의 영수증이 만료된 뒤 새 날짜의 사용량을 감소시켜서는 안 됩니다.
        receipt = "quota:upload:receipt:" + actor.uuid + ":expiry"
        await raw.set(key, 0, px=80)
        await raw.eval(_CONSUME_BYTES, 2, key, receipt, 8, limit, 86400)
        assert 0 <= await raw.pttl(receipt) <= 80
        await asyncio.sleep(0.12)
        await raw.set(key, 200, ex=60)
        assert await raw.eval(_REFUND_BYTES, 2, key, receipt) == 0
        assert int(await raw.get(key)) == 200
    finally:
        for file in files:
            await file.close()
        async for found in raw.scan_iter(match="*" + actor.uuid + "*"):
            await raw.delete(found)
        await raw.aclose()
