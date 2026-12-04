"""Docling conversion. Network use is limited to model downloads, never PDF upload."""

from __future__ import annotations

import gc
import os
import re
from importlib.metadata import version
from pathlib import Path

from .segmentation import SEGMENTATION_VERSION, build_clauses
from .storage import digest, file_hash, read_json, utc_now, write_json, write_jsonl, write_text


RECOVERY_PROFILE = "pypdfium2_low_memory_v1"


def _messages(result) -> list[str]:
    return [str(getattr(error, "error_message", error)) for error in getattr(result, "errors", [])]


def _status(result) -> str:
    return getattr(result.status, "value", str(result.status))


def _has_allocation_failure(error) -> bool:
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, MemoryError) or "std::bad_alloc" in str(error):
            return True
        error = getattr(error, "__cause__", None) or getattr(error, "__context__", None)
    return False


def _check_page_coverage(result, pages):
    page_count = result.input.page_count
    first, last = pages if pages else (1, page_count)
    expected = set(range(first, min(last, page_count) + 1))
    actual = {page.page_no for page in result.pages}
    if actual != expected:
        raise RuntimeError("Docling did not return the complete requested page range. No partial document was saved.")


def _prefer_pdfium() -> bool:
    # Older native parsers over-reserve cell memory on Windows. Keep the
    # installed environment unchanged and use Docling's supported PDF backend.
    parser_version = tuple(int(n) for n in re.findall(r"\d+", version("docling-parse"))[:2])
    return os.name == "nt" and parser_version < (7, 12)


def _convert_pdfium(pdf, options, pages, reason):
    from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
    from docling.datamodel.base_models import InputFormat
    from docling.document_converter import DocumentConverter, PdfFormatOption
    recovery_options = options.model_copy(update={"layout_batch_size": 1, "table_batch_size": 1,
                                                 "ocr_batch_size": 1, "queue_max_size": 4})
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(
        pipeline_options=recovery_options, backend=PyPdfiumDocumentBackend)})
    result = converter.convert(pdf, raises_on_error=False, **({"page_range": pages} if pages else {}))
    if _status(result) != "success" or _messages(result):
        details = "; ".join(_messages(result))
        raise RuntimeError("Docling's alternative PDF backend also failed: " + (_status(result) + ": " + details)
                           + ". No partial document was saved.")
    _check_page_coverage(result, pages)
    return result, {"backend": "pypdfium2", "recovered": reason == "std::bad_alloc", "reason": reason,
                    "profile": RECOVERY_PROFILE, "native_parser_version": version("docling-parse")}


def _convert_with_recovery(pdf: Path, options, pages=None, *, prefer_pdfium=False):
    """Avoid affected Windows parsers; retry native allocation failures elsewhere."""
    from docling.backend.docling_parse_backend import DoclingParseDocumentBackend
    from docling.datamodel.base_models import InputFormat
    from docling.document_converter import DocumentConverter, PdfFormatOption
    if prefer_pdfium:
        print("Using Docling's PyPDFium backend with smaller batches to avoid the installed native parser's allocation failure.", flush=True)
        return _convert_pdfium(pdf, options, pages, "legacy_native_parser_memory_guard")
    kwargs = {"raises_on_error": False, **({"page_range": pages} if pages else {})}
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(
        pipeline_options=options, backend=DoclingParseDocumentBackend)})
    failure = None
    try:
        result = converter.convert(pdf, **kwargs)
        messages = _messages(result)
        if _status(result) == "success" and not messages:
            _check_page_coverage(result, pages)
            return result, {"backend": "docling_parse", "recovered": False}
        failure = RuntimeError("; ".join(messages) or "Docling conversion status: " + _status(result))
    except Exception as exc:
        if not _has_allocation_failure(exc):
            raise
        failure = exc
    if not _has_allocation_failure(failure):
        raise RuntimeError(f"Docling conversion failed: {failure}. No partial document was saved.") from failure
    print("Docling's native parser encountered std::bad_alloc. Retrying the complete requested page range with the PyPDFium backend and smaller batches.", flush=True)
    if "result" in locals():
        del result
    del converter
    failure = None
    gc.collect()
    return _convert_pdfium(pdf, options, pages, "std::bad_alloc")


