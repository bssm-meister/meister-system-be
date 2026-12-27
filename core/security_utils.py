"""
core/security_utils.py - Part B·C·D 공통 보안 유틸리티 모듈.

1. Excel / CSV Formula Injection 이스케이프 (`sanitize_excel_cell`, `contains_excel_formula`)
2. Zip Bomb & `.xlsx` 리소스 고갈 방어 (`validate_zip_bomb`, `validate_xlsx_workbook`)
3. SSRF 방어 외부 URL & DNS 해석 IP 검증 (`validate_external_url`, `is_blocked_ip`)
"""

from __future__ import annotations

import asyncio
import io
import ipaddress
import re
import socket
import stat
import struct
import time
import zipfile
import zlib
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from core.exceptions import AppException, ErrorCode

# ==============================================================================
# 1. Excel / CSV 수식 인젝션(Formula Injection) 방어
# ==============================================================================

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "|")
_LEADING_CONTROL_AND_SPACE_RE = re.compile(r"^[\s\x00-\x1f\x7f]+")
_LEADING_CONTROL_ONLY_RE = re.compile(r"^[\x00-\x1f\x7f]+")


def contains_excel_formula(value: Any) -> bool:
    """문자열 셀 값이 공백·개행·제어문자 포함 Excel/CSV 수식 인젝션 접두사로 시작하는지 판별합니다."""
    if not isinstance(value, str) or not value:
        return False
    if value[0] in _FORMULA_PREFIXES or ord(value[0]) < 0x20:
        return True
    stripped = _LEADING_CONTROL_AND_SPACE_RE.sub("", value)
    return bool(stripped) and stripped[0] in _FORMULA_PREFIXES


def sanitize_excel_cell(value: Any) -> Any:
    """
    Excel/CSV 내보내기·가져오기 시 문자열 셀의 선행 제어문자를 제거하고 수식 문자를 `'`로 이스케이프합니다.
    숫자 타입(`int`, `float`, `Decimal`)이나 `None`/`bool`은 원본 타입을 보존합니다.
    """
    if not isinstance(value, str) or not value:
        return value
    cleaned = _LEADING_CONTROL_ONLY_RE.sub("", value)
    if contains_excel_formula(value) or contains_excel_formula(cleaned):
        return "'" + cleaned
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
DEFAULT_MAX_XLSX_UNCOMPRESSED_BYTES: int = 20_971_520  # 20MB (OOXML DOM 메모리 팽창 방어)
DEFAULT_MAX_XLSX_XML_ENTRY_BYTES: int = 10_485_760  # 10MB (sharedStrings/styles 등 단일 XML 상한)
DEFAULT_MAX_XLSX_SHEETS: int = 20
DEFAULT_MAX_XLSX_ROWS: int = 10_000
DEFAULT_MAX_XLSX_COLS: int = 100
DEFAULT_MAX_XLSX_TOTAL_CELLS: int = 200_000
DEFAULT_XLSX_PARSE_TIMEOUT_SECONDS: float = 10.0

_WIN_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:")


def _measure_archive_size(source: bytes | bytearray | io.BytesIO | str | Path) -> int:
    """압축 파일의 실제 바이트 크기를 측정합니다 (Central Directory compress_size 위조 우회 방어)."""
    if isinstance(source, (bytes, bytearray)):
        return len(source)
    if isinstance(source, (str, Path)):
        return Path(source).stat().st_size
    if hasattr(source, "seek") and hasattr(source, "tell"):
        cur_pos = source.tell()
        source.seek(0, io.SEEK_END)
        size = source.tell()
        source.seek(cur_pos)
        return int(size)
    return 0


