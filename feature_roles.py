"""Bind prepared read-only QA sessions to a local origin and one registered role."""
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

ROLE_NAMES = {"public":"비로그인", "customer":"일반 사용자", "merchant":"가맹점"}
STORAGE_KEYS = {"customer":"jwt_token", "merchant":"merchant_jwt_token"}


def prepared_sessions(origin):
    path = os.getenv("PASSIVE_QA_SESSIONS")
    host = urlsplit(origin).hostname or ""
    if not path or not (host in {"127.0.0.1","localhost","::1"} or host.endswith(".localhost")):
        return {}
    with Path(path).open(encoding="utf-8") as source:
        data = json.load(source)
    if data.get("origin") != origin:
        return {}
    sessions = data.get("roles", {})
    if not isinstance(sessions, dict) or any(role not in STORAGE_KEYS or not isinstance(token,str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{12,8192}",token) for role,token in sessions.items()):
        raise ValueError("로컬 QA 세션 파일 형식을 확인하세요.")
    return sessions


async def initialize_context(context, origin, role, token):
    if token:
        args = json.dumps([origin,STORAGE_KEYS[role],token])
        await context.add_init_script(script="(([origin,key,token])=>{if(location.origin===origin) localStorage.setItem(key,token)})("+args+")")
