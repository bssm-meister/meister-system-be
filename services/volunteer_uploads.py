"""공통 업로드 예산을 공유하고 실패한 계획서의 바이트 예약만 원자적으로 환급합니다."""

from uuid import uuid4

from fastapi import UploadFile

from core.authorization import Actor
from core.circuit_breaker import StrictRedisWrapper
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit
from core.storage import delete_upload_files_safely, save_upload_file

_DAILY_BYTES = 500 * 1024 * 1024
_CONSUME_BYTES = """
-- PLAN_UPLOAD_RESERVE: receipt는 해당 quota bucket과 동시에 만료됩니다.
local cur = tonumber(redis.call('GET', KEYS[1]) or '0')
local inc = tonumber(ARGV[1])
if cur + inc > tonumber(ARGV[2]) then return -1 end
local nxt = redis.call('INCRBY', KEYS[1], inc)
if redis.call('TTL', KEYS[1]) < 0 then redis.call('EXPIRE', KEYS[1], ARGV[3]) end
redis.call('PSETEX', KEYS[2], math.max(1, redis.call('PTTL', KEYS[1])), inc)
return nxt
"""
_REFUND_BYTES = """
-- PLAN_UPLOAD_REFUND: 단회 receipt로 이 요청의 양만 환급; 다른 업로드/새 날짜 예산은 보존.
local amount = redis.call('GET', KEYS[2])
if not amount then return 0 end
local cur = redis.call('GET', KEYS[1])
if cur then redis.call('DECRBY', KEYS[1], math.min(tonumber(cur), tonumber(amount))) end
redis.call('DEL', KEYS[2])
return 1
"""


async def discard_plan_attachment(saved: dict, actor: Actor, redis: StrictRedisWrapper) -> None:
    try:
        await delete_upload_files_safely([saved["file_path"]])
    finally:
        await redis.eval(_REFUND_BYTES, 2, f"quota:upload:bytes:{actor.uuid}", saved["quota_receipt"])


async def save_plan_attachment(
    file: UploadFile, actor: Actor, redis: StrictRedisWrapper, *, category: str = "volunteer_plans"
) -> dict:
    # 횟수는 성공 건수가 아닌 시도 횟수입니다. 실패 시에도 유지해 반복 시도를 제한합니다.
    await check_rate_limit(redis, f"rl:upload:{actor.uuid}", limit=10, window_seconds=60)
    await check_rate_limit(redis, f"quota:upload:count:{actor.uuid}", limit=100, window_seconds=86400)
    key = f"quota:upload:bytes:{actor.uuid}"
    if int(await redis.get(key) or 0) >= _DAILY_BYTES:
        raise AppException(ErrorCode.RATE_LIMIT_EXCEEDED, "일일 파일 업로드 용량 한도를 초과했습니다.")
    saved = await save_upload_file(file, category=category)
    saved["quota_receipt"] = f"quota:upload:receipt:{actor.uuid}:{uuid4().hex}"
    try:
        consumed = await redis.eval(
            _CONSUME_BYTES, 2, key, saved["quota_receipt"], int(saved["file_size"]), _DAILY_BYTES, 86400
        )
        if int(consumed) < 0:
            raise AppException(ErrorCode.RATE_LIMIT_EXCEEDED, "일일 파일 업로드 용량 한도를 초과했습니다.")
    except BaseException:
        await discard_plan_attachment(saved, actor, redis)
        raise
    return saved
