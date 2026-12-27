# 진급 마이그레이션과 자동 라우터 등록

진급 준비는 생활규정 설명과 학년도별 봉사 기준을 함께 복제한다. #34는 #38의 스키마 커밋 `e841a2d`를 포함하며 최신 develop의 사용자 동의 이력을 선행 리비전으로 연결한다.

| 리비전 | 선행 리비전 | 변경 |
| --- | --- | --- |
| `0003_user_policy_consents` (develop) | `0002_years` | 약관 및 개인정보 동의 이력 |
| `0003_partc_criteria_imports` (#38 공통 스키마) | `0003_user_policy_consents` | 생활규정 설명, 봉사 기준, 중복 반영 방지 테이블 |
| `0004_promotions` (#34) | `0003_partc_criteria_imports` | 진급 명단 해시, 미리보기 시각, 교사 배정안 |
| `0005_area_description` (#51 연동안) | `0004_promotions` | 인증 영역 설명 |

#34의 단일 head는 `0004_promotions`다. #38과 합칠 때 동일한 Part C 마이그레이션은 하나만 유지한다. #51은 #34 반영 후 위 순서에 맞춰 연결한다. 두 리비전의 숫자 접두사가 같아도 전체 ID와 `down_revision`으로 순서가 정해진다. #38의 `c4919b4`와 같은 마이그레이션을 사용한다.

#52의 자동 등록을 사용한다. `routers/promotions.py`에서 공개한 `router`가 진급 API 6개를 제공한다. 각 파트의 수동 등록 변경은 제외하고 `main.py`를 develop과 동일하게 유지한다.

## 설치 및 검증

- 기존 `0002_years`, `0003_user_policy_consents` 또는 동의 이력 테이블이 이미 있는 최신 `0003_partc_criteria_imports` DB는 백업 후 `alembic upgrade head`를 실행한다.
- 최신 `databases_v2.sql`로 초기화한 빈 DB는 `alembic stamp 0001_baseline_v2` 후 온라인으로 `alembic upgrade head`를 실행한다. 온라인 실행은 기존 컬럼과 테이블을 확인한다.
- `alembic current`와 `alembic heads`의 리비전이 일치하는지 확인한다. 오프라인 SQL 생성은 실제 스키마의 기존 컬럼을 검사할 수 없으므로 이전 버전 스키마에만 사용한다.

## 이전 초안을 적용한 개발 DB

이전 초안에서 `0003_partc_criteria_imports`와 `0004_promotions`를 먼저 적용했다면 선행 리비전이 추가되어도 Alembic이 동의 이력 테이블을 자동으로 만들지 않는다. `user_policy_consents`가 이미 있는 최신 두 리비전에는 아래 절차를 적용하지 않는다. 아래 절차는 `0002_years`까지 정상 적용된 개발 DB에서 `alembic_version`에 이전 리비전 한 행만 있는 경우에 한정한다.

1. 쓰기를 중지하고 복구 가능한 백업을 만든다. `SELECT version_num FROM alembic_version`의 결과가 `0003_promotions`, `0003_partc_criteria_imports`, `0004_promotions` 중 하나인지 확인한다. 그 외의 이력 또는 여러 행이 있으면 이 절차를 사용하지 않는다.
2. 이전 진급 초안은 `promotion_batches`에 `roster_hash`, `source_hash`, `previewed_at`, `teacher_mappings`가 모두 있어야 한다. 이전 Part C 초안과 `0004_promotions`는 `merit_rules.description`, `volunteer_criteria`, `volunteer_import_entries`도 확인한다. 일부만 있으면 먼저 실제 스키마와 변경 이력을 대조한다.
3. 새 코드에서 `alembic stamp --purge 0002_years`로 버전 표지만 다시 기록한다. 이 명령은 기존 버전 기록을 모두 지우므로 위 전제 조건을 충족하는 경우에만 실행한다.
4. `alembic upgrade head`로 동의 이력부터 순서대로 적용한다. 기존 진급 배치 수와 해시, 봉사 기준 및 동의 이력 보존 여부를 확인한다. 이전 초안의 downgrade는 데이터를 제거하므로 전환에 사용하지 않는다.
