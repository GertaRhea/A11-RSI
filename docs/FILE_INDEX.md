# File-by-file source index

Active v0.9.5 code, reusable compatibility modules, tests and configuration. The legacy folder is not a separately supported release. Historical migration safeguards are not a supported path for this public snapshot.

## Repository root

| File | Role / public symbols |
|---|---|
| `.env.example` | Empty credential variable names. |
| `.gitignore` | Private files and runtime exclusion rules. |
| `README.md` | Project overview, setup and use. |
| `report_coverage.py` | Candidate experiment-report coverage statistics. Symbols: summarize, read_rows. |
| `requirements-linux.txt` | Dependency/version specification. |
| `verify_release.py` | Source snapshot SHA-256 integrity verification. Symbols: sha. |

## engine/a11v09

| File | Role / public symbols |
|---|---|
| `engine/a11v09/__init__.py` | A11 v09.1 offline foundation. No network or submission transport. |
| `engine/a11v09/archive.py` | Implementation for archive. Symbols: evaluations, seal, export, nonoverlap, pack, split_bundle, bundle_input, verify.... |
| `engine/a11v09/backup_media.py` | Mounted backup destinations, pinned to the enrolled medium for a write. Symbols: mount_identity, enroll, destination_path. |
| `engine/a11v09/cli.py` | Implementation for cli. Symbols: InjectedInterruption, demo, main. |
| `engine/a11v09/core.py` | Atomic persistence, hashing, exceptions, redaction and locks. Symbols: ConfigError, IntegrityError, AdmissionError, IsolationUnavailable, BudgetExhausted, Incomparable, RestoreConflict, utc.... |
| `engine/a11v09/cpu_budget.py` | Supervise one trusted v09 qualification inside a transient user service. Symbols: cpu_usage, current_group, require_supervisor, supervise. |
| `engine/a11v09/data.py` | Implementation for data. Symbols: fixture, manifest, public, view, train_model, predict, score, write_predictions.... |
| `engine/a11v09/fixture_transport.py` | Deterministic, closed offline response fixtures for controller recovery tests. Symbols: validate_responses, default_variant. |
| `engine/a11v09/harness.py` | Implementation for harness. Symbols: known_fixture, probe, validate, render, create_template, fixture_extensions, dispatch. |
| `engine/a11v09/local_preflight.py` | Run a fixed, trusted CPU baseline on historical labeled Train and Dev. Symbols: evaluate_local. |
| `engine/a11v09/manual.py` | Contracts, admission receipts, and manual sandbox execution for v09.1. Symbols: check_schema, check_value, read_source, verify_candidate, ManualRunner, run_manual. |
| `engine/a11v09/policy_worker.py` | Independent Policy Validation for committed offline fixture candidates. Symbols: authorized_request, main. |
| `engine/a11v09/process.py` | Cancellation and cleanup for a trusted evaluation worker. Symbols: run_worker, record_cancellation, raise_cancel. |
| `engine/a11v09/real_data.py` | Read-only migration of historical fixed train/Dev splits. Symbols: read_table, prepare_fixed. |
| `engine/a11v09/runtime.py` | Implementation for runtime. Symbols: check_config, route, comparison, usage, evaluation_protocol, verify_evaluation_receipt, Controller. |
| `engine/a11v09/s2/__init__.py` | Explicit v09.2 protocol; legacy v09.1 entry points remain separate. |
| `engine/a11v09/s2/adapters/__init__.py` | Python package initializer. |
| `engine/a11v09/s2/adapters/registry.py` | Static supported task registry and adapter dispatch. Symbols: TaskSpec, get_spec, build_adapter. |
| `engine/a11v09/s2/adapters/table.py` | Generic tabular task splits, candidate inputs and scoring. Symbols: read_csv, score_rows, stable, partition, TableAdapter. |
| `engine/a11v09/s2/behavior.py` | Behavior evidence, privacy checks and summary. Symbols: seed_check, effect_entry, diagnostic_section, diagnostic_check, request_fact, collect_facts, verify_check, summarize.... |
| `engine/a11v09/s2/budget.py` | Request, evaluation and campaign quota accounting. Symbols: request_bucket, remaining, BudgetLedger. |
| `engine/a11v09/s2/campaign.py` | Active orchestration of version evolution, evaluation and lifecycle. Symbols: trusted_json, read_decision_artifact, save_decision_artifact, CampaignController. |
| `engine/a11v09/s2/campaign_clock.py` | Elapsed time and deadline tracking. Symbols: ClockFault, elapsed, CampaignClock. |
| `engine/a11v09/s2/candidate_worker.py` | No-sudo solve.py supervisor, using the existing v08 bwrap execution path. Symbols: execute, worker. |
| `engine/a11v09/s2/capabilities.py` | Versioned read-only guide and strict plan option contract. Symbols: mechanism_values, plan_example, examples, build_contract, build_catalog, validate_check_spec, validate_candidate_checks, validate_options. |
| `engine/a11v09/s2/changes.py` | Version changes, extension admission and integrity checks. Symbols: simulate_extension, S2VersionManager, cases_for, qualification_runner, ChangeApplier. |
| `engine/a11v09/s2/cli.py` | Implementation for cli. Symbols: dispatch. |
| `engine/a11v09/s2/clock_transition.py` | Only the interrupted NET02 Spooky smoke may retain its legacy evidence ID. Symbols: require, scope, verify_transition, check_source, interrupted_stage. |
| `engine/a11v09/s2/config.py` | Strict run-spec validation, presets, fixed model contract and fingerprints. Symbols: merge, validate_models, stage1, stage2, bucket_limits, role_limits, validate, validate_legacy.... |
| `engine/a11v09/s2/context.py` | Bounded evidence context and legal memory selection. Symbols: legal_memory_view, freeze_selected_memory, ContextBuilder. |
| `engine/a11v09/s2/contracts.py` | Implementation for contracts. Symbols: RepairableChangeError, ModelSpec, CampaignSpec, BudgetView, EvalReceipt, Stage1Projection, PublicState, Plan.... |
| `engine/a11v09/s2/credentials.py` | Credential isolation and environment sanitization. Symbols: non_api_env, unset_property. |
| `engine/a11v09/s2/evaluation.py` | Trusted L1 search, L2 replay and sealed candidate selection. Symbols: compare, rank_l2, rank_rows, selection_roles, EvaluationService. |
| `engine/a11v09/s2/experiment.py` | Structured candidate experiment-report contract and validation. Symbols: read_report. |
| `engine/a11v09/s2/extension_worker.py` | Extension dispatch through a dedicated supervised systemd user service. Symbols: verify_qualification, SupervisedExtensionRunner, worker, supervise. |
| `engine/a11v09/s2/inheritance.py` | Frozen candidate source selection and inheritance. Symbols: code_bytes, eligible_sources, resolve_source, seed_section, delivered. |
| `engine/a11v09/s2/interventions.py` | Controller-only, bounded interventions; no generated code controls budgets. Symbols: strategy_decision, duplicate_decision. |
| `engine/a11v09/s2/investigation.py` | Bounded diagnostic tool calls and evidence validation. Symbols: safe, file_bytes, build_snapshot, result, byte_size, page, dispatch, QueryFormatError.... |
| `engine/a11v09/s2/meta.py` | Meta-agent analysis, plan/implementation and fixture decisions. Symbols: collect_plan_issues, validate_plan, MetaAgent, fixture_meta. |
| `engine/a11v09/s2/metrics.py` | Metric direction and comparison utilities. Symbols: utility, gain, row_utility. |
| `engine/a11v09/s2/model_gateway.py` | Budgeted model transport, response receipts and deterministic fixture transport. Symbols: legacy_path, normalize_usage, wire_payload, OfficialTransport, DeterministicTransport, ModelGateway. |
| `engine/a11v09/s2/observations.py` | Strict, bounded Task-side observations (current L1 only). Symbols: build, project. |
| `engine/a11v09/s2/openrouter_transport.py` | One fixed OpenRouter request. No fallback model, redirect, retry or raw reasoning logging. Symbols: TransportError, NoRedirects, category, retry_after, network_handler, make_opener, http_failure, call_openrouter. |
| `engine/a11v09/s2/persistence.py` | Verified backup chain and checkpoint recovery. Symbols: scan, sync_boundary, restore_latest. |
| `engine/a11v09/s2/planfix_transition.py` | One incident only. Retain evidence identity, never rewrite historical scores. Symbols: require, source_scope, verify_target_release, verify_transition, require_launch, claim_resume. |
| `engine/a11v09/s2/reflection.py` | Version and campaign reflection recording. Symbols: safe_text, summary_fields, sanitize_private_tree, attempts_for, build_version_input, version_index, build_campaign_input, load_summary.... |
| `engine/a11v09/s2/report.py` | Campaign reports and version evolution visualization. Symbols: table, summarize_usage, aggregate_usage, campaign_usage, public_projection, export_campaign, work_files, backup.... |
| `engine/a11v09/s2/requalification.py` | Re-admit immutable extension bytes against the original admitted test cases on a new boot/host. Symbols: original_cases, ensure_receipt, requalify_versions. |
| `engine/a11v09/s2/score_worker.py` | Trusted static registry scorer; aggregate output only. |
| `engine/a11v09/s2/search_policy.py` | Programmable search policy and validated action contracts. Symbols: obj, simulate, spec_for, state, restricted, validate_output, choose, combine.... |
| `engine/a11v09/s2/smoke_receipts.py` | Receipt-only verification; does not use the model gateway. Symbols: verify_smoke. |
| `engine/a11v09/s2/spooky.py` | Spooky-specific adapter and prediction validation. Symbols: write_rows, SpookyAdapter. |
| `engine/a11v09/s2/task.py` | Task-agent candidate generation, repair and search. Symbols: grading_hint, candidate_diagnostic, fixture_code, EarlyStopState, next_action, TaskRunner. |
| `engine/a11v09/s2/task_qualification.py` | Target-machine canaries for the distinct solve.py sandbox. Symbols: qualify_task. |
| `engine/a11v09/sandbox.py` | Bwrap bridge with separate fixture and bounded manual launch policies. Symbols: WorkerTimedOut, WorkerFailed, manual_fingerprint, unique_members, scrub_diagnostics, collect_output, SandboxBridge, qualify. |
| `engine/a11v09/sandbox_filter.py` | Construct the Linux syscall filter used by the manual candidate sandbox. Symbols: candidate_filter. |
| `engine/a11v09/sandbox_worker.py` | Trusted worker for the v09 Linux qualification command. Symbols: main. |
| `engine/a11v09/t26.py` | End-to-end T26 probes driven through the manual v09 candidate runner. Symbols: obj, array, candidate, require, qualify_t26. |
| `engine/a11v09/versions.py` | Implementation for versions. Symbols: VersionManager. |
| `engine/a11v09/weight_qualification.py` | Verify a real historical-task baseline weight in a fresh Linux sandbox. Symbols: verify_real_weight. |
| `engine/a11v09/weights.py` | Bounded model artifact metadata and best-candidate history. Symbols: describe_weight, checked_artifact, verify_weight, best_history. |

