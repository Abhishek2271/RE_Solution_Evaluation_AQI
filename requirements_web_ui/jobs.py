"""Owned background workers with observable progress and graceful monitor stop."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from requirements_extraction_pipeline.storage import utc_now

ACTIVE = {"running", "stopping"}


def redact(text):
    key = os.getenv("OPENROUTER_API_KEY", "")
    if key:
        text = text.replace(key, "[redacted]")
    return re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[redacted]", text)


@dataclass
class Job:
    identifier: str
    project_id: str
    action: str
    process: object
    log: Path
    stop_file: Path
    started_at: str
    status: str = "running"
    finished_at: str | None = None

    def public(self):
        code = self.process.poll()
        if code is not None and self.status in ACTIVE:
            self.status = "stopped" if self.status == "stopping" and code == 0 else "completed" if code == 0 else "failed"
            self.finished_at = utc_now()
        tail = ""
        if self.log.exists():
            with self.log.open("rb") as stream:
                stream.seek(max(0, self.log.stat().st_size - 16000))
                tail = stream.read().decode("utf-8", errors="replace")
        return {"id": self.identifier, "project_id": self.project_id, "action": self.action,
                "status": self.status, "started_at": self.started_at, "finished_at": self.finished_at,
                "exit_code": code, "log": redact(tail)}


class JobManager:
    def __init__(self, root: Path, data: Path, command_factory=None):
        self.root, self.data = root, data
        self.command_factory = command_factory
        self.lock = threading.RLock()
        self.jobs = {}

    def current(self, project_id):
        with self.lock:
            matches = [job.public() for job in self.jobs.values() if job.project_id == project_id]
            return matches[-1] if matches else None

    def start(self, project, action, options=None):
        with self.lock:
            previous = self.current(project["id"])
            if previous and previous["status"] in ACTIVE:
                raise ValueError("A task is already running for this document. Stop monitoring before starting another task.")
            identifier = uuid.uuid4().hex
            folder = self.data / "jobs"
            folder.mkdir(parents=True, exist_ok=True)
            log, stop = folder / (identifier + ".log"), folder / (identifier + ".stop")
            payload = {"project": project, "action": action, "options": options or {},
                       "stop_file": str(stop), "parent_pid": os.getpid()}
            command = self.command_factory(payload) if self.command_factory else [sys.executable, "-u", "-B", "-m", "requirements_web_ui.worker"]
            environment = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
            with log.open("w", encoding="utf-8") as stream:
                process = subprocess.Popen(command, cwd=self.root, stdin=subprocess.PIPE, stdout=stream, stderr=subprocess.STDOUT,
                    env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                process.stdin.write(json.dumps(payload).encode("utf-8"))
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass  # An early worker failure is reported through its exit code and log.
            job = Job(identifier, project["id"], action, process, log, stop, utc_now())
            self.jobs[identifier] = job
            return job.public()

    def stop_monitor(self, project_id):
        with self.lock:
            latest = next((job for job in reversed(list(self.jobs.values())) if job.project_id == project_id), None)
            if latest is None or latest.action != "monitor" or latest.public()["status"] not in ACTIVE:
                raise ValueError("No monitor started by this web app is running for the selected document.")
            latest.stop_file.write_text("stop after current scan\n", encoding="utf-8")
            latest.status = "stopping"
            return latest.public()

    def close(self):
        with self.lock:
            for job in self.jobs.values():
                if job.action == "monitor" and job.public()["status"] in ACTIVE:
                    self.stop_monitor(job.project_id)
