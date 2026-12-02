"""
services/calculator.py - Meister V2 배점 엔진, 동적 급간, SSOT 집계 및 기준 복제 서비스.

- `decimal.Decimal` + `ROUND_HALF_UP` 고정소수점 연산 강제
- 8종 `rule_config` / `scoring_type` 양방향 지원 + 문자열 `rule_config` 방어적 `json.loads` (Bug 6 해결)
- `area_grade_thresholds` 동적 S/A/B 급간 판정
- 단일 인증(`calculate_student_certification`) & 3년 누적 졸업 인증(`calculate_cumulative_certification`)
- `copy_criteria_from_year` V2 단일 트랜잭션 복제 (`is_temporary = FALSE` 필터링, Bug 7 해결)
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.exceptions import AppException, ErrorCode

try:
    from asyncmy.cursors import DictCursor
except (ImportError, ModuleNotFoundError):  # pragma: no cover
    DictCursor = None  # type: ignore

SCORING_TYPE_FIXED = 1
SCORING_TYPE_TIERED_DECAY = 2
SCORING_TYPE_LOOKUP_TABLE = 3
SCORING_TYPE_HOURLY_ACCUMULATED = 4
SCORING_TYPE_COUNT_BASED = 5
SCORING_TYPE_WEIGHTED_SUM = 6
SCORING_TYPE_PERCENTILE_RANK = 7
SCORING_TYPE_MANUAL_RUBRIC = 8

SCORING_TYPE_NAMES: Dict[int, str] = {
    1: "FIXED",
    2: "TIERED_DECAY",
    3: "LOOKUP_TABLE",
    4: "HOURLY_ACCUMULATED",
    5: "COUNT_BASED",
    6: "WEIGHTED_SUM",
    7: "PERCENTILE_RANK",
    8: "MANUAL_RUBRIC",
}

_RULE_TYPE_ALIASES: Dict[str, str] = {
    "FIXED": "FIXED",
    "고정점수형": "FIXED",
    "TIERED_DECAY": "TIERED_DECAY",
    "TIERED_PASS": "TIERED_DECAY",
    "등급환산형": "TIERED_DECAY",
    "LOOKUP_TABLE": "LOOKUP_TABLE",
    "SCORE_BRACKET": "LOOKUP_TABLE",
    "LEVEL_BASE": "LOOKUP_TABLE",
    "구간점수형": "LOOKUP_TABLE",
    "HOURLY_ACCUMULATED": "HOURLY_ACCUMULATED",
    "시간계산형": "HOURLY_ACCUMULATED",
    "COUNT_BASED": "COUNT_BASED",
    "COUNT_MULTIPLY": "COUNT_BASED",
    "DEDUCTION": "COUNT_BASED",
    "감점형": "COUNT_BASED",
    "WEIGHTED_SUM": "WEIGHTED_SUM",
    "BEST_WITH_BONUS": "BEST_WITH_BONUS",
    "가산점형": "WEIGHTED_SUM",
    "PERCENTILE_RANK": "PERCENTILE_RANK",
    "SUM_CAP": "SUM_CAP",
    "최대점제한형": "SUM_CAP",
    "MANUAL_RUBRIC": "MANUAL_RUBRIC",
    "BEST_ONLY": "BEST_ONLY",
    "최상위인정형": "BEST_ONLY",
}

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")


def to_decimal(value: Any, default: str = "0") -> Decimal:
    """임의 수치를 안전하게 Decimal로 변환합니다."""
    if value is None or value == "":
        return Decimal(default)
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def round_decimal(value: Any, places: int = 1) -> float:
    """ROUND_HALF_UP 기반 반올림 후 float 반환 (API 직렬화 계약 호환)."""
    d = to_decimal(value)
    quant = Decimal("10") ** (-places)
    return float(d.quantize(quant, rounding=ROUND_HALF_UP))


def round_decimal_raw(value: Decimal, places: int = 1) -> Decimal:
    quant = Decimal("10") ** (-places)
    return value.quantize(quant, rounding=ROUND_HALF_UP)


def parse_rule_config(rule_config: Any) -> Dict[str, Any]:
    """
    Bug 6 방어적 파싱:
    DB JSON 컬럼이 `str`/`bytes`로 반환되더라도 안전하게 `dict`로 파싱합니다.
    """
    if rule_config is None:
        return {}
    if isinstance(rule_config, dict):
        return dict(rule_config)
    if isinstance(rule_config, (bytes, bytearray)):
        try:
            rule_config = rule_config.decode("utf-8")
        except UnicodeDecodeError:
            return {}
    if isinstance(rule_config, str):
        raw = rule_config.strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}
    return {}


def parse_grade(text: str) -> Optional[str]:
    if not text:
        return None
    m = re.search(r"\b([SABCDsabcd])\b|([1-9])\s*등급", text)
    if m:
        if m.group(1):
            return m.group(1).upper()
        if m.group(2):
            return f"{m.group(2)}등급"
    return None


def parse_numeric_score(text: str) -> Optional[Decimal]:
    if not text:
        return None
    clean = re.sub(r"\d{4}[-./]\d{1,2}[-./]\d{1,2}", "", text)
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*(?:점|점수|회|건)?", clean)
    if matches:
        nums = [to_decimal(x) for x in matches if to_decimal(x) <= Decimal("2000")]
        if nums:
            return nums[-1]
    return None


def parse_hours(text: str) -> Optional[Decimal]:
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:시간|hr|hours|h)\b", text, re.IGNORECASE)
    if m:
        return to_decimal(m.group(1))
    clean = re.sub(r"\d{4}[-./]\d{1,2}[-./]\d{1,2}", "", text)
    nums = re.findall(r"\b(\d+(?:\.\d+)?)\b", clean)
    if nums:
        return to_decimal(nums[0])
    return None


def _match_range_condition(val: Decimal, condition: str) -> bool:
    if not condition:
        return False
    cond = condition.strip().replace(" ", "").replace("점", "")
    if ">=" in cond or "이상" in cond:
        m_num = re.search(r"(\d+(?:\.\d+)?)", cond)
        if m_num and val >= to_decimal(m_num.group(1)):
            return True
    if "<=" in cond or "이하" in cond:
        m_num = re.search(r"(\d+(?:\.\d+)?)", cond)
        if m_num and val <= to_decimal(m_num.group(1)):
            return True
    m_range = re.search(r"(\d+(?:\.\d+)?)[~-](\d+(?:\.\d+)?)", cond)
    if m_range:
        low, high = to_decimal(m_range.group(1)), to_decimal(m_range.group(2))
        if low <= val <= high:
            return True
    try:
        return Decimal(cond) == val
    except InvalidOperation:
        return False


def _clamp(value: Decimal, max_limit: Optional[Decimal]) -> Decimal:
    clamped = max(_ZERO, value)
    if max_limit is not None:
        clamped = min(clamped, max_limit)
    return clamped


def _resolve_rule_type(config: Dict[str, Any], scoring_type: Optional[int]) -> str:
    raw_type = str(config.get("type") or "").strip().upper()
    if raw_type in _RULE_TYPE_ALIASES:
        return _RULE_TYPE_ALIASES[raw_type]
    if raw_type:
        return raw_type
    if scoring_type is not None and int(scoring_type) in SCORING_TYPE_NAMES:
        return SCORING_TYPE_NAMES[int(scoring_type)]
    return "FIXED"


def calculate_recommended_score(
    scoring_type: Optional[int],
    item_max_score: Any,
    detail_text: Optional[str] = None,
    scoring_rules: Optional[List[Dict[str, Any]]] = None,
    rule_config: Any = None,
    *,
    numeric_value: Any = None,
    achieved_value: Optional[str] = None,
    values_map: Optional[Dict[str, Any]] = None,
    percentile: Any = None,
) -> float:
    """
    8종 `rule_config` / `scoring_type`에 따라 단일 증빙 추천 점수를 Decimal 정밀도로 산출합니다.
    """
    max_score_d = to_decimal(item_max_score, "100") if item_max_score is not None else _HUNDRED
    config = parse_rule_config(rule_config)
    rules = scoring_rules or []
    rule_type = _resolve_rule_type(config, scoring_type)
    text_input = achieved_value or detail_text or ""

    if rule_type == "FIXED":
        if "score" in config or "fixed_score" in config:
            fixed_d = to_decimal(config.get("score", config.get("fixed_score")), str(max_score_d))
            return round_decimal(_clamp(fixed_d, max_score_d), 1)
        if rules and text_input:
            clean = text_input.strip().lower()
            for r in rules:
                cond = str(r.get("condition_value") or "").strip().lower()
                if cond and cond in clean:
                    return round_decimal(_clamp(to_decimal(r.get("score"), str(max_score_d)), max_score_d), 1)
        return round_decimal(_clamp(max_score_d, max_score_d), 1)

    if rule_type == "TIERED_DECAY":
        if numeric_value is not None:
            base = to_decimal(numeric_value)
            rates = config.get("rates") or config.get("decay_rates") or [1.0]
            rate = to_decimal(rates[0], "1") if rates else Decimal("1")
            return round_decimal(_clamp(base * rate, max_score_d), 1)
        grade = parse_grade(text_input)
        if grade and rules:
            for r in rules:
                cond = str(r.get("condition_value") or r.get("grade_label") or "").strip().upper()
                if cond == grade.upper():
                    return round_decimal(_clamp(to_decimal(r.get("score"), "0"), max_score_d), 1)
        base_score = to_decimal(config.get("base_score"), str(max_score_d))
        return round_decimal(_clamp(base_score, max_score_d), 1)

    if rule_type == "LOOKUP_TABLE":
        num_val = to_decimal(numeric_value) if numeric_value is not None else parse_numeric_score(text_input)
        table = config.get("table") or config.get("brackets") or []
        if num_val is not None and isinstance(table, list) and table:
            sorted_rows = sorted(
                table,
                key=lambda row: to_decimal(row.get("min", row.get("min_value", 0))),
                reverse=True,
            )
            for entry in sorted_rows:
                min_v = to_decimal(entry.get("min", entry.get("min_value", 0)))
                max_v = entry.get("max", entry.get("max_value"))
                if num_val >= min_v and (max_v is None or num_val <= to_decimal(max_v)):
                    return round_decimal(_clamp(to_decimal(entry.get("score"), "0"), max_score_d), 1)
            return 0.0
        if num_val is not None and rules:
            for r in rules:
                cond = str(r.get("condition_value") or "")
                min_v = r.get("min_value")
                max_v = r.get("max_value")
                if min_v is not None and num_val >= to_decimal(min_v) and (max_v is None or num_val <= to_decimal(max_v)):
                    return round_decimal(_clamp(to_decimal(r.get("score"), "0"), max_score_d), 1)
                if cond and _match_range_condition(num_val, cond):
                    return round_decimal(_clamp(to_decimal(r.get("score"), "0"), max_score_d), 1)
        if num_val is not None:
            return round_decimal(_clamp(num_val, max_score_d), 1)
        return 0.0

    if rule_type == "HOURLY_ACCUMULATED":
        hours = to_decimal(numeric_value) if numeric_value is not None else (parse_hours(text_input) or _ZERO)
        unit_score = to_decimal(
            config.get("unit_score", config.get("unit_rate")),
            str(rules[0].get("score")) if rules else "1",
        )
        rule_max = to_decimal(config["max_score"]) if config.get("max_score") is not None else max_score_d
        effective_cap = min(rule_max, max_score_d)
        return round_decimal(_clamp(hours * unit_score, effective_cap), 1)

    if rule_type == "COUNT_BASED":
        if numeric_value is not None:
            count_val = to_decimal(numeric_value)
        else:
            parsed = parse_numeric_score(text_input)
            count_val = parsed if parsed is not None else Decimal("1")
        if "penalty_per_unit" in config:
            penalty = to_decimal(config["penalty_per_unit"], "2")
            base = to_decimal(config.get("base_score"), str(max_score_d))
            return round_decimal(_clamp(base - (count_val * penalty), max_score_d), 1)
        unit_score = to_decimal(
            config.get("unit_score", config.get("score_per_count")),
            str(rules[0].get("score")) if rules else "1",
        )
        rule_max = to_decimal(config["max_score"]) if config.get("max_score") is not None else max_score_d
        effective_cap = min(rule_max, max_score_d)
        return round_decimal(_clamp(count_val * unit_score, effective_cap), 1)

    if rule_type in ("WEIGHTED_SUM", "BEST_WITH_BONUS"):
        weights = config.get("weights")
        if isinstance(weights, dict) and isinstance(values_map, dict):
            weighted_total = _ZERO
            for key, weight in weights.items():
                weighted_total += to_decimal(values_map.get(key, 0)) * to_decimal(weight, "0")
            return round_decimal(_clamp(weighted_total, max_score_d), 1)
        base = to_decimal(config.get("base_score"), "0")
        bonus = to_decimal(config.get("bonus"), str(rules[0].get("score")) if rules else "0")
        return round_decimal(_clamp(base + bonus, max_score_d), 1)

    if rule_type in ("PERCENTILE_RANK", "SUM_CAP"):
        pct_val = to_decimal(percentile if percentile is not None else numeric_value, "1")
        cutoffs = config.get("cutoffs") or []
        scores_cfg = config.get("scores") or []
        if isinstance(cutoffs, list) and isinstance(scores_cfg, list) and cutoffs and scores_cfg:
            for idx, cutoff in enumerate(cutoffs):
                if pct_val <= to_decimal(cutoff) and idx < len(scores_cfg):
                    return round_decimal(_clamp(to_decimal(scores_cfg[idx]), max_score_d), 1)
            if len(scores_cfg) > len(cutoffs):
                return round_decimal(_clamp(to_decimal(scores_cfg[-1]), max_score_d), 1)
            return 0.0
        if numeric_value is not None:
            return round_decimal(_clamp(to_decimal(numeric_value), max_score_d), 1)
        return round_decimal(_clamp(max_score_d, max_score_d), 1)

    if rule_type in ("MANUAL_RUBRIC", "BEST_ONLY"):
        rubric = config.get("rubric") or []
        if isinstance(rubric, list) and rubric and text_input:
            clean = text_input.strip().lower()
            for item in rubric:
                lvl = str(item.get("level") or item.get("grade") or "").strip().lower()
                if lvl and lvl == clean:
                    return round_decimal(_clamp(to_decimal(item.get("score"), "0"), max_score_d), 1)
        if numeric_value is not None:
            return round_decimal(_clamp(to_decimal(numeric_value), max_score_d), 1)
        parsed = parse_numeric_score(text_input)
        if parsed is not None:
            return round_decimal(_clamp(parsed, max_score_d), 1)
        return round_decimal(_clamp(max_score_d, max_score_d), 1)

    return round_decimal(_clamp(max_score_d, max_score_d), 1)


def calculate_area_grade(
    score: Any,
    max_score: Any,
    thresholds: Optional[Dict[str, Any]] = None,
) -> str:
    """
    `area_grade_thresholds` 기반 동적 S/A/B 등급 판정 (미지정 시 90/80/70 기본값 폴백).
    선택적 `s_min_score`/`a_min_score`/`b_min_score`가 존재하면 비율과 절대점수를 동시 검증합니다.
    """
    score_d = to_decimal(score)
    max_d = to_decimal(max_score)
    if max_d <= _ZERO:
        return "미달성"

    pct = (score_d / max_d) * _HUNDRED

    t = thresholds or {}
    s_pct = to_decimal(t.get("s_threshold_pct"), "90")
    a_pct = to_decimal(t.get("a_threshold_pct"), "80")
    b_pct = to_decimal(t.get("b_threshold_pct"), "70")

    s_min = to_decimal(t["s_min_score"]) if t.get("s_min_score") is not None else None
    a_min = to_decimal(t["a_min_score"]) if t.get("a_min_score") is not None else None
    b_min = to_decimal(t["b_min_score"]) if t.get("b_min_score") is not None else None

    if pct >= s_pct and (s_min is None or score_d >= s_min):
        return "S"
    if pct >= a_pct and (a_min is None or score_d >= a_min):
        return "A"
    if pct >= b_pct and (b_min is None or score_d >= b_min):
        return "B"
    return "미달성"


def calculate_area_status(
    grade: str,
    pending_count: int,
    pass_grades: Sequence[str] = ("S", "A", "B"),
) -> str:
    """영역 진행 상태 판정 (`달성` | `검토중` | `보완 필요`)."""
    if grade in pass_grades:
        return "달성"
    if pending_count > 0:
        return "검토중"
    return "보완 필요"


def evaluate_composite_rule(
    scores: Sequence[Any],
    rule_config: Any = None,
    item_max_limit: Any = None,
    scoring_type: Optional[int] = None,
) -> float:
    """
    항목 또는 통합 그룹의 다건 점수를 Decimal 정밀도로 집계합니다.
    - `rule_config`가 JSON 문자열인 경우에도 선행 파싱합니다 (Bug 6 해결).
    - 지원 유형: `BEST_WITH_BONUS`, `TIERED_DECAY`, `BEST_ONLY`, `SUM_CAP`,
      `COUNT_BASED`, `HOURLY_ACCUMULATED`, `WEIGHTED_SUM`, `LOOKUP_TABLE`, `PERCENTILE_RANK`, `MANUAL_RUBRIC`, `FIXED`.
    """
    if not scores:
        return 0.0

    dec_scores = sorted((to_decimal(s) for s in scores), reverse=True)
    max_limit_d = to_decimal(item_max_limit) if item_max_limit is not None else None
    config = parse_rule_config(rule_config)
    rule_type = _resolve_rule_type(config, scoring_type) if config else ""

    if not rule_type and scoring_type == SCORING_TYPE_MANUAL_RUBRIC:
        rule_type = "BEST_ONLY"
    elif not rule_type and scoring_type == SCORING_TYPE_TIERED_DECAY and config:
        rule_type = "TIERED_DECAY"

    if rule_type == "BEST_WITH_BONUS":
        best = dec_scores[0]
        extra_count = Decimal(len(dec_scores) - 1)
        bonus_per_extra = to_decimal(config.get("bonus_per_extra"), "2")
        bonus_cap = to_decimal(config.get("bonus_cap"), "4")
        extra_bonus = min(extra_count * bonus_per_extra, bonus_cap)
        return round_decimal(_clamp(best + extra_bonus, max_limit_d), 1)

    if rule_type == "TIERED_DECAY" and (config.get("rates") or config.get("decay_rates") or config):
        rates = config.get("rates") or config.get("decay_rates") or [1.0, 0.5, 0.25]
        total = _ZERO
        for idx, sc in enumerate(dec_scores):
            rate = to_decimal(rates[idx], "0") if idx < len(rates) else _ZERO
            total += sc * rate
        return round_decimal(_clamp(total, max_limit_d), 1)

    if rule_type == "BEST_ONLY":
        return round_decimal(_clamp(dec_scores[0], max_limit_d), 1)

    if rule_type == "WEIGHTED_SUM" and isinstance(config.get("weights"), list):
        weights = config["weights"]
        total = _ZERO
        for idx, sc in enumerate(dec_scores):
            w = to_decimal(weights[idx], "1") if idx < len(weights) else _ZERO
            total += sc * w
        return round_decimal(_clamp(total, max_limit_d), 1)

    # SUM_CAP 및 일반 누적 합산 (Bug 6: 기산정 감점 결과 granted_score 이중 감점 금지)
    total_sum = sum(dec_scores, _ZERO)
    if config.get("max_score") is not None:
        cfg_cap = to_decimal(config["max_score"])
        max_limit_d = min(max_limit_d, cfg_cap) if max_limit_d is not None else cfg_cap
    return round_decimal(_clamp(total_sum, max_limit_d), 1)


def _extract_pass_grades(policy: Optional[Dict[str, Any]]) -> Tuple[str, ...]:
    if not policy:
        return ("S", "A", "B")
    raw = policy.get("pass_grades_json")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = None
    if isinstance(raw, (list, tuple)) and raw:
        return tuple(str(g).strip().upper() for g in raw if str(g).strip())
    min_grade = str(policy.get("required_min_area_grade") or "B").strip().upper()
    if min_grade == "S":
        return ("S",)
    if min_grade == "A":
        return ("S", "A")
    return ("S", "A", "B")


def calculate_student_certification(
    areas: List[Dict[str, Any]],
    submissions: List[Dict[str, Any]],
    merits: List[Dict[str, Any]],
    *,
    thresholds_by_area: Optional[Dict[int, Dict[str, Any]]] = None,
    policy: Optional[Dict[str, Any]] = None,
    item_groups: Optional[Dict[int, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    학생 인증 영역, 제출물, 상벌점, 동적 급간, 정책을 단일 진실 공급원(SSOT)으로 집계합니다.
    """
    area_item_scores: Dict[int, Dict[int, List[Decimal]]] = {}
    area_item_meta: Dict[int, Dict[str, Any]] = {}
    area_pending_counts: Dict[int, int] = {}
    total_pending_count = 0

    for sub in submissions:
        if sub.get("is_deleted"):
            continue
        aid = sub.get("area_id")
        iid = sub.get("item_id")
        st_code = int(sub.get("status_code") or 1)
        g_score = to_decimal(sub.get("granted_score"), "0")
        sc_type = sub.get("scoring_type", 1)
        item_max = sub.get("item_max_score")
        group_id = sub.get("group_id")

        if iid:
            area_item_meta[iid] = {
                "scoring_type": sc_type,
                "item_max_score": item_max,
                "rule_config": sub.get("rule_config"),
                "group_id": group_id,
            }

        if st_code in (1, 2):
            total_pending_count += 1
            if aid:
                area_pending_counts[aid] = area_pending_counts.get(aid, 0) + 1
        elif st_code in (3, 7, 8) and aid and iid:
            area_item_scores.setdefault(aid, {}).setdefault(iid, []).append(g_score)

    area_merit_points: Dict[str, Decimal] = {}
    total_merit_score = _ZERO
    active_demerits = _ZERO
    for m in merits:
        if m.get("is_deleted") or not m.get("is_reflected", True):
            continue
        m_type = str(m.get("type") or "-").strip()
        pts = abs(to_decimal(m.get("points"), "0"))
        rel_area = str(m.get("related_area") or "").strip()

        if m_type in ("-", "벌점", "DEMERIT"):
            signed_pts = -pts
            active_demerits += pts
        else:
            signed_pts = pts

        total_merit_score += signed_pts
        if rel_area:
            area_merit_points[rel_area] = area_merit_points.get(rel_area, _ZERO) + signed_pts

    pass_grades = _extract_pass_grades(policy)
    min_total_score = (
        to_decimal(policy["min_total_score"]) if policy and policy.get("min_total_score") is not None else None
    )
    min_achieved_area_count = (
        int(policy["min_achieved_area_count"])
        if policy and policy.get("min_achieved_area_count") is not None
        else len(areas)
    )

    area_results: List[Dict[str, Any]] = []
    total_score = _ZERO
    achieved_area_count = 0
    is_all_s = bool(areas)
    unmet_areas: List[Dict[str, Any]] = []

    for area in areas:
        aid = int(area["area_id"])
        aname = area["name"]
        amax = to_decimal(area["max_score"], "0")
        items_dict = area_item_scores.get(aid, {})

        ungrouped_sum = _ZERO
        grouped_scores: Dict[int, List[Decimal]] = {}

        for iid, scores_list in items_dict.items():
            meta = area_item_meta.get(iid, {})
            item_score = to_decimal(
                evaluate_composite_rule(
                    scores_list,
                    meta.get("rule_config"),
                    meta.get("item_max_score"),
                    meta.get("scoring_type"),
                )
            )
            gid = meta.get("group_id")
            if gid is not None and item_groups and gid in item_groups:
                grouped_scores.setdefault(gid, []).append(item_score)
            else:
                ungrouped_sum += item_score

        grouped_sum = _ZERO
        for gid, g_scores in grouped_scores.items():
            g_meta = (item_groups or {}).get(gid, {})
            agg_type = g_meta.get("aggregation_type") or "SUM_CAP"
            g_cfg = parse_rule_config(g_meta.get("rule_config"))
            if "type" not in g_cfg:
                g_cfg["type"] = agg_type
            grouped_sum += to_decimal(
                evaluate_composite_rule(
                    g_scores,
                    g_cfg,
                    g_meta.get("max_score"),
                )
            )

        area_raw_score = ungrouped_sum + grouped_sum
        merit_adj = area_merit_points.get(aname, _ZERO)
        final_score_d = round_decimal_raw(_clamp(area_raw_score + merit_adj, amax), 1)
        final_score = float(final_score_d)

        threshold_row = (thresholds_by_area or {}).get(aid) or area.get("thresholds")
        grade_str = calculate_area_grade(final_score_d, amax, thresholds=threshold_row)
        pending_cnt = area_pending_counts.get(aid, 0)
        status_str = calculate_area_status(grade_str, pending_cnt, pass_grades=pass_grades)

        if grade_str != "S":
            is_all_s = False

        if grade_str in pass_grades:
            achieved_area_count += 1
        else:
            unmet_areas.append(
                {
                    "areaId": aid,
                    "area": aname,
                    "grade": grade_str,
                    "score": final_score,
                    "maxScore": float(amax),
                }
            )

        total_score += final_score_d
        area_results.append(
            {
                "areaId": aid,
                "area": aname,
                "score": final_score,
                "maxScore": float(amax),
                "grade": grade_str,
                "status": status_str,
                "pendingCount": pending_cnt,
            }
        )

    total_score_rounded = round_decimal(total_score, 1)
    meets_area_policy = bool(areas) and achieved_area_count >= min_achieved_area_count
    meets_total_policy = min_total_score is None or total_score >= min_total_score
    all_areas_achieved = meets_area_policy and meets_total_policy

    if not areas:
        cert_status = "보완 필요"
    elif all_areas_achieved:
        cert_status = "인증 가능"
    elif total_pending_count > 0:
        cert_status = "검토중"
    else:
        cert_status = "보완 필요"

    return {
        "areas": area_results,
        "totalScore": total_score_rounded,
        "certStatus": cert_status,
        "pendingCount": total_pending_count,
        "totalMeritScore": round_decimal(total_merit_score, 1),
        "pointTotal": round_decimal(total_merit_score, 1),
        "activeDemerits": round_decimal(active_demerits, 1),
        "isAllS": is_all_s,
        "canPrintEvaluation": bool(all_areas_achieved),
        "unmetAreas": unmet_areas,
    }


