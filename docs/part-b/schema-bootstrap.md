새 SQL로 초기화한 DB는 0001 기준 표시 후 온라인 upgrade head를 사용한다. 0002_years는 이미 있는 생성일 열과 단일 활성 인덱스를 재생성하지 않는다. 오프라인 SQL은 기존 구조를 확인할 수 없으므로 이전 스키마 기준으로만 생성한다.

온라인 마이그레이션은 information_schema.COLUMNS/STATISTICS에서 현재 DATABASE()의 존재 여부를 조회한다. MySQL 8.0 격리 DB 두 개(신규 SQL, 이전 SQL)에 0001 stamp→upgrade head→반복 upgrade→0002_cert_policy_default_b downgrade→재upgrade를 적용해 모두 통과했다. 최종 버전은 0002_years이며 컬럼·인덱스가 각각 1개임을 확인했다.
