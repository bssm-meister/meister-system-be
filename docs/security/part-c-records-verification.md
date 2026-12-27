# Part C VOL-07~11 구현 및 보안 검증 (#18)

## 범위와 진척

- POST /api/v2/volunteer/records: 증빙 필수 학생 신청
- GET /api/v2/volunteer/records: 소유권/연도별 학급 SQL 범위의 페이징 목록
- GET /api/v2/volunteer/records/{record_id}: 비공개/미존재 동일 404 상세
- PATCH /api/v2/volunteer/records/{record_id}: 미승인 본인 신청의 버전 조건 수정/재제출
- DELETE /api/v2/volunteer/records/{record_id}: 버전 조건 소프트 삭제/관리자 정리

기존 VOL-01~06 6개 + 신규 VOL-07~11 5개 = Part C 계약 API 36개 중 11개(약 30.6%)를 구현했다. 이는 API 개수 기준이며 업무 난이도 가중 진척률이나 develop 반영률은 아니다. 실적 심사/직접 부여/엑셀/통계/상벌점/알림은 후속 범위다.

**선행 PR #13 (b67fe11)에 의존한다.** 최신 origin/develop(30350ac)에서 feature/volunteer-records를 만든 뒤 #13 코드를 fast-forward로 재사용했다. develop 대상 PR diff에는 미머지 #13 변경도 포함된다. #13을 담당자가 먼저 반영하면 증분 리뷰가 가능하다. 이 작업에서 PR을 머지하지 않는다.

## 보안과 동시성

Strict DTO로 신청자/승인 시간/상태/출처/징계 플래그/파일 경로를 서버 전용으로 제한한다. 승인된 본인·동일 학년도 계획서의 기간·장소·카테고리를 검사하며, 계획서가 없으면 포털 확인번호가 필요하다. 번호 존재 검사는 외부 기관 진위 검증이 아니며 후속 교사 심사에서 실제 증빙을 확인해야 한다.

동결 코어의 인증/학생 인가/요청 제한/파일 검사/일회용 티켓/감사/낙관적 락을 재사용한다. 요청 제한과 전체 바이트 제한은 파싱보다 먼저 적용한다. 파일 저장·파싱·Redis I/O 동안 DB 세션이나 트랜잭션을 유지하지 않는다. COMMIT 결과 불확실 시 첨부를 삭제하지 않는다.

학생 행 FOR UPDATE로 같은 학생의 실적 쓰기를 직렬화하고 일일·학기 합산을 검사한다. 미승인 신청은 applied_hours, 승인 건은 approved_hours(없으면 applied_hours)를 사용하고 삭제/반려/취소/징계/비산입 건을 제외한다. 수정 행은 합산에서 제외한다. 이후 VOL-13~17 구현도 동일 학생 잠금 규약을 따라야 한다. 85시간/인증 점수 확정은 승인 실적만 기존 calculator SSOT에서 처리한다.

GET 포함 민감 조회·변경은 IP, actor UUID, 대상 ID, 버전/상태 및 변경 전후를 동일 트랜잭션으로 감사한다. 감사 로그에는 이름/학번/활동 본문/확인번호/원본 파일명을 넣지 않는다. 응답은 인가된 활동 본문을 포함하되 이름/학번/확인번호/원본 파일명은 제외한다. 목록은 삭제 학생/계정을 SQL에서 제외하고 N+1을 실행하지 않는다.

## 최종 검증

| 검사 | 결과 |
| --- | --- |
| ruff check . | PASS |
| python3 scripts/sast_domain_check.py | 40 files / 0 ERROR / 0 WARNING / 0 suppressed |
| pytest -q | 146 passed / 4 skipped |
| pytest -q -m security | 110 passed / 3 skipped / 37 deselected |
| 신규 HTTP/DTO/계약 회귀 | 32개 통과 (전체 pytest에 포함) |
| 실제 MySQL 8.0 + Redis 7 통합 | 2 passed |
| 같은 DB에서 실적 통합 테스트 반복 | 1 passed |
| Semgrep Part C (p/python + .semgrep/part-c.yml) | 157 rules / 14 files / 0 findings / scanner errors 0 |
| Semgrep 전체 | 157 rules / 42 files / 기존 6 findings / scanner errors 0 |
| CodeQL security-extended | 전체 12건 / develop 30350ac 대비 신규 0건 / Part C 운영 코드 0건 |
| Ruff S | 전체 776건 / Part C 운영 코드 0건 |
| pip-audit strict | 알려진 취약점 없음 |

기본 skip은 외부 인프라 통합 테스트다. 신규 MySQL/Redis 통합 2개는 별도 격리 환경에서 명시적으로 실행했다. 실제 DB에서 같은 학생 1.5h 동시 신청 중 1개만 성공하고 다른 1개는 일일 상한 거부, 같은 version 동시 수정 중 1개만 성공/1개 409, 학급 격리, 학기 20h 상한, 감사 트리거 실패 후 롤백/autocommit 복구, 실패 파일 삭제/바이트 환급을 검증했다. 반복 실행에서는 이전 학급 테스트 데이터의 영향을 막도록 학생 필터를 사용했다.

Semgrep 기존 6건은 main.py 설정 2건과 bootstrap_admin.py 설정 4건이다. CodeQL 12건은 core/audit.py 1, core/storage.py 6, core/email.py 4, routers/system.py 1이다. Ruff S는 신규 테스트 assert 및 기존 코드 항목을 포함하므로 전체 0건이라고 보고하지 않는다. CodeQL CLI 2.27.6 / python-queries 1.9.2를 사용했다. Bandit/Trivy/Gitleaks는 PATH 및 프로젝트 venv에 없어 실행하지 않았다. 동결 core/DDL/Alembic 변경은 없다.

## 재현

```sh
ruff check . && python3 scripts/sast_domain_check.py && pytest -q
pytest -q -m security
pytest -q tests/test_volunteer_records.py
PARTC_MYSQL_CONFIG=<격리 loopback partc_test DB JSON> PARTC_REDIS_CONFIG=<격리 Redis JSON> \
  pytest -q tests/integration/test_volunteer_records_mysql.py tests/integration/test_volunteer_uploads_redis.py
semgrep scan --config p/python --config .semgrep/part-c.yml \
  --include 'routers/volunteer*.py' --include 'services/volunteer*.py' --include 'schemas/volunteer*.py' \
  --strict --error --metrics=off .
ruff check --select S .
pip freeze --exclude-editable > /tmp/partc-requirements.txt
pip-audit --strict --no-deps --disable-pip -r /tmp/partc-requirements.txt
```

테스트 컨테이너는 임의 loopback 포트로 격리했고 검증 후 컨테이너와 임시 접속정보를 제거했다. 원본 JSON/SARIF/로그는 로컬 `검사결과/part-c-18/`에 보존한다. 표준 계약과 생성 OpenAPI는 docs/V2_API_CONTRACT.md 및 docs/openapi_v2.yaml을 참고한다.
