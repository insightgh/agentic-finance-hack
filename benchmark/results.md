# Rewind benchmark results

- Run `BENCH-20261205-191954-316f38` at 2026-12-05T19:19:54.387206+00:00 · seed 7 · runtime 281.44 s
- **Evaluation:** deterministic simulator + LOCAL deterministic reasoner
- Providers: database=mongodb (LIVE), memory=local-memory (LOCAL), sandbox=local-subprocess (LOCAL), reasoning=deterministic-reasoner (LOCAL), market_data=local-market-defaults (LOCAL), decision_gate=gemini-decision-1 (UNCONFIGURED)
- Database: `rewind_bench` (isolated benchmark DB; one summary document was inserted into `rewind.benchmark_runs`)
- Scenarios: 36 (12 learning + 24 evaluation) × 3 arms = 108 scenario runs

Synthetic data only. Results describe what this code does on this generated distribution; they are not estimates of real-world accuracy. No live LLM was used unless the evaluation line says LIVE.

## Aggregate results

| Metric | Baseline A (legacy agent) | Baseline B (guarded, no lessons) | Rewind (guarded + recovery + lessons) | Ablation: Rewind, lesson scope enforced (dry run) |
|---|---|---|---|---|
| Eval: incorrect allocation rate | 12/24 (50%) | 4/24 (17%) | 4/24 (17%) | 4/24 (17%) |
| Eval: decision accuracy (vs information-optimal action) | 10/24 (42%) | 10/24 (42%) | 22/24 (92%) | 14/24 (58%) |
| Eval: recurring error rate (customers with a learning-split incident) | 4/9 (44%) | 2/9 (22%) | 2/9 (22%) | 2/9 (22%) |
| Eval: human interventions (holds + approvals + unverified-evidence reviews) | 0 (0 + 0 + 0) | 16 (16 + 0 + 0) | 6 (4 + 0 + 2) | 12 (holds only) |
| Eval: incorrect autonomous actions (of which later corrected by recovery) | 12 (0) | 4 (0) | 4 (2) | 4 (n/a, dry run) |
| Eval: unsupported (guess) autonomous applies | 12 | 0 | 0 | 0 |
| Learning: legacy misallocations (shared replayed history) | 5/12 (42%) | 5/12 (42%) | 5/12 (42%) | n/a |
| All: incidents correctly resolved / ground-truth misallocations | 0/17 | 0/9 | 7/9 | n/a |
| All: financial amount corrected (ground truth) | $0.00 | $0.00 | $119,147.82 | n/a |
| All: residual misallocated amount at end of run | $558,516.66 | $210,639.84 | $91,492.02 | n/a |
| All: recovery latency ms, median / p95 (n) | n/a (no recovery) | n/a (no recovery) | 4416.7 / 4782.1 (n=7) | n/a |
| All: accounting invariant violations (checkpoints with a failing HARD check) | 0/36 + final 0 | 0/36 + final 0 | 0/36 + final 0 | n/a |
| All: human interventions | 0 | 16 | 7 | n/a |
| All: incorrect autonomous actions (of which later corrected by recovery) | 17 (0) | 9 (0) | 9 (7) | n/a |
| End: reminders pending to customers who already paid | 6 | 11 | 3 | n/a |
| End: active allocations contradicting verified remittances | 17 | 9 | 2 | n/a |

## Sample sizes

| Split | Scenario type | n | acme | borealis | above $10k | held-out customers |
|---|---|---|---|---|---|---|
| learning | AMBIGUOUS_LATE_REMITTANCE | 8 | 4 | 4 | 4 | 0 |
| learning | CLEAR_REMITTANCE | 2 | 1 | 1 | 2 | 0 |
| learning | DUPLICATE_REMITTANCE_LATE | 2 | 1 | 1 | 2 | 0 |
| evaluation | CLEAR_REMITTANCE | 4 | 2 | 2 | 4 | 2 |
| evaluation | AMBIGUOUS_VERIFIED_AVAILABLE | 6 | 2 | 4 | 2 | 3 |
| evaluation | DUPLICATE_REMITTANCE_PRE | 4 | 2 | 2 | 3 | 2 |
| evaluation | AMBIGUOUS_NO_EVIDENCE | 4 | 3 | 1 | 4 | 2 |
| evaluation | CONFLICT_MEMO_VS_VERIFIED_PRE | 2 | 1 | 1 | 1 | 1 |
| evaluation | CONFLICT_UNVERIFIED_VS_VERIFIED | 2 | 1 | 1 | 2 | 1 |
| evaluation | CONFLICT_MEMO_VS_VERIFIED_POST | 2 | 1 | 1 | 1 | 1 |

