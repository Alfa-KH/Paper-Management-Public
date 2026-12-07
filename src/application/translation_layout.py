"""Small, secret-free PDF provenance stored outside the library scan tree."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def layout_from_docling(document: dict) -> dict:
    return {
        "version": 1,
        "texts": [
            {k: item[k] for k in ("text", "label", "prov") if k in item}
            for item in document.get("texts", [])
        ],
        "pictures": [{"prov": p.get("prov", [])} for p in document.get("pictures", [])],
    }


def layout_cache_path(note: Path) -> Path:
    # Notes live in library/<author initial>/*.md, never beside this cache.
    key = hashlib.sha256(str(note.resolve()).encode()).hexdigest()
    return note.parent.parent.parent / ".translations" / "layouts" / f"{key}.json"


def save_layout(note: Path, layout: dict, pdf: Path) -> None:
    if not layout:
        return
    from src.application.translation_service import atomic_write

    value = {**layout, "pdf_hash": hashlib.sha256(pdf.read_bytes()).hexdigest()}
    atomic_write(layout_cache_path(note), json.dumps(value, ensure_ascii=False))


def read_layout(note: Path) -> dict:
    path = layout_cache_path(note)
    pdf = note.with_suffix(".pdf")
    if not path.exists() or not pdf.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("pdf_hash") != hashlib.sha256(pdf.read_bytes()).hexdigest():
        return {}
    return value


def _rect(prov: dict) -> tuple[float, float, float, float]:
    b = prov["bbox"]
    return (
        min(b["l"], b["r"]),
        min(b["t"], b["b"]),
        max(b["l"], b["r"]),
        max(b["t"], b["b"]),
    )


def figure_labels(layout: dict) -> list[dict]:
    """Only short non-caption text geometrically overlapping a picture edge.

    The 12pt margin catches labels just outside the detected image. Text must
    lie horizontally inside it; arbitrary nearby prose must never be removed.
    """
    found = []
    for item in layout.get("texts", []):
        full_text = item.get("text", "")
        if item.get("label") not in ("text", "list_item"):
            continue
        for prov in item.get("prov", []):
            start, end = prov.get("charspan", [0, len(full_text)])
            text = full_text[start:end].strip()
            if not text or len(text) > 32:
                continue
            rect = _rect(prov)
            for picture in layout.get("pictures", []):
                for image in picture.get("prov", []):
                    if prov["page_no"] != image["page_no"]:
                        continue
                    x0, y0, x1, y1 = _rect(image)
                    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
                    if x0 <= cx <= x1 and y0 - 12 <= cy <= y1 + 12:
                        found.append(
                            {
                                "text": text,
                                "page": prov["page_no"],
                                "bbox": prov["bbox"],
                                "item_text": full_text,
                                "charspan": [start, end],
                            }
                        )
                        break
    return found
