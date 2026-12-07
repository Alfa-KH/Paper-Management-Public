"""Explicit pilot/retry commands. Automatic translation stays disabled by default."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import frontmatter

from src.adapters.openai_translation import TranslationFailure
from src.application.bilingual_document import BEGIN
from src.application.translation_service import REASONS, TranslationService
from src.application.translation_wiki import create_wiki_preview
from src.config.settings import load_settings
from src.config.translation import TranslationSettings, api_key_available

PILOT_DOI = "10.1212/wnl.0000000000005121"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Obsidian対訳: prepare はAPIを使わず、run は1本だけ処理します。"
    )
    parser.add_argument(
        "command", choices=("prepare", "run", "retry", "status", "wiki", "revise")
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--note", type=Path, help="省略時は Arlotti et al. 2018")
    parser.add_argument("--job", help="retry/wiki のジョブID")
    parser.add_argument(
        "--wiki", action="store_true", help="対訳後に adaptive DBS のWiki見本を作成"
    )
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
        options = TranslationSettings.from_settings(settings)
        library = Path(settings["paths"]["library_root"])
        service = TranslationService(
            library,
            options.model,
            on_progress=lambda message: print(message, flush=True),
        )
        if args.command == "status":
            for job in service.jobs():
                print(
                    json.dumps(
                        {
                            k: job[k]
                            for k in ("id", "status", "reason", "model", "usage")
                        },
                        ensure_ascii=False,
                    )
                )
            return 0
        if args.command != "prepare" and not api_key_available():
            print(REASONS["missing_api_key"])
            return 2
        if args.command in ("retry", "wiki") or (args.command == "revise" and args.job):
            if not args.job:
                parser.error("--job が必要です")
            job_id = args.job
        else:
            note = args.note
            if note is None:
                for path in library.glob("*/*.md"):
                    if str(frontmatter.load(path).get("paper_id", "")) == PILOT_DOI:
                        note = path
                        break
            if note is None:
                print("対象論文が見つかりません。--note で指定してください。")
                return 2
            if BEGIN in note.read_text(encoding="utf-8"):
                matches = [
                    j
                    for j in service.jobs()
                    if service._note(j["note"]) == note.resolve()
                ]
                if not matches:
                    print("対訳済みノートの生成履歴が見つかりません。")
                    return 2
                job_id = max(matches, key=lambda j: j["created_at"])["id"]
            else:
                paper_id = str(frontmatter.load(note).get("paper_id", ""))
                job_id = service.enqueue(note, paper_id)
        if args.command == "prepare":
            print(f"準備完了（API未使用）: {job_id}")
            return 0
        if args.command != "wiki":
            print("対訳処理を開始します。完了済みの項目は再利用します。", flush=True)
            job = (
                service.revise(job_id)
                if args.command == "revise"
                else service.run(job_id, retry=args.command in ("run", "retry"))
            )
            job_id = job["id"]
            print(f"{job['status']}: {job_id}", flush=True)
            if job["status"] != "complete":
                print(REASONS.get(job["reason"], "他の処理が実行中です。"))
                return 2
        if args.wiki or args.command == "wiki":
            print("Wiki見本を作成しています…", flush=True)
            print(f"Wiki: {create_wiki_preview(service, job_id)}")
        return 0
    except TranslationFailure as exc:
        print(
            REASONS.get(
                exc.code,
                "Wikiまたは翻訳を完了できませんでした。原文を確認してください。",
            )
        )
        return 2
    except Exception:
        # Never expose raw request/SDK/config contents, including credentials.
        print(
            "処理を完了できませんでした。設定・対象ノート・生成履歴を確認してください。"
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
