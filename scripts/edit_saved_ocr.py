"""Local OCR editor worker; never starts a server or loads OCR models."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.ocr_edit import prepare_or_save

if __name__ == "__main__":
    try:
        request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        from app.services.translation_layout import synchronize
        if request.get("operation") == "retranslate":
            ocr = Path(request["ocr"])
            manifest = json.loads((ocr/"manifest.json").read_text(encoding="utf-8"))
            previous = Path(request["translation"])
            pair = json.loads((previous/"manifest.json").read_text(encoding="utf-8"))
            tables_only = request.get("tables_only") is True
            if tables_only:
                from app.services.table_translation import needs_translation
                source = json.loads((ocr/"source.json").read_text(encoding="utf-8"))
                expected = {b["id"] for b in source["blocks"] if needs_translation(b)}
                valid = (pair.get("ocr_revision") == request["revision"] and pair.get("complete")
                         and not pair.get("pending_blocks") and not pair.get("table_translation") and expected)
            else:
                expected = set(pair.get("pending_blocks", []))
                valid = pair.get("layout_revision") == request["revision"]
            if manifest["source_revision"] != request["revision"] or not valid or expected != set(request["texts"]):
                raise ValueError("原文或译文已更新，请重新打开")
            result = synchronize(previous, ocr, ocr, Path(request["output"]), request["texts"], tables_only=tables_only)
            Path(request["result"]).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            sys.exit(0)
        artifact = prepare_or_save(Path(request["saved"]), Path(request["output"]), Path(request["workspace"]), request)
        translations, warnings = [], []
        for index, entry in enumerate(request.get("translations", [])):
            try:
                synced = synchronize(Path(entry["saved"]), Path(request["saved"]), Path(request["output"]),
                                     Path(request["output"]).parent / f"translation-{index}")
                if synced["changed"]:
                    translations.append({**synced, "language": entry["language"], "attachmentID": entry["attachmentID"]})
            except Exception as error:
                warnings.append(f"{entry.get('language', '')} 译文类别同步未完成：{error}")
        Path(request["result"]).write_text(json.dumps({"artifact": artifact, "translations": translations,
            "warnings": warnings}, ensure_ascii=False), encoding="utf-8")
    except Exception as error:
        Path(request["result"]).write_text(json.dumps({"error": str(error)}, ensure_ascii=False), encoding="utf-8")
        sys.exit(1)
