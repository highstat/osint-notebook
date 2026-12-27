"""Content-addressed sources and offline case reports."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import evidence_photos
from graph_export import snapshots
from source_map import graph_stats, network, render_html

MAX_PHOTOS = 20
PHOTO_ERRORS = {
    "unsafe_path": "Use a direct path to an evidence image file.",
    "unsupported_file": "Evidence images must be regular files up to 32 MiB.",
    "invalid_image": "An evidence file is not a readable image.",
    "preview_limit": "Limit each source to 64 MiB of evidence images.",
}


def case_dir(case):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", case):
        raise ValueError("Use a short case ID containing letters, digits, - or _.")
    root = Path(
        os.environ.get("OSINT_DATA_DIR", "~/.local/share/claude-osint")
    ).expanduser()
    directory = root.resolve() / case
    if any(path.is_symlink() for path in (directory, directory / "evidence", directory / "photos")):
        raise ValueError("Case, evidence and photo directories must be real directories.")
    return directory


@contextmanager
def case_lock(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def write_file(path, content):
    fd, name = tempfile.mkstemp(dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def source_url(url):
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or any(ch.isspace() for ch in url)
        or "\\" in url
    ):
        raise ValueError("Expected a public HTTPS source URL without credentials.")
    return url


def record(
    case,
    url,
    title,
    excerpt,
    *,
    origin="submitted",
    parents=None,
    via=None,
    related=None,
    photos=None,
):
    """Only the built-in API client may label a saved response as directly observed.

    Evidence images are validated and hashed before anything is written. Their
    hashes become part of the source record, so the receipt covers them too.
    """
    source_url(url)
    if (
        not title.strip()
        or not excerpt.strip()
        or len(title) > 300
        or len(excerpt) > 20000
    ):
        raise ValueError(
            "Provide a title (1–300 characters) and excerpt (1–20000 characters)."
        )
    row = {"url": url, "title": title, "excerpt": excerpt, "origin": origin}
    if parents:
        if not isinstance(parents, list) or not all(
            isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key)
            for key in parents
        ):
            raise ValueError("Use complete SHA-256 receipts from this case as parents.")
        row["parents"] = list(dict.fromkeys(parents))
    if via is not None:
        if not via.strip() or len(via) > 300:
            raise ValueError("Describe the discovery step in 1–300 characters.")
        row["via"] = via.strip()
    if related:
        if not isinstance(related, dict) or not all(
            isinstance(key, str)
            and re.fullmatch("[a-f0-9]{64}", key)
            and isinstance(label, str)
            and 0 < len(label.strip()) <= 300
            for key, label in related.items()
        ):
            raise ValueError(
                "Use SHA-256 receipts and a short relationship label for each link."
            )
        row["related"] = [
            [key, label.strip()] for key, label in sorted(related.items())
        ]
    originals = {}
    if photos:
        row["photos"], originals = _index_photos(photos)
    blob = json.dumps(row, ensure_ascii=False, sort_keys=True).encode()
    digest = hashlib.sha256(blob).hexdigest()
    folder = case_dir(case) / "evidence"
    with case_lock(folder.parent):
        if parents or related:
            known = {source["sha256"] for source in _read_sources(folder.parent)}
            if not known.issuperset(parents or []) or not known.issuperset(
                related or {}
            ):
                raise ValueError(
                    "Unknown reference. Use a saved source from this case."
                )
        if originals:
            _store_photos(folder.parent / "photos", row["photos"], originals)
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / (digest + ".json")
        if path.is_symlink():
            raise ValueError("Invalid evidence file.")
        if path.exists():
            if path.read_bytes() != blob:
                raise ValueError("Corrupt evidence. Review the file before retrying.")
        else:
            write_file(path, blob)
    return {
        "sha256": digest,
        "tag": tag(row),
        "source": url,
        "parents": row.get("parents", []),
        "via": row.get("via"),
        "related": row.get("related", []),
        "photos": [item["sha256"] for item in row.get("photos", [])],
    }


def _index_photos(paths):
    if (
        not isinstance(paths, list)
        or not 0 < len(paths) <= MAX_PHOTOS
        or not all(isinstance(value, str) and value.strip() for value in paths)
    ):
        raise ValueError(f"Provide 1–{MAX_PHOTOS} local image paths.")
    if not all(Path(value).expanduser().is_absolute() for value in paths):
        raise ValueError("Use absolute paths for evidence images.")
    try:
        return evidence_photos.index_photos(paths)
    except OSError as error:
        raise ValueError("Cannot read an evidence image. Check the path.") from error
    except ValueError as error:
        raise ValueError(PHOTO_ERRORS.get(str(error), str(error))) from error


def _store_photos(store, metadata, originals):
    """Write originals once, named by content hash. Existing files must match."""
    store.mkdir(mode=0o700, exist_ok=True)
    for item in metadata:
        target = store / item["file"]
        if target.is_symlink():
            raise ValueError("Invalid photo file.")
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError("Corrupt photo store. Review the file before retrying.")
        else:
            write_file(target, originals[item["sha256"]])


def _check_photos(row):
    items = row.get("photos", [])
    if not isinstance(items, list) or not all(
        isinstance(item, dict)
        and isinstance(item.get("sha256"), str)
        and re.fullmatch("[a-f0-9]{64}", item["sha256"])
        and isinstance(item.get("name"), str)
        and 0 < len(item["name"]) <= 255
        and isinstance(item.get("file"), str)
        and item["file"] == item["sha256"] + Path(item["file"]).suffix.lower()
        and Path(item["file"]).suffix.lower() in evidence_photos.EXTENSIONS
        for item in items
    ):
        raise ValueError("Invalid photo reference in a saved source.")


def tag(row):
    return "observed" if row["origin"] == "github-api" else "unverified"


def read_sources(case):
    directory = case_dir(case)
    with case_lock(directory):
        return _read_sources(directory)


def _read_sources(directory):
    folder = directory / "evidence"
    if not folder.is_dir():
        raise ValueError("No evidence saved for this case.")
    previous = directory / "dossier.json"
    if previous.is_symlink():
        raise ValueError("Invalid dossier path.")
    expected = set()
    if previous.exists():
        dossier = json.loads(previous.read_text(encoding="utf-8"))
        if dossier.get("case") != directory.name or not isinstance(
            dossier.get("sources"), list
        ):
            raise ValueError("Incompatible dossier. Choose a new case ID.")
        expected = {row["sha256"] for row in dossier["sources"]}
    rows = []
    for path in sorted(folder.iterdir()):
        if (
            path.is_symlink()
            or not path.is_file()
            or not re.fullmatch(r"[a-f0-9]{64}\.json", path.name)
        ):
            raise ValueError("Unexpected file in evidence directory.")
        blob = path.read_bytes()
        if hashlib.sha256(blob).hexdigest() != path.stem:
            raise ValueError(f"Checksum mismatch for {path.name}")
        row = json.loads(blob)
        source_url(row["url"])
        _check_photos(row)
        saved = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        rows.append(
            {
                **row,
                "tag": tag(row),
                "sha256": path.stem,
                "saved_utc": saved.isoformat(),
            }
        )
        expected.discard(path.stem)
    if expected:
        raise ValueError("Previously reported evidence is missing.")
    known = {row["sha256"] for row in rows}
    for row in rows:
        references = set(row.get("parents", []))
        references.update(key for key, _ in row.get("related", []))
        if not references.issubset(known):
            raise ValueError("A source in the graph is missing.")
    if not rows:
        raise ValueError("No evidence saved for this case.")
    return rows


def verify_legacy(directory):
    """Read a classic dossier without changing its evidence index or exposing its contents."""
    folder = directory / "evidence"
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError("Expected a local evidence directory.")
    data = json.loads((directory / "dossier.json").read_text(encoding="utf-8"))
    index = data.get("evidence") if isinstance(data, dict) else None
    if not isinstance(index, list):
        raise TypeError("Missing evidence index.")
    known = {}
    duplicates = 0
    for row in index:
        name = row.get("file") if isinstance(row, dict) else None
        if isinstance(name, str):
            name = name.removeprefix("evidence/")
        if (
            not isinstance(name, str)
            or Path(name).name != name
            or name in ("", ".", "..")
        ):
            raise ValueError("Invalid evidence index entry.")
        if name in known:
            duplicates += 1
            continue
        known[name] = row.get("sha256")
    files = {p.name: p for p in folder.iterdir()}
    changed = 0
    for name in files.keys() & known.keys():
        path = files[name]
        if path.is_symlink() or not path.is_file():
            changed += 1
            continue
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != known[name]:
                changed += 1
    missing = len(known.keys() - files.keys())
    unindexed = len(files.keys() - known.keys())
    return {
        "ok": bool(known) and not (changed or missing or unindexed or duplicates),
        "indexed": len(known),
        "duplicates": duplicates,
        "missing": missing,
        "unindexed": unindexed,
        "changed": changed,
    }


def report(case, images=False):
    directory = case_dir(case)
    with case_lock(directory):
        rows = _read_sources(directory)
        return _render(directory, case, rows, images)


def _render(directory, case, rows, images):
    hosts = {urlsplit(row["url"]).hostname for row in rows}
    # Source N is node N, so gallery entries can point at graph nodes directly.
    ordered = sorted(rows, key=lambda row: row["saved_utc"])
    graph = network(ordered)
    photos, skipped = evidence_photos.case_photos(directory, ordered)
    page = render_html(case, {**graph, "photos": photos})
    dossier = {"case": case, "sources": rows}
    write_file(
        directory / "dossier.json",
        json.dumps(dossier, ensure_ascii=False, indent=2).encode(),
    )
    write_file(directory / "graph.html", page.encode())
    result = {
        "sources": len(rows),
        "hosts": len(hosts),
        **graph_stats(graph),
        "report": str(directory / "graph.html"),
        "dossier": str(directory / "dossier.json"),
        "photos": len(photos),
        "linked_photos": sum(1 for photo in photos if photo["nodes"]),
    }
    if skipped:
        result["photos_skipped"] = skipped
    if images:
        try:
            files = snapshots(case, graph)
            if photos:
                files["png"] = evidence_photos.attach_png(files["png"], photos)
                files["svg"] = evidence_photos.attach_svg(files["svg"], photos)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result["image_error"] = str(error)
        else:
            for ext, content in files.items():
                path = directory / ("graph." + ext)
                write_file(path, content)
                result[ext] = str(path)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify-legacy").add_argument("directory", type=Path)
    build = commands.add_parser("report")
    build.add_argument("case")
    build.add_argument(
        "--images",
        action="store_true",
        help="Also export PNG, SVG and DOT with Graphviz",
    )
    add = commands.add_parser("add")
    add.add_argument(
        "--parent",
        action="append",
        help="Parent SHA-256 receipt, repeat for more sources",
    )
    add.add_argument("--via", help="How this source was discovered")
    add.add_argument(
        "--photo",
        action="append",
        help="Absolute path to a local evidence image, repeat for more",
    )
    add.add_argument(
        "--related",
        nargs=2,
        action="append",
        metavar=("SHA256", "LABEL"),
        help="Directed relationship to an existing source",
    )
    for arg in ("case", "url", "title", "excerpt"):
        add.add_argument(arg)
    args = parser.parse_args()
    try:
        if args.command == "verify-legacy":
            result = verify_legacy(args.directory)
        elif args.command == "add":
            result = record(
                args.case,
                args.url,
                args.title,
                args.excerpt,
                parents=args.parent,
                via=args.via,
                related=dict(args.related or []),
                photos=args.photo,
            )
        else:
            result = report(args.case, images=args.images)
        print(json.dumps(result, indent=2))
        if result.get("ok") is False:
            raise SystemExit(1)
    except (ValueError, TypeError, OSError) as error:
        parser.error(str(error))
