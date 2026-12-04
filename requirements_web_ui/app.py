"""Loopback-only Flask interface around the unchanged Python pipelines."""
from __future__ import annotations

import atexit
import os
import re
import secrets
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, render_template, request, send_file
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename

from requirements_extraction_pipeline.storage import file_hash
from .data import Workspace
from .jobs import ACTIVE, JobManager, redact


def create_app(root=None, data_dir=None, command_factory=None):
    root = Path(root or Path(__file__).resolve().parent.parent).resolve()
    from dotenv import load_dotenv
    load_dotenv(root / ".env", override=False)
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=128 * 1024 * 1024, JSON_SORT_KEYS=False)
    workspace = Workspace(root, Path(data_dir or root / "runs/web-ui"))
    jobs = JobManager(root, workspace.data, command_factory)
    app.extensions.update(workspace=workspace, jobs=jobs)
    token = secrets.token_urlsafe(32)
    atexit.register(jobs.close)

    @app.before_request
    def local_request():
        host = urlsplit("http://" + request.host).hostname
        if host not in {"127.0.0.1", "localhost", "::1"}:
            abort(403, "This interface is available on this computer only.")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
                abort(403, "Cross-origin actions are not allowed.")
            if not secrets.compare_digest(request.headers.get("X-Workspace-Token", ""), token):
                abort(403, "Reload the page before submitting this action.")

    @app.after_request
    def response_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        inline = " 'unsafe-inline'" if request.path.startswith("/files/") else ""
        response.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'" + inline + "; style-src 'self'" + inline
            + "; img-src 'self' data:; frame-src 'self'; object-src 'self'; base-uri 'none'; frame-ancestors 'self'")
        return response

    @app.errorhandler(HTTPException)
    def http_error(exc):
        return jsonify(error=exc.description), exc.code

    @app.errorhandler(ValueError)
    def value_error(exc):
        return jsonify(error=redact(str(exc))), 409

    @app.errorhandler(KeyError)
    def missing(exc):
        return jsonify(error=str(exc).strip("'")), 404

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/config")
    def config():
        return jsonify(token=token, model=os.getenv("OPENROUTER_MODEL", "qwen/qwen3.7-max"),
                       model_configured=bool(os.getenv("OPENROUTER_API_KEY", "").strip()), max_upload_mb=128)

    def summary(project):
        return workspace.summary(project, jobs.current(project["id"]))

    @app.get("/api/documents")
    def documents():
        return jsonify(documents=[summary(project) for project in workspace.projects()])

    @app.get("/api/documents/<identifier>")
    def document(identifier):
        return jsonify(summary(workspace.get(identifier)))

    def save_pdf(folder):
        uploaded = request.files.get("pdf")
        if uploaded is None or not uploaded.filename:
            abort(400, "Choose a PDF file.")
        name = secure_filename(uploaded.filename) or "document.pdf"
        if Path(name).suffix.lower() != ".pdf":
            abort(400, "Choose a file with a .pdf extension.")
        if not folder.resolve().is_relative_to(root):
            abort(400, "Upload destination is outside the workspace.")
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / (uuid.uuid4().hex + ".upload")
        try:
            uploaded.save(temporary)
            with temporary.open("rb") as stream:
                if b"%PDF-" not in stream.read(1024):
                    abort(400, "This file does not contain a PDF header.")
            try:
                from pypdf import PdfReader
                reader = PdfReader(temporary)
                if reader.is_encrypted and not reader.decrypt(""):
                    abort(400, "Use a PDF that can be opened without a password.")
                if len(reader.pages) < 1:
                    abort(400, "The PDF has no pages.")
            except HTTPException:
                raise
            except Exception:
                abort(400, "The PDF could not be read. Check it opens correctly before uploading.")
            target = folder / (uuid.uuid4().hex[:8] + "_" + name)
            temporary.replace(target)
            return target, name
        finally:
            temporary.unlink(missing_ok=True)

    @app.post("/api/documents")
    def upload():
        identifier = uuid.uuid4().hex[:16]
        folder = workspace.data / "documents" / identifier / "source"
        try:
            pdf, name = save_pdf(folder)
        except Exception:
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
                if not any(folder.parent.iterdir()):
                    folder.parent.rmdir()
            raise
        sha = file_hash(pdf)
        for existing in workspace.projects():
            path = Path(existing["pdf"])
            same_options = all(field not in request.form or (request.form[field] == "true") == existing.get(field, False)
                               for field in ("ocr", "iatf_examples"))
            if path.is_file() and same_options and file_hash(path) == sha:
                pdf.unlink()
                folder.rmdir()
                folder.parent.rmdir()
                return jsonify(document=summary(existing), reused=True), 200
        project = workspace.add(pdf, Path(name).stem.replace("_", " "), identifier=identifier,
                                ocr=request.form.get("ocr") == "true", iatf_examples=request.form.get("iatf_examples") == "true", filename=name)
        return jsonify(document=summary(project), reused=False), 201

    def ready(project, action):
        state = summary(project)
        if action in {"extract", "less", "monitor"} and not state["prepared"]:
            raise ValueError("Ingest the PDF with Docling first.")
        if action in {"less", "monitor"} and not (Path(project["extraction"]) / "candidates.json").is_file():
            raise ValueError("Extract requirements before starting this stage.")
        if action in {"less", "monitor"} and state["extraction_status"] != "complete":
            raise ValueError("Finish or resume extraction before starting this stage.")
        if action in {"extract", "less"} and not os.getenv("OPENROUTER_API_KEY", "").strip():
            raise ValueError("Set OPENROUTER_API_KEY in the local .env file and restart the web app.")
        if action == "less":
            from requirements_formalization_using_LESS.workflow import load_requirements
            _, supported = load_requirements(Path(project["extraction"]) / "candidates.json")
            if not supported:
                raise ValueError("There are no passed binding obligations or prohibitions available for LESS conversion.")
        if action == "monitor" and state["monitoring"]["external_scan_active"]:
            raise ValueError("Another monitoring command is scanning this document. Wait for it to finish.")

    @app.post("/api/documents/<identifier>/jobs")
    def start_job(identifier):
        project = workspace.get(identifier)
        payload = request.get_json(silent=True) or {}
        action = payload.get("action")
        if action not in {"prepare", "extract", "less", "monitor"}:
            abort(400, "Choose a supported pipeline action.")
        ready(project, action)
        options = {}
        if action == "monitor":
            interval = payload.get("interval", 60)
            if type(interval) is not int or not 1 <= interval <= 86400:
                abort(400, "Monitoring interval must be a whole number between 1 and 86400 seconds.")
            options["interval"] = interval
        return jsonify(job=jobs.start(project, action, options)), 202

    @app.post("/api/documents/<identifier>/monitoring/stop")
    def stop_monitor(identifier):
        workspace.get(identifier)
        return jsonify(job=jobs.stop_monitor(identifier)), 202

    @app.post("/api/documents/<identifier>/revisions")
    def upload_revision(identifier):
        project = workspace.get(identifier)
        if not (Path(project["extraction"]) / "candidates.json").is_file():
            raise ValueError("Extract requirements to establish this document as a monitoring baseline first.")
        pdf, name = save_pdf(workspace.incoming(project))
        return jsonify(filename=name, message="Revision added. Start monitoring to compare it."), 201

    def pagination(rows):
        try:
            page, size = max(1, int(request.args.get("page", 1))), int(request.args.get("size", 25))
        except ValueError:
            abort(400, "Invalid page number.")
        size = min(100, max(1, size))
        total = len(rows)
        pages = max(1, (total + size - 1) // size)
        page = min(page, pages)
        return {"items": rows[(page-1)*size:page*size], "page": page, "pages": pages, "total": total}

    @app.get("/api/documents/<identifier>/candidates")
    def candidates(identifier):
        project = workspace.get(identifier)
        records = workspace.candidates(project)
        query, category, review = (request.args.get(key, "").strip().lower() for key in ("q", "category", "review"))
        selected = []
        for record in records:
            passed = record["review"]["passed_automated_checks"] is True
            if category and record["classification"]["category"] != category:
                continue
            if review == "passed" and not passed or review == "flagged" and passed:
                continue
            text = " ".join(str(record.get(k, "")) for k in ("requirement_id", "text")) + " " + record["source"]["clause_id"] + " " + record["source"].get("evidence_text", "")
            if query and query not in text.lower():
                continue
            selected.append(record)
        return jsonify(**pagination(selected), summary=workspace.candidate_summary(project))

    @app.get("/api/documents/<identifier>/less")
    def less(identifier):
        project = workspace.get(identifier)
        rows = workspace.less_records(project)
        query, status = (request.args.get(key, "").strip().lower() for key in ("q", "status"))
        rows = [r for r in rows if (not status or r["status"] == status or status == "unconverted" and r["status"] in {"needs_review", "skipped_validation", "skipped_modality"})
                and (not query or query in (r["requirement_id"] + " " + r["text"] + " " + r["clause_id"] + " " + r["less"]).lower())]
        return jsonify(**pagination(rows), summary=workspace.less_summary(project))

    @app.get("/files/<identifier>/<path:name>")
    def file(identifier, name):
        project = workspace.get(identifier)
        if name == "source.pdf":
            path = Path(project["pdf"])
            manifest = workspace.cache.read(Path(project["prepared"]) / "manifest.json", {})
            expected = manifest.get("config", {}).get("source_sha256")
            if expected and path.is_file() and file_hash(path) != expected:
                raise ValueError("The source PDF changed after ingestion. Restore the matching PDF before opening its evidence links.")
        elif name == "candidates.json":
            path = Path(project["extraction"]) / name
        elif name in {"requirements.ess", "formalized_requirements.json"}:
            path = Path(project["less"]) / name
        elif re.fullmatch(r"monitoring/comparisons/[A-Za-z0-9_-]+/(?:review\.html|changes\.json|changes\.xlsx)", name):
            path = Path(project["monitoring"]) / name.removeprefix("monitoring/")
        elif re.fullmatch(r"monitoring/versions/[0-9a-f]{64}/source\.pdf", name):
            path = Path(project["monitoring"]) / name.removeprefix("monitoring/")
        else:
            abort(404, "This file is not a public pipeline artifact.")
        if not path.resolve().is_relative_to(root) or not path.is_file():
            abort(404, "This artifact is not available yet.")
        attachment = request.args.get("download") == "1"
        return send_file(path, as_attachment=attachment, download_name=Path(name).name, conditional=True)

    return app
