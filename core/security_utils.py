"""
core/security_utils.py - Part B·C·D 공통 보안 유틸리티 모듈.

1. Excel / CSV Formula Injection 이스케이프 (`sanitize_excel_cell`, `contains_excel_formula`)
2. Zip Bomb & `.xlsx` 리소스 고갈 방어 (`validate_zip_bomb`, `validate_xlsx_workbook`)
3. SSRF 방어 외부 URL & DNS 해석 IP 검증 (`validate_external_url`, `is_blocked_ip`)
"""

from __future__ import annotations

import io
import ipaddress
from pathlib import Path
import socket
from typing import Any, Iterable, Optional, Sequence, Union
from urllib.parse import urlparse
import zipfile

from core.exceptions import AppException, ErrorCode

# ==============================================================================
# 1. Excel / CSV 수식 인젝션(Formula Injection) 방어
# ==============================================================================

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "|")


def contains_excel_formula(value: Any) -> bool:
    """문자열 셀 값이 Excel/CSV 수식 인젝션 접두사로 시작하는지 판별합니다."""
    if not isinstance(value, str) or not value:
        return False
    return value[0] in _FORMULA_PREFIXES or value.lstrip(" ")[0:1] in _FORMULA_PREFIXES


def sanitize_excel_cell(value: Any) -> Any:
    """
    Excel/CSV 내보내기·가져오기 시 문자열 셀의 선행 수식 문자를 `'`로 이스케이프합니다.
    숫자 타입(`int`, `float`, `Decimal`)이나 `None`/`bool`은 원본 타입을 보존합니다.
    """
    if not isinstance(value, str) or not value:
        return value
    if value[0] in _FORMULA_PREFIXES or value.lstrip(" ")[0:1] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def sanitize_excel_row(row: Sequence[Any]) -> list[Any]:
    """행 전체의 셀 값을 수식 인젝션으로부터 안전하게 이스케이프합니다."""
    return [sanitize_excel_cell(cell) for cell in row]


# ==============================================================================
# 2. Zip Bomb & .xlsx 리소스 고갈(DoS) 방어
# ==============================================================================

DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES: int = 52_428_800  # 50MB
DEFAULT_MAX_ZIP_RATIO: float = 100.0
DEFAULT_MAX_ZIP_ENTRIES: int = 1000
DEFAULT_MAX_XLSX_SHEETS: int = 20
DEFAULT_MAX_XLSX_ROWS: int = 10_000
DEFAULT_MAX_XLSX_COLS: int = 100


def validate_zip_bomb(
    source: Union[bytes, bytearray, io.BytesIO, str, Path],
    *,
    max_uncompressed_bytes: int = DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES,
    max_ratio: float = DEFAULT_MAX_ZIP_RATIO,
    max_entries: int = DEFAULT_MAX_ZIP_ENTRIES,
) -> dict[str, Any]:
    """
    `.zip`/`.xlsx` 아카이브의 엔트리 수, 압축 해제 총 크기, 압축률(Zip Bomb),
    엔트리 경로 순회(`../`)를 사전 검증합니다.
    """
    file_obj: Any = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    try:
        with zipfile.ZipFile(file_obj, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise AppException(
                    ErrorCode.VALIDATION_ERROR,
                    f"압축 파일 내 항목 수가 허용 한도({max_entries}개)를 초과했습니다.",
                )

            total_uncompressed = 0
            total_compressed = 0
            for info in infos:
                norm_name = info.filename.replace("\\", "/")
                if norm_name.startswith("/") or ".." in norm_name.split("/"):
                    raise AppException(
                        ErrorCode.INVALID_FILE_TYPE,
                        "압축 파일 내부에 허용되지 않은 경로 탐색 문자가 포함되어 있습니다.",
                    )
                total_uncompressed += max(0, int(info.file_size))
                total_compressed += max(0, int(info.compress_size))
                if total_uncompressed > max_uncompressed_bytes:
                    raise AppException(
                        ErrorCode.FILE_TOO_LARGE,
                        "압축 해제 용량이 최대 허용 한도(50MB)를 초과했습니다.",
                    )

            ratio = (total_uncompressed / total_compressed) if total_compressed > 0 else 0.0
            if total_compressed > 0 and ratio > max_ratio:
                raise AppException(
                    ErrorCode.INVALID_FILE_TYPE,
                    "비정상적인 압축률(Zip Bomb 의심)이 감지되어 업로드를 차단했습니다.",
                )

            return {
                "entry_count": len(infos),
                "total_uncompressed_bytes": total_uncompressed,
                "total_compressed_bytes": total_compressed,
                "compression_ratio": round(ratio, 2),
            }
    except AppException:
        raise
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise AppException(
            ErrorCode.INVALID_FILE_TYPE,
            "유효하지 않거나 손상된 압축/Excel 파일입니다.",
        ) from exc


def validate_xlsx_workbook_limits(
    source: Union[bytes, bytearray, io.BytesIO, str, Path],
    *,
    max_sheets: int = DEFAULT_MAX_XLSX_SHEETS,
    max_rows: int = DEFAULT_MAX_XLSX_ROWS,
    max_cols: int = DEFAULT_MAX_XLSX_COLS,
    max_uncompressed_bytes: int = DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES,
    max_ratio: float = DEFAULT_MAX_ZIP_RATIO,
) -> dict[str, Any]:
    """
    `.xlsx` 파일에 대해 Zip Bomb 검증 후 `openpyxl(..., read_only=True, data_only=True)`로
    최대 시트 수·행 수·열 수 상한을 검증합니다.
    """
    import openpyxl

    zip_stats = validate_zip_bomb(
        source,
        max_uncompressed_bytes=max_uncompressed_bytes,
        max_ratio=max_ratio,
    )
    file_obj: Any = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    wb = openpyxl.load_workbook(file_obj, read_only=True, data_only=True)
    try:
        sheet_names = list(wb.sheetnames)
        if len(sheet_names) > max_sheets:
            raise AppException(
                ErrorCode.VALIDATION_ERROR,
                f"Excel 시트 수가 허용 한도({max_sheets}개)를 초과했습니다.",
            )

        max_seen_rows = 0
        max_seen_cols = 0
        for name in sheet_names:
            ws = wb[name]
            rows = int(ws.max_row or 0)
            cols = int(ws.max_column or 0)
            if rows > max_rows:
                raise AppException(
                    ErrorCode.VALIDATION_ERROR,
                    f"Excel 행 수가 허용 한도({max_rows}행)를 초과했습니다.",
                )
            if cols > max_cols:
                raise AppException(
                    ErrorCode.VALIDATION_ERROR,
                    f"Excel 열 수가 허용 한도({max_cols}열)를 초과했습니다.",
                )
            max_seen_rows = max(max_seen_rows, rows)
            max_seen_cols = max(max_seen_cols, cols)

        return {
            **zip_stats,
            "sheet_count": len(sheet_names),
            "max_rows": max_seen_rows,
            "max_cols": max_seen_cols,
        }
    finally:
        wb.close()


# ==============================================================================
# 3. SSRF 방어 (외부 URL 스킴 · 호스트 화이트리스트 · DNS 해석 IP 검증)
# ==============================================================================

_CLOUD_METADATA_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT / 일부 클라우드 내부 대역
    ipaddress.ip_network("fe80::/10"),
)


