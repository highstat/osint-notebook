"""Compact offline Graphviz snapshots of the same network used by the HTML report."""

import json
import math
import shutil
import subprocess
import unicodedata
from collections import defaultdict


def _graphviz(args, **kwargs):
    """Run Graphviz and keep its own error message when it fails."""
    try:
        return subprocess.run(args, capture_output=True, check=True, **kwargs)
    except subprocess.CalledProcessError as error:
        detail = error.stderr or b""
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", "replace")
        detail = " ".join(detail.split())[-400:] or f"exit status {error.returncode}"
        if "no layout engine support" in detail:
            detail += (
                " On Debian or Ubuntu install libgvplugin-neato-layout8,"
                " then run `sudo dot -c` to register Graphviz plugins."
            )
        raise ValueError(f"Graphviz {args[0].rsplit('/', 1)[-1]} failed: {detail}") from error


# Dimensions in points. Reserve the full label footprint during layout.
WIDTH, HEIGHT = 190, 66
STEP_X, STEP_Y = WIDTH + 22, HEIGHT + 22


def _wrap(text):
    """Bound both lines, allowing wider glyphs more space."""
    lines = [""]
    width = 0
    for char in " ".join(text.split()):
        size = (
            13
            if unicodedata.east_asian_width(char) in "WF"
            or char in "MW"
            or char.isupper()
            else 8
        )
        if width + size > WIDTH - 24:
            if len(lines) == 2:
                lines[-1] = lines[-1].rstrip() + "…"
                break
            lines.append("")
            width = 0
        lines[-1] += char
        width += size
    return "\n".join(lines)


def _positions(graph, neato):
    """Lay out connected components first, then tile isolated records separately."""
    edges = graph["edges"]
    linked = sorted({e[k] for e in edges for k in ("from", "to")})
    coords = {}
    if linked:
        layout = [
            'graph { graph [start=42, overlap=false, sep="+16", pack=38, packmode="graph"];',
            f'node [shape=box, fixedsize=true, label="", width={WIDTH / 72}, height={HEIGHT / 72}];',
        ]
        layout.extend(f"{e['from']} -- {e['to']};" for e in edges)
        result = _graphviz(
            [neato, "-Tplain"],
            input="\n".join(layout + ["}"]),
            text=True,
            timeout=30,
        )
        for line in result.stdout.splitlines():
            fields = line.split()
            if fields and fields[0] == "node":
                coords[int(fields[1])] = (float(fields[2]) * 72, float(fields[3]) * 72)
        if sorted(coords) != linked:
            raise ValueError("Graphviz returned an incomplete layout.")

    loose = [i for i in range(len(graph["nodes"])) if i not in coords]
    # Neato may leave oversized gaps after removing overlaps. Compress each
    # axis as far as the fixed label footprints allow, keeping node order.
    for axis, stride, clearance in ((1, STEP_Y, STEP_X), (0, STEP_X, STEP_Y)):
        previous = []
        for i in sorted(linked, key=lambda i: coords[i][axis]):
            point = list(coords[i])
            baseline = stride / 2
            for other in previous:
                if abs(other[1 - axis] - point[1 - axis]) < clearance:
                    baseline = max(baseline, other[axis] + stride)
            point[axis] = max(baseline, point[axis] * 0.46)
            coords[i] = tuple(point)
            previous.append(point)

    # Fold an unbranched path in traversal order. Sorting by coordinates can
    # draw an edge across unrelated nodes when a long path bends.
    neighbours = defaultdict(set)
    for e in edges:
        a, b = e["from"], e["to"]
        neighbours[a].add(b)
        neighbours[b].add(a)
    tips = [i for i in linked if len(neighbours[i]) == 1]
    if (
        len(linked) >= 6
        and len(tips) == 2
        and all(len(v) <= 2 for v in neighbours.values())
    ):
        path = [tips[0]]
        while True:
            options = neighbours[path[-1]].difference(path[-2:])
            if not options:
                break
            path.append(next(iter(options)))
        if len(path) == len(linked):
            columns = math.ceil(math.sqrt(len(linked) * 1.55 * STEP_Y / STEP_X))
            for j, i in enumerate(path):
                row, col = divmod(j, columns)
                if row % 2:
                    col = columns - 1 - col
                coords[i] = ((col + 0.5) * STEP_X, (row + 0.5) * STEP_Y)

    w = max((x for x, y in coords.values()), default=0) + STEP_X / 2
    h = max((y for x, y in coords.values()), default=0) + STEP_Y / 2
    if h > w and linked and not loose:
        # Stretch horizontally only, preserving the separation of labels.
        scale = 1.32 * h / w
        coords = {i: (x * scale, y) for i, (x, y) in coords.items()}
        w *= scale
    if loose:
        # Solve for a landscape canvas including the height of the network above it.
        ratio = 1.52
        base = ratio * h / 2
        target = base + math.sqrt(base**2 + ratio * len(loose) * STEP_X * STEP_Y)
        columns = min(len(loose), max(1, round(max(w, target) / STEP_X)))
        offset = max(0, (columns * STEP_X - w) / 2)
        coords = {i: (x + offset, y) for i, (x, y) in coords.items()}
        for j, i in enumerate(loose):
            row, col = divmod(j, columns)
            coords[i] = ((col + 0.5) * STEP_X, -(row + 0.5) * STEP_Y - 45)
    return coords, loose


