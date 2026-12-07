from __future__ import annotations

import hashlib

import frontmatter
import pytest

from src.adapters.openai_translation import TranslationFailure
from src.application.bilingual_document import (
    BEGIN,
    END,
    InvalidTranslation,
    parse_body,
)
from src.application.organized_document import organize
from src.application.translation_review import (
    apply_source_reviews,
    mask_reviewed_text,
    source_digest,
)
from src.application.translation_service import TranslationService
from tests.application.test_translation import HEADER, TAIL, FakeTranslator


def prepared(tmp_path):
    note = tmp_path / "library/A/paper.md"
    note.parent.mkdir(parents=True)
    body = "## Abstract Objectives\n\nWe observed 6 patients.\n\n## Methods\n\nFollowed for 8 hours.\n\n## Introduction\n\nAt baseline (drug off,\n\n![Figure](paper.assets/figure.png)\n\nstimulation off after 12 hours).\n\n## Results\n\nResults were preliminary."
    note.write_text(HEADER + body + TAIL, encoding="utf-8")
    fake = FakeTranslator()
    service = TranslationService(note.parent.parent, translator=fake)
    job_id = service.enqueue(note, "test")
    job = service.run(job_id)
    assert job["status"] == "complete"
    note.with_suffix(".pdf").write_bytes(b"original PDF fixture")
    original = (service._job_path(job_id).parent / "original.md").read_text(
        encoding="utf-8"
    )
    doc = organize(
        original[job["start"] : job["end"]], frontmatter.loads(original).metadata
    )
    return service, note, fake, job, doc


def test_review_preserves_anchors_summary_notes_and_reuses_translations(tmp_path):
    service, note, fake, job, doc = prepared(tmp_path)
    original = note.read_text(encoding="utf-8") + "\n追記メモ\n"
    note.write_text(original, encoding="utf-8")
    first = next(b for b in doc.body if b.source.startswith("At baseline"))
    last = next(b for b in doc.body if b.source.startswith("stimulation off"))
    abstract = doc.abstract.units[0]
    edits = [
        dict(
            id=first.units[0].id,
            source_hash=source_digest(first.units[0].source),
            source=first.source + " " + last.source,
            source_before_merge=first.source,
            merge_with=last.id,
            merge_source_hash=source_digest(last.source),
            pages=[1],
            evidence="The PDF columns join this sentence.",
            ja="ベースライン（服薬オフ、12時間後の刺激オフ）。",
            needs_review=False,
        ),
        dict(
            id=abstract.id,
            source_hash=source_digest(abstract.source),
            pages=[1],
            evidence="PDF abstract headings checked.",
            ja="**目的**\n\n6人を観察した。\n\n**方法**\n\n8時間追跡した。",
            needs_review=False,
        ),
    ]
    pdf_hash = hashlib.sha256(note.with_suffix(".pdf").read_bytes()).hexdigest()
    calls = fake.calls
    result = service.apply_review(job["id"], edits, pdf_hash=pdf_hash)
    assert result["status"] == "complete"
    assert fake.calls == calls and result["usage"] == []
    output = note.read_text(encoding="utf-8")
    assert "**目的**" in output and "**方法**" in output
    abstract_output = output.split("## Abstract")[1].split("## 本文")[0]
    assert abstract_output.count("[!quote]- 英語原文") == 1
    assert f"^tr-{last.id}" in output
    assert "追記メモ" in output and "[PDF](paper.pdf)" in output
    assert output.count(BEGIN) == output.count(END) == 1
    assert result["summary"] == job["summary"]
    assert (service._job_path(result["id"]).parent / "before.md").read_text(
        encoding="utf-8"
    ) == original
    assert (
        service.apply_review(job["id"], edits, pdf_hash=pdf_hash)["id"] == result["id"]
    )
    assert note.read_text(encoding="utf-8") == output


def test_review_checks_pdf_and_manual_edits(tmp_path):
    service, note, _, job, doc = prepared(tmp_path)
    with pytest.raises(TranslationFailure, match="conflict"):
        service.apply_review(job["id"], [], pdf_hash="not-the-pdf")
    pdf_hash = hashlib.sha256(note.with_suffix(".pdf").read_bytes()).hexdigest()
    changed = note.read_text(encoding="utf-8").replace(BEGIN, BEGIN + "手編集")
    note.write_text(changed, encoding="utf-8")
    with pytest.raises(TranslationFailure, match="conflict"):
        service.apply_review(job["id"], [], pdf_hash=pdf_hash)
    assert note.read_text(encoding="utf-8") == changed


def test_review_retains_specific_warning_reason(tmp_path):
    service, note, _, job, doc = prepared(tmp_path)
    unit = doc.body[-1].units[0]
    reason = "原本にもこの語がありますが、定義が明記されていません。"
    edit = dict(
        id=unit.id,
        source_hash=source_digest(unit.source),
        pages=[1],
        evidence="原本を照合",
        ja="予備的な結果である。",
        needs_review=True,
        review_message=reason,
    )
    result = service.apply_review(
        job["id"],
        [edit],
        pdf_hash=hashlib.sha256(note.with_suffix(".pdf").read_bytes()).hexdigest(),
    )
    assert result["status"] == "complete"
    assert "> " + reason in note.read_text(encoding="utf-8")


def test_review_rejects_invented_number_or_wrong_source():
    unit = parse_body("Six patients at 130 Hz, p &lt; 0.05.")[0].units[0]
    assert (
        unit.restore(mask_reviewed_text(unit, "六人、130 Hz、p < 0.05。"))
        == "六人、130 Hz、p < 0.05。"
    )
    with pytest.raises(InvalidTranslation):
        mask_reviewed_text(unit, "六人、140 Hz、p < 0.05。")
    doc = organize("A statement.", {"title": "Test"})
    with pytest.raises(InvalidTranslation, match="review_source_changed"):
        apply_source_reviews(
            doc, [dict(id=doc.body[0].units[0].id, source_hash="wrong")]
        )


