from __future__ import annotations

import csv
import io
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from .proxy_bridge import looks_like_proxy

MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_BATCH_ROWS = 100

_HEADER_ALIASES = {
    "login": {"login", "account", "username", "email", "user", "phone", "账号", "帐号", "用户名", "邮箱", "登录账号", "登录名", "手机号"},
    "password": {"password", "passwd", "pwd", "pass", "密码", "登录密码"},
    "note": {"note", "remark", "label", "name", "memo", "备注", "标签", "名称"},
    "expected_username": {"expected_username", "expected", "handle", "tiktok_username", "预期用户名", "核对用户名", "tiktok用户名"},
    "proxy": {"proxy", "proxy_server", "proxy_url", "external_proxy", "代理", "代理地址", "外部代理"},
    "proxy_username": {"proxy_username", "proxy_user", "代理用户名", "代理账号"},
    "proxy_password": {"proxy_password", "proxy_pass", "proxy_pwd", "代理密码"},
    "proxy_domain": {"domain_pattern", "proxy_domain", "域名规则", "代理域名"},
    "two_factor_secret": {
        "two_factor_secret", "2fa", "2fa_secret", "totp", "totp_secret", "otp_secret",
        "twofactor", "authenticator", "2fa密钥", "二步验证密钥", "双重验证密钥", "验证器密钥",
    },
}


def _looks_like_totp_secret(value: str) -> bool:
    """True for a Base32 TOTP secret or an otpauth provisioning URI."""
    text = (value or "").strip()
    if not text:
        return False
    if text.lower().startswith("otpauth://"):
        return True
    compact = re.sub(r"[\s-]+", "", text).upper().rstrip("=")
    return len(compact) >= 16 and bool(re.fullmatch(r"[A-Z2-7]+", compact))


def _normalize_header(cell: str) -> str:
    cleaned = re.sub(r"[\s_\-（）()]+", "", cell.strip().lower())
    for field, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            if cleaned == re.sub(r"[\s_\-（）()]+", "", alias.lower()):
                return field
    return ""


def _col_index(cell_ref: str) -> int:
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    index = 0
    for ch in letters:
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return max(0, index - 1)


