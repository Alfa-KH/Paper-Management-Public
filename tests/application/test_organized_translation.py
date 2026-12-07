from __future__ import annotations

import re

import pytest

from src.adapters.openai_translation import TranslationFailure
from src.application.bilingual_document import (
    BEGIN,
    END,
    InvalidTranslation,
    parse_body,
)
from src.application.organized_document import (
    organize,
    render_organized,
    validate_summary,
)
from src.application.translation_layout import figure_labels, read_layout, save_layout
from src.application.translation_service import TranslationService
from tests.application.test_translation import HEADER, TAIL, FakeTranslator

ARTICLE = """## Test

Jane Smith, PhD; John Doe, MD

Journal of Testing 2020;3:1-6. doi:10.123/test

## Abstract Objectives

Study the intervention in 6 patients.

## Methods

Observe patients for 8 hours.

## Results

There was an improvement of 30%.

## Conclusions

Results are preliminary.

## Classification of evidence

Class IV evidence.

*These authors equally contributed to this work.

From the Department of Neurology, Example University.

Go to Journal.org for full disclosures.

The Article Processing Charge was funded by Example.

This is an open access article distributed under a license.

## Correspondence

Prof. Smith smith@example.org

## Glossary

DBS = deep brain stimulation.

Treatment may help patients. This study investigated feasibility.

## Methods

We studied 6 patients. Peak dose 1 was evaluated.

## Results

The voltage was lower at the end peak dose1

Figure 2. Treatment results.

![Figure 2](test.assets/figure-2.png)

dose1

dose2

(A) Changes in the treatment response.

(normalized voltage 0.67 vs 0.38, p = 0.046). No adverse events.

## Discussion

This was an open-label study and long-term results remain unknown.

## Study funding

Funded by a research grant.

## Disclosure

Smith holds shares in Example Inc.

## References

1. Smith. Original English title. 2020.

## Test

Jane Smith, PhD; John Doe, MD

Cite as: Journal of Testing 2020;3:1-6. doi:10.123/test

## Study question

Is the treatment feasible?
"""


def prov(page=2, left=130, top=413, right=155, bottom=403, span=(0, 5)):
    return {
        "page_no": page,
        "bbox": {
            "l": left,
            "t": top,
            "r": right,
            "b": bottom,
            "coord_origin": "BOTTOMLEFT",
        },
        "charspan": list(span),
    }


def layout():
    sentence = "The voltage was lower at the end peak dose1"
    return {
        "texts": [
            {
                "text": sentence,
                "label": "text",
                "prov": [
                    prov(1, span=(0, len(sentence) - 6)),
                    prov(span=(len(sentence) - 5, len(sentence))),
                ],
            },
            {"text": "dose1", "label": "text", "prov": [prov()]},
            {"text": "dose2", "label": "text", "prov": [prov(left=170, right=195)]},
            {"text": "Figure 2. Caption", "label": "caption", "prov": [prov()]},
            {
                "text": "Real text",
                "label": "text",
                "prov": [prov(left=600, right=650, span=(0, 9))],
            },
        ],
        "pictures": [{"prov": [prov(left=50, right=540, top=715, bottom=406)]}],
    }


def translated(doc):
    fake = FakeTranslator()
    units = [u for b in doc.blocks for u in b.units]
    result, _ = fake.translate([{"id": u.id, "text": u.text} for u in units], [], "")
    summary, _ = fake.summarize(doc.summary_sources())
    return {u["id"]: u for u in result["units"]}, summary


