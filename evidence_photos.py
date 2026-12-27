"""Offline previews for explicitly indexed, hash-checked evidence files."""

import base64
import hashlib
import io
import math
import os
import stat
import warnings
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

from PIL import Image, ImageDraw, ImageFont, ImageOps

EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".avif",
    ".tiff",
    ".tif",
    ".bmp",
}
MAX_BYTES = 32 * 1024 * 1024
MAX_PREVIEWS = 64 * 1024 * 1024


def read_image(folder, name):
    if not name or Path(name).name != name or folder.is_symlink():
        raise ValueError("unsafe_path")
    with os.fdopen(
        os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > MAX_BYTES:
            raise ValueError("unsupported_file")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("unsupported_file")
    return raw


def preview(raw, budget):
    try:
        with (
            warnings.catch_warnings(),
            Image.open(
                io.BytesIO(raw),
                formats=["JPEG", "PNG", "GIF", "WEBP", "AVIF", "TIFF", "BMP"],
            ) as image,
        ):
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            if image.width * image.height > 40_000_000:
                raise ValueError("image too large")
            image.thumbnail((1440, 1440), Image.Resampling.LANCZOS)
            rgba = ImageOps.exif_transpose(image).convert("RGBA")
            result = Image.new("RGB", rgba.size, "white")
            result.paste(rgba, mask=rgba.getchannel("A"))
            buf = io.BytesIO()
            result.save(buf, "JPEG", quality=88, optimize=True)
    except (
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        Image.UnidentifiedImageError,
    ) as exc:
        raise ValueError("invalid_image") from exc
    if buf.tell() > budget:
        raise ValueError("preview_limit")
    return buf.getvalue()


def attachments(directory, data, rows, *, storage="evidence"):
    photos = []
    skipped = Counter()
    folder = directory / storage
    index = [
        e
        for e in data.get("evidence", [])
        if isinstance(e, dict)
        and isinstance(e.get("file"), str)
        and Path(e["file"]).suffix.lower() in EXTENSIONS
    ]
    counts = Counter(e["file"] for e in index)
    budget = MAX_PREVIEWS
    for item in index:
        name = item["file"]
        digest = item.get("sha256")
        if counts[name] != 1:
            skipped["duplicate_entry"] += 1
            continue
        try:
            raw = read_image(folder, name)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("checksum")
            raw = preview(raw, budget)
        except OSError:
            skipped["unavailable"] += 1
            continue
        except ValueError as exc:
            skipped[str(exc)] += 1
            continue
        budget -= len(raw)
        aliases = {
            name,
            "evidence/" + name,
            directory.name + "/evidence/" + name,
            "cases/" + directory.name + "/evidence/" + name,
            str(folder / name),
            (folder / name).as_uri(),
            digest,
        }
        targets = [
            i
            for i, row in enumerate(rows)
            if any(
                unquote(str(ref)).removeprefix("./") in aliases
                for ref in row.get("photo_refs", [])
            )
        ]
        photos.append(
            {
                "name": item.get("name") or name,
                "sha256": digest,
                "nodes": targets,
                "image": base64.b64encode(raw).decode("ascii"),
            }
        )
    return photos, dict(skipped)


def index_photos(paths):
    """Validate local inputs and deduplicate by original bytes before any case writes."""
    originals = {}
    metadata = []
    remaining = MAX_PREVIEWS
    for value in paths:
        path = Path(value).expanduser()
        if path.suffix.lower() not in EXTENSIONS:
            raise ValueError("Unsupported evidence image extension.")
        # Inputs may live under a symlinked directory such as /tmp on macOS. The
        # file itself is still opened with O_NOFOLLOW.
        raw = read_image(path.parent.resolve(), path.name)
        digest = hashlib.sha256(raw).hexdigest()
        if digest in originals:
            continue
        if sum(map(len, originals.values())) + len(raw) > MAX_PREVIEWS:
            raise ValueError("Limit each source to 64 MiB of evidence images.")
        remaining -= len(preview(raw, remaining))
        originals[digest] = raw
        metadata.append({"sha256":digest,"name":path.name,"file":digest + path.suffix.lower()})
    return metadata, originals


def case_photos(directory, rows):
    """Build one gallery entry per original, linked to every source citing its hash."""
    index = {}
    refs = []
    for row in rows:
        photos = row.get("photos", [])
        for item in photos:
            index.setdefault(item["sha256"], item)
        refs.append({"photo_refs": [p["sha256"] for p in photos]})
    return attachments(directory, {"evidence":list(index.values())}, refs, storage="photos")


def contact_sheet(photos, width):
    """Use numbered previews so they can be checked against the HTML index."""
    cols = max(1, min(len(photos), width // 285))
    rows = math.ceil(len(photos) / cols)
    step = min(345, max(110, (width - 80) // cols))
    height = 104 + rows * (step + 44)
    sheet = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(sheet)
    try:
        title = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 30)
        label = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 21)
    except OSError:
        title = ImageFont.load_default(size=30)
        label = ImageFont.load_default(size=21)
    draw.line((40, 0, width - 40, 0), fill="#e2e3e5", width=2)
    draw.text(
        (46, 26), f"Evidence images  ·  {len(photos)}", fill="#27292c", font=title
    )
    for i, photo in enumerate(photos):
        y, x = divmod(i, cols)
        left, top = 40 + x * step, 88 + y * (step + 44)
        with Image.open(io.BytesIO(base64.b64decode(photo["image"]))) as im:
            im.thumbnail((step - 20, step - 20), Image.Resampling.LANCZOS)
            sheet.paste(
                im, (left + (step - im.width) // 2, top + (step - im.height) // 2)
            )
        draw.text(
            (left + step // 2, top + step + 4),
            f"#{i + 1:02d}",
            anchor="mt",
            font=label,
            fill="#505963",
        )
    return sheet


def attach_png(blob, photos):
    with Image.open(io.BytesIO(blob)) as original:
        sheet = contact_sheet(photos, original.width)
        out = Image.new(
            "RGB", (original.width, original.height + sheet.height), "white"
        )
        out.paste(original)
        out.paste(sheet, (0, original.height))
        buf = io.BytesIO()
        out.save(buf, "PNG")
        return buf.getvalue()


def attach_svg(blob, photos):
    """Keep Graphviz paths vector-based and append the local proof sheet."""
    import re

    svg = blob.decode("utf-8")
    box = re.search(r'viewBox="0(?:\.0+)? 0(?:\.0+)? ([\d.]+) ([\d.]+)"', svg)
    if not box:
        raise ValueError("Unexpected Graphviz viewBox")
    width, height = map(float, box.groups())
    sheet = contact_sheet(photos, max(600, min(5200, round(width))))
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=90)
    preview = base64.b64encode(out.getvalue()).decode("ascii")
    extra = width * sheet.height / sheet.width
    svg = svg.replace(box.group(0), f'viewBox="0 0 {width} {height + extra}"', 1)
    svg = re.sub(r'height="[\d.]+pt"', f'height="{height + extra}pt"', svg, count=1)
    image = f'<image x="0" y="{height}" width="{width}" height="{extra}" xlink:href="data:image/jpeg;base64,{preview}" />'
    return svg.replace("</svg>", image + "\n</svg>").encode("utf-8")
