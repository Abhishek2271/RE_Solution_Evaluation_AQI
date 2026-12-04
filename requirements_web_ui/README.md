# Local requirements web interface

A separate Python/Flask web layer around the existing ingestion, extraction, LESS and
monitoring pipelines. Core pipeline code is unchanged. Existing results are read directly;
the interface imports the current IATF run when first started.

## Start

From `pipeline_source`, using the existing Conda environment:

```powershell
conda activate gpu_enabled
python -m requirements_web_ui
```

Open **http://127.0.0.1:8765**. Use `--port 8766` if that port is occupied. Keep the app running
while using its controls. Dependencies are already installed in `gpu_enabled`; `requirements.txt`
records them. For another environment the optional dependency group is `pip install -e ".[web]"`.
The server binds to loopback only. It is a local workspace, not an authenticated shared-hosting
service. There is no cloud deployment or external storage.

## Workflow

1. **Source & extraction:** choose a PDF, optionally enable OCR for scanned pages or the
   curated IATF examples, then click **Upload & ingest**. Docling runs locally in the same
   Python environment. After preparation, click **Extract requirements**. Job status,
   clause progress and task logs remain visible while work runs in a child process.
2. **Candidates:** filter/search by text, ID, clause, category or validation result. Open
   **Evidence** for source quotations, inherited context, classification explanation,
   validation reasons and the full record JSON. PDF links include the original PDF page.
   **View JSON** and **Export JSON** use the canonical `candidates.json` directly.
3. **LESS:** click **Convert to LESS**. View converted statements, conversion failures and
   the reasons records were skipped. Only passed binding obligations/prohibitions enter
   the supplied LESS grammar. Failed extraction checks and unsupported modalities remain
   distinct. Download the `.ess` file or the existing formalization JSON. **Resume / retry
   conversion** reuses successful checkpoints and can make model calls for unresolved work.
4. **Monitoring:** start the web-managed monitoring engine, choose an interval, upload a
   full revision PDF, and open HTML/Excel/JSON comparison reports. Its baseline stays fixed.
   **Stop** requests a graceful stop after the current scan; the status remains **Stopping**
   until the worker has actually exited. Last scan status and conversion errors are shown.

Loading existing outputs, filtering, source navigation and exports make no LLM calls.
Extraction and LESS buttons use the configured `.env` model provider and can incur inference
costs. API keys stay on the server and are never returned to the browser. No model request is
made just by starting the app or switching tabs. PDF bytes are processed locally by Docling;
the existing extraction/formalization stages send their configured text/context to the model.

The monitoring status and Stop button refer to the monitor started by this web app. A CLI
watcher started in another terminal has its own lifecycle; stop it there before starting a
second monitor for the same baseline. Closing a browser tab does not stop the web server.
On normal server shutdown the app requests its owned monitor workers to stop. Stop requests
never forcibly kill Docling during a scan or remove its lock while it is being used.

## Files

- `runs/web-ui/workspace.json`: internal document index; no duplicate requirement register.
- `runs/web-ui/documents/<ID>/source/`: uploaded source PDF.
- `runs/web-ui/documents/<ID>/prepared/`: native Docling/prepared source artifacts.
- `runs/web-ui/documents/<ID>/extraction/candidates.json`: the canonical extraction register.
- `runs/web-ui/documents/<ID>/less-formalization/`: existing LESS pipeline outputs.
- `runs/web-ui/documents/<ID>/monitoring/`: existing monitoring snapshots and comparisons.
- `runs/web-ui/documents/<ID>/updates/`: uploaded revisions waiting for monitoring.
- `runs/web-ui/jobs/`: internal worker logs and stop-request signals.

The imported IATF run keeps its existing paths under `runs/iatf/`; it is not copied or
re-extracted. Uploading an identical PDF with matching options selects the existing document.
Different OCR/example options can create a separate run. The original PDF, extraction JSON
and LESS statements are never edited through the review interface. Exports are streamed from
existing files; no CSVs or duplicate requirement JSON files are generated.

## Verification

```powershell
python -m unittest discover -s tests -p "test_web_ui.py" -v
python -m unittest discover -s tests -v
```

Tests exercise valid/invalid uploads, readiness checks, filtering, unconverted LESS records,
PDF byte-range/source links, JSON downloads, local-only access, background task failure,
monitor start/stop and credential redaction. They use synthetic inputs and mocked model
functions/worker commands; no real model requests are needed.

`tests/web_ui_client_smoke.cjs` is an optional Node check of client logic against a running
local app using a minimal DOM fixture. It is not a substitute for visual/browser testing.

On Windows with an affected native parser version (before 7.12), ingestion uses Docling's
alternative PyPDFium backend with smaller batches up front. Other configurations retry
with that backend if Docling reports `std::bad_alloc` in PDF preprocessing. The log records the retry;
no page is skipped and successful cached outputs remain intact. Runtime errors now include
their actual message in the task log. A Hugging Face DNS warning followed by successful
cached model loading is distinct from the native parser failure.

Progress files are replaced atomically using unique temporary files. Brief Windows
file-sharing denials during JSON reads or replacement are retried for up to about
1.5 seconds. If access remains blocked, the task log names the affected file and the
previous destination remains intact. Restart the web app to load changes in its reader;
new extraction workers load the writer fix immediately. **Extract requirements** resumes
matching checkpoints, so keep the same input settings and retain the `checkpoints/` folder.
