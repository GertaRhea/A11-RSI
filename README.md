# A11 + RSI — Self-Improving ML Competition Agents

A11 is a research framework for **automating machine-learning competitions and improving the agents that solve them**. Given a task and its local dataset, an agent generates Python solutions, runs experiments, and searches for better models. A second agent learns from those experiments and improves the first agent's workflow.

The key idea is **harness-level recursive self-improvement (RSI)**: improve *how the agent searches*, not just the solution it finds. A harness is the collection of prompts, search policies, hooks and tools that governs the Task Agent. The framework does not train LLM weights or automatically submit entries to Kaggle.

## 1. System architecture: two nested optimization loops

```mermaid
flowchart TB
    INPUT["Competition task + local data"]

    subgraph OUTER["Outer loop · Meta Agent"]
        direction TB
        M1["Inspect scores, failures and reflections"]
        M2["Investigate and propose a harness change"]
        M3["New harness: prompts / policy / hooks / tools"]
        M1 --> M2 --> M3
    end

    subgraph INNER["Inner loop · Task Agent"]
        direction LR
        T1["Generate candidate Python code"]
        T2["Run training in a sandbox"]
        T3["Score on Dev"]
        T4["Diagnose and choose next action"]
        T1 --> T2 --> T3 --> T4
        T4 -->|"Repair or search"| T1
    end

    CTRL["Campaign Controller<br/>Admission · budgets · versioning<br/>evaluation · checkpoints · final selection"]
    INPUT --> T1
    M3 -->|"Admitted harness"| T1
    T4 -->|"Version evidence + reflection"| M1
    CTRL -.->|"Governs"| M2
    CTRL -.->|"Governs"| T2

    classDef meta fill:#EDE9FE,stroke:#7C3AED,color:#312E81
    classDef task fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A
    classDef controller fill:#F1F5F9,stroke:#64748B,color:#0F172A
    class M1,M2,M3 meta
    class T1,T2,T3,T4 task
    class INPUT,CTRL controller
```

- **Task Agent (inner loop):** improves the competition solution, e.g. by changing features, models or training code.
- **Meta Agent (outer loop):** improves the Task Agent's search process based on recorded evidence, e.g. by modifying its prompts or search policy.
- **Campaign Controller:** independently enforces budgets, runs admission and scoring, records versions and chooses the final result. Neither agent controls its own score.

## 2. Recursive harness evolution: from one harness to a version tree

```mermaid
flowchart TB
    V0["V000<br/>Initial harness"]
    V1["V001<br/>Candidate strategy A"]
    V2["V002<br/>Candidate strategy B"]
    V3["V003<br/>Refine strategy A"]
    V4["V004<br/>Explore another strategy"]

    V0 -->|"Propose + admit"| V1
    V0 -->|"Propose + admit"| V2
    V1 -->|"Propose + admit"| V3
    V2 -->|"Propose + admit"| V4

    E["Evaluate each admitted version<br/>Task search + frozen best solution"]
    M["Meta Agent<br/>Compare evidence and select an eligible parent"]
    V0 -.-> E
    V1 -.-> E
    V2 -.-> E
    V3 -.-> E
    V4 -.-> E
    E --> M

    classDef root fill:#F1F5F9,stroke:#64748B,color:#0F172A
    classDef version fill:#EDE9FE,stroke:#7C3AED,color:#312E81
    classDef evaluation fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A
    class V0 root
    class V1,V2,V3,V4,M version
    class E evaluation
```

*Illustrative tree, not a recorded experimental outcome.* The Meta Agent can select an eligible historical harness as a parent rather than modifying only the latest version. Each admitted child is evaluated independently under a bounded Task Agent search. The best solution from each L1 search is frozen; subsequent versions may start fresh, reuse the parent's best solution, or inherit the global best eligible solution. The controller retains history and prevents incompatible or invalid changes from proceeding. This allows both branching exploration and targeted refinement without assuming every change is an improvement.

## 3. Evaluation pipeline: search cheaply, verify at higher fidelity

```mermaid
flowchart TB
    L0["L0 · Harness admission<br/>Validate proposed changes"]
    L1["L1 · Candidate search<br/>Smaller training subset + Dev scoring"]
    FREEZE["Freeze best valid candidate<br/>Score on separate Policy data"]
    D{"Run mode"}
    P["Pilot<br/>Select by L1 Policy Score"]
    L2["Formal · L2 promotion<br/>Replay frozen code on full training pool"]
    F["Select by L2 Policy Score<br/>Generate test predictions"]
    SEAL["Seal selected version and results"]
    H["Optional post-seal hidden evaluation<br/>Authorized evaluator only"]

    L0 --> L1 --> FREEZE --> D
    D -->|"Pilot"| P --> SEAL
    D -->|"Formal"| L2 --> F --> SEAL
    SEAL -.->|"Formal only"| H

    classDef gate fill:#F1F5F9,stroke:#64748B,color:#0F172A
    classDef search fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A
    classDef replay fill:#D1FAE5,stroke:#059669,color:#064E3B
    class L0,D,SEAL gate
    class L1,FREEZE,P search
    class L2,F,H replay
```

