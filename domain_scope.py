"""Normalize a single hostname and select it from the repository scope."""
from dataclasses import dataclass
from hashlib import sha256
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


@dataclass(frozen=True)
class ScopeRule:
    base: str
    wildcard: bool
    excluded: bool

    def matches(self, host):
        if self.wildcard:
            return host.endswith("." + self.base)
        return host == self.base

    @property
    def text(self):
        return ("!" if self.excluded else "") + ("*." if self.wildcard else "") + self.base


def _ordered(rules):
    return tuple(sorted(rules, key=lambda r: (not r.excluded, r.wildcard, -len(r.base), r.base)))


def _sections(entries, *, strict=False):
    sections = {"": set()}
    label = ""
    for raw in entries.splitlines():
        entry = raw.strip()
        header = re.fullmatch(r"#\s*program\s*:(.*)", entry, re.I)
        if header:
            label = header.group(1).strip()
            if not re.fullmatch(r"[\w][\w .()&-]{0,63}", label):
                raise ValueError("프로그램 이름은 1~64자의 이름으로 지정하세요.")
            sections.setdefault(label, set())
            continue
        if not entry or entry.startswith("#"):
            continue
        excluded = entry.startswith("!")
        if excluded:
            entry = entry[1:].strip()
        wildcard = entry.startswith("*.")
        try:
            if strict and any(char.isspace() or ord(char) < 32 for char in entry):
                raise ValueError
            base = domain_name(entry[2:] if wildcard else entry)
        except ValueError:
            # Ignoring a broken exclusion could authorize its host through a wildcard.
            if excluded:
                raise ValueError("프로그램 제외 규칙의 도메인 형식이 올바르지 않습니다.") from None
            if strict:
                raise ValueError("TARGET_DOMAINS에는 줄마다 호스트 또는 *.example.org 형태의 규칙을 등록하세요.") from None
            continue
        sections[label].add(ScopeRule(base, wildcard, excluded))
    return sections


def _decision(host, rules):
    match = next((r for r in rules if r.matches(host)), None)
    if match is None:
        return {"host": host, "state": "review", "rule": "", "reason": "이 호스트와 일치하는 프로그램 규칙이 없습니다."}
    effect = "제외" if match.excluded else "허용"
    kind = "하위 도메인" if match.wildcard else "정확한 호스트"
    return {"host": host, "state": "excluded" if match.excluded else "in_scope", "rule": match.text,
            "reason": f"{kind} {effect} 규칙과 일치합니다."}


def within_namespace(name, namespace):
    return name == namespace or name.endswith("." + namespace)


def _namespace(host, rules):
    bases = (r.base for r in rules if not r.excluded and r.wildcard and r.matches(host))
    return max(bases, key=len, default=host)


def _overlap(a, b):
    if a.wildcard and b.wildcard:
        return within_namespace(a.base, b.base) or within_namespace(b.base, a.base)
    return a.matches(b.base) if not b.wildcard else b.matches(a.base)


class AmbiguousProgram(ValueError):
    pass


@dataclass(frozen=True)
class _Policy:
    program: str
    namespace: str
    owned_rules: tuple
    rules: tuple
    lines: tuple

    def decision(self, name):
        if self.program:
            local = any(r.matches(name) for r in self.owned_rules)
        else:
            local = within_namespace(name, self.namespace)
        if local:
            return _decision(name, self.rules)
        unknown = _decision(name, ())
        unknown["reason"] = "선택한 프로그램의 범위와 연결할 근거가 없습니다."
        return unknown

    def permits_ct_name(self, name):
        if not self.program:
            return within_namespace(name, self.namespace)
        # For an explicit program, an unrelated co-tenant SAN is never displayed.
        return self.decision(name)["state"] == "in_scope"


def _select(host, entries):
    return _select_from_sections(host, _sections(entries))


