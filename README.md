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