def _assert_no_raw_nul_in_zip_filenames(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo]) -> None:
    """
    Python stdlib `zipfile.ZipInfo`는 파일명의 NUL(`\x00`) 이후를 자동 절단하므로,
    Local File Header 및 Central Directory의 원시 파일명 바이트에서 `\x00` 포함 여부를 직접 검증합니다.
    """
    fp = getattr(zf, "fp", None)
    if fp is None or not hasattr(fp, "seek") or not hasattr(fp, "read"):
        return
    saved_pos = fp.tell()
    try:
        for info in infos:
            fp.seek(info.header_offset)
            lfh = fp.read(30)
            if len(lfh) == 30 and lfh[:4] == b"PK\x03\x04":
                (fname_len,) = struct.unpack("<H", lfh[26:28])
                raw_lfh_name = fp.read(fname_len)
                if b"\x00" in raw_lfh_name:
                    raise AppException(
                        ErrorCode.INVALID_FILE_TYPE,
                        "압축 파일 내부에 허용되지 않은 제어 문자(NUL)가 포함되어 있습니다.",
                    )

        start_dir = getattr(zf, "start_dir", None)
        if isinstance(start_dir, int) and start_dir >= 0:
            fp.seek(start_dir)
            for _ in range(len(infos)):
                cd = fp.read(46)
                if len(cd) < 46 or cd[:4] != b"PK\x01\x02":
                    break
                fn_len, ex_len, cm_len = struct.unpack("<HHH", cd[28:34])
                raw_cd_name = fp.read(fn_len)
                if b"\x00" in raw_cd_name:
                    raise AppException(
                        ErrorCode.INVALID_FILE_TYPE,
                        "압축 파일 내부에 허용되지 않은 제어 문자(NUL)가 포함되어 있습니다.",
                    )
                if ex_len or cm_len:
                    fp.seek(ex_len + cm_len, io.SEEK_CUR)
    finally:
        fp.seek(saved_pos)


