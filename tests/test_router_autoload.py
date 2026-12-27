"""routers/ 패키지 자동 등록 검증 회귀 테스트."""

from __future__ import annotations

from main import app


def test_autoload_registers_all_existing_routes_without_duplicates() -> None:
    """기존 엔드포인트를 유지하고 기능 추가 후에도 operationId가 중복되지 않는지 검증."""
    paths = app.openapi()["paths"]
    ops = [
        (method.upper(), path)
        for path, methods in paths.items()
        for method in methods
        if method.lower() in {"get", "post", "put", "patch", "delete"}
    ]
    operation_ids = [paths[path][method.lower()]["operationId"] for method, path in ops]
    assert len(ops) >= 43
    assert len(operation_ids) == len(set(operation_ids))

    expected = {
        ("GET", "/health"),
        ("GET", "/health/ready"),
        ("POST", "/api/v2/auth/login"),
        ("GET", "/api/v2/codebook"),
        ("POST", "/api/v2/uploads"),
        ("GET", "/api/v2/years"),
        ("POST", "/api/v2/years/{target_year}/copy-from/{source_year}"),
        ("GET", "/api/v2/criteria/grade-thresholds"),
        ("POST", "/api/v2/submissions/{submission_id}/download-ticket"),
        ("POST", "/api/v2/volunteer/plans"),
        ("POST", "/api/v2/volunteer/records"),
    }
    assert expected.issubset(set(ops))