def _parse_xlsx(content: bytes) -> list[list[str]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ValueError("无法解析 XLSX 文件，请确认文件未损坏") from exc
    with archive:
        names = set(archive.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for si in root.findall(".//{*}si"):
                text = "".join(t.text or "" for t in si.findall(".//{*}t"))
                shared_strings.append(text)
        sheet_name = None
        for candidate in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet.xml"):
            if candidate in names:
                sheet_name = candidate
                break
        if sheet_name is None:
            sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            if not sheets:
                raise ValueError("XLSX 文件中未找到工作表")
            sheet_name = sheets[0]
        sheet_root = ET.fromstring(archive.read(sheet_name))
        rows: list[list[str]] = []
        for row_el in sheet_root.findall(".//{*}sheetData/{*}row"):
            values: list[str] = []
            for cell in row_el.findall("{*}c"):
                ref = cell.attrib.get("r", "")
                col = _col_index(ref) if ref else len(values)
                while len(values) <= col:
                    values.append("")
                cell_type = cell.attrib.get("t", "")
                if cell_type == "inlineStr":
                    val = "".join(t.text or "" for t in cell.findall(".//{*}t"))
                else:
                    v_el = cell.find("{*}v")
                    raw = (v_el.text or "") if v_el is not None else ""
                    if cell_type == "s" and raw.isdigit():
                        idx = int(raw)
                        val = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                    else:
                        val = raw
                values[col] = val.strip()
            if any(v for v in values):
                rows.append(values)
        return rows


def _decode_text(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("文件编码无法识别，请使用 UTF-8 或 Excel 导出的 CSV/XLSX")


def _parse_delimited(text: str, ext: str) -> list[list[str]]:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    sample = "\n".join(lines[:10])
    if ext == ".tsv" or ("\t" in lines[0] and "," not in lines[0]):
        delimiter = "\t"
    else:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = "\t" if "\t" in lines[0] else ","
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    rows: list[list[str]] = []
    for row in reader:
        cleaned = [cell.strip() for cell in row]
        if any(cleaned):
            rows.append(cleaned)
    return rows


def parse_account_document(filename: str, content: bytes) -> list[dict[str, str]]:
    if not content:
        raise ValueError("上传的文档为空")
    if len(content) > MAX_DOCUMENT_BYTES:
        raise ValueError("文档过大，请控制在 2 MB 以内")
    ext = Path(filename or "").suffix.lower()
    if ext == ".xlsx":
        raw_rows = _parse_xlsx(content)
    elif ext in {".csv", ".tsv", ".txt", ""}:
        raw_rows = _parse_delimited(_decode_text(content), ext)
    else:
        raise ValueError("仅支持上传 CSV、TSV、TXT 或 XLSX 文档")
    if not raw_rows:
        raise ValueError("文档中没有可导入的数据行")

    header_map: dict[str, int] = {}
    first_mapped = [_normalize_header(cell) for cell in raw_rows[0]]
    has_header = any(field in {"login", "password"} for field in first_mapped)
    start_idx = 1 if has_header else 0
    if has_header:
        for idx, field in enumerate(first_mapped):
            if field and field not in header_map:
                header_map[field] = idx

    parsed: list[dict[str, str]] = []
    for row in raw_rows[start_idx:]:
        proxy = ""
        proxy_username = ""
        proxy_password = ""
        proxy_domain = ""
        two_factor_secret = ""
        if has_header:
            login = row[header_map["login"]].strip() if "login" in header_map and header_map["login"] < len(row) else ""
            password = row[header_map["password"]].strip() if "password" in header_map and header_map["password"] < len(row) else ""
            note = row[header_map["note"]].strip() if "note" in header_map and header_map["note"] < len(row) else ""
            expected = row[header_map["expected_username"]].strip() if "expected_username" in header_map and header_map["expected_username"] < len(row) else ""
            proxy = row[header_map["proxy"]].strip() if "proxy" in header_map and header_map["proxy"] < len(row) else ""
            proxy_username = row[header_map["proxy_username"]].strip() if "proxy_username" in header_map and header_map["proxy_username"] < len(row) else ""
            proxy_password = row[header_map["proxy_password"]].strip() if "proxy_password" in header_map and header_map["proxy_password"] < len(row) else ""
            proxy_domain = row[header_map["proxy_domain"]].strip() if "proxy_domain" in header_map and header_map["proxy_domain"] < len(row) else ""
            two_factor_secret = row[header_map["two_factor_secret"]].strip() if "two_factor_secret" in header_map and header_map["two_factor_secret"] < len(row) else ""
        else:
            login = row[0].strip() if len(row) > 0 else ""
            password = row[1].strip() if len(row) > 1 else ""
            col2 = row[2].strip() if len(row) > 2 else ""
            col3 = row[3].strip() if len(row) > 3 else ""
            col4 = row[4].strip() if len(row) > 4 else ""
            col5 = row[5].strip() if len(row) > 5 else ""
            note = ""
            expected = ""
            # Columns after password are not fixed: the web sheet puts 2FA
            # third, older sheets put a proxy third, and exports differ.
            # Identify each value by shape instead of by position.
            columns = [value for value in (col2, col3, col4, col5) if value]
            two_factor_secret = next(
                (value for value in columns if _looks_like_totp_secret(value)),
                "",
            )
            remaining = [value for value in columns if value != two_factor_secret]
            proxy = next((value for value in remaining if looks_like_proxy(value)), "")
            remaining = [value for value in remaining if value != proxy]
            handle = next((value for value in remaining if value.startswith("@")), "")
            if handle:
                expected = handle
                remaining = [value for value in remaining if value != handle]
                note = remaining[0] if remaining else ""
            elif len(remaining) >= 2:
                note = remaining[0]
                expected = remaining[-1]
            elif remaining:
                note = remaining[0]
        if not login and not password and not note:
            continue
        item = {
            "login": login[:160],
            "password": password[:200],
            "note": note[:200],
            "expected_username": expected.lstrip("@")[:24],
        }
        if proxy or proxy_username or proxy_password or proxy_domain:
            item["proxy"] = proxy[:300]
            item["proxy_username"] = proxy_username[:160]
            item["proxy_password"] = proxy_password[:200]
            item["proxy_domain"] = proxy_domain[:200]
        if two_factor_secret:
            item["two_factor_secret"] = two_factor_secret[:400]
        parsed.append(item)
        if len(parsed) >= MAX_BATCH_ROWS:
            break
    if not parsed:
        raise ValueError("未解析到有效账号行，请检查列名或分隔符")
    return parsed


def _read_available_memory_mb() -> int:
    avail_mb: int | None = None
    try:
        meminfo = Path("/proc/meminfo").read_text(encoding="utf-8")
        for line in meminfo.splitlines():
            if line.startswith("MemAvailable:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    avail_mb = int(parts[1]) // 1024
                    break
    except OSError:
        pass
    try:
        limit_raw = Path("/sys/fs/cgroup/memory.max").read_text(encoding="utf-8").strip()
        curr_raw = Path("/sys/fs/cgroup/memory.current").read_text(encoding="utf-8").strip()
        if limit_raw.isdigit() and curr_raw.isdigit():
            cgroup_avail = max(0, (int(limit_raw) - int(curr_raw)) // (1024 * 1024))
            avail_mb = cgroup_avail if avail_mb is None else min(avail_mb, cgroup_avail)
    except OSError:
        pass
    return avail_mb if avail_mb is not None else 8192


def compute_smart_concurrency(viewer_limit: int) -> dict[str, Any]:
    cpu_count = os.cpu_count() or 2
    try:
        load_1m = os.getloadavg()[0]
    except OSError:
        load_1m = 0.0
    avail_mb = _read_available_memory_mb()
    # Reserve ~1.5 GB headroom and ~600 MB per headless Chromium session.
    mem_slots = max(1, (avail_mb - 1536) // 600)
    load_ratio = load_1m / max(1, cpu_count)
    if load_ratio >= 1.5:
        cpu_slots = max(2, cpu_count // 4)
    elif load_ratio >= 1.0:
        cpu_slots = max(2, cpu_count // 2)
    else:
        cpu_slots = max(2, int((cpu_count - load_1m * 0.5) * 0.85))
    recommended = max(1, min(viewer_limit, mem_slots, cpu_slots))
    return {
        "recommended": recommended,
        "viewer_limit": viewer_limit,
        "memory_available_mb": avail_mb,
        "cpu_count": cpu_count,
        "load_1m": round(load_1m, 2),
    }
