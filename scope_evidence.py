"""Read host names from user-selected files without following links or OpenAPI references."""
from collections.abc import Mapping
import json
from pathlib import Path
from urllib.parse import urlsplit

from domain_scope import domain_name, within_namespace


MAX_FILE = 16 * 1024 * 1024
METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
EXTENSIONS = {".har", ".json", ".yaml", ".yml"}


def _payload(file):
    if isinstance(file, tuple):
        filename, raw = file
        extension = Path(filename).suffix.lower()
        if extension not in EXTENSIONS:
            return None
        if not isinstance(raw, bytes):
            raise ValueError("업로드 파일의 바이트 데이터가 필요합니다.")
    else:
        path = Path(file)
        extension = path.suffix.lower()
        if extension not in EXTENSIONS:
            return None
        with path.open("rb") as stream:
            raw = stream.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise ValueError("호스트 자료 한 파일은 16 MiB까지 읽을 수 있습니다.")
    try:
        if extension in {".yaml", ".yml"}:
            # No remote references, Python constructors or YAML aliases.
            try:
                import yaml
            except ImportError:
                raise ValueError("YAML을 가져오려면 PyYAML을 설치하거나 OpenAPI JSON을 사용하세요.") from None
            try:
                if any(isinstance(token, yaml.tokens.AliasToken) for token in yaml.scan(raw)):
                    raise ValueError("별칭을 사용하는 YAML은 JSON으로 변환한 뒤 가져오세요.")
                return yaml.safe_load(raw)
            except yaml.YAMLError:
                raise ValueError("YAML 문서 형식이 올바르지 않습니다.") from None
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        raise ValueError("호스트 자료의 문서 형식이 올바르지 않습니다.") from None


def _from_url(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme in {"http", "https"} and url.username is None and url.password is None:
            # Reject malformed ports, even when the rest of the URL parses.
            _ = url.port
            return url.hostname
    except ValueError:
        pass
    return None


def _server_hosts(node):
    servers = node.get("servers")
    if isinstance(servers, list):
        for server in servers:
            if isinstance(server, Mapping):
                yield _from_url(server.get("url")), "OpenAPI"


def _certificate_hosts(records, namespace):
    if namespace:
        for item in records:
            if isinstance(item, Mapping):
                for field in ("name_value", "common_name"):
                    value = item.get(field)
                    if isinstance(value, str):
                        for name in value.splitlines():
                            yield name, "crt.sh"


def _host_sources(doc, namespace):
    if isinstance(doc, list):
        yield from _certificate_hosts(doc, namespace)
        return
    if not isinstance(doc, Mapping):
        return
    log = doc.get("log")
    if isinstance(log, Mapping) and isinstance(log.get("entries"), list):
        for item in log["entries"]:
            req = item.get("request") if isinstance(item, Mapping) else None
            if isinstance(req, Mapping):
                yield _from_url(req.get("url")), "HAR"
        return
    if "openapi" in doc or "swagger" in doc:
        if str(doc.get("swagger", "")) == "2.0" and isinstance(doc.get("host"), str):
            yield _from_url("https://" + doc["host"]), "OpenAPI"
        yield from _server_hosts(doc)
        paths = doc.get("paths")
        if isinstance(paths, Mapping):
            for path, item in paths.items():
                if not isinstance(path, str) or not path.startswith("/") or not isinstance(item, Mapping):
                    continue
                yield from _server_hosts(item)
                for method in METHODS:
                    operation = item.get(method)
                    if isinstance(operation, Mapping):
                        yield from _server_hosts(operation)
        return
    for key in ("hosts", "assets"):
        entries = doc.get(key)
        if isinstance(entries, list):
            for item in entries:
                yield (item.get("host") if isinstance(item, Mapping) else item), "프로그램 자료"


def evidence_hosts(files, namespace=None):
    """Return only unique {host, source} pairs. CT SAN evidence requires a selected namespace."""
    visible = namespace if callable(namespace) else None
    if namespace is not None and visible is None:
        namespace = domain_name(namespace)
        def visible(name):
            return within_namespace(name, namespace)
    observed = set()
    for file in files:
        for value, source in _host_sources(_payload(file), namespace):
            try:
                host = domain_name(value)
            except ValueError:
                continue
            if source == "crt.sh" and not visible(host):
                continue
            observed.add((host, source))
    return [{"host": host, "source": source} for host, source in sorted(observed)]