def calculate_cumulative_certification(
    areas: List[Dict[str, Any]],
    submissions: List[Dict[str, Any]],
    merits: List[Dict[str, Any]],
    volunteer_records: Optional[List[Dict[str, Any]]] = None,
    *,
    thresholds_by_area: Optional[Dict[int, Dict[str, Any]]] = None,
    policy: Optional[Dict[str, Any]] = None,
    item_groups: Optional[Dict[int, Dict[str, Any]]] = None,
    required_volunteer_hours: Any = "85.0",
) -> Dict[str, Any]:
    """
    3년 누적 졸업 인증 판정 (5대 영역 기준 + 3년 누적 봉사 85시간 + 순벌점 기준).
    """
    cert_result = calculate_student_certification(
        areas=areas,
        submissions=submissions,
        merits=merits,
        thresholds_by_area=thresholds_by_area,
        policy=policy,
        item_groups=item_groups,
    )

    cumulative_hours = _ZERO
    for vol in volunteer_records or []:
        if vol.get("is_deleted"):
            continue
        if vol.get("status") != "APPROVED":
            continue
        if not vol.get("is_counted_as_volunteer", True):
            continue
        if vol.get("is_disciplinary", False):
            continue
        hours = vol.get("approved_hours") if vol.get("approved_hours") is not None else vol.get("applied_hours")
        cumulative_hours += to_decimal(hours, "0")

    required_hours_d = to_decimal(required_volunteer_hours, "85.0")
    volunteer_ok = cumulative_hours >= required_hours_d
    demerit_ok = to_decimal(cert_result.get("activeDemerits"), "0") <= _ZERO
    areas_ok = bool(cert_result.get("canPrintEvaluation"))

    graduation_cert_eligible = areas_ok and volunteer_ok and demerit_ok
    cert_result["cumulativeVolunteerHours"] = round_decimal(cumulative_hours, 1)
    cert_result["requiredVolunteerHours"] = round_decimal(required_hours_d, 1)
    cert_result["volunteerRequirementMet"] = volunteer_ok
    cert_result["demeritRequirementMet"] = demerit_ok
    cert_result["graduationCertEligible"] = graduation_cert_eligible
    return cert_result


