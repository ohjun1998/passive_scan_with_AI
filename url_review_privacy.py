"""Conservative URL shapes for review; values and unfamiliar names stay local."""

import re
from urllib.parse import unquote, unquote_plus, urlsplit


MAX_PATH = 192
MAX_SEGMENTS = 12
MAX_PARAMETERS = 8
MAX_PARAMETER_NAME = 32
VALUE = "{value}"
PARAMETER = "{param}"
SAMPLE_ID = re.compile(r"U[1-9][0-9]{0,8}\Z")
STATUS = re.compile(r"[1-5][0-9]{2}\Z")

# This is intentionally a vocabulary, not an identifier-detection heuristic.
# An unfamiliar short word can still be a person's name, password, or private title.
ROUTE_WORDS = frozenset("""
    api apis app application apps web www rest graphql rpc services service endpoint endpoints
    v1 v2 v3 v4 v5 v6 v7 v8 v9 v10 version versions index main home default public private
    admin administrator administration manage management manager console dashboard debug test
    health healthcheck status metrics info about help docs doc documentation swagger openapi
    robots sitemap well known security txt json xml yaml yml html htm asp aspx jsp php do action
    auth authenticate authentication authorization authorize login logout signin signout signup
    sign in out up register registration reset password passwords passwd pwd recover recovery
    forgot change verify verification confirm confirmation challenge captcha otp mfa oauth oauth2
    callback callbacks redirect redirects return sso saml token tokens access refresh id session
    sessions csrf xsrf jwt invite invitation invitations secret secrets key keys certificate
    certificates user users account accounts customer customers member members person people
    contact contacts profile profiles me self current settings setting preferences preference
    roles role permission permissions group groups team teams organization organizations tenant
    tenants employee employees authz acl policy policies audit audits history histories log logs
    activity activities events event notification notifications message messages inbox outbox
    list listing search find query filter filters sort page pages detail details view show read
    get fetch all new latest recent count counts lookup exists check validate validation result
    results response responses request requests batch bulk create add update edit save delete
    remove cancel enable disable activate deactivate import export print preview copy share
    link links url urls resource resources object objects item items record records data metadata
    order orders payment payments pay checkout cart carts basket baskets purchase purchases
    transaction transactions transfer transfers balance balances amount amounts money fund funds
    billing bill bills invoice invoices receipt receipts refund refunds credit credits debit
    wallet wallets bank banks finance financial currency currencies subscription subscriptions
    plan plans coupon coupons discount discounts product products catalogue catalog category
    categories book books article articles post posts board boards comment comments content
    document documents file files folder folders directory directories upload uploads download
    downloads attachment attachments image images photo photos avatar avatars media video videos
    audio assets asset static css js mjs cjs map source sources sourcecode raw blob blobs stream
    config configuration settings env dotenv git svn hg entries head refs objects hooks packed
    backup backups archive archives dump dumps sql db sqlite sqlite3 zip tar gz tgz bz2 xz 7z rar
    bak old tmp temp log ini conf config properties pem crt cer p12 pfx key pub csv tsv xls xlsx
    pdf doc docx ppt pptx odt rtf md markdown text txt png jpg jpeg gif svg webp ico woff woff2
    ttf eot wasm manifest webmanifest lock package packages composer requirements readme license
    server client frontend backend build dist release releases develop development production
    prod staging stage dev local system systems internal external include includes lib libs
    vendor vendors module modules plugin plugins component components template templates theme
    themes wp content wpadmin wpcontent wpincludes wpjson apiadmin apiservice requesthandler
    accountservice userservice paymentservice fileservice graphqlservice restservice
""".split())
EXTENSIONS = frozenset("""
    txt json xml yaml yml html htm asp aspx jsp php do css js mjs cjs map sql db sqlite sqlite3
    zip tar gz tgz bz2 xz 7z rar bak old tmp log ini conf properties pem crt cer p12 pfx key pub
    csv tsv xls xlsx pdf doc docx ppt pptx odt rtf md png jpg jpeg gif svg webp ico woff woff2 ttf
    eot wasm webmanifest lock
""".split())
PARAM_WORDS = frozenset("""
    a b c d e f i k n p q s t v x id ids identifier identifiers key keys token tokens access
    refresh auth authentication authorization password passwd pwd secret session csrf xsrf jwt
    oauth oauth2 code state nonce challenge scope scopes client user account customer member
    person contact email phone mobile address telephone zipcode profile role roles permission permissions group team organization tenant
    employee owner parent child object item record resource document file folder attachment
    upload download image media avatar name names filename path filepath directory extension
    type types format mime content encoding charset version api action operation method mode
    function feature route endpoint url uri redirect return callback destination next target
    ref reference source origin host domain port protocol scheme location language locale lang
    page paging pagination offset limit size length start end count total sort order direction
    orderby sortby asc desc filter filters search query keyword keywords term terms text fields
    field select selection include includes exclude excluded expand cursor after before from to
    date time timestamp created updated since until range year month day status state enabled
    active deleted public private verified available current me self all first last category
    categoryid product book article post board comment cart basket order payment pay checkout
    purchase transaction transfer balance amount money fund billing bill invoice receipt refund
    credit debit wallet bank finance currency subscription plan coupon discount price quantity
    number num index indexno no seq sequence flag value values data json xml payload body params
    parameter parameters option options setting settings config configuration view detail list
    result response request export import format output input inputfile outputfile template
    format include exclude downloadname attachmentid documentid recordid objectid userid
    accountid paymentid orderid filename filepath clientid redirecturi returnurl accesstoken
    refreshtoken sessionid apikey username useragent contenttype xapi
""".split())
SENSITIVE_PARENTS = frozenset("""
    token tokens access-token refresh-token password passwords passwd pwd reset reset-password
    verify verification invite invitation invitations session sessions secret secrets key keys
    api-key apikey auth authenticate authorization callback confirmation challenge otp jwt
""".split())
SENSITIVE_PARENT_KEYS = frozenset(re.sub(r"[-_.]", "", part) for part in SENSITIVE_PARENTS)
SENSITIVE_PARENT_WORDS = frozenset("""
    password passwords passwd pwd token tokens session sessions secret secrets otp jwt invite
    invites invitation invitations verify verification callback reset recover recovery login
    signin auth authenticate authentication authorize authorization key keys credential credentials
    confirmation challenge
""".split())
COLLECTION_PARENTS = frozenset("""
    user users account accounts customer customers member members person people contact contacts
    employee employees tenant tenants order orders payment payments invoice invoices receipt
    receipts document documents file files attachment attachments record records object objects
    product products book books article articles post posts comment comments
""".split())
COLLECTION_ACTIONS = frozenset("""
    me self current profile settings preferences list search find query filter sort page count
    all new latest recent detail view show get fetch create add update edit save delete remove
    export import upload download preview status history permissions roles available check
""".split())
_PERCENT = re.compile(r"%(?![0-9a-fA-F]{2})")
_PARAM_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.\[\]-]{0,31}\Z")