## engine/analyze.py

| File | Role / public symbols |
|---|---|
| `engine/analyze.py` | Read-only experiment metrics and result analysis. Symbols: write_csv, analyze. |

## engine/configs

| File | Role / public symbols |
|---|---|
| `engine/configs/s2/empty_memory.json` | Validated campaign configuration: empty_memory. |
| `engine/configs/s2/jigsaw.formal.json` | Validated campaign configuration: jigsaw / formal. |
| `engine/configs/s2/jigsaw.offline.json` | Validated campaign configuration: jigsaw / offline. |
| `engine/configs/s2/jigsaw.stage1.offline.json` | Validated campaign configuration: jigsaw / stage1 / offline. |
| `engine/configs/s2/jigsaw.stage2.offline.json` | Validated campaign configuration: jigsaw / stage2 / offline. |
| `engine/configs/s2/leaf.formal.json` | Validated campaign configuration: leaf / formal. |
| `engine/configs/s2/leaf.offline.json` | Validated campaign configuration: leaf / offline. |
| `engine/configs/s2/may.formal.json` | Validated campaign configuration: may / formal. |
| `engine/configs/s2/may.offline.json` | Validated campaign configuration: may / offline. |
| `engine/configs/s2/nomad.formal.json` | Validated campaign configuration: nomad / formal. |
| `engine/configs/s2/nomad.offline.json` | Validated campaign configuration: nomad / offline. |
| `engine/configs/s2/spooky.base.json` | Validated campaign configuration: spooky / base. |
| `engine/configs/s2/spooky.formal.json` | Validated campaign configuration: spooky / formal. |
| `engine/configs/s2/spooky.offline.json` | Validated campaign configuration: spooky / offline. |
| `engine/configs/s2/spooky.smoke.json` | Validated campaign configuration: spooky / smoke. |