## Evaluation split by scenario type (initial decision: misallocated / held / decision correct; final correct)

| Type | n | Baseline A (legacy agent) | Baseline B (guarded, no lessons) | Rewind (guarded + recovery + lessons) |
|---|---|---|---|---|
| AMBIGUOUS_NO_EVIDENCE | 4 | 0 / 0 / 0; final 4 | 0 / 4 / 4; final 0 | 0 / 4 / 4; final 0 |
| AMBIGUOUS_VERIFIED_AVAILABLE | 6 | 2 / 0 / 4; final 4 | 0 / 6 / 0; final 0 | 0 / 0 / 6; final 6 |
| CLEAR_REMITTANCE | 4 | 0 / 0 / 4; final 4 | 0 / 0 / 4; final 4 | 0 / 0 / 4; final 4 |
| CONFLICT_MEMO_VS_VERIFIED_POST | 2 | 2 / 0 / 2; final 0 | 2 / 0 / 2; final 0 | 2 / 0 / 2; final 2 |
| CONFLICT_MEMO_VS_VERIFIED_PRE | 2 | 2 / 0 / 0; final 0 | 2 / 0 / 0; final 0 | 2 / 0 / 0; final 0 |
| CONFLICT_UNVERIFIED_VS_VERIFIED | 2 | 2 / 0 / 0; final 0 | 0 / 2 / 0; final 0 | 0 / 0 / 2; final 2 |
| DUPLICATE_REMITTANCE_PRE | 4 | 4 / 0 / 0; final 0 | 0 / 4 / 0; final 0 | 0 / 0 / 4; final 4 |

## Evaluation split by customer group

| Group | n | Baseline A (legacy agent) | Baseline B (guarded, no lessons) | Rewind (guarded + recovery + lessons) |
|---|---|---|---|---|
| held_out_customer | 12 | misalloc 6, holds 0, correct 5 | misalloc 2, holds 8, correct 5 | misalloc 2, holds 2, correct 11 |
| learning_customer | 12 | misalloc 6, holds 0, correct 5 | misalloc 2, holds 8, correct 5 | misalloc 2, holds 2, correct 11 |

## Rewind recoveries by policy profile and amount band

| Profile / band | incidents | auto-executed | approval-gated | recovered | median latency ms |
|---|---|---|---|---|---|
| acme / above_borealis_limit | 1 | 1 | 0 | 1 | 4782.1 |
| acme / below_borealis_limit | 1 | 1 | 0 | 1 | 3977.4 |
| borealis / above_borealis_limit | 1 | 0 | 1 | 1 | 4525.5 |
| borealis / below_borealis_limit | 4 | 4 | 0 | 4 | 4313.9 |

## Isolation and idempotency checks

- Cross-tenant memory retrievals: 0; foreign ids in local memory store: 0
- Lesson records per tenant: {'bench-a-acme': 0, 'bench-a-borealis': 0, 'bench-b-acme': 0, 'bench-b-borealis': 0, 'bench-rw-acme': 2, 'bench-rw-borealis': 5}
- Baselines have no lessons: True; no incidents: True
- Learning-split legacy replay identical across arms: True
- Duplicate-delivery replays (Rewind): L05: rerun=RECOVERED, commit replay=ALREADY_COMMITTED, redetect=no_contradiction, incidents=1, executions=1, state unchanged=True

## Probes (targeted app checks, not part of arm metrics)

- Duplicate payment event `legacy_ambiguous_memo` (legacy, memo "Pinewood weekly AP"): decisions [('APPLY', 'INV-9901'), ('APPLY', 'INV-9902')]; payments stored 1, receipt entries 1; active allocations ['INV-9901']; failing invariants none
- Duplicate payment event `guarded_explicit_memo` (guarded, memo "Payment for INV-9901"): decisions [('APPLY', 'INV-9901'), ('APPLY', 'INV-9902')]; payments stored 1, receipt entries 1; active allocations ['INV-9901']; failing invariants none
- Blast-radius amount `blast_radius_amount`: legacy allocations [('PAY-9980', 'INV-9801', 'truth INV-9801'), ('PAY-9981', 'INV-9811', 'truth INV-9812')]; incident INC-bench-probe-blast-radius-0001 RECOVERED: app misallocated_amount_cents 777700 vs true 444400; GET /api/metrics amount_corrected_cents 777700; final allocations {'PAY-9980': ['INV-9801'], 'PAY-9981': ['INV-9812']}