def _decode(value, *, query=False):
    """Decode at most twice; reject malformed or still-encoded components."""
    decoder = unquote_plus if query else unquote
    try:
        for _ in range(2):
            if _PERCENT.search(value):
                return None
            decoded = decoder(value, encoding="utf-8", errors="strict")
            if decoded == value:
                break
            value = decoded
        return None if "%" in value else value
    except (UnicodeError, ValueError):
        return None


def _tokens(value):
    value = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", value)
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return [word.casefold() for word in re.split(r"[-_.\[\]\s]+", value) if word]


def sanitize_parameter_name(value):
    if not isinstance(value, str):
        return PARAMETER
    if value == PARAMETER:
        return value
    decoded = _decode(value, query=True)
    if decoded is None or not _PARAM_NAME.fullmatch(decoded):
        return PARAMETER
    words = _tokens(decoded)
    return decoded if words and all(word in PARAM_WORDS for word in words) else PARAMETER


def sanitize_path(value):
    if not isinstance(value, str) or not value.startswith("/"):
        raise ValueError("relative path required")
    parts = [part for part in value.split("/") if part]
    visible, previous, previous_sensitive = [], "", False
    for part in parts[:MAX_SEGMENTS]:
        decoded = _decode(part)
        allowed = decoded is not None and 0 < len(decoded) <= 64
        if allowed and decoded == VALUE:
            shown = VALUE
        elif (not allowed or any(char in decoded for char in "/\\;?#{=}:@")
              or any(ord(char) < 33 or ord(char) > 126 for char in decoded)):
            shown = VALUE
        else:
            words = _tokens(decoded)
            known = bool(words) and all(word in ROUTE_WORDS for word in words)
            public = (not previous_sensitive and known
                      and (previous not in COLLECTION_PARENTS or decoded.casefold() in COLLECTION_ACTIONS))
            shown = decoded if public else VALUE
        visible.append(shown)
        previous = re.sub(r"[-_.]", "", decoded.casefold()) if decoded is not None else ""
        previous_sensitive = (previous in SENSITIVE_PARENT_KEYS
                              or bool(set(_tokens(decoded or "")) & SENSITIVE_PARENT_WORDS)
                              or previous == "signin")
    if len(parts) > MAX_SEGMENTS:
        visible[-1] = VALUE
    while len("/" + "/".join(visible)) > MAX_PATH:
        visible.pop()
        if visible and visible[-1] != VALUE:
            visible[-1] = VALUE
    return "/" + "/".join(visible)


def sanitize_sample(url, sample_id, status):
    if (not isinstance(sample_id, str) or not SAMPLE_ID.fullmatch(sample_id)
            or not isinstance(url, str) or len(url) > 8192
            or "\\" in url or any(char.isspace() or ord(char) < 32 for char in url)):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        parsed.port  # Reject malformed authorities consistently with browser URL parsing.
        path = sanitize_path(parsed.path or "/")
        names = {sanitize_parameter_name(pair.split("=", 1)[0])
                 for pair in parsed.query.split("&") if pair}
        parameters = sorted(names)[:MAX_PARAMETERS]
        code = str(status) if STATUS.fullmatch(str(status)) else "unrecorded"
        return {"id": sample_id, "path": path, "parameters": parameters, "status": code}
    except (UnicodeError, ValueError):
        return None


def validate_sample(sample):
    if (not isinstance(sample, dict) or set(sample) != {"id", "path", "parameters", "status"}
            or not isinstance(sample["id"], str) or not SAMPLE_ID.fullmatch(sample["id"])
            or not isinstance(sample["path"], str) or len(sample["path"]) > MAX_PATH
            or not isinstance(sample["parameters"], list) or len(sample["parameters"]) > MAX_PARAMETERS
            or not isinstance(sample["status"], str)
            or (sample["status"] != "unrecorded" and not STATUS.fullmatch(sample["status"]))):
        raise ValueError("invalid masked URL sample")
    parameters = sample["parameters"]
    if (any(not isinstance(name, str) or len(name) > MAX_PARAMETER_NAME
            or sanitize_parameter_name(name) != name for name in parameters)
            or parameters != sorted(set(parameters))
            or sanitize_path(sample["path"]) != sample["path"]):
        raise ValueError("noncanonical masked URL sample")
    return {"id": sample["id"], "path": sample["path"],
            "parameters": list(parameters), "status": sample["status"]}
