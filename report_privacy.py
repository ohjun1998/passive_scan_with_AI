"""Mask credential-like query values at the shared-report serialization boundary."""
import re
from secrets import token_hex
from urllib.parse import quote, unquote_plus


# Exact parameter names after case and separator normalization. E.g. apiKey,
# api_key, and X-API-Key match; ordinary pagination keys remain intact.
_PRIVATE_NAMES = frozenset({
    "token", "accesstoken", "refreshtoken", "idtoken", "authtoken", "sessiontoken",
    "bearertoken", "csrftoken", "xsrftoken", "jwt", "samlresponse", "assertion",
    "apikey", "xapikey", "accesskey", "privatekey", "secretkey", "secret", "clientsecret",
    "auth", "authorization", "password", "passwd", "pwd", "sessionid",
    "jsessionid", "phpsessid", "signature", "sig", "xamzsignature",
    "xamzcredential", "xamzsecuritytoken", "xgoogsignature", "xgoogcredential",
})
_PAIR = re.compile(r"(?:^|[?&#;])(?:amp;)?([^?&#;=\s<>\"']+)=", re.IGNORECASE)
_VALUE_END = re.compile(r"""[&#\s<>"]|;(?=[\w%.[\]-]+=)""")
_ENCODED_QUERY = re.compile(r"%(?:3f|23|26|25)", re.IGNORECASE)
_ALIAS = re.compile(r"REDACTED-[a-f0-9]{32}\Z")
_QUERY_FIELDS = {"query", "querystring", "queryparameters", "queryparams", "searchparams", "params"}


def _private_name(name):
    if not isinstance(name, str):
        return False
    name = unquote_plus(name).casefold()
    # Bracketed fields occur in both namespaced and list-style form queries.
    return any(re.sub(r"[-_.\s]", "", part) in _PRIVATE_NAMES
               for part in re.split(r"[\[\]]", name) if part)


def _rewrite(text, replacement, depth=0):
    if "=" not in text:
        return text
    output = []
    offset = 0
    has_escapes = "%" in text
    for match in _PAIR.finditer(text):
        start = match.end()
        if start < offset:
            continue
        private = _private_name(match[1])
        if not private and not has_escapes:
            continue
        end_match = _VALUE_END.search(text, start)
        end = end_match.start() if end_match else len(text)
        raw = text[start:end]
        if not raw:
            continue
        if private:
            new_value = replacement(raw)
        elif _ENCODED_QUERY.search(raw):
            # An archive or return URL can carry its own encoded query string.
            decoded = unquote_plus(raw)
            if "?" not in decoded and "#" not in decoded and not _ENCODED_QUERY.search(decoded):
                continue
            if depth >= 4:
                new_value = replacement(raw)
            else:
                # Wrapping as a query value also handles multiply encoded URLs.
                wrapper = "nested=" + decoded if "=" not in decoded else decoded
                nested = _rewrite(wrapper, replacement, depth + 1)
                if nested == wrapper:
                    continue
                if wrapper != decoded:
                    nested = nested[len("nested="):]
                new_value = quote(nested, safe="")
        else:
            continue
        if new_value != raw:
            output.extend((text[offset:start], new_value))
            offset = end
    if not output:
        return text
    output.append(text[offset:])
    return "".join(output)


def has_private_query(text):
    """Both raw and share-masked values are unsuitable for cross-export URL identity."""
    return isinstance(text, str) and _rewrite(text, lambda _: "") != text


class ShareRedactor:
    """Use one instance per export to preserve joins without publishing reversible hashes."""
    def __init__(self):
        self._aliases = {}
        self._spellings = {}

    def _alias(self, value):
        if not value or _ALIAS.fullmatch(value):
            return value
        if value not in self._aliases:
            self._aliases[value] = "REDACTED-" + token_hex(16)
        return self._aliases[value]

    def _url_alias(self, raw):
        value = unquote_plus(raw, errors="surrogateescape")
        if _ALIAS.fullmatch(value):
            return raw
        # Keep two distinct observed URL strings distinct even if they differ
        # only in how the same private value was percent-encoded.
        spellings = self._spellings.setdefault(value, {})
        if raw not in spellings:
            spellings[raw] = ("REDACTED-" + token_hex(16)) if spellings else self._alias(value)
        return spellings[raw]

    def redact_text(self, text):
        return _rewrite(text, self._url_alias)

    def _mask_values(self, value):
        if isinstance(value, (list, tuple)):
            return [self._mask_values(entry) for entry in value]
        if isinstance(value, dict):
            return {key: self._mask_values(entry) for key, entry in value.items()}
        return self._alias(str(value)) if value is not None else None

    def redact_payload(self, value, query=False):
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, (list, tuple)):
            if query and len(value) == 2 and _private_name(value[0]):
                return [value[0], self._mask_values(value[1])]
            return [self.redact_payload(row, query) for row in value]
        if not isinstance(value, dict):
            return value
        result = {}
        private_field = _private_name(value.get("key", value.get("name")))
        for key, item in value.items():
            if (query and _private_name(key)) or (private_field and key == "value"):
                masked = self._mask_values(item)
            else:
                masked = self.redact_payload(item, isinstance(key, str) and key.casefold() in _QUERY_FIELDS)
            new_key = self.redact_text(key) if isinstance(key, str) else key
            result[new_key] = masked
        return result
