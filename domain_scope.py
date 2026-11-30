"""Normalize a single hostname and select it from the repository scope."""
from ipaddress import ip_address
import re
from urllib.parse import urlsplit


def domain_name(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("도메인 하나를 입력하세요.")
    value = value.strip()
    try:
        parsed = urlsplit(value if "://" in value else "//" + value)
        if (parsed.scheme not in ("", "http", "https") or parsed.username is not None or parsed.password is not None
                or parsed.port is not None or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        if len(host) > 253 or "." not in host or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")
        ) or host.split(".")[-1].isdigit():
            raise ValueError
        try:
            ip_address(host)
        except ValueError:
            return host
    except (UnicodeError, ValueError):
        pass
    raise ValueError("경로나 포트가 없는 도메인을 입력하세요. 예: example.com")


def allowed_host(requested, entries):
    host = domain_name(requested)
    for line in entries.splitlines():
        entry = line.strip().lower().rstrip(".")
        if not entry or entry.startswith("#"):
            continue
        wildcard = entry.startswith("*.")
        try:
            base = domain_name(entry[2:] if wildcard else entry)
        except ValueError:
            continue
        if host == base or (wildcard and host.endswith("." + base)):
            return host
    raise ValueError("입력한 호스트가 저장소의 TARGET_DOMAINS 범위에 없습니다.")