def test_sections_bibliography_abstract_and_publisher_digest():
    doc = organize(ARTICLE, {"title": "Test"}, layout())
    assert "Jane Smith" in doc.authors and "Journal of Testing" in doc.journal
    sent = "\n".join(u.source for b in doc.blocks for u in b.units)
    assert "Jane Smith" not in sent and "doi:10.123/test" not in sent
    assert "equally contributed" not in sent and "smith@example" not in sent
    assert len(doc.abstract.units) == 1
    assert "Class IV evidence" in doc.abstract.units[0].source
    assert {
        "用語集",
        "資金提供",
        "利益相反",
        "参考文献",
        "雑誌掲載の短縮版",
    } <= doc.other.keys()
    assert "1. Smith." not in sent
    assert "Is the treatment feasible?" not in str(doc.summary_sources())
    trans, summary = translated(doc)
    output = render_organized(doc, trans, summary)
    assert (
        output.index("AI生成要約")
        < output.index("## Abstract")
        < output.index("## 本文")
        < output.index("## その他")
    )
    abstract = output.split("## Abstract", 1)[1].split("## 本文", 1)[0]
    assert abstract.count("[!quote]- 英語原文") == 1
    old = parse_body(ARTICLE)
    for b in old:
        if b.source == "Class IV evidence.":
            assert f"^tr-{b.id}" in abstract
    assert "equally contributed" not in output
    assert output.count("![Figure 2]") == 1


def test_geometry_removes_only_verified_label_spans_and_rejoins_body():
    doc = organize(ARTICLE, {"title": "Test"}, layout())
    assert len(figure_labels(layout())) == 3
    assert len([e for e in doc.exclusions if e["reason"] == "figure_axis_label"]) == 2
    assert any(c["reason"] == "page_continuation" for c in doc.corrections)
    assert not any(b.source in ("dose1", "dose2") for b in doc.body)
    combined = next(b for b in doc.body if b.source.startswith("The voltage"))
    assert "end peak (normalized" in combined.source
    assert "Peak dose 1 was evaluated." in str(doc.summary_sources())
    assert "[Figure 2]" in str([b.source for b in doc.body])
    trans, summary = translated(doc)
    output = render_organized(doc, trans, summary)
    continuation = next(
        b for b in parse_body(ARTICLE) if b.source.startswith("(normalized")
    )
    assert f"^tr-{continuation.id}" in output


def test_no_geometry_means_no_speculative_word_deletion():
    doc = organize(ARTICLE, {"title": "Test"})
    assert any(b.source == "dose1" for b in doc.body)
    assert not doc.corrections


def test_layout_cache_invalidated_when_pdf_changes(tmp_path):
    note = tmp_path / "library" / "A" / "test.md"
    note.parent.mkdir(parents=True)
    pdf = note.with_suffix(".pdf")
    pdf.write_bytes(b"first PDF")
    save_layout(note, layout(), pdf)
    assert read_layout(note)["pictures"]
    assert not list(note.parent.glob("*.json"))
    pdf.write_bytes(b"new PDF")
    assert read_layout(note) == {}


def legacy(tmp_path):
    note = tmp_path / "library" / "A" / "paper.md"
    note.parent.mkdir(parents=True)
    note.write_text(HEADER + ARTICLE + TAIL, encoding="utf-8")
    fake = FakeTranslator()
    service = TranslationService(note.parent.parent, "test", translator=fake)
    job_id = service.enqueue(note, "test")
    # A genuine v1 persisted job, not a v2 run disguised as one.
    job = service._read(job_id)
    job.pop("format_version")
    service._save(job)
    assert service.run(job_id)["status"] == "complete"
    return service, note, fake, job_id


def test_revision_reuses_translation_preserves_notes_anchors_and_is_idempotent(
    tmp_path,
):
    service, note, fake, job_id = legacy(tmp_path)
    before = note.read_text(encoding="utf-8") + "\n追加したメモ\n"
    note.write_text(before, encoding="utf-8")
    sent = []
    translate = fake.translate
    fake.translate = lambda units, *args: (
        sent.extend(u["id"] for u in units) or translate(units, *args)
    )
    revised = service.revise(job_id)
    assert revised["status"] == "complete"
    assert sent == ["abstract-v2"]
    assert revised["parent_job"] == job_id
    assert (service._job_path(revised["id"]).parent / "before.md").read_text(
        encoding="utf-8"
    ) == before
    output = note.read_text(encoding="utf-8")
    assert output.count(BEGIN) == output.count(END) == 1
    assert "追加したメモ" in output and "[[Other]]" in output
    anchors = re.findall(r"^(?:> )*\^tr-[\w-]+$", output, re.M)
    assert len(anchors) == len(set(anchors))
    calls = fake.calls
    assert service.revise(job_id)["id"] == revised["id"]
    assert fake.calls == calls
    assert service.run(job_id)["status"] == "complete"
    assert note.read_text(encoding="utf-8") == output