def is_blocked_ip(ip_str: str) -> bool:
    """사설·루프백·링크로컬·클라우드 메타데이터·멀티캐스트·예약 IP(IPv4-mapped IPv6 포함) 여부를 판별합니다."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True

    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return True

    return any(ip_obj in net for net in _CLOUD_METADATA_NETWORKS)


def _resolve_host_ips(hostname: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppException(
            ErrorCode.VALIDATION_ERROR,
            "외부 호스트 주소를 확인할 수 없습니다.",
        ) from exc

    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and sockaddr[0] not in ips:
            ips.append(str(sockaddr[0]))
    if not ips:
        raise AppException(ErrorCode.VALIDATION_ERROR, "외부 호스트의 IP 주소를 확인할 수 없습니다.")
    return ips


def validate_external_url(
    raw_url: str,
    *,
    allowed_hosts: Optional[Iterable[str]] = None,
    allow_http: bool = False,
    resolve_dns: bool = True,
) -> str:
    """
    외부 URL 요청(NEIS 연동, `submissions.link_url` 등) 전 SSRF를 차단합니다.
    - 스킴 화이트리스트 (`https://` 기본, `allow_http=True` 시 `http://` 추가 허용)
    - `allowed_hosts` 지정 시 정확 일치 호스트만 허용
    - IP 리터럴 및 DNS 해석 결과 모든 IP가 사설/루프백/클라우드 메타데이터 대역이면 즉시 차단
    """
    if not raw_url or not isinstance(raw_url, str):
        raise AppException(ErrorCode.VALIDATION_ERROR, "유효하지 않은 외부 URL입니다.")

    url = raw_url.strip()
    parsed = urlparse(url)
    allowed_schemes = ("https", "http") if allow_http else ("https",)
    if parsed.scheme.lower() not in allowed_schemes:
        raise AppException(ErrorCode.VALIDATION_ERROR, "허용되지 않은 URL 프로토콜입니다.")

    if parsed.username or parsed.password:
        raise AppException(ErrorCode.VALIDATION_ERROR, "URL에 인증 정보를 포함할 수 없습니다.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname in ("localhost", "localhost.localdomain"):
        raise AppException(ErrorCode.VALIDATION_ERROR, "내부 호스트 URL은 허용되지 않습니다.")

    if allowed_hosts is not None:
        normalized_allowed = {h.strip().lower() for h in allowed_hosts if h and h.strip()}
        if hostname not in normalized_allowed:
            raise AppException(ErrorCode.VALIDATION_ERROR, "허용되지 않은 외부 도메인입니다.")

    # IP 리터럴 직접 입력 검사
    try:
        ipaddress.ip_address(hostname)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        if is_blocked_ip(hostname):
            raise AppException(ErrorCode.VALIDATION_ERROR, "내부망 또는 예약된 IP 주소로의 요청은 차단됩니다.")
        return url

    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        resolved_ips = _resolve_host_ips(hostname, port)
        for ip_str in resolved_ips:
            if is_blocked_ip(ip_str):
                raise AppException(
                    ErrorCode.VALIDATION_ERROR,
                    "내부망 또는 클라우드 메타데이터 IP로 해석되는 URL은 차단됩니다.",
                )

    return url
