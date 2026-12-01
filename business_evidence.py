"""Build a business/API index from user-selected local evidence. No URL is fetched."""
from collections import defaultdict
from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import PurePath
import re
from urllib.parse import urljoin, urlsplit

MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES = 12, 8 * 1024**2, 16 * 1024**2
MAX_ROWS = 1000
EXTENSIONS = {".html", ".htm", ".json", ".har", ".yaml", ".yml"}
METHODS = {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE", "TRACE"}
BASIS = {"openapi": "documented", "help": "documented", "archive_page": "inferred",
         "manual": "documented", "browser": "observed", "har": "observed", "archive_url": "inferred",
         "browser_candidate": "inferred"}
TITLE = re.compile(r"[\w가-힣][\w가-힣 .:/()·+&-]{0,95}\Z")
FILE = re.compile(r"[\w가-힣][\w가-힣 .()_-]{0,95}\Z")
PATH_PART = re.compile(r"[\w.~%+-]+|\{[a-zA-Z_][a-zA-Z0-9_]*\}")
PARAM = re.compile(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}")
TAG = '<script type="application/json" id="report-data">'
SENSITIVE = re.compile(r"@|://|[0-9a-fA-F]{24,}|\b\d{9,}\b|[A-Za-z0-9_=-]{36,}")


def title(value):
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())
    return value if TITLE.fullmatch(value) and not SENSITIVE.search(value) else ""


def public_path(path):
    if (not isinstance(path, str) or not path.startswith("/") or path.startswith("//") or
            len(path) > 400 or "?" in path or "#" in path or "\\" in path or
            re.search(r"%(?:00|0a|0d|2e|2f|40|5c)", path, re.I)):
        return ""
    if any(p in (".", "..") or (p and not PATH_PART.fullmatch(p)) for p in path.split("/")):
        return ""
    return path


def same_host_url(value, host, base=None):
    if not isinstance(value, str) or len(value) > 8192 or any(ord(c) < 32 for c in value) or "\\" in value:
        return None
    try:
        parts = urlsplit(urljoin(base, value) if base else value)
        if parts.scheme not in ("https", "http") or parts.hostname != host or parts.username is not None:
            return None
        port = parts.port
    except ValueError:
        return None
    origin = parts.scheme + "://" + host
    if port is not None and port != (443 if parts.scheme == "https" else 80):
        origin += ":" + str(port)
    path = public_path(parts.path or "/")
    return (origin, path) if path else None


def public_reference(value, host):
    pair = same_host_url(value, host)
    if pair and not SENSITIVE.search(pair[1]) and "%" not in pair[1]:
        return "".join(pair)
    return ""


def business_key(name):
    return " ".join(name.casefold().split())


def evidence(kind, source, digest, locator, **detail):
    identifier = sha256(f"{digest}\n{kind}\n{locator}".encode()).hexdigest()[:20]
    return {"id": "ev-" + identifier, "kind": kind, "basis": BASIS[kind], "source": source,
            "locator": locator, **detail}


def collect_files(files):
    selected, total = {}, 0
    for name, raw in (files.items() if isinstance(files, Mapping) else files):
        if len(selected) >= MAX_FILES:
            raise ValueError("근거 파일은 12개까지 가져올 수 있습니다.")
        if not isinstance(name, str) or not FILE.fullmatch(name) or PurePath(name).suffix.lower() not in EXTENSIONS:
            raise ValueError("지원하는 형식의 파일 이름을 지정하세요.")
        if name.casefold() in selected:
            raise ValueError("같은 이름의 근거 파일을 두 번 선택했습니다.")
        if not isinstance(raw, bytes) or len(raw) > MAX_FILE_BYTES:
            raise ValueError("근거 파일 한 개는 8 MiB까지 가져올 수 있습니다.")
        total += len(raw)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("근거 파일 합계는 16 MiB까지 가져올 수 있습니다.")
        selected[name.casefold()] = (name, raw)
    return selected


def read_object(name, raw):
    if PurePath(name).suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml
        except ImportError:
            raise ValueError("YAML 파일에는 PyYAML이 필요합니다.") from None
        # Resolve ordinary mappings, never execute tags or expand recursive aliases.
        try:
            if any(isinstance(token, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken))
                   for token in yaml.scan(raw)):
                raise ValueError("YAML 앵커가 포함된 명세는 JSON으로 가져오세요.")
            return yaml.safe_load(raw)
        except yaml.YAMLError:
            raise ValueError("YAML 형식을 해석할 수 없습니다.") from None
    return json.loads(raw)