def validate_zip_bomb(
    source: bytes | bytearray | io.BytesIO | str | Path,
    *,
    max_uncompressed_bytes: int = DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES,
    max_ratio: float = DEFAULT_MAX_ZIP_RATIO,
    max_entries: int = DEFAULT_MAX_ZIP_ENTRIES,
    max_entry_uncompressed_bytes: int | None = None,
) -> dict[str, Any]:
    """
    `.zip`/`.xlsx` 아카이브의 엔트리 수, 압축 해제 총 크기, 단일 엔트리 크기, 압축률(Zip Bomb),
    엔트리 경로 순회(`../`·Windows 드라이브·NUL) 및 Unix 심볼릭 링크를 사전 검증합니다.
    """
    actual_archive_size = _measure_archive_size(source)
    file_obj: Any = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    try:
        with zipfile.ZipFile(file_obj, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise AppException(
                    ErrorCode.VALIDATION_ERROR,
                    f"압축 파일 내 항목 수가 허용 한도({max_entries}개)를 초과했습니다.",
                )

            _assert_no_raw_nul_in_zip_filenames(zf, infos)

            total_uncompressed = 0
            total_compressed = 0
            chunk_size = 65536
            for info in infos:
                raw_name = info.filename
                if "\x00" in raw_name:
                    raise AppException(
                        ErrorCode.INVALID_FILE_TYPE,
                        "압축 파일 내부에 허용되지 않은 제어 문자(NUL)가 포함되어 있습니다.",
                    )
                unix_mode = info.external_attr >> 16
                if (
                    stat.S_ISLNK(unix_mode)
                    or stat.S_ISFIFO(unix_mode)
                    or stat.S_ISBLK(unix_mode)
                    or stat.S_ISCHR(unix_mode)
                    or stat.S_ISSOCK(unix_mode)
                ):
                    raise AppException(
                        ErrorCode.INVALID_FILE_TYPE,
                        "압축 파일 내부에 허용되지 않은 심볼릭 링크 또는 특수 파일이 포함되어 있습니다.",
                    )
                norm_name = raw_name.replace("\\", "/")
                path_parts = norm_name.split("/")
                non_dot_parts = [part for part in path_parts if part not in ("", ".")]
                if (
                    norm_name.startswith("/")
                    or _WIN_DRIVE_PATH_RE.match(norm_name)
                    or (non_dot_parts and _WIN_DRIVE_PATH_RE.match(non_dot_parts[0]))
                    or ".." in path_parts
                ):
                    raise AppException(
                        ErrorCode.INVALID_FILE_TYPE,
                        "압축 파일 내부에 허용되지 않은 경로 탐색 문자가 포함되어 있습니다.",
                    )
                total_compressed += max(0, int(info.compress_size))
                # Central Directory 헤더(info.file_size) 및 디렉터리 표기('/')는 위조 가능하므로 모든 엔트리를 스트리밍 검증합니다.
                entry_actual = 0
                with zf.open(info, "r") as member_fp:
                    while True:
                        chunk = member_fp.read(chunk_size)
                        if not chunk:
                            break
                        entry_actual += len(chunk)
                        if max_entry_uncompressed_bytes is not None and entry_actual > max_entry_uncompressed_bytes:
                            raise AppException(
                                ErrorCode.FILE_TOO_LARGE,
                                "압축 파일 내 단일 항목의 압축 해제 용량이 허용 한도를 초과했습니다.",
                            )
                        total_uncompressed += len(chunk)
                        if total_uncompressed > max_uncompressed_bytes:
                            raise AppException(
                                ErrorCode.FILE_TOO_LARGE,
                                "압축 해제 용량이 최대 허용 한도를 초과했습니다.",
                            )
                if info.is_dir() and (entry_actual > 0 or int(info.file_size) > 0):
                    raise AppException(
                        ErrorCode.INVALID_FILE_TYPE,
                        "압축 파일 내부에 비정상적인 디렉터리 항목 데이터가 포함되어 있습니다.",
                    )
                # 헤더가 실제보다 더 큰 값을 선언한 경우도 방어적으로 상한 확인
                if int(info.file_size) > max_uncompressed_bytes or (
                    max_entry_uncompressed_bytes is not None and int(info.file_size) > max_entry_uncompressed_bytes
                ):
                    raise AppException(
                        ErrorCode.FILE_TOO_LARGE,
                        "압축 해제 용량이 최대 허용 한도를 초과했습니다.",
                    )

            if actual_archive_size > 0 and total_compressed > 0:
                effective_compressed = min(total_compressed, actual_archive_size)
            else:
                effective_compressed = actual_archive_size or total_compressed

            if effective_compressed == 0 and total_uncompressed > 0:
                raise AppException(
                    ErrorCode.INVALID_FILE_TYPE,
                    "비정상적인 압축률(Zip Bomb 의심)이 감지되어 업로드를 차단했습니다.",
                )
            ratio = (total_uncompressed / effective_compressed) if effective_compressed > 0 else 0.0
            if effective_compressed > 0 and ratio > max_ratio:
                raise AppException(
                    ErrorCode.INVALID_FILE_TYPE,
                    "비정상적인 압축률(Zip Bomb 의심)이 감지되어 업로드를 차단했습니다.",
                )

            return {
                "entry_count": len(infos),
                "total_uncompressed_bytes": total_uncompressed,
                "total_compressed_bytes": effective_compressed,
                "compression_ratio": round(ratio, 2),
            }
    except AppException:
        raise
    except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError, ValueError) as exc:
        raise AppException(
            ErrorCode.INVALID_FILE_TYPE,
            "유효하지 않거나 손상된 압축/Excel 파일입니다.",
        ) from exc


