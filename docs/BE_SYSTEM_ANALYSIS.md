# 마이스터 인증제 백엔드(`BE/`) 시스템 분석 · 기능 명세 · 결함 리포트

> **분석 범위**: `/Users/satellite/개발/meister-backend/BE` 백엔드 코드베이스 및 SQL/문서 전반 (프론트엔드 `FE/` 제외)

---

## 1. 시스템 개요 및 아키텍처

### 1.1 기술 스택 (`BE/requirements.txt`)
| 영역 | 패키지 및 고정 버전 | 용도 |
| :--- | :--- | :--- |
| **웹 프레임워크 / ASGI** | `fastapi==0.143.0`, `starlette==1.8.0`, `uvicorn==0.54.0`, `pydantic==2.14.1` | 비동기 REST API, 요청/응답 스키마 검증 |
| **데이터베이스 / 캐시** | `asyncmy==0.2.16`, `redis==8.1.0` | 비동기 MySQL 커넥션 풀, Redis 캐시 · Rate Limit · Pub/Sub |
| **인증 / 암호화** | `pyjwt==2.15.1`, `bcrypt==5.0.0`, `passlib==1.7.4`, `cryptography==50.0.2` | JWT(Access Token), 비밀번호 해싱, API 키 등 암호화 |
| **외부 HTTP / 파일 / 메일** | `httpx==0.28.1`, `python-multipart==0.0.32`, `aiosmtplib==5.1.3` | 멀티 프로바이더 AI · NEIS API 호출, 파일 업로드, OTP 메일 |
| **문서 / 엑셀 파싱·생성** | `openpyxl==3.1.5`, `reportlab==5.0.1` | 일괄 등록 Excel 파싱, 통계 XLSX/PDF 내보내기 |
| **환경설정 / 관제 UI** | `python-dotenv==1.2.4`, `rich==15.0.0` | `.env` 로드, UDP 로그 실시간 터미널 모니터(`monitor.py`) |

---