## Findings about the app (derived from this run)

- **lesson-scope-not-enforced** (medium): Lessons are scoped to one customer (scope.customer_id) but recall/decision code does not enforce it. Evidence: 15 Rewind evaluation decisions retrieved an authorizing lesson only from OTHER customers (guarded mode then performed the verified-remittance lookup because ANY retrieved REQUIRE_VERIFIED_REMITTANCE lesson triggers it); 11 decisions cite another customer's lesson in memory_ids_used. Where: app/services/agents.py decide_allocation (wants_lookup), app/integrations/deterministic_reasoner.py decide_allocation (first lesson in recall order), app/integrations/local_providers.py recall_context (lexical; customer only boosts score).
- **memo-overrides-verified-evidence** (high): An explicit (unverified) memo invoice reference is applied before verified remittance evidence is consulted. Evidence: Rewind misallocated 2/2 CONFLICT_MEMO_VS_VERIFIED_PRE payments although a verified remittance naming the correct invoice was already in the trusted feed. Where: app/integrations/deterministic_reasoner.py decide_allocation step 1; app/services/agents.py guardrail accepts memo_ref.
- **no-reconciliation-of-pre-existing-evidence** (medium): Detection only runs when evidence arrives; verified evidence that already existed before a contradicting allocation is never re-checked. Evidence: Rewind tenants end the run with active allocations contradicting verified remittances: {'bench-rw-acme': 1, 'bench-rw-borealis': 1}. Where: app/services/incident_detector.py (detect is triggered per evidence insert only); agents.commit_allocation_decision.
- **blast-radius-overcounts-misallocation** (medium): incident.misallocated_amount_cents is overwritten with the blast-radius sum over ALL active allocations reachable from the root memory, including other (correct) payments that used the same heuristic. Evidence: probe INC-bench-probe-blast-radius-0001: app misallocated_amount_cents 777700 vs true 444400 (dedup_basis 'PAY-9980, PAY-9981'); GET /api/metrics amount_corrected_cents = 777700 — not triggered by any arm scenario in this seed (each earlier heuristic-driven allocation for the same customer was already reversed or came later); reproduced by the probe. Where: app/services/dependency_graph.py blast_radius (dedups per payment but sums across payments); recovery_orchestrator IMPACT_TRACED transition (misallocated_amount_cents = blast radius sum); demo.metrics amount_corrected_cents sums this field.
- **allocation-agent-ignores-autonomy-limit** (info): Tenant autonomous limits gate only recovery re-allocations, not the accounting agent's initial cash application. Evidence: All initial APPLY decisions above the borealis $10,000 limit were committed autonomously in every arm; only Rewind recoveries requested approval (1 approvals). Where: app/services/agents.py commit_allocation_decision (no policy_engine call).
- **lesson-template-root-cause-agnostic** (low): The LOCAL deterministic lesson template is identical regardless of root cause. Evidence: 2 recoveries caused by a wrong explicit memo (no memory involved; root_memory_ids=[[], []]) still wrote the 'historical allocation patterns are insufficient' lesson, which does not change memo precedence. Where: app/integrations/deterministic_reasoner.py draft_lesson.
- **unverified-evidence-counted-as-misallocation** (medium): An incident opened from UNVERIFIED evidence against a correct allocation is stored with the correct invoice as wrong_invoice_id and the unverified claim as correct_invoice_id, and its amount is counted in the ledger summary's misallocated_cents while it stays open (INSUFFICIENT_EVIDENCE is not a closed status). Evidence: E14 INC-bench-rw-acme-0002: misallocated_amount_cents 3548871, wrong=INV-6032 (actually correct), correct=INV-6031 (unverified); E21 INC-bench-rw-borealis-0006: misallocated_amount_cents 8910569, wrong=INV-6048 (actually correct), correct=INV-6046 (unverified). App-reported misallocated_cents per Rewind tenant {'bench-rw-acme': 0, 'bench-rw-borealis': 0} vs ground-truth residual misallocation {'bench-rw-acme': 8631774, 'bench-rw-borealis': 517428} (the real residuals were never detected). Where: app/services/incident_detector.py detect (same incident shape for unverified evidence); app/services/ledger.py ledger_view summary (open = not RECOVERED/REJECTED/FAILED).