## engine/legacy_v08

| File | Role / public symbols |
|---|---|
| `engine/legacy_v08/a11v08/__init__.py` | A11 campaign protocol v08. |
| `engine/legacy_v08/a11v08/bank.py` | Audit immutable development traces and build a versioned evidence-backed bank. Symbols: audit, build. |
| `engine/legacy_v08/a11v08/demo.py` | Deterministic validation fixtures. No model code is executed by the mock executor. Symbols: csv_write, write_data, make_demo, transport, executor. |
| `engine/legacy_v08/a11v08/group.py` | Legacy compatibility module: group. Symbols: memory_for, prompt_for, parse_code, verify_inputs, record_snapshot, digest_bytes, execute_group. |
| `engine/legacy_v08/a11v08/lite.py` | Prepare local Lite inputs from MLE-bench public inputs or preserved v07 splits. Symbols: split, zip_entries, pack_images, dogs_input, prepare, import_v07. |
| `engine/legacy_v08/a11v08/live.py` | Fixed-fold live validation and review-only submission receipts. Symbols: write_rows, split_rows, prepare, validate_folds, run_folds, enqueue, record_receipt, main. |
| `engine/legacy_v08/a11v08/live_baseline.py` | A local fixed-fold reference for pipeline checks, using the Python standard library. Symbols: fit_fold, baseline. |
| `engine/legacy_v08/a11v08/manifest.py` | Legacy compatibility module: manifest. Symbols: name, code_identity, validate_policy, load_manifest. |
| `engine/legacy_v08/a11v08/reporting.py` | Grade immutable predictions independently and summarize campaign evidence. Symbols: snapshot_path, historical_metrics, grade, write_csv, summarize. |
| `engine/legacy_v08/a11v08/rsi.py` | Two-round, recoverable policy selection using development evidence only. Symbols: project_trace, development, start, proposal_input, validate_proposal, persist_decision, propose, decide.... |
| `engine/legacy_v08/a11v08/sandbox.py` | Run generated candidates with an isolated filesystem and network on Linux. Symbols: base_command, probe, execute. |
| `engine/legacy_v08/a11v08/storage.py` | Legacy compatibility module: storage. Symbols: utc, digest, atomic, save, file_at, copy_verified, lock, finite_score. |
| `engine/legacy_v08/a11v08/tasks.py` | Legacy compatibility module: tasks. Symbols: Task, read_csv, by_id, number, prediction_values, auc, score, hidden_score.... |
| `engine/legacy_v08/a11v08/transport.py` | Legacy compatibility module: transport. Symbols: redact, ModelError, NoRedirects, official. |
| `engine/legacy_v08/agent_progress.py` | Stage progress and opt-in, explicitly filtered LangSmith traces. Symbols: AgentProgress. |
| `engine/legacy_v08/campaign.py` | Default is a read-only v08 campaign preflight. Symbols: state_of, main. |
| `engine/legacy_v08/common/agent_checkpoint.py` | Stage checkpoints: resume without silently repeating a model request. Symbols: read, save, checkpoint, restore. |
| `engine/legacy_v08/common/cactus_adapter.py` | Cactus outer split matches bundled MLE-bench (test_size=.19, random_state=0). Symbols: prepare, score. |
| `engine/legacy_v08/common/check_package.py` | Legacy compatibility module: check package. |
| `engine/legacy_v08/common/collect_memory.py` | Collect matched memory on/off groups, optionally grade frozen finals. Zero API calls. Symbols: collect. |
| `engine/legacy_v08/common/cross_memory.py` | Frozen, evidence-backed cross-competition memory with deterministic retrieval. Symbols: sha, MemoryContext, retrieve. |
| `engine/legacy_v08/common/io_utils.py` | Legacy compatibility module: io utils. Symbols: stamp, read, write, sha, checked_copy, candidate_env. |
| `engine/legacy_v08/common/prepare.py` | Build a NEW work copy; never edits restored/frozen source or records. Symbols: csv_info, make_prompt, install. |
| `engine/legacy_v08/common/process_control.py` | Stop the candidate or Agent subprocess and its descendants. Symbols: descendants, stop_tree. |
| `engine/legacy_v08/common/report.py` | Offline collection, official-function grading, percentiles, and billing merge. Symbols: csv_write, metric_gap, beat_ratio, grade, collect. |
| `engine/legacy_v08/common/runner.py` | Run three independent, bounded strategy groups. Never runs without --max-calls. Symbols: gpu_sample, launch, requests_in, choose_best, freeze, preflight, agent_command, latest_request_failure.... |
| `engine/legacy_v08/common/smoke_nomad.py` | Replay a local Nomad solve.py through the candidate executor and development scorer. Symbols: main. |
| `engine/legacy_v08/common/test_checkpoint.py` | Offline regressions for the runner-level checkpoint/resume protocol. Symbols: fake_agent_source, Task, CheckpointTests, TransientFailureTests. |
| `engine/legacy_v08/common/test_collect_memory.py` | Regression tests for collect memory. Symbols: PairedCollectionTests. |
| `engine/legacy_v08/common/test_distilled_memory.py` | Regression tests for distilled memory. Symbols: DistilledMemoryTests. |
| `engine/legacy_v08/common/test_kit.py` | Regression tests for kit. Symbols: KitTests. |
| `engine/legacy_v08/common/test_memory_checkpoint.py` | Memory retrieval and real Agent stage recovery without network calls. Symbols: MemoryCheckpointTests. |
| `engine/legacy_v08/common/test_nomad_limits.py` | Offline regressions for the Nomad executor options. Symbols: NomadLimitsTests. |
| `engine/legacy_v08/common/test_v07_profile.py` | Exercise the actual profile -> Agent args -> provider request without HTTP. Symbols: OutputBudgetTests. |
| `engine/legacy_v08/common/week2_agent_v02.py` | Run a configured A11 task with one-shot, greedy or tree search on Ollama. Symbols: AgentState, write_json, read_prompt, extract_code, fingerprint, log_tail, candidate_cpu_settings, candidate_command.... |
| `engine/legacy_v08/fivepc/cactus_adapter.py` | Cactus outer split matches bundled MLE-bench (test_size=.19, random_state=0). Symbols: prepare, score. |
| `engine/legacy_v08/fivepc/io_utils.py` | Legacy compatibility module: io utils. Symbols: stamp, read, write, sha, checked_copy, candidate_env. |
| `engine/legacy_v08/model_backends/__init__.py` | Provider-neutral model generation adapters. |
| `engine/legacy_v08/model_backends/base.py` | Legacy compatibility module: base. Symbols: classify_error, is_secret_key, ModelProfile, GenerationResult. |
| `engine/legacy_v08/model_backends/factory.py` | Legacy compatibility module: factory. Symbols: profile_for, create_backend. |
| `engine/legacy_v08/model_backends/langchain_chat.py` | Lazy LangChain provider loading; no vendor SDK is needed for Ollama-only runs. Symbols: normalize_message, LangChainBackend. |
| `engine/legacy_v08/model_backends/ollama_native.py` | Legacy compatibility module: ollama native. Symbols: OllamaNativeBackend. |
| `engine/legacy_v08/profile_official.json` | Official model profile referencing an environment variable. |
| `engine/legacy_v08/requirements-linux-cp310.lock` | Dependency/version specification. |
| `engine/legacy_v08/task_config.py` | Load task-specific data, output contracts, metrics and evaluator entry points. Symbols: TaskConfig. |
| `engine/legacy_v08/test_stage_a.py` | Regression tests for stage a. Symbols: Interrupted, StageA. |
| `engine/legacy_v08/test_stage_b.py` | Regression tests for stage b. Symbols: StageB. |
| `engine/legacy_v08/test_stage_c.py` | Regression tests for stage c. Symbols: StageC. |
| `engine/legacy_v08/test_stage_d.py` | Regression tests for stage d. Symbols: StageD. |
| `engine/legacy_v08/tree_search.py` | Bounded draft/debug/improve search over candidate programs. Symbols: TreeSearchPolicy, tree_snapshot. |
| `engine/legacy_v08/verify_release.py` | Check the SHA-256 of all files delivered in the v08 release. Symbols: sha, verify. |
| `engine/legacy_v08/week2_agent.py` | Run a configured A11 task with one-shot, greedy or tree search on Ollama. Symbols: AgentState, write_json, read_prompt, extract_code, fingerprint, log_tail, candidate_cpu_settings, candidate_command.... |

