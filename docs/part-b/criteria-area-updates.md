# YRC-06 인증 영역 수정과 설명 저장·복제

weight와 ratio를 동일 백분율의 호환 필드로 지원하고 5영역 100%·900점 불변식을 검사한다. 설명 컬럼과 멱등 마이그레이션을 추가하고 기존 기준 복제에 설명을 보존한다. 기존 상벌점의 이름 연결을 바꾸는 이름 수정은 검토 오류로 차단한다.

Ruff·도메인 SAST(56파일, 오류·경고 0) 및 전체 pytest 261 passed / 외부 인프라 5 skipped. 별도 격리 MySQL 8.0.46에서 실제 HTTP·SQL·인가·감사 실패 롤백을 확인했다. 전체 테스트에는 기존 다른 파트 회귀 검사가 포함된다. core는 변경하지 않는다.

기존 DB는 Alembic upgrade head가 필요하다. 새 head는 0005_area_description이다. 기존 DB upgrade·반복 upgrade·downgrade·재upgrade와 최신 초기 SQL → 0001 stamp → upgrade를 검증했다. downgrade는 설명 컬럼과 설명 값을 제거한다. 오프라인 SQL은 기존에 설명 컬럼이 없는 스키마를 전제로 한다.