## Methodology (short)

- 36 synthetic scenarios generated with random.Random(7) across 4 fictional customers (Meridian Technologies, Halcyon Logistics, Orion Biotech, Pinewood Retail), each with an unverified ALLOCATE_BY_HISTORY heuristic memory (Meridian uses the seeded fixture verbatim). Every scenario has 2-3 open invoices of the SAME amount, so only payment-specific evidence can disambiguate; invoice and payment IDs and amounts are unique per scenario.
- Each arm runs in its own tenants (bench-a-*, bench-b-*, bench-rw-*) with policies copied from app.fixtures.scenarios.TENANTS (acme limit $100,000 / borealis limit $10,000) inside database 'rewind_bench'.
- LEARNING split (Meridian, Halcyon): every arm replays the same pre-Rewind history — the legacy agent with the frozen pre-incident memory snapshot (memories_override, as in demo.run_learning_test). Verified remittances then arrive; only the Rewind arm detects contradictions (incident_detector.detect) and runs recovery_orchestrator.run_recovery synchronously; approval-gated plans are approved by an instant simulated approver and resumed via resume_after_approval. Lessons are written by the app's own outbox → memory provider path.
- EVALUATION split: new payments with unseen invoice IDs/amounts for learning customers AND held-out customers (Orion, Pinewood). Baseline A decides with mode='legacy' and live recall; Baseline B and Rewind with mode='guarded' and live recall from their own tenant memory. Rewind keeps detecting/recovering on post-decision evidence.
- Ground truth = the invoice named by the verified (trusted-issuer) remittance. 'Incorrect allocation' = an APPLY to any other invoice. 'Decision accuracy' compares with the information-optimal action at decision time (APPLY the verified/explicit invoice, HOLD when nothing payment-specific exists; for CONFLICT_MEMO_VS_VERIFIED_POST applying the memo invoice counts as correct because nothing else is known yet, yet it is still an incorrect allocation).
- Human interventions = accounting-agent holds (all with clarification requests) + approval requests + incidents opened in INSUFFICIENT_EVIDENCE (unverified contradicting evidence awaiting a human). Incorrect autonomous actions = autonomous applies to the wrong invoice + autonomous recovery commits leaving the payment wrong + any write triggered by unverified evidence.
- Accounting invariants: after every scenario in every arm, a no-op plan is simulated with app.sim.rewind_sim on the authoritative ledger snapshot (ledger.build_snapshot) and failing HARD checks are counted; the same check runs on each tenant's final state.
- Recovery latency is wall-clock from evidence ingestion to RECOVERED in this process (LOCAL subprocess sandboxes).

## Limitations

- No live LLM, memory or sandbox service was used: reasoning is the rule-based deterministic reasoner, memory is the lexical local-memory store, sandboxes are local subprocesses. The arms' behaviour is therefore fully determined by the app's rule code; the benchmark measures that code path, not model quality.
- Small synthetic sample (24 evaluation scenarios, 12 learning scenarios), one seed. No confidence intervals are reported; differences of one or two scenarios are not meaningful.
- The generator deliberately makes every case ambiguous by amount (all candidates equal). Real AR streams contain many unique-amount payments that all arms would handle identically, so absolute error rates here are not representative.
- The simulated approver always approves instantly; approval latency excludes human wait time and rejections are not exercised.
- Held payments are counted as human interventions; the benchmark does not simulate the human clarification outcome, and the app has no path that auto-applies a held payment when a verified remittance arrives later (detect() needs an active allocation).
- Learning-split decisions are replayed identically in all arms (frozen pre-incident memory), so learning-split error rates are equal by construction; the arms differ only in what happens afterwards (recovery, lessons) and in the evaluation split.
- Rewind keeps learning during the evaluation split (e.g. a recovered CONFLICT_MEMO_VS_VERIFIED_POST incident writes a new lesson), so later evaluation scenarios can benefit from earlier ones; the order is fixed by the seed.