- **L0:** check whether a proposed harness is admissible before running its Task Agent.
- **L1:** run a budgeted search on a smaller training subset. Use Dev scores to choose the candidate solution and separate Policy scores to compare harness performance.
- **L2:** in Formal mode, replay the frozen candidate code on the full training pool without further Task Agent search. Eligible versions may be promoted during evolution; the baseline receives its required replay before further decisions. Pilot mode stops at L1.
- **Selection:** the controller seals the winner according to the relevant Policy score. Hidden labels or official grading are outside the optimization loop and require separately authorized evaluation data.

This separation is intended to reduce unnecessary expensive training, preserve fair comparisons across harnesses, and avoid selecting a winner using hidden test outcomes.

## Repository layout

```text
engine/
  a11v09/                   Foundation: storage, isolation, scoring, execution
    s2/                     Active campaign & self-improvement controller
      adapters/             Task registry and table adapters
  configs/s2/               Task presets and empty memory configuration
  templates/s2/             Task / Meta prompts and initial harness
  legacy_v08/               Compatibility implementation and scorer helpers
  tools/                    CLI, data preparation, qualification, export
  tests/                    Foundation, evolution, budget and recovery tests
  analyze.py                Result analysis
run/                        Linux / WSL entry-point scripts
offline_guard/              Network denial for offline validation
requirements-linux.txt      Dependency versions from the qualified environment
report_coverage.py           Read-only candidate-report coverage analysis
verify_release.py            Source snapshot integrity check
scripts/                    Public-release audit
docs/                       File-by-file module index
```

See [the file-by-file index](docs/FILE_INDEX.md) for the purpose of each Python module, template, config and script.

## Tasks

| Alias | Competition | Metric | Direction |
|---|---|---|---|
| spooky | spooky-author-identification | Log loss | Minimize |
| leaf | leaf-classification | Log loss | Minimize |
| jigsaw | jigsaw-toxic-comment-classification-challenge | ROC AUC | Maximize |
| may | tabular-playground-series-may-2022 | ROC AUC | Maximize |
| nomad | nomad2018-predict-transparent-conductors | RMSLE | Minimize |

All five have synthetic offline adapters. Real Nomad remains unqualified in this release. Other real experiments require the individual task's local data and successful host/reference qualification. Competition metrics and local Dev scores are not official leaderboard scores.

## Quick start (no API keys or datasets)

Python 3.10 or newer is sufficient for the standard-library synthetic checks. For Linux/macOS shells, from the repository root:

```bash
export PYTHONPATH="$PWD/offline_guard:$PWD/engine"
python3 -B verify_release.py
python3 -B -m tools.launch check --task spooky --mode offline --dry-run
python3 -B -m unittest tests.s2.test_memory tests.s2.test_budget -v
DEMO=$(mktemp -d)
python3 -B -m tools.launch launch --task spooky --mode offline \
  --backup-dir "$DEMO/backup" --accept-local-backup \
  --work "$DEMO/work" --out "$DEMO/results"
```

The offline mode generates synthetic fixtures in code and uses deterministic model responses. It is a pipeline demonstration, **not an ML benchmark result**. The network guard is used for this path, and no credentials are needed. Linux-specific isolation tests may be unavailable on other platforms.

PowerShell equivalent (from the repository root):

```powershell
$env:PYTHONPATH = "$PWD\offline_guard;$PWD\engine"
python -B verify_release.py
python -B -m tools.launch check --task spooky --mode offline --dry-run
python -B -m unittest tests.s2.test_memory tests.s2.test_budget -v
```

## Real experiment setup (Ubuntu / WSL)

Real model-generated Python execution requires Ubuntu/Linux, system CPython 3.10, Bubblewrap (`bwrap`), a functioning systemd user session and cgroup isolation. Use a Linux filesystem (e.g. WSL home directory) rather than a Windows-mounted path. Do not weaken these checks to get a run working.

```bash
bash run/setup.sh
```

This explicitly installs the dependency versions from a trusted package index into `runtime/venv`; no wheels or virtual environment are committed. Dependency availability may differ by platform/index. If the locked versions are unavailable, stop rather than silently changing the qualified environment.

### Prepare your data locally

Obtain the selected competition's data from Kaggle or an authorized MLE-bench installation, subject to its rules and license. Accept the competition rules when required. Unzip the source data locally so that `train.csv`, `test.csv` and `sample_submission.csv` are in the same directory. Never commit them.