def test_revision_stops_if_generated_region_was_hand_edited(tmp_path):
    service, note, _, job_id = legacy(tmp_path)
    changed = note.read_text(encoding="utf-8").replace(BEGIN, BEGIN + "\n手編集")
    note.write_text(changed, encoding="utf-8")
    with pytest.raises(TranslationFailure, match="conflict"):
        service.revise(job_id)
    assert note.read_text(encoding="utf-8") == changed


def test_revision_stops_on_edit_during_summary_and_preserves_cached_result(tmp_path):
    service, note, fake, job_id = legacy(tmp_path)
    before = note.read_text(encoding="utf-8")
    summarize = fake.summarize

    def edit(blocks):
        note.write_text(before + "手編集", encoding="utf-8")
        return summarize(blocks)

    fake.summarize = edit
    revised = service.revise(job_id)
    assert revised["status"] == "conflict"
    assert revised["summary"]
    assert note.read_text(encoding="utf-8").endswith("手編集")


def test_revision_resumes_after_summary_failure_without_retranslation(tmp_path):
    service, note, fake, job_id = legacy(tmp_path)
    before = note.read_text(encoding="utf-8")
    summarize = fake.summarize
    fake.summarize = lambda _: (_ for _ in ()).throw(
        TranslationFailure("connection_failed")
    )
    failed = service.revise(job_id)
    assert failed["status"] == "blocked"
    assert note.read_text(encoding="utf-8") == before
    calls = fake.calls
    fake.summarize = summarize
    assert service.revise(job_id)["status"] == "complete"
    assert fake.calls == calls


def test_summary_invalid_source_rejected():
    doc = organize(ARTICLE, {"title": "Test"})
    _, summary = translated(doc)
    summary["purpose"][0]["source_blocks"] = ["not-a-source"]
    with pytest.raises(InvalidTranslation, match="invalid_summary_source"):
        validate_summary(summary, doc.summary_sources())


def test_cli_revise_and_run_do_not_repeat_paid_generation(tmp_path, monkeypatch):
    from src.translation_cli import main

    service, note, fake, job_id = legacy(tmp_path)
    monkeypatch.setattr(
        "src.translation_cli.load_settings",
        lambda _: {"paths": {"library_root": str(service.library_root)}},
    )
    monkeypatch.setattr("src.translation_cli.api_key_available", lambda: True)
    monkeypatch.setattr(
        "src.translation_cli.TranslationService", lambda *a, **kw: service
    )
    assert main(["revise", "--job", job_id]) == 0
    count = fake.calls
    assert main(["run", "--note", str(note)]) == 0
    assert main(["revise", "--note", str(note)]) == 0
    assert fake.calls == count


def test_repeated_methods_heading_ends_abstract():
    doc = organize(
        "## Abstract\n\nPurpose.\n\n## Methods\n\nAbstract methods.\n\n## Results\n\nAbstract results.\n\n## Methods\n\nActual body methods.",
        {"title": "Test"},
    )
    assert "Actual body" not in doc.abstract.source
    assert any("Actual body" in b.source for b in doc.body)


def test_unclassified_front_prose_is_preserved_and_flagged():
    doc = organize(
        "## Test\n\nAn ambiguous introductory statement.\n\n## Abstract\n\nAn abstract.\n\n## Introduction\n\nBody.",
        {"title": "Test"},
    )
    assert "未分類（要確認）" in doc.other
    assert doc.other["未分類（要確認）"][0].source.startswith("An ambiguous")
