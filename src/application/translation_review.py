"""Auditable, PDF-checked corrections without changing the immutable source."""

from __future__ import annotations

import hashlib
from collections import defaultdict, deque

from src.application.bilingual_document import PROTECTED, InvalidTranslation, _unit


def source_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def mask_reviewed_text(unit, text: str) -> str:
    """Reuse the normal number/link validator for human-reviewed full translations."""
    indices = defaultdict(deque)
    for i, value in enumerate(unit.protected):
        indices[value].append(i)

    def replace(match):
        queue = indices.get(match[0])
        if queue:
            return f"⟦P{queue.popleft()}⟧"
        # Existing translations may render &lt; as < outside a numeric token.
        # Preserve that operator and mask only the original numeric portion.
        for value, available in indices.items():
            if available and value[0].isdigit() and match[0].endswith(value):
                prefix = match[0][: -len(value)]
                if prefix.strip() in ("<", ">", "≤", "≥", "="):
                    return prefix + f"⟦P{available.popleft()}⟧"
        return match[0]

    masked = PROTECTED.sub(replace, text)
    if unit.restore(masked) != text.strip():
        raise InvalidTranslation("review_text_changed")
    return masked


def apply_source_reviews(doc, reviews: list[dict]) -> None:
    for review in reviews:
        block = next(
            (b for b in doc.blocks if any(u.id == review["id"] for u in b.units)), None
        )
        if block is None:
            raise InvalidTranslation("review_unit_missing")
        unit = next(u for u in block.units if u.id == review["id"])
        if source_digest(unit.source) != review["source_hash"]:
            raise InvalidTranslation("review_source_changed")
        if "source" not in review:
            continue
        # Whole paragraphs only. Table cells retain their original structure.
        if len(block.units) != 1 or block.kind not in ("paragraph", "abstract"):
            raise InvalidTranslation("unsupported_source_review")
        block.source = review["source"]
        block.units = [_unit(unit.id, block.source)]
        segments = [(block.id, block.source)]
        if review.get("merge_with"):
            merged = next((b for b in doc.body if b.id == review["merge_with"]), None)
            if (
                merged is None
                or source_digest(merged.source) != review["merge_source_hash"]
            ):
                raise InvalidTranslation("review_merge_changed")
            segments = [
                (block.id, review["source_before_merge"]),
                (merged.id, merged.source),
            ]
            if block.source != review["source_before_merge"] + " " + merged.source:
                raise InvalidTranslation("review_merge_mismatch")
            doc.body.remove(merged)
        doc.source_segments[block.id] = segments
