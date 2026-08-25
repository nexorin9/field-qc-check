# Field QC Indicator Check System

> Match this month's indicator Excel against your hospital / health authority red lines, then get a clear read on "which numbers are actually off," "which red lines were crossed," and "what to fix first" — drop-in content for medical affairs monthly reports, insurance audit packets, and DRG-by-disease registries.

The three jobs a Quality Control (QC) officer does every month — "look up indicators → match red lines → write remediation plans" — are now partly automated: this system automates the first two and provides structured checklists plus an auditable ledger for the third. The system does not diagnose, does not prescribe, and does not sign on anyone's behalf — every conclusion is finalized only after clinical staff review.

## Applicable Scenarios / Target Roles

| Role | When to use | What you get |
|------|-------------|--------------|
| QC officer / Medical Affairs staff | Before DRG-by-disease monthly reports, antibiotic stewardship reviews, and hospital-infection monthly reports are due | Residual table (which department, which disease, which month, which indicator crossed a red line) + high/medium/low remediation priority + paragraphs ready to paste into the monthly report |
| Insurance Office / Medical Records Office | Self-check before health authority / insurance audit; recalc last month after a red-line policy changes | Ledger of every historical run (each batch leaves a trace with a caliber tag and reviewer) + reproducible output for the same problem |
| Information Department engineer | After wiring up the in-house indicator monthly-report feed, verify that an updated red-line policy still keeps last month's data compliant | HTTP upload of Excel + one-call JSON check / one-line CLI run / Web dashboard for browsing historical runs |

> **Table discipline**: This table only lists the role in plain language, the business moment, and the verifiable output. HL7/REST paths, field names, webhook parameters, etc. are placed in the "Commands / API / Configuration" section.

## Key Capabilities

- **Indicator → Red line → Anomaly list**: Upload this month's indicator Excel and the red-line policy JSON. The system automatically computes the residual direction and degree of deviation for every (department × disease × month × indicator) tuple.
- **Priority ranking**: Three tiers — high/medium/low. Entries that cross a red line are forced to high priority. Output is ready to paste into a medical affairs monthly report.
- **Auditable remediation ledger**: Every check is persisted to `runs/<run_id>.json`, including problem hash, caliber version (`policy_version`), reviewer name, and confirmation timestamp. Append-only, no overwrites.
- **Reproducible on the same input**: Given the same Excel + the same red-line file, running twice produces identical results. After a red-line change, recalculating the previous month shows differences that only come from the policy version change.
- **Three usage modes**: CLI (`fqcheck solve ...`), HTTP upload (`POST /solve`), and a Web dashboard (htmx table + checkbox confirmation) — all share the same pipeline.

## Quick Start

```bash
# 1. Install dependencies
cd field-qc-check
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Copy environment sample (optional; defaults work for the demo)
cp .env.example .env

# 3. One-command demo: desensitized sample Excel + red-line JSON → solve → confirm → export checklist
bash scripts/demo.sh

# 4. Verify
pytest tests/ -q
# "X passed" indicates: desensitized sample loading, least-squares check, residual table generation, ledger persistence, Excel export all work.
```

## Commands / API / Configuration

### CLI Subcommands

| Subcommand | Purpose | Example |
|------------|---------|---------|
| `fqcheck solve <indicators.xlsx> <policy.json>` | Upload indicators + red-line policy, run one check, output run_id | `fqcheck solve tests/fixtures/indicators.xlsx config/policy.json` |
| `fqcheck list` | List every run in the remediation ledger (run_id / time / caliber version / status) | `fqcheck list` |
| `fqcheck show <run_id>` | Print the residual table + priority summary for a specific run | `fqcheck show 2026-08-001` |
| `fqcheck confirm <run_id> --reviewer <name>` | Push state: proposed → confirmed (writes reviewer + confirmation time) | `fqcheck confirm 2026-08-001 --reviewer Dr. Zhang` |
| `fqcheck export <run_id> --out <path>` | Export the remediation checklist as Excel (with reviewer + confirmation time + caliber version) | `fqcheck export 2026-08-001 --out remediation.xlsx` |

