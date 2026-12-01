"""Capture the registered bookstore search and detail journey for the full HTML report."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from domain_scope import repository_targets

BOOKSHOP_HOST = "jjokbit-bookshop-qa.dhwns5285.chatgpt.site"
BOOKSHOP_ORIGIN = "https://" + BOOKSHOP_HOST
PROFILE = Path(__file__).with_name("feature-catalogs") / "jjokbit.json"
PUBLIC_DOCUMENT_TARGETS = ("/catalogue/", "/catalogue/?q=%ED%8C%8C%EB%9E%91&category=", "/books/blue-hour/")


def capture(targets, output):
    if BOOKSHOP_HOST not in repository_targets(targets):
        return None
    from feature_walk import catalog, exercise
    profile = catalog(PROFILE)
    if profile["origin"] != BOOKSHOP_ORIGIN:
        raise ValueError("쪽빛문고 도메인과 시나리오의 대상이 일치하지 않습니다.")
    walk = asyncio.run(exercise(profile, "catalog", None, 0, profile["request_limit"], print,
                                get_form_path="/catalogue/", public_document_targets=PUBLIC_DOCUMENT_TARGETS))
    output.write_text(json.dumps(walk, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for journey in walk["features"]:
        print(f'{journey["name"]} · {journey["state"]}')
        for phase in journey.get("phases", []):
            rows = [row for row in journey["rows"] if row.get("phase") == phase["index"]]
            received = sum(row["state"] == "response" for row in rows)
            print(f'  {phase["activity"]} · {phase["action"]} · 수신 응답 {received}건')
    return walk


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    capture(os.environ.get("TARGET_DOMAINS", ""), args.output)
