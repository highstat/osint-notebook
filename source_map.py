"""Build a self-contained, offline network from recorded evidence and links."""

import base64
import hashlib
import json
from html import escape
from pathlib import Path
from urllib.parse import urlsplit


def node_kind(row, host):
    section = row.get("section")
    if section:
        return section
    if row.get("origin") == "github-api" or host in ("github.com", "gitlab.com"):
        return "project"
    path = urlsplit(row.get("url") or "").path.lower()
    if path.endswith((".pdf", ".md", ".docx")) or host.startswith("docs."):
        return "document"
    if path.endswith((".jpg", ".jpeg", ".png", ".webp", ".mp4")):
        return "media"
    return "website"


def network(rows):
    """Retain all discovery edges, including converging paths and cross-references."""
    indices = {row["sha256"]: index for index, row in enumerate(rows)}
    if len(indices) != len(rows):
        raise ValueError("Duplicate source identifier.")
    nodes = []
    edges = []
    for index, row in enumerate(rows):
        url = row.get("url") or ""
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        via = row.get("via") or (
            "GitHub API" if row.get("origin") == "github-api" else ""
        )
        nodes.append(
            {
                "title": row["title"],
                "kind": node_kind(row, host),
                "category": row.get("category") or host,
                "via": via,
                "tag": row.get("tag") or "unverified",
                "url": url if parsed.scheme in ("http", "https") and host else "",
                "excerpt": row.get("excerpt") or "",
                "saved": row.get("saved_utc") or "",
                "hash": "" if row.get("legacy") else row["sha256"],
            }
        )
        for parent in dict.fromkeys(row.get("parents") or []):
            if parent not in indices or indices[parent] == index:
                raise ValueError("Invalid discovery reference.")
            edges.append(
                {
                    "from": indices[parent],
                    "to": index,
                    "kind": "discovery",
                    "label": via,
                }
            )
        for target, label in row.get("related", []):
            # Older local reports also stored a reverse entry for the text inspector.
            if row.get("legacy") and label.startswith("Incoming · "):
                continue
            if target not in indices or indices[target] == index:
                raise ValueError("Invalid relationship reference.")
            edges.append(
                {
                    "from": index,
                    "to": indices[target],
                    "kind": "relation",
                    "label": label,
                }
            )
    return {"nodes": nodes, "edges": edges}


def render_map(case, rows):
    graph = network(sorted(rows, key=lambda row: row.get("saved_utc") or ""))
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    script = template.split('<script type="module">', 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return (
        template.replace("{{script_hash}}", digest)
        .replace("{{case}}", escape(str(case)))
        .replace("{{data}}", escape(json.dumps(graph, ensure_ascii=False), quote=False))
    )
