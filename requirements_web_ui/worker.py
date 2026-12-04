"""Thin subprocess adapter; the core pipeline implementations remain unchanged."""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path


def parent_alive(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 0x00000102
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def run(payload):
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env", override=False)
    project, action, options = payload["project"], payload["action"], payload.get("options", {})
    paths = {key: Path(project[key]) for key in ("pdf", "prepared", "extraction", "less", "monitoring", "incoming")}
    if action == "prepare":
        from requirements_extraction_pipeline.conversion import prepare_pdf
        result = prepare_pdf(paths["pdf"], paths["prepared"], device=project.get("device", "auto"),
                             ocr=project.get("ocr", False))
    elif action == "extract":
        from requirements_extraction_pipeline.extraction import run_extraction
        from requirements_extraction_pipeline.settings import ExtractionSettings
        settings = ExtractionSettings.from_environment(few_shot_profile="config/few_shot_examples.json" if project.get("iatf_examples") else "")
        result = run_extraction(paths["prepared"], paths["extraction"], settings)
    elif action == "less":
        from requirements_formalization_using_LESS.workflow import run_formalization
        result = run_formalization(paths["extraction"] / "candidates.json", paths["less"])
    elif action == "monitor":
        from requirements_monitoring_pipeline.workflow import initialize, scan
        stop, signal = threading.Event(), Path(payload["stop_file"])
        def watch_stop():
            while not stop.wait(0.25):
                if signal.exists() or not parent_alive(payload["parent_pid"]):
                    stop.set()
        threading.Thread(target=watch_stop, daemon=True).start()
        if not (paths["monitoring"] / "monitor.json").exists():
            print("Initializing the fixed baseline from the selected document.", flush=True)
            initialize(paths["prepared"], paths["extraction"] / "candidates.json", paths["monitoring"], workbook=None,
                       incoming=paths["incoming"], version=project["name"])
        print("Monitoring started. Stop requests wait for the current scan to finish.", flush=True)
        while not stop.is_set():
            result = scan(paths["monitoring"], device=project.get("device", "auto"))
            print(json.dumps({k: v for k, v in result.items() if k != "results"}, ensure_ascii=False), flush=True)
            if stop.wait(options.get("interval", 60)):
                break
        print("Monitoring stopped cleanly.", flush=True)
        return {"status": "stopped"}
    else:
        raise ValueError("Unknown pipeline action.")
    public = {k: v for k, v in result.items() if k not in {"config", "execution", "artifact_hashes", "processing_scope"}}
    print(json.dumps(public, ensure_ascii=False), flush=True)
    return result


def main():
    from .jobs import redact
    try:
        result = run(json.load(sys.stdin))
        return 1 if result.get("status") == "failed" else 0
    except (ValueError, OSError, RuntimeError) as exc:
        print("Task failed: " + redact(str(exc)), flush=True)
        return 1
    except Exception as exc:
        print(f"Task failed ({type(exc).__name__}). Review the saved run and input settings before retrying.", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
