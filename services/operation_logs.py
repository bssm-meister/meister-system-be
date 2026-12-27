"""Keep credentials and search terms out of request-line logs without changing log formats."""

import logging

from httpx import URL

_PRIVATE_PATHS = (
    "/api/v2/admin/users",
    "/api/v2/admin/graduates",
    "/api/v2/notifications/stream",
    "/api/v2/batch/tasks/",
    "/api/v2/uploads/exports/",
    "/hub/schoolInfo",
    "/hub/classInfo",
)
_INVITATIONS = "/api/v2/admin/users/invitations/"


def _redact(value):
    if not isinstance(value, (str, URL)):
        return value
    raw = str(value)
    # Leave already sanitized URLs and unrelated log arguments unchanged.
    if "?" not in raw and _INVITATIONS not in raw:
        return value
    if any(path in raw for path in _PRIVATE_PATHS):
        clean = raw.partition("?")[0]
        if _INVITATIONS in clean:
            clean = clean.partition(_INVITATIONS)[0] + _INVITATIONS + "[REDACTED]"
        return clean
    return value


class OperationLogFilter(logging.Filter):
    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(_redact(value) for value in record.args)
        return True


_REQUEST_FILTER = OperationLogFilter()


def protect_request_logs():
    for name in ("httpx", "uvicorn.access", "meister.middleware"):
        logger = logging.getLogger(name)
        logger.addFilter(_REQUEST_FILTER)