## engine/requirements-offline.lock

| File | Role / public symbols |
|---|---|
| `engine/requirements-offline.lock` | Dependency/version specification. |

## engine/requirements-s2.lock

| File | Role / public symbols |
|---|---|
| `engine/requirements-s2.lock` | Dependency/version specification. |

## engine/templates

| File | Role / public symbols |
|---|---|
| `engine/templates/s2/meta/campaign_reflect.md` | Harness template: campaign reflect. |
| `engine/templates/s2/meta/improve.md` | Harness template: improve. |
| `engine/templates/s2/meta/plan.md` | Harness template: plan. |
| `engine/templates/s2/meta/reflect.md` | Harness template: reflect. |
| `engine/templates/s2/task/version_reflect.md` | Harness template: version reflect. |
| `engine/templates/s2/v000/policy/strategy.json` | Harness template: strategy. |
| `engine/templates/s2/v000/prompts/debug.md` | Harness template: debug. |
| `engine/templates/s2/v000/prompts/generate.md` | Harness template: generate. |
| `engine/templates/s2/v000/prompts/system.md` | Harness template: system. |

## engine/tests

| File | Role / public symbols |
|---|---|
| `engine/tests/__init__.py` | Python package initializer. |
| `engine/tests/s2/__init__.py` | v09.2 tests; no network or paid API. |
| `engine/tests/s2/helpers.py` | Implementation for helpers. Symbols: Case. |
| `engine/tests/s2/test_admission.py` | Regression tests for admission. Symbols: Admission. |
| `engine/tests/s2/test_archive.py` | Regression tests for archive. Symbols: Archive. |
| `engine/tests/s2/test_b2_01.py` | Offline B2 fixtures. No transport beyond deterministic model responses. Symbols: B2. |
| `engine/tests/s2/test_behavior.py` | Regression tests for behavior. Symbols: RepairReproduction, CombinedController, ContractActualRequests. |
| `engine/tests/s2/test_budget.py` | Regression tests for budget. Symbols: Budget. |
| `engine/tests/s2/test_campaign.py` | Regression tests for campaign. Symbols: PromoteTransport, AllInvalidTransport, Campaign. |
| `engine/tests/s2/test_capabilities.py` | Regression tests for capabilities. Symbols: Catalog. |
| `engine/tests/s2/test_changes.py` | Regression tests for changes. Symbols: Changes. |
| `engine/tests/s2/test_context.py` | Regression tests for context. Symbols: Context. |
| `engine/tests/s2/test_end_to_end.py` | Regression tests for end to end. Symbols: EndToEnd. |
| `engine/tests/s2/test_evaluation.py` | Regression tests for evaluation. Symbols: Evaluation. |
| `engine/tests/s2/test_evidence01.py` | Evidence01 offline end-to-end tests with deterministic Task/Meta. Symbols: Evidence. |
| `engine/tests/s2/test_extensions_linux.py` | Regression tests for extensions linux. Symbols: LinuxExtensions. |
| `engine/tests/s2/test_gateway.py` | Regression tests for gateway. Symbols: Gateway. |
| `engine/tests/s2/test_grade_sealed.py` | Regression tests for grade sealed. Symbols: Grade. |
| `engine/tests/s2/test_independent01.py` | Regression tests for independent01. Symbols: Independent. |
| `engine/tests/s2/test_inheritance.py` | Regression tests for inheritance. Symbols: Inheritance. |
| `engine/tests/s2/test_interventions.py` | Regression tests for interventions. Symbols: effect, Interventions. |
| `engine/tests/s2/test_investigation.py` | Stage 2 budget, durable query turns and seven-tool boundary offline checks. Symbols: controller, evidence, query, Turns, Investigation, Sequence, qone, state_for.... |
| `engine/tests/s2/test_memory.py` | Regression tests for memory. Symbols: Memory. |
| `engine/tests/s2/test_meta.py` | Regression tests for meta. Symbols: Meta. |
| `engine/tests/s2/test_observations.py` | Regression tests for observations. Symbols: Observations. |
| `engine/tests/s2/test_output_hf01.py` | Regression tests for output hf01. Symbols: OutputChecks. |
| `engine/tests/s2/test_planfix_contract.py` | Regression tests for planfix contract. Symbols: PlanFixContract. |
| `engine/tests/s2/test_planfix_transition.py` | Regression tests for planfix transition. Symbols: PlanFixTransition. |
| `engine/tests/s2/test_policy.py` | Regression tests for policy. Symbols: Policy. |
| `engine/tests/s2/test_protocol.py` | Regression tests for protocol. Symbols: Protocol. |
| `engine/tests/s2/test_reflection.py` | Independent Stage 1 fixture suite; never runs a real model or dataset. Symbols: Stage1. |
| `engine/tests/s2/test_reports.py` | Regression tests for reports. Symbols: Reports. |
| `engine/tests/s2/test_resume.py` | Regression tests for resume. Symbols: Resume. |
| `engine/tests/s2/test_search_policy.py` | Stage 2 production controller path, exact offline fixture functions only. Symbols: change_cases, PolicyTransport, SearchPolicy. |
| `engine/tests/s2/test_selection.py` | Regression tests for selection. Symbols: Selection. |
| `engine/tests/s2/test_smoke_receipts.py` | Regression tests for smoke receipts. Symbols: SmokeReceipts. |
| `engine/tests/s2/test_spooky.py` | Regression tests for spooky. Symbols: Spooky. |
| `engine/tests/s2/test_stage3.py` | V09.5 Stage 3 acceptance; no real transport or candidate scripts. Symbols: evidence, QueryOnce, snapshot, Stage3. |
| `engine/tests/s2/test_task.py` | Regression tests for task. Symbols: Task. |
| `engine/tests/s2/test_versions.py` | Regression tests for versions. Symbols: Versions. |
| `engine/tests/s3/__init__.py` | Python package initializer. |
| `engine/tests/s3/test_net01.py` | Regression tests for net01. Symbols: Network. |
| `engine/tests/s3/test_net02_clock.py` | Regression tests for net02 clock. Symbols: Test03. |
| `engine/tests/s3/test_p0.py` | Regression tests for p0. Symbols: V093. |
| `engine/tests/s3/test_rc03_review.py` | RC03 independent-review regressions. Every transport here is a mock, never network. Symbols: MockError, FailingImplementation, MockProvider, Review. |
| `engine/tests/s3/test_rc04_dual_models.py` | RC04 offline HTTP-boundary regressions. All credentials are fresh synthetic values. Symbols: FakeHTTP, DualModels. |
| `engine/tests/s3/test_requalify.py` | Regression tests for requalify. Symbols: Rebind. |
| `engine/tests/test_acceptance_gaps.py` | Regression tests for acceptance gaps. Symbols: LeafSplitTests, PredictionRecoveryTests. |
| `engine/tests/test_best_weights.py` | Regression tests for best weights. Symbols: BestWeightTests. |
| `engine/tests/test_fixture_recovery.py` | Regression tests for fixture recovery. Symbols: OfflineRecoveryTests. |
| `engine/tests/test_foundation.py` | Regression tests for foundation. Symbols: Cut, Tests. |
| `engine/tests/test_linux_development.py` | Regression tests for linux development. Symbols: WorkspaceTests, VersionIntegrityTests, RuntimeTests, TableTests, HookTests, PromotionTests, ArchiveTests, AcceptanceTests. |
| `engine/tests/test_manual_sandbox.py` | Regression tests for manual sandbox. Symbols: ManualSandboxTests. |
| `engine/tests/test_media_and_cancel.py` | Regression tests for media and cancel. Symbols: Workspace, MediaTests, CancelTests, MemoryRestoreTests. |
| `engine/tests/test_queue_and_policy.py` | Regression tests for queue and policy. Symbols: QueueAndPolicyTests. |
| `engine/tests/test_rc13_budget_activation.py` | Regression tests for rc13 budget activation. Symbols: RC13Corrections. |
| `engine/tests/test_redaction_acceptance.py` | Regression tests for redaction acceptance. Symbols: RedactionAcceptanceTests. |
| `engine/tests/test_sandbox_qualification.py` | Regression tests for sandbox qualification. Symbols: SandboxQualificationTests. |
| `engine/tests/test_schedule.py` | Regression tests for schedule. Symbols: Schedule. |

