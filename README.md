# meister-system-be

부산소프트웨어마이스터고 역량인증제 V2 백엔드 저장소입니다.  
FastAPI + MySQL + Redis 기반이며, **Part A (플랫폼·인증·파일·시스템) 및 동결된 `core/` 코어 모듈**이 구현되어 있습니다.

## 브랜치 전략: Git Workflow

본 저장소는 **Git Workflow (Git Flow)** 전략을 따릅니다.

| 브랜치 | 역할 | 비고 |
| :--- | :--- | :--- |
| `main` | 프로덕션 배포 브랜치 | 직접 커밋 금지 (`release/*`, `hotfix/*` 병합만 허용) |
| `develop` | 다음 릴리즈 개발 통합 브랜치 | 기본 개발 작업 통합 |
| `feature/*` | 기능 개발 브랜치 | `develop`에서 분기 → PR로 `develop` 병합 |
| `release/*` | 릴리즈 준비 및 QA 브랜치 | `develop`에서 분기 → `main` 및 `develop` 병합 |
| `hotfix/*` | 프로덕션 긴급 패치 브랜치 | `main`에서 분기 → `main` 및 `develop` 병합 |

> **주의**: `core/` 디렉터리는 Part A 완료 이후 치명적 버그 수정 외 변경을 금지합니다.

## 커밋 컨벤션 (Commit Guideline)

모든 커밋 메시지는 **이슈 번호 기반 Conventional Commits 확장 형식**을 따릅니다.

### 기본 형식

```text
<type>: (#<이슈번호>) <변경 요약>
<type1>, <type2>: (#<이슈번호>) <변경 요약>
```

### 예시

- `docs: (#39) API 계약서 및 OpenAPI 명세 추가`
- `feat: (#39) 상벌점 임계치 알림 API 구현`
- `docs, feat: (#39) OpenAPI 명세 갱신 및 알림 엔드포인트 추가`
- `fix: (#42) 벌점 합산 소수점 오차 수정`

### 타입 목록

| 타입 | 설명 |
| :--- | :--- |
| `feat` | 새로운 기능 추가 |
| `fix` | 버그 수정 |
| `docs` | 문서, API 계약서, 주석 변경 |
| `refactor` | 동작 변경 없는 코드 리팩터링 |
| `test` | 테스트 코드 추가 및 수정 |
| `chore` | 빌드, 패키지, 설정, 기타 유지보수 작업 |
| `style` | 포맷팅, 세미콜론 등 코드 스타일 수정 |
| `perf` | 성능 개선 |
| `ci` | CI/CD 워크플로우 및 스크립트 수정 |
| `build` | 빌드 시스템 및 Docker/의존성 구성 변경 |

### 작성 규칙

- 이슈 번호는 `(#번호)` 형식으로 콜론 뒤에 표기합니다.
- 하나의 커밋에 성격이 다른 작업이 함께 포함된 경우 복수 타입을 쉼표(`, `)로 구분해 병기합니다(예: `docs, feat: (#39) ...`).
- 변경 요약은 무엇을 왜 변경했는지 한 줄로 명확히 작성합니다.

## 문서 (Docs)

- [V2 API 계약서](docs/V2_API_CONTRACT.md)
- [OpenAPI v2 명세](docs/openapi_v2.yaml)
- [기존 시스템 분석 문서](docs/BE_SYSTEM_ANALYSIS.md)

