"""Workspace metadata and read-only projections of canonical pipeline outputs."""
from __future__ import annotations

import json
import threading
import uuid
from collections import Counter
from pathlib import Path
from requirements_extraction_pipeline.json_export import passed_checks
from requirements_extraction_pipeline.storage import file_hash, read_json, utc_now, write_json


class JsonCache:
    def __init__(self):
        self.lock, self.cache = threading.RLock(), {}

    def read(self, path, default=None):
        path = Path(path)
        try:
            stat = path.stat()
        except FileNotFoundError:
            return default
        key = str(path.resolve())
        signature = stat.st_mtime_ns, stat.st_size
        with self.lock:
            if key not in self.cache or self.cache[key][0] != signature:
                self.cache[key] = signature, read_json(path)
            return self.cache[key][1]


class Workspace:
    def __init__(self, root, data):
        self.root, self.data = Path(root).resolve(), Path(data).resolve()
        if not self.data.is_relative_to(self.root):
            raise ValueError("Web workspace must be inside the pipeline project.")
        self.data.mkdir(parents=True, exist_ok=True)
        self.path = self.data / "workspace.json"
        self.lock, self.cache = threading.RLock(), JsonCache()
        if not self.path.exists():
            projects = []
            base = self.root / "runs/iatf"
            manifest = self.cache.read(base / "prepared/manifest.json", {})
            if manifest:
                pdf = Path(manifest.get("source_path", ""))
                state = self.cache.read(base / "monitoring/monitor.json", {})
                expected = manifest.get("config", {}).get("source_sha256")
                if (not pdf.is_file() or expected and file_hash(pdf) != expected) and state:
                    snapshot = self.cache.read(state["baseline_snapshot"], {})
                    pdf = Path(snapshot.get("archived_source_path", ""))
                if pdf.is_file() and pdf.resolve().is_relative_to(self.root) and (not expected or file_hash(pdf) == expected):
                    project = self._project("iatf", "IATF 16949:2016", pdf, base, imported=True)
                    project.update(extraction=str(base / "few-shot-extraction"), device="cuda", iatf_examples=True)
                    project["incoming"] = state.get("incoming", str(self.root / "source/iatf-updates"))
                    projects.append(project)
            write_json(self.path, {"schema_version": 1, "projects": projects})

    def _project(self, identifier, name, pdf, base, imported=False):
        return {"id": identifier, "name": name, "filename": pdf.name, "created_at": utc_now(), "imported": imported,
                "pdf": str(pdf.resolve()), "prepared": str(base / "prepared"), "extraction": str(base / "extraction"),
                "less": str(base / "less-formalization"), "monitoring": str(base / "monitoring"),
                "incoming": str(base / "updates"), "device": "auto", "ocr": False, "iatf_examples": False}

    def projects(self):
        with self.lock:
            return read_json(self.path)["projects"]

    def get(self, identifier):
        project = next((p for p in self.projects() if p["id"] == identifier), None)
        if project is None:
            raise KeyError("Document not found.")
        for name in ("pdf", "prepared", "extraction", "less", "monitoring", "incoming"):
            if not Path(project[name]).resolve().is_relative_to(self.root):
                raise ValueError("Document path is outside the workspace.")
        return project

    def add(self, pdf, name, *, ocr=False, iatf_examples=False, identifier=None, filename=None):
        with self.lock:
            identifier = identifier or uuid.uuid4().hex[:16]
            base = self.data / "documents" / identifier
            project = self._project(identifier, name, pdf, base)
            project.update(ocr=ocr, iatf_examples=iatf_examples, filename=filename or pdf.name)
            data = read_json(self.path)
            data["projects"].append(project)
            write_json(self.path, data)
            return project

    def candidates(self, project):
        return self.cache.read(Path(project["extraction"]) / "candidates.json", {}).get("candidates", [])

    def candidate_summary(self, project):
        records = self.candidates(project)
        passed = sum(passed_checks(r) for r in records)
        return {"total": len(records), "passed": passed, "flagged": len(records) - passed,
                "categories": dict(Counter(r["classification"]["category"] for r in records))}

    def less_records(self, project):
        output = self.cache.read(Path(project["less"]) / "formalized_requirements.json", {}).get("requirements", [])
        converted = {item["requirement_id"]: item for item in output}
        rows = []
        for record in self.candidates(project):
            item = converted.get(record["requirement_id"])
            classification = record["classification"]
            issues, unresolved = [], []
            if not passed_checks(record):
                status = "skipped_validation"
                issues = [r["reason"] for r in record["review"].get("failure_reasons", [])] or record["review"].get("validation_errors", []) or ["Automated extraction checks did not pass."]
            elif classification.get("category") not in {"binding_obligation", "prohibition"} or classification.get("extraction_class") != "requirement":
                status = "skipped_modality"
                issues = ["The supplied LESS grammar supports binding obligations and prohibitions. This modality is preserved in the extraction register."]
            elif item:
                status = "converted" if item.get("included_in_ess") is True else "needs_review"
                issues, unresolved = item.get("validation_errors", []), item.get("unresolved", [])
            else:
                status = "pending"
            rows.append({"requirement_id": record["requirement_id"], "text": record["text"],
                         "clause_id": record["source"]["clause_id"], "category": classification["category"],
                         "status": status, "less": item.get("less", "") if item else "", "issues": issues,
                         "unresolved": unresolved, "pdf_pages": record["source"].get("pdf_pages", [])})
        return rows

    def less_summary(self, project):
        counts = Counter(row["status"] for row in self.less_records(project))
        return {key: counts[key] for key in ("converted", "needs_review", "skipped_validation", "skipped_modality", "pending")}

    def monitoring(self, project, job=None):
        folder = Path(project["monitoring"])
        state = self.cache.read(folder / "monitor.json", {})
        history = []
        for check in reversed(state.get("checks", [])):
            path = Path(check["report"]).resolve()
            if not path.is_relative_to(folder.resolve()):
                continue
            report = self.cache.read(path, {})
            if not report:
                continue
            history.append({"checked_at": check["checked_at"], "baseline_check": check.get("baseline_check", False),
                            "version": report["current"]["version"], "summary": report["summary"],
                            "base_url": f'/files/{project["id"]}/monitoring/' + path.parent.relative_to(folder.resolve()).as_posix()})
        status = "running" if job and job["action"] == "monitor" and job["status"] == "running" else "stopping" if job and job["action"] == "monitor" and job["status"] == "stopping" else "stopped"
        external_busy = status == "stopped" and (folder / ".monitor.lock").exists()
        return {"initialized": bool(state), "status": status, "external_scan_active": external_busy,
                "scan_in_progress": (folder / ".monitor.lock").exists(), "last_scan": state.get("last_scan"),
                "last_check_at": state.get("last_check_at"), "history": history,
                "incoming": str(self.incoming(project))}

    def incoming(self, project):
        state = self.cache.read(Path(project["monitoring"]) / "monitor.json", {})
        path = Path(state.get("incoming", project["incoming"])).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Updates folder is outside the workspace.")
        return path

    def summary(self, project, job=None):
        manifest = self.cache.read(Path(project["prepared"]) / "manifest.json", {})
        extraction = self.cache.read(Path(project["extraction"]) / "run.json", {})
        less_run = self.cache.read(Path(project["less"]) / "run.json", {})
        return {"id": project["id"], "name": project["name"], "filename": project["filename"],
                "created_at": project["created_at"], "imported": project["imported"],
                "source_url": f'/files/{project["id"]}/source.pdf',
                "prepared": bool(manifest), "clause_count": manifest.get("clause_count", 0),
                "ocr": project["ocr"], "iatf_examples": project["iatf_examples"],
                "completed_clauses": extraction.get("completed_clauses", 0),
                "less_completed": less_run.get("completed_requirements", 0), "less_planned": less_run.get("planned_requirements", 0),
                "extraction_status": extraction.get("status"), "selected_clauses": extraction.get("planned_clauses", 0),
                "candidates": self.candidate_summary(project), "less": self.less_summary(project),
                "less_status": less_run.get("status"), "job": job,
                "monitoring": self.monitoring(project, job)}
