"""Keep screenshot files and their recorded URLs inside portable HTML reports."""
import base64
import argparse
import json
from pathlib import Path, PureWindowsPath
import re
import sqlite3
from urllib.parse import urlsplit


IMAGE_TYPES = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".webp": "webp"}
DATA_IMAGE = re.compile(r"data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/]+={0,2}")


def image_name(name):
    if not isinstance(name, str):
        return False
    path = PureWindowsPath(name)
    return (path.name == name and not path.is_reserved() and path.suffix.lower() in IMAGE_TYPES
            and not re.search(r'[<>:"/\\|?*\x00-\x1f]', name))


def screenshot_url(value):
    if not isinstance(value, str) or re.search(r"[\x00-\x20\x7f]", value):
        return ""
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme in ("http", "https") and parsed.hostname else ""
    except ValueError:
        return ""


def record_url(mapping, name, url):
    if not image_name(name):
        return
    value = screenshot_url(url) or None
    if name not in mapping:
        mapping[name] = value
    elif mapping[name] != value:
        # A filename collision cannot identify one captured address.
        mapping[name] = None


def export_manifest(database, output):
    mapping = {}
    if database.is_file():
        with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "results" in tables:
                query = "SELECT url, filename FROM results WHERE failed = 0 AND filename IS NOT NULL"
            elif "urls" in tables:
                query = "SELECT url, screenshot_path FROM urls WHERE screenshot_path IS NOT NULL"
            else:
                query = None
            if query:
                for url, filename in connection.execute(query):
                    if isinstance(filename, str):
                        record_url(mapping, PureWindowsPath(filename).name, url)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    return mapping


def merge_manifests(directory, output):
    mapping = {}
    for path in sorted(directory.glob("screenshot_manifest_*.json")):
        if path.is_symlink():
            continue
        recorded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(recorded, dict):
            raise ValueError("Screenshot manifest must map image filenames to captured URLs")
        for name, url in recorded.items():
            record_url(mapping, name, url)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    return mapping


def embedded_assets(run):
    assets = run.get("imageAssets")
    if not isinstance(assets, dict):
        return {}
    return {name: {"src": entry["src"], "url": screenshot_url(entry.get("url"))}
            for name, entry in assets.items()
            if image_name(name) and name in run.get("images", []) and isinstance(entry, dict)
            and isinstance(entry.get("src"), str) and DATA_IMAGE.fullmatch(entry["src"])}


def screenshot_assets(run, directory=None):
    assets = embedded_assets(run)
    if directory is None:
        return assets
    gallery = directory / "screenshot_report"
    images = gallery / "images"
    if gallery.is_symlink() or images.is_symlink() or not images.is_dir():
        return assets
    manifest = gallery / "manifest.json"
    mapping = {}
    if manifest.is_file() and not manifest.is_symlink():
        try:
            recorded = json.loads(manifest.read_text(encoding="utf-8"))
            if isinstance(recorded, dict):
                mapping = recorded
        except (OSError, ValueError):
            pass
    for name in run.get("images", []):
        if not image_name(name):
            continue
        path = images / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            source = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError:
            continue
        if not source:
            continue
        mime = IMAGE_TYPES[path.suffix.lower()]
        url = screenshot_url(mapping[name]) if name in mapping else assets.get(name, {}).get("url", "")
        assets[name] = {"src": f"data:image/{mime};base64,{source}", "url": url}
    return assets


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "merge"))
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.action == "export":
        export_manifest(args.source, args.output)
    else:
        merge_manifests(args.source, args.output)
