# 통합 보안 감사 Part C 후속 패치 (#35)

기준: 최신 develop `2c71ffb`. 기존 PR #13/#19는 이미 팀에서 머지되었으므로 새 feature/part-c-audit-hardening 브랜치에서 후속 패치를 분리했다. 리베이스 후 운영 코어/Part A/DDL/Alembic 변경은 없다.

## 수정 및 재현

1. 인증: 코어 `_require_access_credentials`를 DB/Redis 팩토리 호출보다 먼저 사용한다. 누락·손상·만료·위조 서명 토큰은 multipart 파싱도 하지 않고 401로 거부한다. 가드가 확인한 실시간 Actor를 request.state에서 재사용하고 역할 판정은 코어 require_roles에 위임한다. 일반 조회/수정·파일 없는 계획 제출은 Actor DB 조회 1회다. 파일 업로드는 긴 파일 I/O 이후 JWT/Redis/DB 재검증을 유지하므로 전·후 2회이며, 조회 결과를 요청 간 캐시하지 않는다.
2. 연도 인가: 단건 조회/계획 심사의 선행 가드는 ACTIVE/GRACE_PERIOD의 유효 담임 배정을 허용한다. 이후 범위 SQL과 코어 인가가 실제 리소스 연도·학급을 확인하므로 타 학급·미존재는 동일 404다. 현재 연도에서는 일반교사인 이전 GRACE_PERIOD 담임의 계획/실적 조회·계획 심사와 권한 회수 차단을 HTTP 및 실제 MySQL에서 재현했다. 기본 목록 정책은 변경하지 않는다.
3. DB 정리: 시작/rollback/autocommit 복구 오류에 safe_close_connection을 사용한다. 정리 실패가 원본 AppException/commit 오류/취소를 덮어쓰지 않는다. 정리 오류만 발생하면 오류를 전파하고 연결을 폐기한다. 확정된 rollback만 첨부 삭제/환급 대상으로 인정하며 COMMIT 불확실 상태의 파일 보존은 유지한다.
4. Low — **후속 심사 준비**: VOL-13~17은 현재 구현되어 있지 않다. validate_reviewed_record_budget 검증 함수/역할 검사/회귀 테스트와 연결 규약을 추가했다. 학생의 저장된 예외 플래그를 무시하고 기본 False/None의 교사 확인 값으로 인정 시간을 재검증한다. 이 함수는 승인 상태/점수를 쓰지 않는다. 향후 엔드포인트는 행 인가 및 학생 FOR UPDATE 후 이 함수를 호출하고 교사 확인 값을 저장해야 한다. API 연결이 완료되었다고 보고하지 않는다.
5. Low — 테스트 타임존: tests/integration/conftest.py를 +00:00으로 통일했다. 가짜 커넥션으로 실제 fixture가 UTC SET을 실행하는지 확인하고 실제 MySQL에서도 session.time_zone을 확인했다.

## 검증 결과

| 검사 | 결과 |
| --- | --- |
| Ruff | PASS |
| Domain SAST | 52 files / 0 ERROR / 0 WARNING / 0 suppressed |
| pytest -q | 228 passed / 5 skipped |
| pytest -q -m security | 165 passed / 3 skipped / 65 deselected |
| 신규 감사 재현 회귀 | 19 passed (전체 suite에 포함) |
| 실제 MySQL 8.0 + Redis 7 | 3 passed |
| Semgrep Part C | 157 rules / 15 files / 0 findings / scanner errors 0 |
| Semgrep 전체 | 157 rules / 55 files / 기존 6 findings / scanner errors 0 |
| CodeQL security-extended | 최신 develop 기준/패치 모두 13건 / 신규 0건 / Part C 운영 코드 0건 |
| Ruff S | 전체 920건 / Part C 운영 코드 0건 |
| pip-audit strict | 알려진 취약점 없음 |

기본 skip 5개 중 Part C 계획/실적/Redis 통합 3개는 별도 격리 환경에서 명시적으로 검증했다. 나머지 Part B 외부 인프라 검증을 수행했다고 주장하지 않는다. 테스트 컨테이너는 임의 loopback 포트/전용 partc_test DB를 사용했고 종료 후 컨테이너·임시 접속정보를 제거했다.

CodeQL은 CLI 2.27.6 / python-queries 1.9.2의 python-security-extended를 사용했다. 최신 develop을 별도 추출해 동일 엔진으로 분석했으며 rule/file/line 기준 신규 탐지는 없다. 기존 탐지는 core/audit.py 1, core/storage.py 6, core/email.py 4, routers/system.py 2다. Semgrep 기존 6건은 main.py 설정 2건과 bootstrap_admin.py 설정 4건이다. Ruff S 전체는 테스트 assert 및 기존 코드 항목을 포함하므로 전체 0건이라고 보고하지 않는다. Bandit/Trivy/Gitleaks는 PATH/프로젝트 venv에 없어 실행하지 않았다.

## 재현 명령

```sh
ruff check . && python3 scripts/sast_domain_check.py && pytest -q
pytest -q -m security
pytest -q tests/test_volunteer_auth_guard.py tests/test_volunteer_year_scope.py \
  tests/test_volunteer_db_cleanup.py tests/test_volunteer_review_contract.py
PARTC_MYSQL_CONFIG=<격리 loopback partc_test DB JSON> PARTC_REDIS_CONFIG=<격리 Redis JSON> \
  pytest -q tests/integration/test_volunteer_plans_mysql.py \
  tests/integration/test_volunteer_records_mysql.py tests/integration/test_volunteer_uploads_redis.py
semgrep scan --config p/python --config .semgrep/part-c.yml \
  --include 'routers/volunteer*.py' --include 'services/volunteer*.py' --include 'schemas/volunteer*.py' \
  --error --strict --metrics=off .
ruff check --select S .
pip freeze --exclude-editable > /tmp/partc35-requirements.txt
pip-audit --strict --no-deps --disable-pip -r /tmp/partc35-requirements.txt
```

원본 JSON/SARIF/로그는 로컬 검사결과/part-c-35/에 보존한다. Public 요청/응답 DTO는 바꾸지 않았으며 상세 동작 규약은 docs/V2_API_CONTRACT.md를 갱신했다.
