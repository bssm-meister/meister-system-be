# 교사용 일회용 임시 항목 생성 (YRC-07-A)

`POST /api/v2/criteria/items/temporary`는 로그인한 교사만 사용할 수 있다. 생성자는 인증 Actor의 teachers_id로 기록하고 is_temporary=true, is_consumed=false를 서버에서 결정한다. DTO의 미정의 필드는 거부한다.

- 이름은 공백만인 값이 아닌 1~100자, 영역 ID는 양의 INT 범위, max_score는 양수·소수 둘째 자리·999.99 이하이며 영역 만점을 초과할 수 없다.
- target_grade는 생략/NULL 또는 0~3이다. 특정 학년 영역에서는 해당 학년을 명시해야 한다.
- CLOSED 연도는 차단한다. 연도 → 영역 순으로 잠그고 항목 생성과 요청자/IP/변경 정보 감사를 같은 트랜잭션으로 처리한다. 감사 실패 시 생성도 롤백한다.
- 교사별 분당 20회 제한, Redis 장애 시 fail-closed다. 임시 항목은 내부 FIXED 규칙으로 만들며 이 API는 실적 점수를 부여하지 않는다.
- 직접·다중 부여에서의 일회 소비는 별도 SUB-11/12 구현 범위다. 이 기능 병합 후 최신 develop에서 후속 작업한다. 본 PR은 생성 API만 제공한다.