class PageInfo(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.canonical = ""
        self.capture = ""
        self.text = {"h1": "", "title": ""}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in self.text and not self.text[tag]:
            self.capture = tag
        if tag == "link" and "canonical" in (attrs.get("rel") or "").lower().split():
            self.canonical = attrs.get("href") or ""
        if tag == "meta" and not self.canonical and attrs.get("property") == "og:url":
            self.canonical = attrs.get("content") or ""

    def handle_endtag(self, tag):
        if tag == self.capture:
            self.capture = ""

    def handle_data(self, data):
        if self.capture:
            self.text[self.capture] = (self.text[self.capture] + " " + data)[:160]


class Index:
    def __init__(self, host):
        self.host = host
        self.groups = {}
        self.operations = {}
        self.sources = []
        self.unassigned = []

    def group(self, name):
        return self.groups.setdefault(business_key(name), {"name": name, "operations": [], "evidence": []})

    def operation(self, name, origin, method, path, item):
        group = self.group(name)
        key = (business_key(name), origin, method, path)
        if key not in self.operations:
            op = {"host": self.host, "origin": origin, "method": method, "path": path, "evidence": []}
            group["operations"].append(op)
            self.operations[key] = op
        self.operations[key]["evidence"].append(item)

    def result(self):
        return {"groups": list(self.groups.values()), "sources": self.sources, "unassigned": self.unassigned}


def method_name(value):
    return value.upper() if isinstance(value, str) and value.upper() in METHODS else ""


def declared_route(index, business, origin, method, path, item):
    if not public_path(path) or SENSITIVE.search(path) or "%" in path or not method:
        return False
    index.operation(business, origin, method, path, item)
    return True


def openapi(index, data, binding, emit, status):
    reference = public_reference(binding.get("url"), index.host)
    servers = data.get("servers", [{"url": "/"}])
    if str(data.get("swagger", "")) == "2.0":
        if data.get("host"):
            # Swagger's default scheme is the source document's own scheme.
            schemes = data.get("schemes") or ([urlsplit(reference).scheme] if reference else [])
            servers = [{"url": s + "://" + data["host"] + data.get("basePath", "/")} for s in schemes if s in ("http", "https")]
        else:
            servers = [{"url": data.get("basePath", "/")}]
    paths = data.get("paths")
    if not isinstance(paths, dict):
        raise ValueError
    n = 0
    for path, entry in paths.items():
        if not isinstance(entry, dict) or not public_path(path):
            continue
        if "$ref" in entry:
            status["state"] = "partial"
        for verb, operation in entry.items():
            method = method_name(verb)
            if not method or not isinstance(operation, dict):
                continue
            n += 1
            if n > MAX_ROWS:
                status["state"] = "partial"
                return
            tags = operation.get("tags", [])
            name = title(binding.get("business")) or (title(tags[0]) if isinstance(tags, list) and len(tags) == 1 else "")
            name = name or title(operation.get("summary")) or title(operation.get("operationId")) or "API 명세"
            choices = operation.get("servers", entry.get("servers", servers))
            if not isinstance(choices, list):
                continue
            accepted = set()
            for server in choices[:32]:
                url = server.get("url") if isinstance(server, dict) else None
                if not url or "{" in url or "}" in url:
                    continue
                pair = same_host_url(url, index.host, reference)
                if pair and pair not in accepted:
                    accepted.add(pair)
                    full = pair[1].rstrip("/") + path
                    if declared_route(index, name, pair[0], method, full, emit("openapi", f"operation {n}", **({"url": reference} if reference else {}))):
                        status["count"] += 1
            if not accepted:
                status["state"] = "partial"
    if n and not status["count"] and status["state"] == "partial":
        status["state"] = "unbound"


class RouteIndex:
    def __init__(self, groups):
        self.static = defaultdict(list)
        self.patterns = defaultdict(list)
        for group in groups:
            for op in group["operations"]:
                origin, path = op["origin"], op["path"]
                parts = path.split("/")
                if any(PARAM.fullmatch(x) for x in parts):
                    self.patterns[origin, len(parts)].append((parts, op))
                else:
                    self.static[origin, path].append(op)

    def match(self, origin, path, method):
        concrete = self.static.get((origin, path), [])
        if concrete:
            return [op for op in concrete if not method or op["method"] == method]
        parts = path.split("/")
        matches = []
        for rule, op in self.patterns[origin, len(parts)]:
            if (not method or op["method"] == method) and all(a == b or (b and PARAM.fullmatch(a)) for a, b in zip(rule, parts)):
                matches.append(op)
        return matches


def import_business_page(index, parsed, binding, emit, status):
    url = public_reference(binding.get("url") or parsed.canonical, index.host)
    if not url:
        status["state"] = "unbound"
        return
    name = title(binding.get("business")) or title(parsed.text["h1"]) or title(parsed.text["title"])
    if not name:
        status["state"] = "unbound"
        return
    kind = "help" if binding.get("kind") == "help" else "archive_page"
    status["kind"] = kind
    index.group(name)["evidence"].append(emit(kind, "document", url=url))
    status["count"] += 1


def manual_operations(index, binding, name, url, emit, status, prefix=""):
    operations = binding.get("operations", [])
    if not isinstance(operations, list):
        raise ValueError
    for i, row in enumerate(operations[:MAX_ROWS], 1):
        if status["count"] >= MAX_ROWS:
            status["state"] = "partial"
            break
        if not isinstance(row, dict):
            continue
        path = row.get("path")
        pair = same_host_url(path, index.host, url) if path and public_path(path) else None
        if pair and declared_route(index, name, pair[0], method_name(row.get("method")), pair[1],
                                   emit("manual", f"{prefix}operation {i}", url=url)):
            status["count"] += 1
    if len(operations) > MAX_ROWS:
        status["state"] = "partial"


def receipt(index, matches, method, received, row_evidence, status, *, origin):
    if not method or type(received) is not int or not 100 <= received <= 599:
        return
    if len(matches) == 1:
        matches[0]["evidence"].append(row_evidence)
    else:
        # An unmatched HTTP record supplies no trustworthy public business name or display path.
        index.unassigned.append({"host": index.host, "origin": origin, "method": method, "path": "",
                                 "evidence": [row_evidence]})
    status["count"] += 1


def har(index, entries, emit, status, routes):
    if not isinstance(entries, list):
        raise ValueError
    for i, entry in enumerate(entries[:MAX_ROWS], 1):
        if not isinstance(entry, dict):
            continue
        request, response = entry.get("request"), entry.get("response")
        if not isinstance(request, dict) or not isinstance(response, dict):
            continue
        pair = same_host_url(request.get("url"), index.host)
        method, code = method_name(request.get("method")), response.get("status")
        if pair:
            receipt(index, routes.match(*pair, method), method, code, emit("har", f"entry {i}", status=code),
                    status, origin=pair[0])
    if len(entries) > MAX_ROWS:
        status["state"] = "partial"


def browser(index, data, emit, status, routes):
    if data.get("schema") != 1 or not data.get("runs") or not isinstance(data["runs"][0], dict):
        raise ValueError
    run = data["runs"][0]
    walks = run.get("featureWalks") or ([run["featureWalk"]] if run.get("featureWalk") else [])
    n = 0
    for wi, walk in enumerate(walks, 1):
        if not isinstance(walk, dict):
            continue
        pair = same_host_url(walk.get("origin"), index.host)
        if not pair:
            continue
        # Carry over a saved model suggestion only with an actual cited public UI observation.
        inventory = walk.get("inventory") or {}
        controls = inventory.get("unmatched", [])
        for suggestion in inventory.get("groups", []):
            if not isinstance(suggestion, dict) or suggestion.get("audience", "public") != "public":
                continue
            name = title(suggestion.get("name"))
            if not name or not isinstance(suggestion.get("indices"), list):
                continue
            for ix in dict.fromkeys(i for i in suggestion["indices"] if type(i) is int):
                if not 0 <= ix < len(controls) or not isinstance(controls[ix], dict):
                    continue
                c = controls[ix]
                if c.get("audience", "public") != "public" or not c.get("on"):
                    continue
                n += 1
                if n > MAX_ROWS:
                    status["state"] = "partial"
                    return
                index.group(name)["evidence"].append(emit("browser_candidate", f"site {wi}, UI element {ix+1}"))
                status["count"] += 1
        for fi, feature in enumerate(walk.get("features", []), 1):
            if not isinstance(feature, dict):
                continue
            proven = {}
            for phase in feature.get("phases", []):
                for proof in phase.get("proof", []):
                    for row_id in proof.get("matches", []):
                        proven[row_id] = (title(phase.get("activity")) or title(feature.get("name")),
                                          proof.get("method"), proof.get("path"), phase.get("index"))
            for ri, row in enumerate(feature.get("rows", []), 1):
                n += 1
                if n > MAX_ROWS:
                    status["state"] = "partial"
                    return
                method, code, path = method_name(row.get("method")), row.get("status"), row.get("path")
                if row.get("state") != "response" or not public_path(path) or not method or type(code) is not int or not 100 <= code <= 599:
                    continue
                locator = f"site {wi}, feature {fi}, record {ri}"
                row_id = row.get("id")
                if isinstance(row_id, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,32}-[0-9]{3,6}", row_id) and not SENSITIVE.search(row_id):
                    locator += " (" + row_id + ")"
                item = emit("browser", locator, status=code)
                matches = routes.match(pair[0], path, method)
                name, verb, route, phase_index = proven.get(row.get("id"), ("", "", "", None))
                if len(matches) == 1:
                    receipt(index, matches, method, code, item, status, origin=pair[0])
                elif (not matches and name and verb == method and route == path and phase_index == row.get("phase")
                      and 200 <= code < 300 and not SENSITIVE.search(path) and "%" not in path
                      and not any(any(c.isdigit() for c in part) and re.fullmatch(r"[\da-fA-F-]{4,}|\d+", part) for part in path.split("/"))):
                    index.operation(name, pair[0], method, path, item)
                    status["count"] += 1
                else:
                    receipt(index, matches, method, code, item, status, origin=pair[0])


def attach_archive_evidence(host, projected, archive_urls):
    """Corroborate distinct documented operations with method-unknown archive paths."""
    validate_business_evidence(host, projected)
    result = deepcopy(projected)
    if not result["groups"]:
        return result
    routes = RouteIndex(result["groups"])
    seen = {e["id"] for group in result["groups"] for op in group["operations"] for e in op["evidence"]}
    for i, url in enumerate(archive_urls):
        if i >= 100000:
            break
        pair = same_host_url(url, host)
        if pair:
            matches = routes.match(*pair, "")
            if len(matches) == 1:
                op = matches[0]
                item = evidence("archive_url", "공개 URL 기록", op["origin"], "path " + op["path"])
                if item["id"] not in seen:
                    op["evidence"].append(item)
                    seen.add(item["id"])
    return result


def validate_business_evidence(host, data):
    """Validate the minimal interchange format before attaching it to a report."""
    def invalid():
        raise ValueError("업무 근거 자료의 형식 또는 대상 호스트가 일치하지 않습니다.")

    def small_text(value, maximum=160):
        return isinstance(value, str) and len(value) <= maximum and all(ord(c) >= 32 for c in value)

    def source_name(name):
        return isinstance(name, str) and bool(FILE.fullmatch(name))

    def check_list(value):
        if not isinstance(value, list) or len(value) > 50000:
            invalid()
        return value

    def check_rows(rows):
        for item in check_list(rows):
            if (not isinstance(item, dict) or set(item) - {"id", "kind", "basis", "source", "locator", "status", "url"}
                    or not re.fullmatch(r"ev-[0-9a-f]{20}", str(item.get("id", ""))) or not isinstance(item.get("kind"), str) or item["kind"] not in BASIS
                    or BASIS[item["kind"]] != item.get("basis") or not source_name(item.get("source"))
                    or not small_text(item.get("locator"), 470)):
                invalid()
            kind = item["kind"]
            locator = item["locator"]
            allowed = {"openapi": r"operation \d+", "help": r"document(?: \d+)?", "archive_page": r"document",
                       "manual": r"document \d+(?: operation \d+)?", "browser": r"site \d+, feature \d+, record \d+(?: \([a-z][a-z0-9-]{0,32}-[0-9]{3,6}\))?",
                       "har": r"entry \d+", "browser_candidate": r"site \d+, UI element \d+", "archive_url": r"path /.*"}
            if not re.fullmatch(allowed[kind], locator):
                invalid()
            if kind == "archive_url" and (not public_path(locator.partition(" ")[2]) or SENSITIVE.search(locator.partition(" ")[2])):
                invalid()
            if "status" in item and (type(item["status"]) is not int or not 100 <= item["status"] <= 599):
                invalid()
            if "url" in item and (not item["url"] or public_reference(item["url"], host) != item["url"]):
                invalid()

    def check_op(op, unmatched=False):
        if not isinstance(op, dict) or set(op) != {"host", "origin", "method", "path", "evidence"}:
            invalid()
        origin = same_host_url(op["origin"], host)
        if (op["host"] != host or not origin or origin[0] != op["origin"] or not isinstance(op["method"], str) or op["method"] not in METHODS
                or (not unmatched and (not public_path(op["path"]) or SENSITIVE.search(op["path"]) or "%" in op["path"]))
                or (unmatched and op["path"] != "")):
            invalid()
        check_rows(op["evidence"])

    if not isinstance(data, dict) or set(data) != {"groups", "unassigned", "sources"}:
        invalid()
    for group in check_list(data["groups"]):
        if (not isinstance(group, dict) or set(group) != {"name", "operations", "evidence"}
                or not group.get("name") or title(group["name"]) != group["name"]):
            invalid()
        check_rows(group["evidence"])
        for op in check_list(group["operations"]):
            check_op(op)
    for op in check_list(data["unassigned"]):
        check_op(op, unmatched=True)
    for src in check_list(data["sources"]):
        if (not isinstance(src, dict) or set(src) != {"id", "source", "kind", "state", "count"}
                or not re.fullmatch(r"src-[0-9a-f]{20}", str(src.get("id", ""))) or not source_name(src.get("source"))
                or not isinstance(src["kind"], str) or src["kind"] not in {*BASIS, "manifest", "unsupported"}
                or not isinstance(src["state"], str) or src["state"] not in {"ok", "partial", "unbound", "empty", "error"}
                or type(src["count"]) is not int or not 0 <= src["count"] <= MAX_ROWS*33):
            invalid()
    return data


def merge_business_evidence(host, existing, new):
    if existing is None:
        return deepcopy(validate_business_evidence(host, new))
    validate_business_evidence(host, existing)
    validate_business_evidence(host, new)
    index = Index(host)
    sources, assigned_rows, seen = {}, set(), set()
    for part in (existing, new):
        for src in part["sources"]:
            sources[src["id"]] = dict(src)
        for group in part["groups"]:
            merged = index.group(group["name"])
            for item in group["evidence"]:
                key = (business_key(group["name"]), item["id"])
                if key not in seen:
                    seen.add(key)
                    merged["evidence"].append(dict(item))
            for op in group["operations"]:
                for item in op["evidence"]:
                    key = (business_key(group["name"]), op["origin"], op["method"], op["path"], item["id"])
                    if key not in seen:
                        seen.add(key)
                        assigned_rows.add(item["id"])
                        index.operation(group["name"], op["origin"], op["method"], op["path"], dict(item))
    index.sources = list(sources.values())
    # A later source can introduce a second documented business for the same endpoint.
    # Recheck previously assigned receipts against the combined evidence.
    routes = RouteIndex(index.groups.values())
    disputed = {}
    for op in index.operations.values():
        retained = []
        for item in op["evidence"]:
            kind = item["kind"]
            if kind in ("archive_url", "browser", "har"):
                method = "" if kind == "archive_url" else op["method"]
                if len(routes.match(op["origin"], op["path"], method)) != 1:
                    if kind != "archive_url":
                        disputed[item["id"]] = {"host": host, "origin": op["origin"], "method": method,
                                               "path": "", "evidence": [item]}
                    continue
            retained.append(item)
        op["evidence"] = retained
    for op in disputed.values():
        index.unassigned.append(op)
    for group in index.groups.values():
        group["operations"] = [op for op in group["operations"] if op["evidence"]]
    for part in (existing, new):
        for op in part["unassigned"]:
            retain = [e for e in op["evidence"] if e["id"] not in assigned_rows]
            if retain:
                index.unassigned.append({**op, "evidence": deepcopy(retain)})
                assigned_rows.update(e["id"] for e in retain)
    return validate_business_evidence(host, index.result())


def recognize(name, raw):
    if PurePath(name).suffix.lower() in (".html", ".htm"):
        text = raw.decode("utf-8-sig")
        if TAG in text:
            return "browser", json.loads(text.partition(TAG)[2].partition("</script>")[0])
        parser = PageInfo()
        parser.feed(text)
        parser.close()
        return "archive_page", parser
    value = read_object(name, raw)
    if isinstance(value, dict):
        if value.get("passiveEvidence") == 1:
            return "manifest", value
        if "openapi" in value or "swagger" in value:
            return "openapi", value
        if "log" in value:
            return "har", value
        if value.get("schema") == 1 and "runs" in value:
            return "browser", value
        if "hosts" in value or "assets" in value:
            return "scope", None
    if isinstance(value, list) and all(isinstance(v, dict) and ("name_value" in v or "common_name" in v) for v in value):
        return "scope", None
    raise ValueError("지원하지 않는 자료 형식")


def build_business_evidence(host, files, archive_urls=()):
    """Read bytes in memory; do not persist originals, JSON bodies, headers or query values."""
    selected = collect_files(files)
    index = Index(host)
    decoded, bindings = [], {}
    for key, (name, raw) in selected.items():
        digest = sha256(raw).hexdigest()
        status = {"id": "src-"+sha256((key+digest).encode()).hexdigest()[:20], "source": name,
                  "kind": "unsupported", "state": "ok", "count": 0}
        try:
            kind, value = recognize(name, raw)
        except (UnicodeError, ValueError, RecursionError):
            status["state"] = "error"
            index.sources.append(status)
            continue
        if kind == "scope":
            continue
        status["kind"] = kind
        index.sources.append(status)
        decoded.append((kind, key, value, status, digest))
    # Declarations are read before the documents they annotate, regardless of upload order.
    for kind, _, value, status, digest in decoded:
        if kind != "manifest":
            continue
        documents = value.get("documents")
        if not isinstance(documents, list):
            status["state"] = "error"
            continue
        for i, doc in enumerate(documents[:MAX_ROWS], 1):
            if status["count"] >= MAX_ROWS:
                status["state"] = "partial"
                break
            if not isinstance(doc, dict):
                status["state"] = "partial"
                continue
            file_key = doc.get("file")
            if file_key is not None and (not isinstance(file_key, str) or file_key.casefold() not in selected):
                status["state"] = "partial"
                continue
            url = public_reference(doc.get("url"), host)
            if not url:
                status["state"] = "partial"
                continue
            if file_key:
                file_key = file_key.casefold()
                if file_key in bindings:
                    raise ValueError("한 파일에 대한 근거 문서 연결을 하나만 지정하세요.")
                bindings[file_key] = doc
            name = title(doc.get("business"))
            if name:
                def emit(k, loc, **detail):
                    return evidence(k, status["source"], digest, loc, **detail)
                index.group(name)["evidence"].append(emit("manual", f"document {i}", url=url))
                status["count"] += 1
                try:
                    manual_operations(index, doc, name, url, emit, status, prefix=f"document {i} ")
                except ValueError:
                    status["state"] = "partial"
        if len(documents) > MAX_ROWS:
            status["state"] = "partial"
    route_stage, routes = "", None
    for kind, key, value, status, digest in sorted(decoded, key=lambda src: {"browser":1, "har":2}.get(src[0], 0)):
        def emit(k, loc, **detail):
            return evidence(k, status["source"], digest, loc, **detail)
        try:
            if kind == "openapi":
                openapi(index, value, bindings.get(key, {}), emit, status)
            elif kind == "archive_page":
                import_business_page(index, value, bindings.get(key, {}), emit, status)
            elif kind in ("har", "browser"):
                if route_stage != kind:
                    routes = RouteIndex(index.groups.values())
                    route_stage = kind
                if kind == "har":
                    har(index, value["log"]["entries"], emit, status, routes)
                else:
                    browser(index, value, emit, status, routes)
        except (ValueError, KeyError, IndexError, AttributeError, TypeError, RecursionError):
            status["state"] = "partial" if status["count"] else "error"
        if status["state"] == "ok" and not status["count"]:
            status["state"] = "empty"
    return attach_archive_evidence(host, index.result(), archive_urls)