async def copy_criteria_from_year(
    conn: Any,
    source_year: int,
    target_year: int,
    actor_uuid: Optional[str] = None,
) -> Dict[str, Any]:
    """
    V2 단일 트랜잭션 기준표 복제 (Bug 7 해결):
    - 폐지된 `certification_area_teachers`/`evaluation_item_teachers` 제외
    - 일회용 임시 항목(`is_temporary = TRUE`)은 절대 복제하지 않음
    """
    cursor_kwargs = {"cursor": DictCursor} if DictCursor is not None else {}
    await conn.autocommit(False)
    try:
        async with conn.cursor(**cursor_kwargs) as cur:
            await cur.execute(
                "SELECT year_id FROM academic_years WHERE year = %s LIMIT 1",
                (source_year,),
            )
            src_row = await cur.fetchone()
            if not src_row:
                raise AppException(ErrorCode.NOT_FOUND, f"원본 학년도({source_year})를 찾을 수 없습니다.")
            src_year_id = int(src_row["year_id"])

            await cur.execute(
                "SELECT year_id FROM academic_years WHERE year = %s LIMIT 1",
                (target_year,),
            )
            tgt_row = await cur.fetchone()
            if not tgt_row:
                raise AppException(ErrorCode.NOT_FOUND, f"대상 학년도({target_year})를 찾을 수 없습니다.")
            tgt_year_id = int(tgt_row["year_id"])

            await cur.execute(
                "SELECT area_id FROM certification_areas WHERE year_id = %s LIMIT 1",
                (tgt_year_id,),
            )
            if await cur.fetchone():
                raise AppException(ErrorCode.CONFLICT, f"{target_year}학년에 이미 인증 기준이 존재합니다.")

            await cur.execute(
                """
                SELECT area_id, grade, name, ratio_pct, max_score, display_order
                FROM certification_areas
                WHERE year_id = %s
                ORDER BY display_order ASC, area_id ASC
                """,
                (src_year_id,),
            )
            src_areas = await cur.fetchall() or []
            if not src_areas:
                raise AppException(ErrorCode.NOT_FOUND, f"원본 학년도({source_year})에 복제할 기준이 없습니다.")

            # 1. certification_policies 복제
            await cur.execute(
                """
                SELECT min_total_score, required_min_area_grade, min_achieved_area_count,
                       pass_grades_json, rule_description
                FROM certification_policies
                WHERE year_id = %s
                LIMIT 1
                """,
                (src_year_id,),
            )
            pol = await cur.fetchone()
            if pol:
                pass_json = (
                    pol["pass_grades_json"]
                    if isinstance(pol["pass_grades_json"], str) or pol["pass_grades_json"] is None
                    else json.dumps(pol["pass_grades_json"], ensure_ascii=False)
                )
                await cur.execute(
                    """
                    INSERT INTO certification_policies (
                        year_id, min_total_score, required_min_area_grade,
                        min_achieved_area_count, pass_grades_json, rule_description
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        tgt_year_id,
                        pol["min_total_score"],
                        pol["required_min_area_grade"],
                        pol["min_achieved_area_count"],
                        pass_json,
                        pol["rule_description"],
                    ),
                )

            # 2. certification_areas 복제
            area_map: Dict[int, int] = {}
            for area in src_areas:
                await cur.execute(
                    """
                    INSERT INTO certification_areas (year_id, grade, name, ratio_pct, max_score, display_order)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        tgt_year_id,
                        area["grade"],
                        area["name"],
                        area["ratio_pct"],
                        area["max_score"],
                        area["display_order"],
                    ),
                )
                area_map[int(area["area_id"])] = int(cur.lastrowid)

            # 3. area_grade_thresholds 복제
            copied_thresholds_count = 0
            await cur.execute(
                """
                SELECT grade, area_id, s_threshold_pct, a_threshold_pct, b_threshold_pct,
                       s_min_score, a_min_score, b_min_score
                FROM area_grade_thresholds
                WHERE year_id = %s
                """,
                (src_year_id,),
            )
            for th in await cur.fetchall() or []:
                new_area_id = area_map.get(int(th["area_id"]))
                if new_area_id is None:
                    continue
                await cur.execute(
                    """
                    INSERT INTO area_grade_thresholds (
                        year_id, grade, area_id,
                        s_threshold_pct, a_threshold_pct, b_threshold_pct,
                        s_min_score, a_min_score, b_min_score
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        tgt_year_id,
                        th["grade"],
                        new_area_id,
                        th["s_threshold_pct"],
                        th["a_threshold_pct"],
                        th["b_threshold_pct"],
                        th["s_min_score"],
                        th["a_min_score"],
                        th["b_min_score"],
                    ),
                )
                copied_thresholds_count += 1

            # 4. evaluation_item_groups 복제
            group_map: Dict[int, int] = {}
            copied_groups_count = 0
            for old_area_id, new_area_id in area_map.items():
                await cur.execute(
                    """
                    SELECT group_id, name, max_score, aggregation_type, rule_config
                    FROM evaluation_item_groups
                    WHERE area_id = %s
                    """,
                    (old_area_id,),
                )
                for grp in await cur.fetchall() or []:
                    cfg_str = (
                        grp["rule_config"]
                        if isinstance(grp["rule_config"], str) or grp["rule_config"] is None
                        else json.dumps(grp["rule_config"], ensure_ascii=False)
                    )
                    await cur.execute(
                        """
                        INSERT INTO evaluation_item_groups (area_id, name, max_score, aggregation_type, rule_config)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (new_area_id, grp["name"], grp["max_score"], grp["aggregation_type"], cfg_str),
                    )
                    group_map[int(grp["group_id"])] = int(cur.lastrowid)
                    copied_groups_count += 1

            # 5. evaluation_items (`is_temporary = FALSE` 필터링) + 하위 과목/규칙 복제
            copied_items_count = 0
            copied_subjects_count = 0
            copied_rules_count = 0
            for old_area_id, new_area_id in area_map.items():
                await cur.execute(
                    """
                    SELECT item_id, group_id, name, target_grade, target_semester,
                           max_score, max_score_per_grade, unit_type, max_count_per_year,
                           display_order, scoring_type, aggregation_scope, requires_evidence,
                           rule_config, is_active
                    FROM evaluation_items
                    WHERE area_id = %s AND is_temporary = FALSE
                    ORDER BY display_order ASC, item_id ASC
                    """,
                    (old_area_id,),
                )
                for item in await cur.fetchall() or []:
                    new_group_id = group_map.get(int(item["group_id"])) if item.get("group_id") else None
                    cfg_str = (
                        item["rule_config"]
                        if isinstance(item["rule_config"], str) or item["rule_config"] is None
                        else json.dumps(item["rule_config"], ensure_ascii=False)
                    )
                    await cur.execute(
                        """
                        INSERT INTO evaluation_items (
                            area_id, group_id, name, target_grade, target_semester,
                            max_score, max_score_per_grade, unit_type, max_count_per_year,
                            display_order, scoring_type, aggregation_scope, requires_evidence,
                            rule_config, is_temporary, is_consumed, is_active
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE, FALSE, %s)
                        """,
                        (
                            new_area_id,
                            new_group_id,
                            item["name"],
                            item["target_grade"],
                            item["target_semester"],
                            item["max_score"],
                            item["max_score_per_grade"],
                            item["unit_type"],
                            item["max_count_per_year"],
                            item["display_order"],
                            item["scoring_type"],
                            item["aggregation_scope"],
                            item["requires_evidence"],
                            cfg_str,
                            item["is_active"],
                        ),
                    )
                    new_item_id = int(cur.lastrowid)
                    copied_items_count += 1

                    await cur.execute(
                        """
                        SELECT target_grade, subject_group, subject_name, is_active
                        FROM evaluation_target_subjects
                        WHERE item_id = %s
                        """,
                        (item["item_id"],),
                    )
                    for subj in await cur.fetchall() or []:
                        await cur.execute(
                            """
                            INSERT INTO evaluation_target_subjects (
                                item_id, target_grade, subject_group, subject_name, is_active
                            ) VALUES (%s, %s, %s, %s, %s)
                            """,
                            (
                                new_item_id,
                                subj["target_grade"],
                                subj["subject_group"],
                                subj["subject_name"],
                                subj["is_active"],
                            ),
                        )
                        copied_subjects_count += 1

                    await cur.execute(
                        """
                        SELECT rule_type, condition_value, min_value, max_value, grade_label,
                               target_grade, target_semester, extra_tag, score, sort_order
                        FROM scoring_rules
                        WHERE item_id = %s
                        """,
                        (item["item_id"],),
                    )
                    for rule in await cur.fetchall() or []:
                        await cur.execute(
                            """
                            INSERT INTO scoring_rules (
                                item_id, rule_type, condition_value, min_value, max_value, grade_label,
                                target_grade, target_semester, extra_tag, score, sort_order
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                new_item_id,
                                rule["rule_type"],
                                rule["condition_value"],
                                rule["min_value"],
                                rule["max_value"],
                                rule["grade_label"],
                                rule["target_grade"],
                                rule["target_semester"],
                                rule["extra_tag"],
                                rule["score"],
                                rule["sort_order"],
                            ),
                        )
                        copied_rules_count += 1

            await cur.execute(
                "UPDATE academic_years SET copied_from_year_id = %s WHERE year_id = %s",
                (src_year_id, tgt_year_id),
            )

        await conn.commit()
    except Exception:
        await conn.rollback()
        raise
    finally:
        try:
            await conn.autocommit(True)
        except Exception:
            pass

    return {
        "source_year": source_year,
        "target_year": target_year,
        "actor_uuid": actor_uuid,
        "copied_areas_count": len(area_map),
        "copied_thresholds_count": copied_thresholds_count,
        "copied_groups_count": copied_groups_count,
        "copied_items_count": copied_items_count,
        "copied_subjects_count": copied_subjects_count,
        "copied_rules_count": copied_rules_count,
        "copied_teacher_mappings_count": 0,
    }