def to_dot(case, graph, neato):
    coords, loose = _positions(graph, neato)
    orphan = set(loose)
    n, m = len(graph["nodes"]), len(graph["edges"])
    title = f"{case}    ·    {n} node{'s' if n != 1 else ''}    ·    {m} link{'s' if m != 1 else ''}"
    lines = [
        "digraph sources {",
        'graph [layout=neato, outputorder=edgesfirst, bgcolor="white", pad=0.32, dpi=144, splines=true, labelloc=t, labeljust=l, fontname="Helvetica", fontsize=16, fontcolor="#22272c"];',
        'node [shape=box, style="rounded,filled", margin="0.09,0.07", fontname="Helvetica", fontsize=12, fontcolor="#25292e", color="#d5dae0", fillcolor="white"];',
        'edge [arrowsize=0.65, color="#737e88", penwidth=1.25];',
        "label=" + json.dumps(title, ensure_ascii=False) + ";",
    ]
    if loose:
        lines.append(
            f'loose [pos="80,-15!", shape=plaintext, fontsize=11, fontcolor="#626c75", label="Unlinked records  ·  {len(loose)}"];'
        )
    for i, node in enumerate(graph["nodes"]):
        x, y = coords[i]
        style = ""
        if i in orphan:
            style = 'shape=plaintext, fontcolor="#505963", '
        elif node["kind"] == "source":
            style = 'fillcolor="#eef1f3", '
        label = _wrap(node["title"])
        if i in orphan:
            label += "\n· " + node["kind"].capitalize()
        lines.append(
            f'{i} [pos="{x:.2f},{y:.2f}!", {style}label={json.dumps(label, ensure_ascii=False)}];'
        )
    for e in graph["edges"]:
        style = "style=dashed" if e["kind"] == "relation" else "style=solid"
        label = json.dumps(e["label"], ensure_ascii=False)
        lines.append(f"{e['from']} -> {e['to']} [{style}, tooltip={label}];")
    return "\n".join([*lines, "}"])


def snapshots(case, graph, png=True):
    """Return files in memory so callers only replace successful exports."""
    neato = shutil.which("neato")
    if not neato:
        raise FileNotFoundError("Install Graphviz (neato) to export SVG and PNG.")
    dot = to_dot(case, graph, neato).encode()
    files = {"dot": dot}
    for fmt in ["svg", "png"] if png else ["svg"]:
        output = _graphviz([neato, "-n2", "-T" + fmt], input=dot, timeout=35)
        if not output.stdout:
            raise ValueError("Graphviz returned an empty image.")
        files[fmt] = output.stdout
    return files