### 1.2 디렉터리 및 모듈 구성
- **엔트리포인트 & 공통 포맷**
  - [BE/main.py](file:///Users/satellite/개발/meister-backend/BE/main.py): FastAPI 앱(`Meister API v1.0.0`), `lifespan`, CORS/보안 헤더 미들웨어, 전역 예외 핸들러, 헬스체크/파일 서빙/티켓/GC 라우트, 도메인 라우터 마운트
  - [BE/database.py](file:///Users/satellite/개발/meister-backend/BE/database.py): 비동기 MySQL 풀 및 Redis 클라이언트 관리
  - [BE/sr_format.py](file:///Users/satellite/개발/meister-backend/BE/sr_format.py): 표준 응답 래퍼(`SrFormat`) 정의
  - [BE/databases.sql](file:///Users/satellite/개발/meister-backend/BE/databases.sql): 전체 18개 테이블 DDL 및 초기 시드
- **코어 모듈 (`BE/core/`)**
  - [BE/core/security.py](file:///Users/satellite/개발/meister-backend/BE/core/security.py): JWT 발급/검증, `normalize_role`, JTI 블랙리스트·사용자 단위 토큰 폐기, 60초 다운로드 티켓 발급/소비
  - [BE/core/authorization.py](file:///Users/satellite/개발/meister-backend/BE/core/authorization.py): 3계층(관리자/담임/전담교사) 데이터 접근 범위 및 권한 제어
  - [BE/core/circuit_breaker.py](file:///Users/satellite/개발/meister-backend/BE/core/circuit_breaker.py): `CircuitBreaker` 상태 머신 및 `SafeRedisWrapper`
  - [BE/core/calculator.py](file:///Users/satellite/개발/meister-backend/BE/core/calculator.py): 8종 배점 유형 · 복합 규칙 · 영역/전체 인증 판정 엔진
  - [BE/core/academic.py](file:///Users/satellite/개발/meister-backend/BE/core/academic.py): `async def get_current_academic_year()` 학년도 산출
  - [BE/core/storage.py](file:///Users/satellite/개발/meister-backend/BE/core/storage.py): `LocalStorageBackend`, `S3StorageBackend`(스텁), 매직바이트/확장자 검증, 고아 파일 GC
  - [BE/core/batch_manager.py](file:///Users/satellite/개발/meister-backend/BE/core/batch_manager.py): `BatchTaskManager` (메모리 + Redis + Pub/Sub SSE 진행률/에러 CSV)
  - [BE/core/ai_provider.py](file:///Users/satellite/개발/meister-backend/BE/core/ai_provider.py): Gemini / OpenAI / Claude / OpenAI-Compatible 통합 LLM 호출기
  - [BE/core/text_analyzer.py](file:///Users/satellite/개발/meister-backend/BE/core/text_analyzer.py): LLM 장애/미설정 시 한국어 키워드·n-gram 기반 로컬 분류 폴백
  - [BE/core/excel_parser.py](file:///Users/satellite/개발/meister-backend/BE/core/excel_parser.py), [BE/core/pdf.py](file:///Users/satellite/개발/meister-backend/BE/core/pdf.py), [BE/core/neis.py](file:///Users/satellite/개발/meister-backend/BE/core/neis.py), [BE/core/email.py](file:///Users/satellite/개발/meister-backend/BE/core/email.py), [BE/core/audit.py](file:///Users/satellite/개발/meister-backend/BE/core/audit.py)
  - [BE/core/logger.py](file:///Users/satellite/개발/meister-backend/BE/core/logger.py): 민감정보 마스킹 및 UDP JSON 브로드캐스트 로거(`setup_logger("meister")`, `log_otp`)
- **도메인 라우터 (`BE/routers/`)**
  - `auth.py`, `students.py`, `submissions.py`, `points.py`, `teachers.py`, `admin.py`, `admin_criteria.py`, `admin_batch.py`, `ai.py`, `ai_teacher.py`, `ai_admin.py`
- **스크립트 & 참고 문서**
  - [BE/scripts/seed_initial_data.py](file:///Users/satellite/개발/meister-backend/BE/scripts/seed_initial_data.py), [BE/scripts/monitor.py](file:///Users/satellite/개발/meister-backend/BE/scripts/monitor.py)
  - [BE/API_CONTRACT.md](file:///Users/satellite/개발/meister-backend/BE/API_CONTRACT.md), [BE/IMPROVEMENT_AREAS.md](file:///Users/satellite/개발/meister-backend/BE/IMPROVEMENT_AREAS.md)

---

### 1.3 애플리케이션 부트스트랩 및 미들웨어 (`BE/main.py`)
1. **Lifespan 관리**: 기동 시 MySQL 및 Redis 커넥션 풀을 초기화하고, `submissions_logs` 및 `merits_log`의 `modifier_uuid` 컬럼을 `VARCHAR(36) NULL`로 자동 보정(`ALTER TABLE ... MODIFY COLUMN`)하여 관리자/시스템 자동 재계산 로그 등 NULL 수정자 기록을 허용합니다.
2. **CORS 정책**: 허용 Origin 기본값은 localhost `3000`/`5173` 포트이며, 설정에 `"*"`가 포함되면 자동으로 `allow_credentials=False`로 전환합니다.
3. **보안 헤더 미들웨어 (`add_security_headers`)**:
   - `X-Content-Type-Options: nosniff`
   - `X-Frame-Options: DENY`
   - `X-XSS-Protection: 1; mode=block`
   - `Referrer-Policy: strict-origin-when-cross-origin`
   - `Cache-Control: no-store`
   - 조건부 `Strict-Transport-Security: max-age=31536000; includeSubDomains`
   - `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'; object-src 'none';`
4. **표준 응답/예외 래퍼**: `HTTPException`, `RequestValidationError`, 미처리 `Exception`에 대해 전역 핸들러를 등록해 모두 `SrFormat` 형식으로 직렬화합니다.
5. **라우터 마운트 전략**: 하위 호환성을 위해 `auth_router`는 `/`와 `/api` 양쪽에, `teachers`는 `/api/teacher` 및 `/api/teachers`에, `criteria`는 `/api/criteria` 및 `/api/admin/criteria`에 이중 마운트됩니다.

---

## 2. 데이터베이스 설계 명세 (`BE/databases.sql`)

총 **18개 테이블**로 구성되며, 핵심 도메인별 분류와 시드 데이터는 다음과 같습니다.

### 2.1 테이블 구성
| 도메인 | 테이블명 | 주요 역할 및 특징 |
| :--- | :--- | :--- |
| **계정 · 학적** | `users`, `students`, `teachers`, `student_academic_records` | 로그인 계정(`uuid`, 역할), 학생/교사 마스터(`name`, `email`, `is_deleted`), 학년도별 반/번호 이력 |
| **기준 · 규칙** | `academic_years`, `certification_areas`, `evaluation_items`, `scoring_rules`, `certification_area_teachers`, `evaluation_item_teachers` | 학년도 정의, 학년(`grade`)·영역별 만점/과목/부서, 세부 항목(`rule_config` JSON, `is_active`), 전담 교사 매핑 |
| **증빙 · 심사** | `submissions`, `submissions_status`, `submissions_logs` | 증빙 제출 본문(`status_code`, `is_deleted`), 상태 코드 마스터(`1~6`), 상태/점수 변경 이력 |
| **상벌점 · 감사** | `merits`, `merits_log`, `system_audit_logs` | 상벌점 원장(`occurred_at`), 변경 이력, 시스템 전역 감사 로그 |
| **AI 어시스턴트** | `chat_conversations`, `chat_messages` | 학생/교사 AI 대화 세션 및 메시지 이력 |

### 2.2 상태 코드 및 주요 시드
- **`submissions_status` 초기 시드 (`1~6`)**:
  - `1`: `제출완료`
  - `2`: `검토중`
  - `3`: `인정완료`
  - `4`: `반려`
  - `5`: `재제출요청`
  - `6`: `이의신청`
- **`submissions_logs` 실제 컬럼**: `log_id`, `submission_id`, `modifier_uuid` (`NULL` 허용), `action_type`, `old_status_code`, `new_status_code` (`NOT NULL`), `old_score`, `new_score`, `comment`, `created_at`
- **기본 관리자 시드 (`BE/databases.sql`)**: ID `admin` / PW `admin123!` (`uuid`: `00000000-0000-0000-0000-000000000001`)
- **평가 영역 시드 (`BE/scripts/seed_initial_data.py`)**: `전공역량`, `외국어역량`, `자격취득`, `인성/봉사`, `창체/독서` (총점 900점 체계)

---

## 3. 도메인별 상세 기능 명세서

### 3.1 헬스체크 및 스토리지 제어 (`BE/main.py`)
| 메서드 / 경로 | 권한/방식 | 기능 명세 |
| :--- | :--- | :--- |
| `GET /health` | 공개 | 서버 상태 확인 |
| `GET /uploads/{file_path:path}` | 다운로드 티켓 | 60초 일회용 다운로드 티켓 검증 후 업로드 파일 서빙 |
| `POST /api/uploads/ticket` | 인증 | 업로드 파일 다운로드용 서명 티켓 발급 |
| `POST /api/admin/storage/gc` | 관리자 | 유예 기간(1시간)을 경과한 미참조 파일 정리(GC) |

### 3.2 인증 및 계정 관리 (`BE/routers/auth.py`, 마운트: `/auth/*`, `/api/auth/*`)
| 메서드 / 경로 | 권한/방식 | 기능 명세 |
| :--- | :--- | :--- |
| `POST /login` | 공개 | 단일 JOIN 조회 + 미존재 계정 `DUMMY_HASH` 검증, IP/실패 횟수 Rate Limit 후 JWT Access Token 발급 (`/refresh` 미구현) |
| `POST /logout` | 인증 | Redis `blacklist:{jti}` 등록으로 현재 Access Token 폐기 |
| `GET /me` | 인증 | 현재 인증 사용자 정보 및 역할(`0->student`, `1->teacher`, `2->admin`) 반환 |
| `POST /send-otp` | 공개 | OTP 발송 및 `log_otp` 로그 출력 (`email_cooldown` 60초 및 IP Rate Limit 적용) |
| `POST /verify-otp` | 공개 | OTP 검증 및 시도 횟수 제한(최대 5회) |
| `POST /register` | 공개 | 초대 코드 또는 관리자 코드 기반 회원가입 (`getdel` 검증 포함) |
| `PATCH /email` | 인증 | 이메일 변경 (`patch_email`, Redis `getdel` 검증 수행 — *Bug 9 참조*) |
| `PATCH /password` | 인증 | 비밀번호 변경 (`patch_password`) 후 `revoke_all_user_tokens()` 및 `record_audit_log()` 수행 |

### 3.3 학생 도메인 (`BE/routers/students.py`, `/api/students/*`)
| 메서드 / 경로 | 기능 명세 |
| :--- | :--- |
| `GET /{student_id}/certification-status` | 학생의 인증 현황 산출 (`areas`, `totalScore`, `certStatus`, `pendingCount`, `totalMeritScore`, `pointTotal`, `isAllS`, `canPrintEvaluation`, `unmetAreas`) |
| `POST /{student_id}/submissions` | 해당 학생 대상 증빙 제출 등록 |
| `GET /{student_id}/submissions` | 해당 학생의 증빙 제출 목록 조회 |
| `GET /{student_id}/points` | 해당 학생의 상벌점 내역 조회 |

### 3.4 증빙 제출 · 심사 · 이의신청 (`BE/routers/submissions.py`, `/api/submissions/*`)
| 메서드 / 경로 | 기능 명세 |
| :--- | :--- |
| `GET ""` | 증빙 제출 목록 조회 |
| `POST ""` | 신규 증빙 제출 등록 (`status_code = 1` 제출완료) |
| `PATCH /{id}/resubmit` | 보완 재제출 (`resubmit_evidence`, 현재 `status_code = 2` 검토중으로 설정 — *Bug 12 참조*) |
| `POST /{id}/download-ticket` | 제출 첨부파일 전용 60초 일회용 다운로드 티켓 발급 |
| `DELETE /{id}` | 제출물 Soft Delete (`is_deleted`) |
| `GET /{id}` | 제출 상세 조회 (`rule_config` `json.loads` 파싱 포함) |
| `PATCH /{id}/approve` | 증빙 승인(`status_code = 3`) 및 `calculate_recommended_score` 기반 점수 부여 (*Bug 6 참조*) |
| `PATCH /{id}/reject` | 증빙 반려(`4`) 또는 재제출요청(`5`) 처리 |
| `PATCH /{id}/score` | 승인 건 점수 수정 |
| `POST /{id}/appeal` | 이의신청 제기(`status_code = 6` — *Bug 12 참조*) |
| `PATCH /{id}/review-appeal` | 이의신청 심사 처리 (*Bug 12 참조*) |

### 3.5 상벌점 관리 (`BE/routers/points.py`, `/api/points/*`)
| 메서드 / 경로 | 기능 명세 |
| :--- | :--- |
| `GET ""` | 상벌점 내역 조회 |
| `POST ""` | 상벌점 부여 (`1~5` 정수 규모 검증) |
| `PATCH /{point_id}` | 상벌점 내역 수정 |
| `DELETE /{point_id}` | 상벌점 내역 삭제 |

### 3.6 교사 도메인 (`BE/routers/teachers.py`, `/api/teacher/*` & `/api/teachers/*`)
| 메서드 / 경로 | 기능 명세 |
| :--- | :--- |
| `GET /dashboard` | 교사용 대시보드 현황 조회 |
| `GET /students` | 학생 목록 및 인증 현황 조회 (*Bug 8: 일반 담임의 파라미터 기반 타 학급 격리 우회 가능*) |
| `GET /students/{student_id}` | 특정 학생 상세 인증 현황 조회 |

### 3.7 학년도 및 인증 기준 관리 (`BE/routers/admin_criteria.py`)
- **학년도 (`/api/years/*`)**:
  - `GET ""`, `POST ""`, `PATCH /{year}`, `DELETE /{year}`: 학년도 목록 조회 · 생성 · 수정 · 삭제
  - `POST /{target_year}/copy-from/{source_year}`: 기준 학년도 평가 기준을 대상 학년도로 복제 (`copy_year_criteria` — *Bug 7 참조*)
- **평가 기준 (`/api/criteria/*` 및 `/api/admin/criteria/*`)**:
  - `GET ""` (`/`): 인증 영역 및 세부 평가 항목 기준 조회
  - `PATCH /areas/{area_id}`: 인증 영역 정보 수정
  - `POST /areas/{area_id}/items`, `PATCH /items/{item_id}`, `DELETE /items/{item_id}`: 평가 항목 생성 · 수정 · 삭제

### 3.8 관리자 운영 · 명단 · NEIS · 비동기 배치 (`BE/routers/admin.py`, `BE/routers/admin_batch.py`, `/api/admin/*`)
1. **모니터링 · 통계 · 재계산 · 초대 (`admin.py`)**:
   - `GET /overview`: 학년도 전체 현황 통계 조회 (*`is_active` 필터 누락 — Bug 5 참조*)
   - `GET /audit-logs`: `system_audit_logs`, `submissions_logs`, `merits_log` 감사 로그 조회 (*필터 오동작 — Bug 12 참조*)
   - `GET /export/stats`: 학년도 통계 파일 내보내기 (`csv` / `xlsx` / `pdf`) (*Bug 5 참조*)
   - `POST /recalculate`: 학생 인증 점수 재계산 (`recalculate_student_certifications`, `fix_anomalies=True` 포함 — *Bug 1 참조*)
   - `POST /invitations`, `GET /invitations`, `DELETE /invitations`: 회원가입 초대 코드 생성 · 조회 · 삭제
2. **사용자 및 학적 명단 관리 (`admin.py`)**:
   - 사용자 계정: `GET /users`, `PATCH /users/{user_uuid}/soft-delete`, `PATCH /users/{user_uuid}/restore`, `DELETE /users/purge-deleted`
   - 학생 명단: `GET /roster/students`, `POST /roster/students`, `PATCH /roster/students/{student_id}`, `PATCH /roster/students/{student_id}/soft-delete`, `PATCH /roster/students/{student_id}/restore`, `DELETE /roster/students/purge`
   - 교사 명단: `GET /roster/teachers`, `POST /roster/teachers`, `PATCH /roster/teachers/{teacher_id}`, `PATCH /roster/teachers/{teacher_id}/soft-delete`, `PATCH /roster/teachers/{teacher_id}/restore`, `DELETE /roster/teachers/purge`
3. **NEIS 연동 및 일괄 등록 (`admin_batch.py`)**:
   - NEIS 조회: `GET /neis/info`, `GET /neis/school-info`, `GET /neis/classes`, `GET /neis/teacher-info`
   - 동기 일괄 등록: `POST /students/batch`, `POST /students/batch/neis`, `POST /teachers/batch`
   - 비동기 대용량 배치: `POST /students/batch/async` → `GET /batch/tasks/{task_id}/progress` (SSE 실시간 스트림) → `GET /batch/tasks/{task_id}` (상태 조회) → `GET /batch/tasks/{task_id}/report/download` (UTF-8 BOM 에러 CSV 다운로드)

### 3.9 AI 지원 기능 (`BE/routers/ai.py`, `ai_teacher.py`, `ai_admin.py`, `/api/ai/*`)
| 메서드 / 경로 | 기능 명세 |
| :--- | :--- |
| `POST /api/ai/classify-submission` | 제출 내용 기반 평가 영역/항목 분류 |
| `POST /api/ai/student/chat` (`/api/ai/chat`) | 학생 대상 AI 채팅 |
| `POST /api/ai/teacher/review-draft` | 교사용 심사 코멘트/점수 초안 생성 |
| `POST /api/ai/teacher/chat` | 교사용 AI 채팅 (타 학급 접근 시 `403 FORBIDDEN_CLASS_ACCESS` 차단) |
| `POST /api/ai/admin/summary-report` | 관리자 요약 리포트 생성 (빈 데이터 시 `totalStudents: 0` 반환) |
| `POST /api/ai/admin/audit-anomalies` | 이상치 AI 감사 (`EXCEEDED_MAX_SCORE`, `riskLevel` 산출) |

---

## 4. 핵심 엔지니어링 구현 방식 정리

### 4.1 8종 배점 엔진 및 인증 판정 (`BE/core/calculator.py`)
1. **8가지 배점 유형 (`1~8`)**: 항목별 특성에 따라 추천 점수(`calculate_recommended_score`)를 산출하며, 감점형(`SCORING_TYPE_DEDUCT = 5`)과 최고 점수만 반영하는 유형(`8`) 등을 포함합니다.
2. **복합 규칙 평가 (`evaluate_composite_rule`)**: 평가 항목의 `rule_config` JSON에 따라 다수 제출물을 합산/선별합니다.
   - `BEST_WITH_BONUS`: 최고 점수 + 추가 건수 보너스
   - `TIERED_DECAY`: 상위 건수부터 단계적 감쇠 비율 적용
   - 유형 `8`: 다중 제출 중 최고 득점 1건만 반영
   - 유형 `5`: 기본 만점에서 감점 누적분 차감
3. **등급 및 인증 판정**:
   - **영역 등급 (`calculate_area_grade`)**: 획득률 `90% 이상 → S`, `80% 이상 → A`, `70% 이상 → B`, `70% 미만 → 미달성`
   - **영역 상태 (`calculate_area_status`)**: `S` 또는 `A`면 `달성`, 아니면 대기/검토 건(`pending_count > 0`) 존재 시 `검토중`, 그 외 `보완 필요`
   - **전체 인증 (`calculate_student_certification`)**: 영역 목록·상벌점 합산을 종합하여 `areas`, `totalScore`, `certStatus` (`보완 필요` / `인증 가능` / `검토중`), `pendingCount`, `totalMeritScore`, `pointTotal`, `isAllS`, `canPrintEvaluation`, `unmetAreas` 반환

### 4.2 보안 · Redis 서킷 브레이커 · 일회용 티켓
1. **토큰 폐기 이중 방어 (`BE/core/security.py`)**:
   - 개별 로그아웃 토큰은 `blacklist:{jti}`로 차단하고, 비밀번호 변경 등 전체 세션 폐기는 `user_token_revoked_at:{user_uuid}` 타임스탬프로 처리하되 현재 요청 등 예외 토큰은 `token_exempt:{jti}`로 보호합니다.
2. **서킷 브레이커 (`BE/core/circuit_breaker.py`)**:
   - `CircuitBreaker`는 연속 `3`회 실패(`failure_threshold=3`) 시 회로를 `OPEN`하여 `30.0`초(`recovery_timeout_sec=30.0`) 후 `HALF_OPEN` 프로브로 전환합니다.
   - `SafeRedisWrapper`는 `get`, `set`, `setex`, `delete`, `ttl`, `incr`, `expire` 7개 명령만 `2.0s` 타임아웃으로 감싸고 예외를 삼켜 기본값(`None`/`False`/`0`/`-1`)을 반환합니다.
3. **일회용 다운로드 티켓 (`BE/core/security.py`)**:
   - TTL `60초` 티켓을 발급하고 `verify_and_consume_download_ticket`에서 Redis Lua `EVAL`로 원자적 검증·삭제를 시도한 뒤, 실패 시 `getdel` 및 프로세스 내 `_MEMORY_TICKET_STORE`로 폴백하도록 설계되었습니다.
4. **파일 업로드 검증 및 GC (`BE/core/storage.py`)**:
   - 최대 `50MB`, `19종` 허용 확장자, `64KB` 청크 단위 스트리밍 저장, 파일 헤더 매직바이트 검사(`validate_magic_bytes`), 업로드 후 `1시간` 유예 기간 기반 고아 파일 GC를 수행합니다.

### 4.3 비동기 배치 · 멀티 프로바이더 AI · UDP 관제 로깅
1. **비동기 배치 (`BE/core/batch_manager.py`)**: `BatchTaskManager`가 작업 상태(`_tasks`)와 Redis 해시(`batch_task:{id}`, TTL `3600s`)를 병행 기록하고 Pub/Sub 채널(`batch_task_channel:{id}`)을 통해 SSE 진행률(3초 keep-alive)과 UTF-8 BOM 실패 내역 CSV를 제공합니다.
2. **멀티 프로바이더 AI (`BE/core/ai_provider.py`, `BE/routers/ai.py`)**: `AIConfig`를 통해 `Gemini`, `OpenAI`, `Claude`, `OpenAI-Compatible` 엔드포인트를 동적 분기하며, 외부 전송 전 `sanitize_and_mask_text`로 `PII_PATTERNS` 개인정보 마스킹 및 제어문자 제거를 수행합니다.
3. **실시간 관제 로거 (`BE/core/logger.py`, `BE/scripts/monitor.py`)**: `SENSITIVE_KEYS`/`SENSITIVE_PATTERN`을 마스킹한 로그와 OTP(`log_otp`)를 `SafeJsonDatagramHandler`가 `127.0.0.1:5140` UDP로 송신하면 `monitor.py`가 Rich 콘솔로 실시간 시각화합니다.

---

## 5. 버그, 보안 취약점 및 시스템 결함 리포트

### 5.1 심각도별 요약
| ID | 심각도 | 분류 | 핵심 내용 | 주요 위치 |
| :--- | :---: | :--- | :--- | :--- |
| **Bug 1** | **Critical** | 런타임 크래시 | `submissions_logs` 존재하지 않는 컬럼명으로 INSERT (SQL 500) | `routers/admin.py:1251-1263` |
| **Bug 2** | **Critical** | 비동기 결함 | `async def get_current_academic_year()` `await` 누락 9건 | `submissions.py`, `admin_batch.py`, `ai_admin.py` |
| **Bug 3** | **Critical** | 보안(인증 우회) | `SafeRedisWrapper`의 예외 은폐로 JWT 블랙리스트 Fail-Open + `__getattr__` 우회 크래시 | `circuit_breaker.py`, `security.py`, `main.py`, `auth.py`, `admin.py` |
| **Bug 4** | **Critical** | 가용성/DoS | Redis 장애 시 `incr()` `None` 반환으로 로그인/OTP Rate Limit `TypeError` 500 | `circuit_breaker.py`, `routers/auth.py` |
| **Bug 5** | **High** | 데이터 왜곡 | `export/stats`의 `grade` 미구분 집계 + PDF 등급 인원 5배(영역 수배) 뻥튀기 + `is_active` 불일치 | `routers/admin.py` |
| **Bug 6** | **High** | 배점 엔진 결함 | `rule_config` `str` 미파싱(무조건 만점 부여), 다수 라우터 `rule_config` SELECT 누락, 감점형(타입 5) 이중 감점 | `calculator.py`, `submissions.py`, `students.py`, `admin.py`, `ai*.py`, `teachers.py` |
| **Bug 7** | **High** | 크래시/복제 누락 | `admin_criteria.py` 미정의 `logger` `NameError` + 학년도 복제 시 과목/부서/전담교사/`rule_config` 누락 | `routers/admin_criteria.py` |
| **Bug 8** | **High** | 권한 격리 우회 | 일반 담임교사가 쿼리 파라미터만으로 타 학급·전교생 목록 열람 가능 | `routers/teachers.py:605-608` |
| **Bug 9** | **High** | 데이터 정합/보안 | 초대코드 가입 시 트랜잭션 밖 사전 INSERT·학적 미생성(로그인 후 404), OTP 쿨다운 선기록, 이메일 변경 시 토큰 폐기/감사 누락 | `routers/auth.py` |
| **Bug 10** | **High** | 스토리지 결함 | `LocalStorageBackend.exists` 미정의 함수 `NameError`, `S3StorageBackend` 미구현 스텁, `ftyp` 4바이트 매직바이트 우회 | `core/storage.py` |
| **Bug 11** | **High** | AI 오동작 | 미존재 Gemini 모델명 하드코딩(`3.8-flash`/`3.5-flash-lite`), `"dummy-base-url"` Bearer 송신 위험, 시드·AI 영역명 완전 불일치 | `ai_provider.py`, `ai.py`, `ai_teacher.py`, `ai_admin.py`, `seed_initial_data.py` |
| **Bug 12** | **Medium** | 상태/로직/문서 | 재제출 상태코드 모순(`2`), 이의신청 동시성·삭제 가드 누락, `occurred_at IS NULL` 연도 누수, `audit-logs` 필터 오동작, `API_CONTRACT.md` 괴리 | `submissions.py`, `admin.py`, `ai*.py`, `API_CONTRACT.md` |

---

### 5.2 상세 결함 분석 및 개선 권고

#### [Bug 1 / Critical] 존재하지 않는 `submissions_logs` 컬럼 INSERT로 인한 500 SQL 오류
- **위치**: [BE/routers/admin.py](file:///Users/satellite/개발/meister-backend/BE/routers/admin.py#L1251-L1263) (`recalculate_student_certifications`, `fix_anomalies=True` 실행 시) vs [BE/databases.sql](file:///Users/satellite/개발/meister-backend/BE/databases.sql#L190-L203)
- **원인**: 재계산 이상치 보정 분기에서 다음 쿼리를 실행합니다:
  ```sql
  INSERT INTO submissions_logs (submission_id, action, reviewer_id, old_score, granted_score, teacher_comment, created_at)
  VALUES (%s, 'SCORE_MODIFY', %s, %s, %s, %s, NOW())
  ```
  실제 `submissions_logs` 테이블 컬럼은 `log_id`, `submission_id`, `modifier_uuid`, `action_type`, `old_status_code`, `new_status_code` (`NOT NULL`), `old_score`, `new_score`, `comment`, `created_at`입니다.
- **영향**: `action`, `reviewer_id`, `granted_score`, `teacher_comment` 4개 컬럼이 존재하지 않으며 `NOT NULL`인 `new_status_code`도 누락되어 `fix_anomalies=True` 요청 시 즉시 MySQL 오류(HTTP 500)가 발생합니다.
- **권고**: 실제 스키마에 맞춰 `(submission_id, modifier_uuid, action_type, old_status_code, new_status_code, old_score, new_score, comment, created_at)` 컬럼으로 수정하고 기존 상태 코드를 `old_status_code`/`new_status_code`에 전달해야 합니다.

---

#### [Bug 2 / Critical] `async def get_current_academic_year()`의 `await` 누락 (총 9곳)
- **위치**: [BE/core/academic.py](file:///Users/satellite/개발/meister-backend/BE/core/academic.py#L29) 정의 (`async def get_current_academic_year(...) -> int`)
  - [BE/routers/submissions.py](file:///Users/satellite/개발/meister-backend/BE/routers/submissions.py#L932) (`932`, `1082`, `1240`, `1492` 라인): `target_year = row.get("year") or get_current_academic_year()`
  - [BE/routers/admin_batch.py](file:///Users/satellite/개발/meister-backend/BE/routers/admin_batch.py#L128) (`128`, `706` 라인): `target_year = row["year"] if row else get_current_academic_year()` / `y_row["year"] if y_row else get_current_academic_year()`
  - [BE/routers/ai_admin.py](file:///Users/satellite/개발/meister-backend/BE/routers/ai_admin.py#L173) (`173`, `546`, `589` 라인): `target_year = get_current_academic_year()`
- **원인**: 코루틴 함수를 `await` 없이 호출하고 있습니다.
- **영향**: `submissions.py`에서는 SQL `INNER JOIN`으로 `row.get("year")`가 truthy일 때만 단락 평가로 운 좋게 회피될 뿐 NULL 시 코루틴 객체가 반환됩니다. 특히 `ai_admin.py:546`에서 DB 미연결 또는 `academic_years`가 비어 있으면 라인 `570`의 `f"{target_year + 1}-03-01"`에서 `TypeError: unsupported operand type(s) for +: 'coroutine' and 'int'` 크래시가 발생하며 `RuntimeWarning: coroutine ... was never awaited`가 누적됩니다.
- **권고**: 9곳 모두 `await get_current_academic_year()`로 수정해야 합니다.

---

#### [Bug 3 / Critical] Fail-Closed JWT 블랙리스트 무력화 (Fail-Open) 및 서킷 브레이커 `__getattr__` 우회 크래시
- **위치**:
  - [BE/core/circuit_breaker.py](file:///Users/satellite/개발/meister-backend/BE/core/circuit_breaker.py#L91-L100) (`get`), `146-155` (`incr`), `168-169` (`__getattr__`)
  - [BE/core/security.py](file:///Users/satellite/개발/meister-backend/BE/core/security.py#L480-L502) (`verify_access_token`/`get_current_user`), `249, 259` (`verify_and_consume_download_ticket`)
  - [BE/main.py](file:///Users/satellite/개발/meister-backend/BE/main.py#L217-L222), [BE/routers/auth.py](file:///Users/satellite/개발/meister-backend/BE/routers/auth.py#L990) (`120, 141, 148, 187, 212, 990, 1211, 1213`), [BE/routers/admin.py](file:///Users/satellite/개발/meister-backend/BE/routers/admin.py#L1436) (`1436, 1450, 1456, 1485`)
- **원인**:
  1. `security.py`와 `main.py`는 `try: is_revoked = await redis.get(...) ... except Exception: raise HTTPException(503)` 구조로 Redis 장애 시 Fail-Closed(503 거부)를 의도했습니다. 그러나 주입된 `SafeRedisWrapper.get()`은 서킷 OPEN이나 예외 시 예외를 던지지 않고 `None`을 반환하므로 `except` 블록이 **절대 실행되지 않습니다**.
  2. `SafeRedisWrapper`는 7개 메서드(`get`, `set`, `setex`, `delete`, `ttl`, `incr`, `expire`)만 래핑하고 `eval`, `getdel`, `sadd`, `srem`, `smembers`, `publish`, `pubsub`가 없어 `__getattr__`이 `_raw_redis`로 직접 전달합니다.
  3. `security.py:259`의 fallback `await redis.getdel(ticket_key)`와 `auth.py:990, 1211, 1213`의 `getdel(...)`에는 `try/except`조차 없습니다. 또한 `batch_manager.py`의 `_get_redis()`는 `database.redis_client` raw 객체를 직접 사용합니다.
- **영향**:
  - Redis 장애 시 로그아웃·비밀번호 변경으로 폐기된 JWT가 검증을 그대로 통과(**인증 무력화, Fail-Open**).
  - 다운로드 티켓 검증(`security.py:259`) 및 회원가입/이메일 변경 검증(`auth.py`) 시 `_raw_redis.getdel` 예외로 500 크래시가 발생하며 `_MEMORY_TICKET_STORE` 폴백에 도달하지 못함.
- **권고**: 인증/블랙리스트 검사에는 장애 시 명시적 예외를 전파하는 엄격한 메서드(예: `strict=True` 옵션 또는 별도 accessor)를 사용하고, `SafeRedisWrapper`에 `eval`, `getdel`, `sadd`, `srem`, `smembers` 등을 구현하거나 호출부에 일관된 예외 처리를 적용해야 합니다.

---

#### [Bug 4 / Critical] Redis 장애 시 로그인 및 OTP Rate-Limit `None > int` 500 크래시
- **위치**: [BE/core/circuit_breaker.py](file:///Users/satellite/개발/meister-backend/BE/core/circuit_breaker.py#L146-L155) (`incr`) 및 [BE/routers/auth.py](file:///Users/satellite/개발/meister-backend/BE/routers/auth.py#L367-L370) (`367-370`, `439-442`, `714-717`, `874-892`)
- **원인**: `SafeRedisWrapper.incr()`은 장애/OPEN 시 `None`을 반환하지만, `auth.py`는 반환값이 `None`인지 검사하지 않고 곧바로 `if ip_requests > 20:`, `5 - failures`, `if ip_otp_count > 10:`, `if attempts > 5:` 연산을 수행합니다. (참고로 `ai.py:267`의 `check_ai_rate_limit`은 `int(count)`에서 `TypeError`가 나면 `except Exception`이 잡아 `return True` fail-open 처리됨)
- **영향**: Redis가 다운되거나 서킷이 열리면 서킷 브레이커 취지와 달리 로그인, OTP 발송, OTP 검증 API가 전부 `TypeError` 500으로 마비됩니다.
- **권고**: `count is None` 분기를 명시하여 Fail-Closed(503/로그인 차단) 또는 Fail-Open 정책을 명확히 처리해야 합니다.

---

#### [Bug 5 / High] 통계 내보내기(`export/stats`)의 `grade` 미구분 왜곡 & PDF 5배 뻥튀기 & `is_active` 불일치
- **위치**: [BE/routers/admin.py](file:///Users/satellite/개발/meister-backend/BE/routers/admin.py#L788-L819) (`788-819`, `882-907`, `1022-1042`, `176-177`, `1127`)
- **원인**:
  1. `export_school_stats`(`789-796`) SQL이 `certification_areas.grade`를 조회/그룹핑하지 않고 전 학년(1~3학년) 영역을 하나의 `areas_list`로 합쳐 모든 학생에게 `calculate_student_certification(areas_list, ...)`을 실행합니다.
  2. 동일 이름의 영역이 `area_score_map`(`892`)에서 덮어써지고 타 학년 영역 배점까지 합산됩니다.
  3. PDF `grade_counts`(`1022-1042`)는 학생별 루프가 아니라 `for sr in student_results: for aname, sc in sr["area_scores"].items():` 내부(영역별)에서 카운트합니다.
  4. `export/stats`는 `is_active = TRUE` 필터를 걸지만 `overview`(`177`)와 `recalculate`(`1127`)는 `is_active` 필터가 없습니다.
- **영향**: 내보내기 통계에서 전교생 점수와 인증 상태(`보완 필요`/`미달성`)가 왜곡되며, PDF 등급별 인원 합계가 실제 학생 수의 영역 배수(예: 5배)로 출력됩니다.
- **권고**: `certification_areas.grade` 기준으로 학년별 영역 Map을 분리하고, PDF 등급 집계는 학생 최종 상태/등급 또는 명시적 영역별 표로 분리하며, 모든 통계 쿼리에 `is_active = TRUE` 기준을 통일해야 합니다.

---

#### [Bug 6 / High] 복합 배점 규칙(`rule_config` / 감점형) 전역 불일치 및 이중 감점
- **위치**:
  - [BE/core/calculator.py](file:///Users/satellite/개발/meister-backend/BE/core/calculator.py#L119) (`119`, `169-173`, `237`, `268-271`)
  - [BE/routers/submissions.py](file:///Users/satellite/개발/meister-backend/BE/routers/submissions.py#L860-L862)
  - `ei.rule_config` SELECT 누락 라우터: `students.py:244-259`, `admin.py:176, 228, 790, 838, 1126, 1177`, `ai.py:933`, `ai_admin.py:112, 143`, `ai_teacher.py:594`, `teachers.py`
- **원인**:
  1. `calculator.py`의 `calculate_recommended_score`와 `evaluate_composite_rule`은 `rule_config`를 `dict`로 가정(`.get()`, `isinstance(rule_config, dict)`)하지만 MySQL `JSON` 드라이버 반환값이 `str`일 때 파싱하지 않습니다.
  2. `approve_submission`(`submissions.py:860`)은 `GET /api/submissions/{id}`(`676-698`)와 달리 `json.loads` 없이 raw 문자열을 그대로 넘겨 `AttributeError`가 발생하고, `except Exception:`(`862`)이 이를 삼켜 무조건 `max_score`를 부여합니다.
  3. 대시보드·통계·재계산·AI 쿼리에서 `ei.rule_config`를 아예 `SELECT`하지 않아 `BEST_WITH_BONUS`/`TIERED_DECAY` 규칙이 계산에 반영되지 않습니다.
  4. 감점형(`SCORING_TYPE_DEDUCT = 5`)은 `calculate_recommended_score`(`169-173`)가 이미 `max_score - penalty`를 계산해 `granted_score`에 저장하는데, `evaluate_composite_rule`(`268-271`)이 `base - sum(sorted_scores)`로 `granted_score`를 한 번 더 빼 버립니다.
- **권고**: `calculator.py` 진입부에서 `str` JSON 파싱을 방어적으로 수행하고, 모든 평가 항목 조회 쿼리에 `ei.rule_config`를 포함하며, 타입 `5`의 저장 단위를 "감점량" 또는 "최종 점수" 중 하나로 통일해 이중 감점을 제거해야 합니다.

---

#### [Bug 7 / High] `admin_criteria.py` 미정의 `logger` `NameError` 및 학년도 복제 필드 누락
- **위치**: [BE/routers/admin_criteria.py](file:///Users/satellite/개발/meister-backend/BE/routers/admin_criteria.py#L536-L609) (`copy_year_criteria`), [684 라인](file:///Users/satellite/개발/meister-backend/BE/routers/admin_criteria.py#L684)
- **원인**: 라인 `684`에서 `logger.warning(f"전담 교사 매핑 복제 생략: {te_err}")`를 호출하지만 파일 내 `logger` 정의/임포트가 없습니다. 또한 `copy_year_criteria`가 `certification_areas` 복제 시 `subject`, `department`, `certification_area_teachers`를 복제하지 않고, `evaluation_items` 복제 시 `rule_config`를 누락합니다.
- **영향**: 전담 교사 매핑 예외 발생 시 `NameError` 500 크래시가 나며, 새 학년도로 기준을 복제하면 복합 규칙과 영역 담당 정보가 유실됩니다.
- **권고**: `setup_logger("meister")` 임포트 및 복제 `INSERT/SELECT` 컬럼 보완이 필요합니다.

---

#### [Bug 8 / High] 일반 담임교사의 타 학급/전교생 목록 조회 격리 우회
- **위치**: [BE/routers/teachers.py](file:///Users/satellite/개발/meister-backend/BE/routers/teachers.py#L544-L545) (독스트링) vs [605-608 라인](file:///Users/satellite/개발/meister-backend/BE/routers/teachers.py#L605-L608) (대조: [BE/routers/ai_teacher.py](file:///Users/satellite/개발/meister-backend/BE/routers/ai_teacher.py#L415-L427))
- **원인**: `teachers.py` 독스트링은 담임 학급 강제 격리(Scope Isolation)를 명시했으나, 실제 구현은 `if grade is not None or req_class is not None or allow_cross_class: target_grade = grade; target_class = req_class`로 되어 있어 일반 교사도 `?grade=1&classNo=2` 또는 `?all=true`만으로 타 학급 및 전교생 목록에 접근할 수 있습니다. 반면 `ai_teacher.py`는 `403 FORBIDDEN_CLASS_ACCESS`로 정상 차단하고 있습니다.
- **권고**: 관리자 또는 정당한 다학급 권한자가 아닌 담임교사에 대해서는 요청 파라미터 override를 차단하고 `403`을 반환하도록 통일해야 합니다.

---

#### [Bug 9 / High] 초대코드 회원가입 트랜잭션 분리·학적 미생성 및 OTP/이메일 변경 보안 허점
- **위치**: [BE/routers/auth.py](file:///Users/satellite/개발/meister-backend/BE/routers/auth.py#L1070-L1133) (`register`), [739 라인](file:///Users/satellite/개발/meister-backend/BE/routers/auth.py#L739) (`send-otp`), [1187 라인](file:///Users/satellite/개발/meister-backend/BE/routers/auth.py#L1187) (`patch_email`)
- **원인 및 영향**:
  1. 초대코드 가입 시 `autocommit(False)`(`1133`) 진입 전에 이미 `INSERT INTO teachers/students (name, email, is_deleted) VALUES (req.id, clean_mail, FALSE)`(`1070-1088`)를 커밋합니다. 이후 `users INSERT` 실패나 초대코드 소진(`1129`) 시 고아 레코드가 남고, 학생 실명 대신 `req.id`가 저장되며, **`student_academic_records` 행이 전혀 생성되지 않아** 로그인 직후 `/certification-status` 조회 시 `404 USER_NOT_FOUND`(`students.py:214`)가 발생합니다.
  2. `POST /send-otp`(`739`)가 초대코드/이메일 중복/명단 존재 검증(`744-825`)보다 앞서 `email_cooldown` 60초를 먼저 기록하므로, 사용자가 오타·404·409 에러를 받아도 60초간 재요청이 차단됩니다.
  3. `patch_email`(`1187`)은 `patch_password`(`1328`)와 달리 이메일 변경 후 `revoke_all_user_tokens()` 및 `record_audit_log()`를 호출하지 않아 기존 토큰이 유지되고 감사 추적이 누락됩니다.
- **권고**: 마스터·학적(`student_academic_records`)·사용자 INSERT와 초대코드 차감을 단일 트랜잭션 내부로 통합하고, `send-otp` 검증 후 쿨다운 기록, `patch_email` 후 세션 폐기 및 감사 로그를 추가해야 합니다.

---

#### [Bug 10 / High] 스토리지 백엔드 미구현/`NameError` 및 매직바이트 검증 우회
- **위치**: [BE/core/storage.py](file:///Users/satellite/개발/meister-backend/BE/core/storage.py#L554-L594)
- **원인 및 영향**:
  1. `LocalStorageBackend.exists()`(`554-558`)가 정의되지 않은 `get_safe_abs_path(file_path)`를 호출해 호출 시 즉시 `NameError`가 발생합니다.
  2. `S3StorageBackend`(`561-594`)는 상단에서 `aioboto3`를 import만 하고 실제 S3 업로드·다운로드·삭제 구현 없이 모든 작업을 `self._local_fallback`에 위임하는 미완성 스텁입니다.
  3. `validate_magic_bytes`는 `mp4`/`mov`/`heic`/`heif` 파일에 대해 `ftyp` 4바이트만 검사하고 하위 호환 브랜드는 검증하지 않습니다.
- **권고**: `exists()`의 경로 헬퍼 수정, `S3StorageBackend` 실제 구현 또는 명시적 미지원 가드, `ftyp` 주요 브랜드 체크 보강이 필요합니다.

---

#### [Bug 11 / High] AI 모델명 하드코딩 불일치, `"dummy-base-url"` 키 전달 및 영역명 괴리
- **위치**:
  - [BE/core/ai_provider.py](file:///Users/satellite/개발/meister-backend/BE/core/ai_provider.py#L33) (`33, 59-64`), [BE/routers/ai.py](file:///Users/satellite/개발/meister-backend/BE/routers/ai.py#L56) (`56, 64-68`)
  - [BE/routers/ai.py](file:///Users/satellite/개발/meister-backend/BE/routers/ai.py#L385) (`385, 402`) 및 [ai_teacher.py](file:///Users/satellite/개발/meister-backend/BE/routers/ai_teacher.py#L219) (`219, 773`), [ai_admin.py](file:///Users/satellite/개발/meister-backend/BE/routers/ai_admin.py#L333) (`333, 941`)
  - [BE/scripts/seed_initial_data.py](file:///Users/satellite/개발/meister-backend/BE/scripts/seed_initial_data.py#L118-L168) vs [BE/routers/ai.py](file:///Users/satellite/개발/meister-backend/BE/routers/ai.py#L187-L238)
- **원인 및 영향**:
  1. `ai_provider.py` 기본값은 실존하지 않는 `"gemini-3.8-flash"`, `ai.py` 기본값은 역시 비표준/불일치인 `"gemini-3.5-flash-lite"`로 하드코딩되어 기본 설정으로 Gemini API 호출 시 404/모델 오류가 발생할 위험이 큽니다.
  2. `get_teacher_ai_config()`/`get_admin_ai_config()`가 키 없는 OpenAI-Compatible 로컬 서버(`base_url`만 존재)일 때 `eff_key = "dummy-base-url"`을 반환하고, 호출부가 이를 그대로 `api_key`로 전달해 실제 Authorization Bearer 헤더로 더미 문자열이 전송될 수 있습니다.
  3. 시드 데이터의 5개 영역명(`전공역량`, `외국어역량`, `자격취득`, `인성/봉사`, `창체/독서`, 900점)과 `ai.py`에 하드코딩된 영역명(`직업기초능력`, `전문기술역량`, `인성/직업의식`, `인문학적 소양`, `외국어 능력`)이 전혀 다릅니다.
- **권고**: 단일 유효 모델 기본값 상수로 통일하고, 로컬 서버용 빈 키 처리 분리 및 `ai.py` 영역 프롬프트의 DB 동적 조회화가 필요합니다.

---

#### [Bug 12 / Medium] 상태 전이 · 동시성 · 날짜 필터 · `audit-logs` 필터 · `API_CONTRACT.md` 괴리
1. **재제출 상태 코드 모순 ([BE/routers/submissions.py](file:///Users/satellite/개발/meister-backend/BE/routers/submissions.py#L319))**: 신규 제출은 `1`(`제출완료`)인데 `resubmit_evidence`는 재제출 직후 `status_code = 2`(`검토중`)로 바로 전환합니다.
2. **이의신청 동시성·삭제 가드 부재 ([BE/routers/submissions.py](file:///Users/satellite/개발/meister-backend/BE/routers/submissions.py#L1316-L1329))**: `appeal`(`1316-1329`) 및 `review-appeal`(`1443-1458`) UPDATE 문에 `status_code = ... AND is_deleted = FALSE` 조건과 `rowcount == 0` 검사가 없어, 삭제된 제출물 변경이나 동시 심사 덮어쓰기(Lost Update)가 가능합니다.
3. **상벌점 `occurred_at IS NULL` 학년도 누수**: `admin.py` (`246`, `856`, `1199`)와 `ai_admin.py` (`164`, `579`)는 `occurred_at IS NULL OR (...)` 조건을 넣어 발생일이 없는 상벌점이 매년 중복 합산되는 반면, `ai.py:953`·`ai_teacher.py:614`는 `NULL`을 제외해 기능 간 총점이 어긋납니다.
4. **`audit-logs` 필터 오동작 ([BE/routers/admin.py](file:///Users/satellite/개발/meister-backend/BE/routers/admin.py#L377-L609))**: `log_type="USER"`를 요청해도 `SYSTEM`과 동일하게 필터 없이 `system_audit_logs` 전체를 반환(`603`)하며, `role` 필터(`562-564`)는 `sys_query`에만 적용되고 `sub_query`·`merit_query`에서는 완전히 무시됩니다.
5. **JWT `/refresh` 엔드포인트 부재 ([BE/routers/auth.py](file:///Users/satellite/개발/meister-backend/BE/routers/auth.py))**: Access Token 만료 시 갱신 수단이 없어 재로그인만 가능합니다.
6. **`API_CONTRACT.md`와 실제 코드 간 심각한 괴리**:
| 항목 | `BE/API_CONTRACT.md` 명세 | 실제 DB / 코드 구현 |
| :--- | :--- | :--- |
| 제출 상태 코드 | `0 / 1 / 2 / 3` | **`1 ~ 6`** (`1=제출완료`, `2=검토중`, `3=인정완료`, `4=반려`, `5=재제출요청`, `6=이의신청`) |
| 파일 업로드 제한 | `10MB`, 5종 확장자 | **`50MB`**, **`19종`** 확장자 (`core/storage.py`) |
| 상벌점 1회 상한 | `100` | **`1 ~ 5`** 정수 (`routers/points.py`) |
| `admin/summary-report` 빈 데이터 | `status: "EMPTY_DATA"` | `totalStudents: 0` 반환 |
| `admin/audit-anomalies` 필드 | `SCORE_EXCEEDS_MAX` / `overallStatus` | `EXCEEDED_MAX_SCORE` / `riskLevel` |

---

## 6. 우선순위별 개선 로드맵
1. **P0 (즉시 핫픽스)**: Bug 1(`submissions_logs` 컬럼 수정), Bug 2(`await get_current_academic_year()` 9곳 보완), Bug 3/4(인증 블랙리스트 Fail-Closed 복원 + `SafeRedisWrapper.incr()`/`getdel` `None` 및 예외 방어), Bug 7(`admin_criteria.py` `logger` 임포트)
2. **P1 (데이터 정합성 · 보안 강화)**: Bug 5(`export/stats` 학년 분리 및 PDF 학생 기준 집계), Bug 6(`rule_config` 파싱·조회 통일 및 감점형 이중 감점 제거), Bug 8(`teachers.py` 학급 격리), Bug 9(초대 가입 트랜잭션·학적 생성·OTP 순서·이메일 변경 시 세션 폐기), Bug 12(이의신청 낙관적 잠금 `WHERE` 가드 및 `occurred_at` 통일)
3. **P2 (아키텍처 · 운영 · 문서 동기화)**: Bug 10(`LocalStorageBackend.exists` 수정 및 S3 구현 여부 결정), Bug 11(Gemini 기본 모델명 단일화 및 DB 기반 AI 프롬프트 영역 연동), `/refresh` 토큰 정책 및 `API_CONTRACT.md` 전면 현행화

---

## 7. V2 고도화 요구사항 검토 및 백엔드 반영 설계 (현장 교사 피드백)

현장 교사 피드백 7개 항목을 현행 `BE/` 분석 결과와 대조하여 **현행 Gap**과 **V2 백엔드 설계 반영 사항**을 정리합니다.

| # | 피드백 요구사항 | 현행 `BE/` 상태 (Gap) | V2 백엔드 반영 설계 |
| :-: | :--- | :--- | :--- |
| **1** | **계정 관리 강화**<br>- 비밀번호 찾기 / 관리자 초기화<br>- 첫 로그인 시 비밀번호 강제 변경 | `auth.py`에 `POST /login`, `PATCH /password`만 존재. 비밀번호 찾기, 관리자 초기화, 강제 변경 플래그 없음. | `users.must_change_password` 컬럼 추가. `/auth/forgot-password`·`/reset-password`(OTP 검증) 및 `/admin/users/{uuid}/reset-password`(임시 PW 발급 + `must_change_password=TRUE` + 토큰 일괄 폐기) 신설. 로그인 응답에 강제 변경 여부 반환 및 미변경 시 타 API 접근 가드. |
| **2** | **인증 판정 기준 동적 설정**<br>- 코드 하드코딩 제거<br>- 학년/영역별 급간·점수 부여 방식 관리자 설정 | `calculator.py`의 `calculate_area_grade`가 `S≥90%`, `A≥80%`, `B≥70%`로 하드코딩. 학년별 다른 급간·영역별 부여 방식 설정 테이블 없음. | `area_grade_thresholds`(학년도·학년·영역별 S/A/B 커트라인 및 기준 유형) 신설. `evaluation_items.rule_config` 스키마를 정형화하여 코드 수정 없이 매년/학년별 판정 기준 동적 계산. |
| **3** | **진급 처리 & 학적 변동 검수**<br>- 불변 고유 키 도입<br>- 새 학년도 생성 시 기준 자동 복제<br>- 졸업생 2년치 보관 후 삭제<br>- 반편성 매칭 시 전출/유급/전입/휴학/자퇴 확인<br>- 담임/교사 권한 수정 확인 | `student_academic_records` 분리는 있으나 진급 마법사, 변동자 검수 단계, 학적 상태(`enrollment_status`), 졸업생 보관 만료 정책, 교사 학년도별 권한 이관 플로우가 없음. | `students` 영구 식별자(`student_id` 불변 보장) + `enrollment_status`(재학/유급/휴학/전출/자퇴/졸업) + `graduated_at`/`retention_until`(졸업 후 2년 보관) 추가. **진급 미리보기(Dry-Run)** API에서 반편성 Excel과 기존 명단을 대조해 정상 진급·전입·전출/자퇴/휴학·유급·졸업을 분류 후 관리자 확정 처리. 교사 담임/전담 권한 일괄·개별 재매핑 API 연계. |
| **4** | **3년 누적형 인증 & 졸업 최종 인증** | `students.py`, `admin.py`, `teachers.py` 모두 단일 `target_year` 기준만 계산. 3년 누적 및 졸업 사정 API 없음. | `GET /api/students/{id}/cumulative-certification`(1~3학년 전체 학년도 합산 및 졸업 인증 판정) 및 관리자 졸업 사정 조회/인증서 출력용 API 신설. |
| **5** | **봉사시간 연동 현황 & 통합 관리** | 전용 테이블/API 없음. `인성/봉사` 영역의 일반 증빙 제출(`submissions`)로만 처리되며 1365/NEIS 자동 연동 없음. | `volunteer_logs` 테이블 신설하여 **학생 신청 / 교사 직접·일괄 부여 / 1365·NEIS Excel 업로드** 3종 경로를 통합하고, 승인 누적 시간을 `인성/봉사` 영역 점수에 자동 반영. |
| **6** | **상벌점 규정화 · 단계 알림 · 상쇄**<br>- 생활규정 선택 시 자동 점수 부여<br>- 벌점 10점/20점 단계 알림(담임·학생기숙사부)<br>- 벌점 상쇄 기능 | `points.py`가 `1~5` 정수만 수동 입력. 생활규정 테이블, 임계치 알림, 부서(학생기숙사부) 수신, 벌점 상쇄 로직 없음. | `merit_rules`(생활규정 항목·고정 점수·유형) 및 `notifications`(벌점 10/20점 등 임계치 도달 시 담임 + 학생기숙사부 역할자 자동 알림) 신설. `merits`에 상쇄(`OFFSET`) 유형 및 원벌점 차감/상쇄 사유 기록 추가. |
| **7** | **역량 인증 교사 직접 입력 & 일괄 등록** | 학생 제출 → 교사 승인 흐름만 존재. 교사 다중/일괄 실적 등록 및 Excel 실적 업로드 없음. | 교사/전담교사용 **역량 실적 직접 등록(즉시 인정 `status_code=3`) + 다중 학생 일괄 등록 + Excel 실적 업로드** API 신설(교무분장 권한 범위 내). |

### 7.1 2026학년도 학교교육계획서 공식 규정 반영 (V2 설계 보완)
1. **공식 5개 영역 및 비율 통일 (`5.3.5`)**:
   - 공식 영역: `직업기초능력(10%)`, `전문기술역량(30%)`, `인성/직업의식(20%)`, `인문학적 소양(20%)`, `외국어 능력(20%)`
   - V2 초기 시드 데이터([seed_initial_data.py](file:///Users/satellite/개발/meister-backend/BE/scripts/seed_initial_data.py))를 공식 5개 영역·비율로 현행화하여 `ai.py`와의 불일치(Bug 11) 해소.
2. **평가 주기 분기 (`5.3.4`)**:
   - 1·2학년은 학기별 평가를 적용하고, **3학년은 1학기만 실시 및 월별 평가**를 지원하도록 평가 회차/마감 모델 설계.
3. **공식 4단계 인증 승인 절차 및 역할 확장 (`5.3.6`, `3.1`, `3.3.2`)**:
   - `① 온라인 입력` (평가요소별 담당교사 · **산학협력/자문위원**) → `② 인증 확인 평가` (**교무기획부장 · 마이스터교육부장**) → `③ 인증위원회 심의 후 결과 통보` (**인증제 담당교사**) → `④ 인증서 수여` (**학교장**) 워크플로우 반영.
   - 부서(`교무기획부` 학적/진급/담임배정, `마이스터부` 인증총괄, `학생기숙사부` 그린마일리지 상벌점·봉사·선도) 및 학급 **`부담임`**, **`산학협력/자문위원`** 권한 구분 지원.
   - 우수 학생 해외 교류 등 선발(`8.2.2`)을 위한 **인증 점수 상위자 랭킹/가중치 조회** 지원.
4. **봉사시간 공식 규정 및 상한·예외 검증 (`부록 6`)**:
   - **목표 기준**: 재학 기간(3년 누적) **85시간** (`인성/직업의식` 영역).
   - **인정 상한 검증**: 평일(정규 6교시 기준 2시간, 1일 최대 8시간 초과 불가), 휴일(1일 최대 8시간), 교내 도우미 봉사(학기당 20시간 이내) 서버 측 검증.
   - **사전 계획 승인 경로**: `1365 / VMS / DOVOL` 미이용 개인 봉사는 `봉사활동 계획서 제출 → 사전 승인 → 실행 후 확인서 제출 → 평가` 상태 흐름 지원(미사전승인 건 사후 심의 예외 처리 포함).
   - **징계·벌점 상쇄 봉사 분리 (`8. 사`)**: `학교 내 봉사`, `사회 봉사` 등 징계·선도 및 **벌점 상쇄 목적의 봉사는 인증/생기부 봉사시간 실적(85시간)으로 인정하지 않도록** `is_counted_as_volunteer = FALSE` 등 플래그로 엄격 분리.