### HTTP Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/solve` | multipart upload `indicators.xlsx` + `policy.json` → returns `{ok, data: {run_id, residual_count, summary}}` |
| GET | `/runs/{id}` | Get the residual table + summary as JSON |
| POST | `/runs/{id}/confirm` | Push state (body must include `reviewer`) |
| GET | `/runs/{id}/export` | Stream the remediation checklist as Excel |

All responses are wrapped in `{ok, data, error}`. CORS is off. No authentication in this round (add a fronting gateway in production).

### Configuration

Via `.env` or environment variables:

| Variable | Default | Meaning |
|----------|---------|---------|
| `FIELD_QC_CONFIG_DIR` | `./config` | Directory holding red-line JSON / priority rules YAML |
| `FIELD_QC_LEDGER_DIR` | `./runs` | Remediation ledger persistence directory |
| `FIELD_QC_HOST` | `127.0.0.1` | HTTP service bind address |
| `FIELD_QC_PORT` | `8765` | HTTP service port |

## Typical Scenarios

**Scenario 1: DRG-by-disease monthly report check (QC officer)**

By the 5th of each month, the QC officer receives DRG-by-disease monthly reports from 5 clinical departments (5 departments × 3 diseases × 12 months ≈ 180 indicator rows). This month, apply the in-house red lines (antibiotic use rate ≤ 60%, average length of stay ∈ [3, 14], complication rate ≤ 5%, mortality rate ≤ 1.5%) and find which entries are anomalous.

```bash
# 1) Copy the monthly report Excel locally
# 2) Run a one-line command
fqcheck solve monthly-report-202608.xlsx config/policy.json --reviewer Officer-Li
# 3) View the high-priority list
fqcheck show <output_run_id> | head -50
# 4) Confirm after review
fqcheck confirm <run_id> --reviewer Officer-Li
# 5) Export the remediation checklist
fqcheck export <run_id> --out remediation-aug.xlsx
```

Expected output: 1 Excel file containing specific anomaly rows such as "Cardiology / Acute MI / July / antibiotic_use_rate 71%", ready to drop directly into the anomaly section of the medical affairs monthly report.

**Scenario 2: Recalc last month after an antibiotic red-line upgrade (Information Department)**

In August, the health authority issues a new document tightening the antibiotic use rate red line from 60% to 50%. The team needs to use the new red lines to recalculate July's data, identifying departments that were "just meeting the bar" and are now "over the line."

```bash
# 1) policy_v2.json is the new red line (policy_version=v2)
# 2) Re-run July's data; same-source Excel is unchanged
fqcheck solve july-indicators.xlsx config/policy_v2.json --reviewer Engineer-Wang
# 3) Compare high-priority differences between v1 (60%) and v2 (50%) runs
#    - Entries that were "just meeting the bar" in v1 → become "over the line" in v2 → high priority
# 4) Export the v2 run as the latest ledger after the policy change
```

Expected output: 1 ledger entry carrying caliber version `policy_version=v2`, reviewer "Engineer-Wang", and confirmation time — directly presentable in an audit as evidence that "red-line update → historical data recalculated against the new caliber."

## Output Sample

**`fqcheck show <run_id>` terminal excerpt** (desensitized):

```
run_id: 2026-08-001
policy_version: 1.2.0
reviewer: Officer-Li
confirm_at: 2026-08-25 14:32:11

Summary:
  high  : 7
  med   : 12
  low   : 38

Top 5 high-priority entries:
  1. Cardiology / Acute MI / 2026-07 / antibiotic_use_rate
     observed=71.2%  baseline=58.4%  residual=+12.8  z_score=3.41  →  over line (≤ 60%)
  2. Pulmonology / Community-Acquired Pneumonia / 2026-07 / avg_los_days
     observed=15.6   baseline=10.2   residual=+5.4   z_score=2.87  →  over line (∈ [3,14])
  ...
```

**Exported Excel fields**:

| Field | Meaning |
|-------|---------|
| department_code / department_name | Department code / name |
| disease_icd10 | Disease ICD-10 code |
| month | Data month |
| indicator | Indicator English key |
| observed / baseline / residual / z_score | Observed value / baseline / residual / Z-score |
| priority | high / medium / low |
| source | Caliber version source (e.g. `policy@1.2.0 + indicators@medical-affairs-2026-08`) |
| reviewer / confirm_at | Reviewer / confirmation time (filled after confirm) |