```bash
PYTHONPATH="$PWD/engine" runtime/venv/bin/python -B -m tools.prepare_data \
  --task spooky --raw /path/to/authorized/raw/spooky
```

The helper creates a **new** deterministic local Dev split and validates it with the task adapter. It deliberately does not reproduce unpublished historical split IDs. Alternatively, provide an existing authorized, compatible prepared split. Required structure:

```text
data/spooky/
  agent_task/
    train.csv
    dev.csv                  # features only
    test.csv
    sample_submission.csv
  evaluator/
    dev_labels.csv           # evaluator only; never exposed to Task Agent
  inputs.manifest.json       # SHA-256 hashes of local inputs
  split_card.json            # verified split layout / identity
```

Do not include hidden test labels in the inputs. The official scorer and sealed official grading can be used locally via `tools.grade_sealed` only when the necessary authorized evaluator data is available. Public exports contain neither original data nor historical result files.

### Credentials and real runs

The checked-in config uses a fixed dual-model contract: Meta via OpenRouter (`openai/gpt-6.2-sol`) and Task via the official DeepSeek API (`deepseek-flash`). No API key is committed. Set `OPENROUTER_API_KEY` and `DEEPSEEK_API_KEY` in your shell or allow the launcher to prompt for them without echo. `.env.example` lists variable names only and is not loaded automatically.

First ensure the network guard from offline tests is removed. Do not reuse an old smoke receipt or checkpoint across release identities.

```bash
unset PYTHONPATH
bash run/check.sh --task spooky
BASE=$(mktemp -d)
bash run/spooky.sh --mode smoke --backup-dir "$BASE/smoke-backup" \
  --accept-local-backup --work "$BASE/smoke-work" --out "$BASE/smoke-results"
```

The smoke run requests explicit API authorization; it can incur charges. After qualification and a successful smoke gate, use the displayed exact receipt path for a pilot:

```bash
bash run/spooky.sh --mode pilot --smoke-receipt /path/to/SMOKE_GATE.json \
  --backup-dir "$BASE/pilot-backup" --accept-local-backup \
  --work "$BASE/pilot-work" --out "$BASE/pilot-results"
```

Use `--mode formal` for a full-budget campaign. Use `--dry-run` on check/launch to inspect the resolved policy, split status and request buckets without inference or training. `--initial-strategy greedy|independent`, `--max-children`, `--max-candidates` and `--config` are validated pilot/formal controls. Inspect the limits before authorizing paid calls. Model access and endpoint availability require your own account; there is no provider substitution.

Optional private memory: set `A11_MEMORY_BANK` to an absolute authorized bank path with its corresponding evidence files. The default empty memory configuration remains usable. Historical bank contents are not distributed. Neither `AUTO` nor `META_ONLY` can retrieve absent evidence.

### Status, recovery and reports

```bash
bash run/status.sh --task spooky --work "$BASE/pilot-work"
bash run/backup.sh --task spooky --work "$BASE/pilot-work"
bash run/export.sh --task spooky --work "$BASE/pilot-work" --out "$BASE/export"
```

Resume only from a verified backup created by the same engine, using the same task, config, model identity and data. Pass `--resume-from /path/to/backup-chain` to a task script, choose new work, backup and output locations, and supply the current smoke receipt for real runs. Older incident-specific recovery scripts are not a supported upgrade path.

Analyze results locally (campaign result ZIP or workspace as specified by the tool):

```bash
python3 report_coverage.py /path/to/campaign-work
PYTHONPATH="$PWD/engine" python3 engine/analyze.py --help
```

Results (including version trees, model responses, code candidates, predictions, receipts, logs and backups) may contain private material. Treat them as local only.

## Validation and publishing

Run `python -B scripts/check_public_release.py` before pushing. The checker validates the source manifest, checks forbidden paths/types and scans for common credential patterns without exposing values. It is defense in depth, not proof that every possible secret is absent. Review staged files and Git history separately.

```bash
PYTHONPATH="$PWD/offline_guard:$PWD/engine" python3 -B -m unittest discover -s engine/tests/s2 -t engine -v
```

The Linux-only tests require the original qualified environment. Legacy compatibility and historical migration tests may depend on excluded material; the public release is for new campaigns, not old experiment state restoration.

## Release scope

Public candidate derived from the v09.5 Report01/HF01, retaining the original RSI logic and output-check fixes. Packaging changes remove private memory and historical results, introduce a local data preparation helper and source-only setup, and require a fresh smoke gate. No paid API calls or real competition outcomes are claimed for this public candidate. The associated case-specific Pair01 recovery scripts, previous release archives, private splits, and prior experimental results are intentionally not part of the repository.

Research code. Before redistribution, ensure you have permission to publish the code and any third-party materials; no license is asserted for materials not owned by the author.