def prepare_pdf(pdf: Path, out: Path, *, device: str = "auto", pages: tuple[int, int] | None = None,
                ocr: bool = False, force: bool = False, cache_dir: Path = Path(".cache/docling")) -> dict:
    if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
        raise ValueError(f"PDF not found: {pdf}")
    source_hash = file_hash(pdf)
    config = {"source_sha256": source_hash, "docling_version": version("docling"), "device": device,
              "pages": list(pages) if pages else None, "ocr": ocr, "segmentation_version": SEGMENTATION_VERSION}
    fingerprint = digest(config)
    manifest_path = out / "manifest.json"
    expected = ["document.json", "document.md", "blocks.jsonl", "clauses.jsonl", "coverage.json"]
    if manifest_path.exists() and not force:
        saved = read_json(manifest_path)
        cached_config = dict(config)
        if saved.get("config", {}).get("recovery_profile") == RECOVERY_PROFILE:
            cached_config["recovery_profile"] = RECOVERY_PROFILE
        if saved.get("fingerprint") != digest(cached_config):
            raise ValueError("Prepared output uses different input/settings. Choose a new --out or use --force.")
        if all((out / name).is_file() and file_hash(out / name) == saved.get("artifact_hashes", {}).get(name) for name in expected):
            return saved
        raise ValueError("Prepared artifacts are incomplete or modified. Re-run prepare with --force.")

    cache_dir = cache_dir.resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(cache_dir / "huggingface"))
    os.environ.setdefault("TORCH_HOME", str(cache_dir / "torch"))
    os.environ.setdefault("EASYOCR_MODULE_PATH", str(cache_dir / "easyocr"))
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.utils.model_downloader import download_models
    from docling_core.types.doc import ContentLayer

    artifacts = download_models(
        output_dir=cache_dir / "models", progress=True,
        with_code_formula=False, with_picture_classifier=False, with_rapidocr=ocr,
    )
    options = PdfPipelineOptions(
        artifacts_path=artifacts, do_ocr=ocr, do_table_structure=True,
        accelerator_options=AcceleratorOptions(device=device),
        enable_remote_services=False, allow_external_plugins=False,
    )
    result, conversion = _convert_with_recovery(pdf, options, pages, prefer_pdfium=_prefer_pdfium())
    if conversion.get("profile"):
        config["recovery_profile"] = RECOVERY_PROFILE
        fingerprint = digest(config)
    document = result.document
    out.mkdir(parents=True, exist_ok=True)
    document.save_as_json(out / "document.json")
    write_text(out / "document.md", document.export_to_markdown())
    blocks = []
    for item, _level in document.iterate_items(included_content_layers={ContentLayer.BODY, ContentLayer.FURNITURE}):
        label = getattr(item.label, "value", str(item.label))
        text = item.export_to_markdown(doc=document) if label == "table" else getattr(item, "text", "")
        if not text or not text.strip():
            continue
        provenance = [
            {"pdf_page": p.page_no, "bbox": p.bbox.model_dump(mode="json"), "docling_charspan": list(p.charspan)}
            for p in getattr(item, "prov", [])
        ]
        blocks.append({"block_id": item.self_ref, "label": label, "text": text, "provenance": provenance})
    write_jsonl(out / "blocks.jsonl", blocks)
    clauses, coverage = build_clauses(blocks, source_hash[:16])
    write_jsonl(out / "clauses.jsonl", clauses)
    write_json(out / "coverage.json", coverage)
    manifest = {
        "schema_version": 1, "created_at": utc_now(), "source_path": str(pdf.resolve()),
        "document_id": source_hash[:16], "fingerprint": fingerprint, "config": config,
        "pdf_pages_converted": sorted({p["pdf_page"] for b in blocks for p in b["provenance"]}),
        "conversion": conversion,
        "block_count": len(blocks), "clause_count": len(clauses),
        "machine_translated_marker_detected": any("machine translated by google" in " ".join(t.text.lower().split()) for t in document.texts),
        "translation_warning": "Validate wording against an authoritative edition before relying on obligations.",
        "artifact_hashes": {name: file_hash(out / name) for name in expected},
    }
    write_json(manifest_path, manifest)
    return manifest
