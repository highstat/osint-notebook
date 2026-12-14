"""Build a self-contained, offline network from recorded evidence and links."""

import base64
import hashlib
import json
import re
from collections import defaultdict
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
    _add_citations(rows, nodes, edges)
    return {"nodes": nodes, "edges": edges}


def _add_citations(rows, nodes, edges):
    """Show exact references without inventing a discovery order or changing receipts."""
    urls = defaultdict(list)
    citations = defaultdict(list)
    for i, row in enumerate(rows):
        url = row.get("url")
        if url:
            urls[url].append(i)
        source = row.get("citation") if row.get("legacy") else url
        if source and source.casefold() not in {"unknown", "none", "n/a", "-", "?"}:
            citations[source].append(i)

    linked = {(e["from"], e["to"]) for e in edges}

    def connect(start, end, label):
        if start == end or (start, end) in linked or (end, start) in linked:
            return
        linked.add((start, end))
        edges.append({"from": start, "to": end, "kind": "relation", "label": label})

    for source, targets in citations.items():
        if len(targets) < 2:
            continue
        # A shared citation is a grouping node, never a new evidence record.
        hub = len(nodes)
        nodes.append(
            {
                "title": source,
                "kind": "source",
                "category": "Shared citation",
                "via": "Same source reference",
                "tag": "",
                "url": "",
                "excerpt": "These records cite the same source. This does not establish common ownership or discovery order.",
                "saved": "",
                "hash": "",
            }
        )
        for target in targets:
            connect(hub, target, "Source for")

    for i, row in enumerate(rows):
        if row.get("legacy"):
            continue
        for ref in re.findall(r"""https?://[^\s<>"']+""", row.get("excerpt") or ""):
            matches = urls.get(ref) or urls.get(ref.rstrip(".,;:!?)]}"))
            if matches and len(matches) == 1:
                connect(i, matches[0], "Mentions URL")


def graph_stats(graph):
    edges = graph["edges"]
    linked = {e[k] for e in edges for k in ("from", "to")}
    return {
        "discovery_links": sum(e["kind"] == "discovery" for e in edges),
        "other_links": sum(e["kind"] == "relation" for e in edges),
        "unlinked": len(graph["nodes"]) - len(linked),
    }


def render_map(case, rows):
    graph = network(sorted(rows, key=lambda row: row.get("saved_utc") or ""))
    return render_html(case, graph)


def render_html(case, graph):
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    script = template.split('<script type="module">', 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return (
        template.replace("{{script_hash}}", digest)
        .replace("{{case}}", escape(str(case)))
        .replace("{{data}}", escape(json.dumps(graph, ensure_ascii=False), quote=False))
    )