## engine/tools

| File | Role / public symbols |
|---|---|
| `engine/tools/__init__.py` | Python package initializer. |
| `engine/tools/audit_behavior.py` | Read-only offline historical behavior audit; never emits candidate source. Symbols: audit, main. |
| `engine/tools/browser_acceptance.py` | Exercise rendered offline pages in a local Firefox WebDriver session. Symbols: instrument, browser, accept. |
| `engine/tools/check_net01.py` | Public model directory check, no API credentials and no inference. |
| `engine/tools/export_result.py` | Result archive creation and integrity verification. Symbols: lock_roles, result_path, ensure_export_available, export_result, verify_result. |
| `engine/tools/grade_sealed.py` | Separate trusted grading of sealed outputs. Symbols: verify_seal, resolve_submissions, aggregate, grade_one, main. |
| `engine/tools/launch.py` | Unified CLI for check, launch, status, backup and export. Symbols: release_hash, paths_for, gate, verify_gate, confirm_release, authorize_models, task_dir, main. |
| `engine/tools/preflight.py` | Real-machine sandbox, task and reference qualification. Symbols: check_host, check_task, check_reference. |
| `engine/tools/prepare_data.py` | Prepare and validate authorized local competition data. Symbols: prepare. |
| `engine/tools/prepare_net03.py` | Read-only NET02 source -> one new NET03 base. Never calls an API. Symbols: prepare. |
| `engine/tools/prepare_planfix01.py` | Read-only preflight by default. Never calls a model or executes historical code. Symbols: anchored_result, time_check, check_source, offline_view, prepare, main. |
| `engine/tools/probe_api.py` | Single local API probe budget; no default network access. Symbols: reserve_probe_call, ProbeTransport, run_probe. |
| `engine/tools/reference_candidate.py` | Small trusted non-model reference per task; no official test is mounted. Symbols: main. |
| `engine/tools/spooky_data_probe.py` | Trusted local data-path probe; no model API, no Kaggle, not a real RSI run. Symbols: main. |
| `engine/tools/spooky_reference.py` | Developer-authored fixed solve.py for non-model validation only. Symbols: rows, main. |