def _select_from_sections(host, sections):
    flat = sections[""]
    matching = [label for label, rr in sections.items() if label and any(not r.excluded and r.matches(host) for r in rr)]
    if len(matching) > 1:
        raise AmbiguousProgram("입력한 호스트가 여러 프로그램에 등록되어 있습니다. 허용 규칙을 구분하세요.")
    if matching:
        label = matching[0]
        owned = sections[label]
        inherited = {r for r in flat if r.excluded and any(_overlap(r, candidate) for candidate in owned
                                                            if not candidate.excluded)}
        # Global exclusions are serialized ahead of the header to keep their original semantics.
        lines = [*sorted(r.text for r in inherited), "# program: " + label, *sorted(r.text for r in owned)]
        return _Policy(label, _namespace(host, owned), _ordered(owned), _ordered(owned | inherited), tuple(lines))
    namespace = _namespace(host, flat)
    local = {r for r in flat if within_namespace(r.base, namespace)}
    ancestors = {r for r in flat if r.wildcard and r.matches(namespace)}
    rules = _ordered(local | ancestors)
    return _Policy("", namespace, _ordered(local), rules, tuple(sorted(r.text for r in rules)))


def _is_structured(sections):
    return len(sections) > 1 or any(rule.excluded for rule in sections[""])


def _plain_targets(sections):
    if _is_structured(sections):
        raise ValueError("프로그램 구역과 제외 규칙이 있는 TARGET_DOMAINS에는 collect 모드를 선택하세요.")
    targets = sorted(rule.text for rule in sections[""])
    if not targets:
        raise ValueError("저장소의 TARGET_DOMAINS에 대상 호스트를 등록하세요.")
    return targets


def repository_targets(entries):
    """Canonical target lines for the repository-wide jobs."""
    return _plain_targets(_sections(entries, strict=True))


def workflow_archive_hosts(entries, mode):
    """An empty result selects the existing repository-wide workflow."""
    if mode not in ("full", "bounded-probe", "collect"):
        raise ValueError("실행 모드는 full, collect 또는 bounded-probe 중 하나를 선택하세요.")
    sections = _sections(entries, strict=True)
    if mode != "collect" or not _is_structured(sections):
        targets = _plain_targets(sections)
        if mode == "collect" and len(targets) == 1 and not targets[0].startswith("*."):
            return targets
        return []

    candidates = sorted({rule.base for rules in sections.values() for rule in rules
                         if not rule.wildcard and not rule.excluded})
    hosts = [host for host in candidates if _select_from_sections(host, sections).decision(host)["state"] == "in_scope"]
    if not hosts:
        raise ValueError("프로그램 구역 또는 제외 규칙을 사용하려면 TARGET_DOMAINS에 수집할 정확한 호스트를 한 줄 이상 허용하세요.")
    return hosts


def scope_decision(host, entries):
    host = domain_name(host)
    try:
        return _select(host, entries).decision(host)
    except AmbiguousProgram as exc:
        return {"host": host, "state": "review", "rule": "", "reason": str(exc)}


def allowed_host(requested, entries):
    decision = scope_decision(requested, entries)
    if decision["state"] == "in_scope":
        return decision["host"]
    raise ValueError("입력한 호스트가 저장소의 TARGET_DOMAINS 범위에 없습니다. " + decision["reason"])


def scope_namespace(requested, entries):
    return _select(domain_name(requested), entries).namespace


def scope_ct_filter(requested, entries):
    return _select(domain_name(requested), entries).permits_ct_name


def scope_policy_fingerprint(requested, entries):
    host = domain_name(requested)
    selection = _select(host, entries)
    canonical = "\n".join(["host-scope-v1", host, selection.namespace, *selection.lines])
    return sha256(canonical.encode("utf-8")).hexdigest()


def scope_inventory(requested, entries, evidence=()):
    """Describe this program without revealing other programs' secret rule entries."""
    host = domain_name(requested)
    selection = _select(host, entries)
    observations = {}
    for item in evidence:
        if isinstance(item, dict):
            if item.get("observed") is False:
                continue
            name = item.get("host")
            labels = item.get("sources", [item.get("source")])
            if not isinstance(labels, (list, tuple)):
                labels = []
        else:
            name, labels = item, []
        try:
            name = domain_name(name)
        except ValueError:
            continue
        sources = {source.strip() for source in labels if isinstance(source, str) and source.strip()}
        if sources and not selection.permits_ct_name(name):
            sources = {source for source in sources if source.casefold() not in {"crt.sh", "crt-sh", "ct", "certificate transparency"}}
            if not sources:
                continue
        observations.setdefault(name, set()).update(sources)
    names = {host, *observations, *(r.base for r in selection.rules if not r.wildcard)}
    assets = [{**selection.decision(name), "requested": name == host, "observed": name in observations,
               "sources": sorted(observations.get(name, ()))} for name in sorted(names)]
    return {"program": selection.program, "namespace": selection.namespace, "rules": list(selection.lines), "assets": assets}
