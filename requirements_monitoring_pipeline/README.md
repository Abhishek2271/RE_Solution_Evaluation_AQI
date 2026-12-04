# Monitoring console guide

Run all commands from the repository root in a Python environment with the dependencies
from `requirements.txt` installed. Monitoring compares complete revisions of the same
document against a fixed baseline and makes no LLM calls.

## Create the initial baseline

You need the complete baseline PDF, its prepared clauses, and its extracted
`candidates.json`. If preparation and extraction are already complete, skip the first
two commands below and use their existing output paths when running `init`.

Place the baseline PDF at `source/baseline.pdf`, or substitute its actual path:

```powershell
python -m requirements_extraction_pipeline prepare `
  --pdf "source/baseline.pdf" `
  --out runs/iatf/prepared `
  --device auto

python -m requirements_extraction_pipeline extract `
  --prepared runs/iatf/prepared `
  --out runs/iatf/few-shot-extraction `
  --no-few-shot
```

The `extract` command requires a valid `OPENROUTER_API_KEY` and model configuration in
your shell or local `.env`, and makes external model calls. `--no-few-shot` uses the
built-in examples; replace it with `--few-shot-profile path/to/examples.json` to use a
curated example profile.

Initialize monitoring once for this baseline, replacing the version label as needed:

```powershell
python -m requirements_monitoring_pipeline init `
  --prepared runs/iatf/prepared `
  --candidates runs/iatf/few-shot-extraction/candidates.json `
  --out runs/iatf/monitoring `
  --incoming source/iatf-updates `
  --source-id S01 `
  --version "Baseline revision label" `
  --no-workbook
```

`init` archives the baseline PDF, creates the updates folder, and generates a baseline
self-comparison. The example uses `--no-workbook` to run without the optional reference
workbook. Replace it with `--workbook "path/to/reference.xlsx"` to include workbook links.

For another baseline, use its own prepared clauses and extraction register, a separate
`--out` directory, and a separate `--incoming` folder. Pass that output directory as
`--run` to subsequent `check`, `scan`, `watch`, and `status` commands. To adopt a newer
revision as the baseline, prepare and extract that revision and initialize a new monitor.

## Monitor revisions in a folder

Copy downloaded complete revisions of the baseline document into the updates folder.
Check the folder once:

```powershell
python -m requirements_monitoring_pipeline scan --device auto
```

Keep checking every 60 seconds:

```powershell
python -m requirements_monitoring_pipeline watch --interval 60 --device auto
```

Press **Ctrl+C** to stop watching. The watcher runs while this console command is active;
it checks local files and does not download new revisions. Every revision is compared
with the original baseline. Previously processed comparisons are reused.

For periodic unattended checks, schedule the `scan` command with your operating system
and use the repository root as its working directory.

## Choose the updates folder

The default is `source/iatf-updates/`, not `source/iatf_update/`. This is an inbox for
`scan` and `watch`; no particular folder name is required. `init` creates the directory
selected by `--incoming` and saves it in the monitor configuration.

To scan or watch another existing folder without changing that configuration:

```powershell
python -m requirements_monitoring_pipeline scan --folder "source/revisions" --device auto
python -m requirements_monitoring_pipeline watch --folder "source/revisions" --interval 60 --device auto
```

A single-file `check` can read a PDF from any location and does not use the updates folder.

## Check one revision

```powershell
python -m requirements_monitoring_pipeline check `
  --pdf "source/new_revision.pdf" `
  --version "New revision label" `
  --device auto
```

## Show status and open reports

```powershell
python -m requirements_monitoring_pipeline status
Invoke-Item runs/iatf/monitoring/review.html
```

The default monitor directory is `runs/iatf/monitoring/`. Its `review.html` links to each
comparison's HTML report, `changes.json`, and `changes.xlsx` when Excel export is enabled.
Use the corresponding report path if you initialized a different `--out` directory.

## Compare two prepared revisions directly

This command uses existing prepared data and does not require an initialized monitor.
The candidates register must come from the previous revision.

```powershell
python -m requirements_monitoring_pipeline compare `
  --previous runs/iatf/prepared `
  --current runs/iatf-new/prepared `
  --candidates runs/iatf/few-shot-extraction/candidates.json `
  --previous-version "Baseline revision label" `
  --current-version "New revision label" `
  --out runs/iatf/manual-comparison `
  --no-workbook
```

## Other console options

| Option | Commands | Use |
| --- | --- | --- |
| `--run PATH` | `check`, `scan`, `watch`, `status` | Select an initialized monitor; default: `runs/iatf/monitoring`. |
| `--device auto`, `cpu`, or `cuda` | `check`, `scan`, `watch` | Select the conversion device; CLI default: `cuda`. |
| `--ocr` | `check`, `scan`, `watch` | Enable OCR when converting revision PDFs. |
| `--cache-dir PATH` | `check`, `scan`, `watch` | Select the model cache; default: `.cache/docling`. |
| `--pattern "*.pdf"` | `scan`, `watch` | Select files in the chosen folder. |
| `--no-xlsx` | `init`, `compare` | Disable Excel export. For a monitor, choose this during initialization. |
| `--clause-map mapping.json` | `check`, `scan`, `watch`, `compare` | Apply a reviewed one-to-one old-to-new clause mapping, such as `{"8.5.2.1": "8.5.2.3"}`. |
| `--allow-structural-change` | `check`, `scan`, `watch`, `compare` | Allow low-overlap comparisons after reviewing major restructuring. |

Show all commands or the options for a specific command:

```powershell
python -m requirements_monitoring_pipeline --help
python -m requirements_monitoring_pipeline init --help
python -m requirements_monitoring_pipeline watch --help
```