def validate_xlsx_workbook_limits(
    source: bytes | bytearray | io.BytesIO | str | Path,
    *,
    max_sheets: int = DEFAULT_MAX_XLSX_SHEETS,
    max_rows: int = DEFAULT_MAX_XLSX_ROWS,
    max_cols: int = DEFAULT_MAX_XLSX_COLS,
    max_total_cells: int = DEFAULT_MAX_XLSX_TOTAL_CELLS,
    timeout_seconds: float = DEFAULT_XLSX_PARSE_TIMEOUT_SECONDS,
    max_uncompressed_bytes: int = DEFAULT_MAX_XLSX_UNCOMPRESSED_BYTES,
    max_xml_entry_bytes: int = DEFAULT_MAX_XLSX_XML_ENTRY_BYTES,
    max_ratio: float = DEFAULT_MAX_ZIP_RATIO,
) -> dict[str, Any]:
    """
    `.xlsx` 파일에 대해 강화된 XML 압축 해제 메모리 상한으로 Zip Bomb 검증 후
    `openpyxl(..., read_only=True, data_only=True)`로 최대 시트 수·행 수·열 수·총 셀 수 상한을 검증합니다.
    """
    import openpyxl

    zip_stats = validate_zip_bomb(
        source,
        max_uncompressed_bytes=max_uncompressed_bytes,
        max_ratio=max_ratio,
        max_entry_uncompressed_bytes=max_xml_entry_bytes,
    )
    if isinstance(source, (bytes, bytearray)):
        file_obj: Any = io.BytesIO(source)
    else:
        file_obj = source
        if hasattr(file_obj, "seek"):
            file_obj.seek(0)
    try:
        wb = openpyxl.load_workbook(file_obj, read_only=True, data_only=True)
    except Exception as exc:
        raise AppException(
            ErrorCode.INVALID_FILE_TYPE,
            "유효하지 않거나 손상된 Excel(.xlsx) 파일입니다.",
        ) from exc
    try:
        sheet_names = list(wb.sheetnames)
        if len(sheet_names) > max_sheets:
            raise AppException(
                ErrorCode.VALIDATION_ERROR,
                f"Excel 시트 수가 허용 한도({max_sheets}개)를 초과했습니다.",
            )

        max_seen_rows = 0
        max_seen_cols = 0
        total_cells = 0
        started_at = time.monotonic()
        for name in sheet_names:
            ws = wb[name]
            # `<dimension>` 메타데이터(ws.max_row/ws.max_column)는 위조 가능하므로 reset_dimensions() 후 실제 행 스트리밍 검증합니다.
            if hasattr(ws, "reset_dimensions"):
                ws.reset_dimensions()
            row_count = 0
            sheet_max_col = 0
            for row in ws.iter_rows(values_only=True):
                if (time.monotonic() - started_at) > timeout_seconds:
                    raise AppException(
                        ErrorCode.VALIDATION_ERROR,
                        "Excel 파일 파싱 제한 시간을 초과했습니다.",
                    )
                row_count += 1
                if row_count > max_rows:
                    raise AppException(
                        ErrorCode.VALIDATION_ERROR,
                        f"Excel 행 수가 허용 한도({max_rows}행)를 초과했습니다.",
                    )
                col_count = len(row) if row is not None else 0
                if col_count > max_cols:
                    raise AppException(
                        ErrorCode.VALIDATION_ERROR,
                        f"Excel 열 수가 허용 한도({max_cols}열)를 초과했습니다.",
                    )
                total_cells += col_count
                if total_cells > max_total_cells:
                    raise AppException(
                        ErrorCode.VALIDATION_ERROR,
                        f"Excel 총 셀 수가 허용 한도({max_total_cells}셀)를 초과했습니다.",
                    )
                sheet_max_col = max(sheet_max_col, col_count)
            max_seen_rows = max(max_seen_rows, row_count)
            max_seen_cols = max(max_seen_cols, sheet_max_col)

        return {
            **zip_stats,
            "sheet_count": len(sheet_names),
            "max_rows": max_seen_rows,
            "max_cols": max_seen_cols,
            "total_cells": total_cells,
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
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return True

    return any(ip_obj in net for net in _CLOUD_METADATA_NETWORKS)


def _normalize_hostname(raw_hostname: str | None) -> str:
    """호스트명 소문자화 및 trailing dot(`localhost.`) 제거."""
    return (raw_hostname or "").strip().lower().rstrip(".")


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


async def _resolve_host_ips_async(hostname: str, port: int) -> list[str]:
    """이벤트 루프를 블로킹하지 않는 비동기 DNS 해석."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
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


def _validate_url_basics(
    raw_url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    allow_http: bool = False,
) -> tuple[str, Any, str, bool]:
    if not raw_url or not isinstance(raw_url, str):
        raise AppException(ErrorCode.VALIDATION_ERROR, "유효하지 않은 외부 URL입니다.")

    if any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in raw_url) or "\\" in raw_url:
        raise AppException(
            ErrorCode.VALIDATION_ERROR,
            "URL에 허용되지 않은 제어 문자 또는 백슬래시가 포함되어 있습니다.",
        )

    url = raw_url.strip()
    if not url:
        raise AppException(ErrorCode.VALIDATION_ERROR, "유효하지 않은 외부 URL입니다.")
    if any(ch.isspace() for ch in url):
        raise AppException(
            ErrorCode.VALIDATION_ERROR,
            "URL 내부에 허용되지 않은 공백 문자가 포함되어 있습니다.",
        )
    parsed = urlparse(url)
    allowed_schemes = ("https", "http") if allow_http else ("https",)
    if parsed.scheme.lower() not in allowed_schemes:
        raise AppException(ErrorCode.VALIDATION_ERROR, "허용되지 않은 URL 프로토콜입니다.")

    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise AppException(ErrorCode.VALIDATION_ERROR, "URL에 인증 정보를 포함할 수 없습니다.")

    try:
        parsed_port = parsed.port
    except ValueError as exc:
        raise AppException(ErrorCode.VALIDATION_ERROR, "유효하지 않은 URL 포트 번호입니다.") from exc
    if parsed_port is not None and not (1 <= parsed_port <= 65535):
        raise AppException(ErrorCode.VALIDATION_ERROR, "유효하지 않은 URL 포트 번호입니다.")

    hostname = _normalize_hostname(parsed.hostname)
    if (
        not hostname
        or hostname in ("localhost", "localhost.localdomain")
        or hostname.endswith((".localhost", ".localhost.localdomain", ".local", ".internal"))
    ):
        raise AppException(ErrorCode.VALIDATION_ERROR, "내부 호스트 URL은 허용되지 않습니다.")

    if allowed_hosts is not None:
        normalized_allowed = {_normalize_hostname(h) for h in allowed_hosts if h and h.strip()}
        if hostname not in normalized_allowed:
            raise AppException(ErrorCode.VALIDATION_ERROR, "허용되지 않은 외부 도메인입니다.")

    try:
        ipaddress.ip_address(hostname)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if not is_ip_literal:
        # 8진수(0177.0.0.1), 16진수(0x7f000001), 정수형(2130706433), 축약형(127.1) 등 비표준 IP 우회 차단
        try:
            socket.inet_aton(hostname)
        except OSError:
            pass
        else:
            raise AppException(ErrorCode.VALIDATION_ERROR, "비표준 형식의 IP 주소는 허용되지 않습니다.")

    if is_ip_literal and is_blocked_ip(hostname):
        raise AppException(ErrorCode.VALIDATION_ERROR, "내부망 또는 예약된 IP 주소로의 요청은 차단됩니다.")

    return url, parsed, hostname, is_ip_literal


def validate_external_url(
    raw_url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    allow_http: bool = False,
    resolve_dns: bool = True,
) -> str:
    """
    외부 URL 요청(NEIS 연동, `submissions.link_url` 등) 전 SSRF를 차단합니다.
    - 스킴 화이트리스트 (`https://` 기본, `allow_http=True` 시 `http://` 추가 허용)
    - trailing dot(`localhost.`) 정규화 및 `not ip.is_global` 차단
    - `allowed_hosts` 지정 시 정확 일치 호스트만 허용
    - IP 리터럴 및 DNS 해석 결과 모든 IP가 비공인 대역이면 즉시 차단
    """
    url, parsed, hostname, is_ip_literal = _validate_url_basics(
        raw_url,
        allowed_hosts=allowed_hosts,
        allow_http=allow_http,
    )
    if is_ip_literal:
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


async def validate_external_url_async(
    raw_url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    allow_http: bool = False,
    resolve_dns: bool = True,
) -> tuple[str, str, str | None]:
    """
    비동기 DNS 해석(`loop.getaddrinfo`) 기반 SSRF 검증.
    DNS Rebinding 방어를 위해 `(정규화 URL, 원본 hostname, 검증된 첫 번째 IP)` 튜플을 반환합니다.
    """
    url, parsed, hostname, is_ip_literal = _validate_url_basics(
        raw_url,
        allowed_hosts=allowed_hosts,
        allow_http=allow_http,
    )
    if is_ip_literal:
        return url, hostname, hostname

    if not resolve_dns:
        return url, hostname, None

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    resolved_ips = await _resolve_host_ips_async(hostname, port)
    for ip_str in resolved_ips:
        if is_blocked_ip(ip_str):
            raise AppException(
                ErrorCode.VALIDATION_ERROR,
                "내부망 또는 클라우드 메타데이터 IP로 해석되는 URL은 차단됩니다.",
            )

    return url, hostname, resolved_ips[0]


async def safe_http_request(
    method: str,
    raw_url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    allow_http: bool = False,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
    **kwargs: Any,
) -> Any:
    """
    DNS Rebinding 및 302 리다이렉트 SSRF를 차단하는 안전 비동기 HTTP 요청 헬퍼.
    - 비동기 DNS 검증 후 검증된 IP로 직접 연결(TLS SNI & Host 헤더 유지)
    - `follow_redirects=False` 강제
    """
    import httpx

    url, hostname, pinned_ip = await validate_external_url_async(
        raw_url,
        allowed_hosts=allowed_hosts,
        allow_http=allow_http,
        resolve_dns=True,
    )
    parsed = urlparse(url)
    req_headers = dict(headers or {})
    target_url = url
    kwargs.pop("follow_redirects", None)
    extensions: dict[str, Any] = dict(kwargs.pop("extensions", {}) or {})

    if pinned_ip and pinned_ip != hostname:
        ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
        netloc = f"{ip_host}:{parsed.port}" if parsed.port else ip_host
        target_url = urlunparse(parsed._replace(netloc=netloc))
        host_header = f"{hostname}:{parsed.port}" if parsed.port else hostname
        # 대소문자 변형('host', 'HOST' 등) 헤더 충돌 및 Host 스푸핑 방지
        req_headers = {k: v for k, v in req_headers.items() if k.lower() != "host"}
        req_headers["Host"] = host_header
        if parsed.scheme.lower() == "https":
            # httpcore 1.x / anyio TLSStream.wrap은 str 타입의 sni_hostname을 요구합니다.
            extensions.setdefault("sni_hostname", hostname)

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        return await client.request(
            method,
            target_url,
            headers=req_headers,
            extensions=extensions or None,
            follow_redirects=False,
            **kwargs,
        )


# ==============================================================================
# 4. 개인정보 표시 제한 마스킹 유틸리티 (개인정보의 안전성 확보조치 기준 제13조)
# ==============================================================================


def mask_name(name: str | None) -> str:
    """성명 마스킹 (2자: '홍*', 3자: '홍*동', 4자 이상: 첫/끝 글자 외 '*')."""
    if not name:
        return ""
    cleaned = name.strip()
    length = len(cleaned)
    if length == 0:
        return ""
    if length == 1:
        return "*"
    if length == 2:
        return f"{cleaned[0]}*"
    return f"{cleaned[0]}{'*' * (length - 2)}{cleaned[-1]}"


def mask_login_id(login_id: str | None) -> str:
    """로그인 ID 마스킹 (앞 최대 2자 노출, 나머지 '*')."""
    if not login_id:
        return ""
    cleaned = login_id.strip()
    length = len(cleaned)
    if length == 0:
        return ""
    if length <= 2:
        return f"{cleaned[0]}{'*' * (length - 1)}"
    return f"{cleaned[:2]}{'*' * (length - 2)}"


def mask_ip_address(ip_str: str | None) -> str:
    """접속 IP 마스킹 (IPv4 뒤 2옥텟 '*.*', IPv6 뒤 그룹 '*')."""
    if not ip_str:
        return ""
    cleaned = ip_str.strip()
    if not cleaned:
        return ""
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError:
        return "***"
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address):
        octets = str(ip_obj).split(".")
        return f"{octets[0]}.{octets[1]}.*.*"
    groups = ip_obj.exploded.split(":")
    return ":".join(groups[:4] + ["****"] * 4)