## offline_guard

| File | Role / public symbols |
|---|---|
| `offline_guard/sitecustomize.py` | Implementation for sitecustomize. Symbols: guard. |

## run

| File | Role / public symbols |
|---|---|
| `run/_launch.sh` | Linux/WSL shell entry point for  launch. |
| `run/backup.sh` | Linux/WSL shell entry point for backup. |
| `run/check.sh` | Linux/WSL shell entry point for check. |
| `run/export.sh` | Linux/WSL shell entry point for export. |
| `run/jigsaw.sh` | Linux/WSL shell entry point for jigsaw. |
| `run/leaf.sh` | Linux/WSL shell entry point for leaf. |
| `run/may.sh` | Linux/WSL shell entry point for may. |
| `run/nomad.sh` | Linux/WSL shell entry point for nomad. |
| `run/setup.sh` | Linux/WSL shell entry point for setup. |
| `run/spooky.sh` | Linux/WSL shell entry point for spooky. |
| `run/status.sh` | Linux/WSL shell entry point for status. |

## scripts

| File | Role / public symbols |
|---|---|
| `scripts/check_public_release.py` | Public-file allowlist, integrity and credential pattern audit. Symbols: main. |

## Generated source manifest

`RELEASE_MANIFEST.json`: SHA-256 and byte size of each reviewed source file. It contains no run ledger or dataset hashes.

- `.gitattributes`: enforce LF text checkout for the verified source snapshot.
- `docs/FILE_INDEX.md`: this complete source index.