## Architecture & Data Flow

```
┌──────────────────┐    ┌──────────────────┐
│  indicators.xlsx │    │   policy.json    │
│  (desensitized   │    │   (red-line      │
│   monthly report)│    │    policy)       │
└────────┬─────────┘    └────────┬─────────┘
         │                       │
         ▼                       ▼
   ┌─────────────────────────────────────┐
   │   dsl/loaders.py  →  ProblemSpec    │  ← normalize columns / mark missing
   │   (DSL loader)                      │     fields as unobserved / report
   │                                     │     key conflicts / inject caliber
   └────────────────┬────────────────────┘
                    │ Problem / ParameterBlock / Bound / ResidualBlock
                    ▼
   ┌─────────────────────────────────────┐
   │   Check engine /                    │
   │   ├ baseline.py  (rolling baseline) │  ← same-department & same-disease
   │   │                                 │     historical-period mean
   │   ├ weight.py    (weights)          │  ← missing field → down-weight to 0.1
   │   ├ bounds.py    (bound pre-check)  │  ← conflicting items marked infeasible
   │   ├ fit.py       (least-squares     │  ← fit-based check anchored on the
   │   │              check)             │     historical baseline
   │   ├ partition.py (block parallel)   │  ← partition by (department, disease)
   │   ├ residual.py  (residual table)   │  ← residual direction + Z-score
   │   ├ priority.py  (priority rules)   │  ← high / medium / low
   │   └ _naive.py    (baseline          │  ← top-10 overlap ≥ 80%
   │                   reference impl)   │
   └────────────────┬────────────────────┘
                    │ ResidualRow[] + check results
                    ▼
   ┌─────────────────────────────────────┐
   │   ledger/                           │
   │   ├ hash.py      (problem hash)     │  ← sha256(canonical_json(problem))
   │   ├ store.py     (run persistence)  │  ← runs/<run_id>.json
   │   └ state.py     (state machine)    │  ← proposed → confirmed → exported
   └────────────────┬────────────────────┘
                    │ RunRecord
                    ▼
   ┌─────────────────────────────────────┐
   │   cli/   fqcheck solve/show/...     │  ← command line
   │   web/   FastAPI + Jinja2 + htmx    │  ← HTTP upload + dashboard
   └─────────────────────────────────────┘
```

## Safety & Compliance Boundaries

- **No diagnostic or treatment recommendations**: The system only outputs "which indicators deviate from the red lines, in which direction, and how severely." It does not diagnose, prescribe, or recommend treatment plans.
- **No automatic writes to EMR/HIS**: All conclusions land as "ledger + Excel." They are considered effective only after clinical staff review (with `reviewer` field and `confirm_at` timestamp).
- **No signature on anyone's behalf**: There is no auto-signing or electronic-seal path. Any external submission is still completed manually by clinical staff.
- **Desensitized samples**: All department codes, disease codes, and names in the demo data are desensitized placeholders — no real patient information is included.

## Project Structure

```
field-qc-check/
├── README.md
├── pyproject.toml
├── requirements.txt
├── .env.example
├── .gitignore
├── qrcode.jpg
├── scripts/
│   └── demo.sh                # one-command demo: desensitized sample → solve → confirm → export
├── docs/
│   └── screenshots/           # Web dashboard screenshots
├── field_qc_check/
│   ├── __init__.py
│   ├── dsl/                   # Declarative Problem DSL: Problem / ParameterBlock / Bound / ResidualBlock
│   ├── schemas/               # pydantic + jsonschema: indicator Excel row / red-line JSON / ProblemSpec
│   ├── check_engine/          # baseline / weights / bound / fit / partition / residual / priority
│   ├── ledger/                # append-only remediation ledger + state machine
│   ├── web/                   # FastAPI + Jinja2 + htmx dashboard
│   └── cli/                   # fqcheck {solve,list,show,confirm,export}
└── tests/
    ├── fixtures/              # desensitized sample Excel / JSON
    └── test_*.py              # per-module pytest tests
```

## License

MIT

---

## Follow Us

Scan the QR code to follow our official account for updates and community access:

![Follow Us](qrcode.jpg)