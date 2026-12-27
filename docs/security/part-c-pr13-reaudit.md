# PR #13 재감사 후속 수정

수정 전 기준: `f436a9f`, develop 기준: `30350ac`.

## 수정과 회귀 테스트

1. `PlanGuardRoute`가 입력 검증과 multipart 파싱 전에 동결 코어의 실시간 인증 및 계정별 요청 제한을 실행한다. 잘못된 query/form/JSON도 요청 예산을 소비한다. 기존 핸들러의 역할/행 단위 인가와 변경 전 세션 재검증은 유지한다. Content-Length 및 실제 수신 바이트를 51 MiB로 제한한다(파일 자체 50 MiB 제한은 동결 storage가 유지). 한도 초과 요청은 파서 진입 전에 차단하며, 청크 multipart의 크기 초과 시 파서 임시 파일을 닫는다.
2. 트랜잭션 결과를 구분해 COMMIT 시작 이전의 확정된 롤백만 첨부 삭제/바이트 환급을 허용한다. COMMIT 확인 응답 유실, 롤백 실패, 커밋 후 세션 정리 실패처럼 결과가 불확실하면 파일과 예약을 보존한다. 불확실한 실패에서 생길 수 있는 미참조 파일은 DB 참조 확인 후 운영 정리가 필요하며, 응답 실패 자체를 성공으로 가장하지 않는다.
3. GRACE_PERIOD의 심사에 한해 이전 학적의 PROMOTED 상태를 허용한다. 현재 ENROLLED/RETAINED, 해당 연도 학급 배정, 행 단위 인가, 잠금/낙관적 버전 검사는 유지한다. 전출 학생과 회수된 담임 권한은 계속 차단한다.

추가된 보안 테스트는 9개 케이스다. 기존 100건 목록 테스트도 1건과 100건의 실제 SQL 수가 동일한지 비교하도록 보강했다. 파싱 전 인증 때문에 발생하는 일정한 인증 조회와 행별 N+1을 구분한다.

수정 전 코드를 별도 `/tmp` 디렉터리에 추출하고 같은 핵심 재현 테스트 6개를 실행했다. 잘못된 입력 예산 1개, 커밋 응답 유실 2개, 진급 후 정상 심사 1개가 실패했고, 전출/권한 회수 차단 2개는 통과했다. COMMIT 응답 유실은 실제 임시 파일과 DB/Redis 테스트 더블을 사용한 오류 주입이며 실제 MySQL 네트워크 장애 실험은 아니다.

## 재현 명령

```sh
ruff check .
python3 scripts/sast_domain_check.py
pytest -q
pytest -q -m security
pytest -q tests/test_volunteer_plans.py -k 'invalid_inputs_consume or body_limit or uncertain_commit or promoted_previous or oversized_chunked or hundred_rows'
semgrep scan --config p/python --config .semgrep/part-c.yml \
  --include 'routers/volunteer*.py' --include 'services/volunteer*.py' \
  --include 'schemas/volunteer_plans.py' --error --strict --metrics=off .
ruff check --select S .
pip freeze --exclude-editable > /tmp/partc-requirements.txt
pip-audit --strict --no-deps --disable-pip -r /tmp/partc-requirements.txt
```

CodeQL: Python security-extended / CLI 2.27.6 / python-queries 1.9.2. 기존 비교 기준은 develop `30350ac`.

## 정적 분석 및 의존성 검사

| 검사 | 결과 |
| --- | --- |
| Ruff 일반 검사 | PASS |
| 도메인 SAST | 35 files / 0 ERROR / 0 WARNING / 0 suppressed |
| Semgrep Part C | 157 rules / 9 files / 0 findings / scanner errors 0 |
| Semgrep 전체 | 157 rules / 37 files / 기존 6 findings / scanner errors 0 |
| CodeQL security-extended | 전체 12건 / develop baseline 대비 신규 0건 / Part C 운영 코드 0건 |
| Ruff S | 전체 688건 / Part C 운영 코드 0건 |
| pip-audit strict | 알려진 취약점 없음 |

Semgrep 전체의 기존 항목은 main.py 설정 2건, bootstrap_admin.py 설정 4건이다. CodeQL 기존 항목은 core/audit.py 1건, core/storage.py 6건, core/email.py 4건, routers/system.py 1건이다. Ruff S는 새 회귀 테스트의 assert 및 기존 코드 항목을 포함하므로 전체 PASS 또는 0건으로 보고하지 않는다. Bandit/Trivy/Gitleaks는 PATH와 프로젝트 가상환경에 설치되어 있지 않아 실행하지 않았다.

실제 MySQL/Redis 통합 테스트는 이번 수정 검증에서 재실행하지 않았다. 기본 pytest의 외부 인프라 관련 skip과 이전 PR에서 수행한 통합 검증을 구분한다. 동결 core, DDL, Alembic 변경은 없다. PR은 develop 대상이며 머지하지 않는다.

## 최종 테스트 결과

- `ruff check . && python3 scripts/sast_domain_check.py && pytest -q`: PASS, **114 passed / 3 skipped**.
- `pytest -q -m security`: **78 passed / 2 skipped / 37 deselected**.
- 새 보안 회귀 9개 + 기존 SQL 일정성 비교 1개: **10 passed / 41 deselected**.
- 수정 전 기준에 같은 핵심 재현 테스트 적용: **4 failed / 2 passed**(결함을 검출하는지 확인하기 위한 의도된 실패).

푸시 직전 `git pull --no-rebase origin develop` 결과는 Already up to date였다. 기능 브랜치에 원자 단위 코드 수정 4개와 이 검증 보고서 커밋을 추가했다. 원본 main/develop 직접 Push 및 PR Merge는 수행하지 않았다.
