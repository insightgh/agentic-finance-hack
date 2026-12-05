// Types for the Rewind backend API (docs/API_CONTRACT.md, v1).
// All money values are integer cents (`*_cents`). All dates are ISO strings.

export type ProviderMode = 'LIVE' | 'LOCAL' | 'UNCONFIGURED' | 'ERROR';

// ---------------------------------------------------------------- health

export interface ProviderStatus {
  name: string;
  mode: ProviderMode;
  target?: string | null;
  detail?: string | null;
  latency_ms?: number | null;
}

export type ProviderKey = 'database' | 'memory' | 'sandbox' | 'reasoning' | 'market_data' | 'decision_gate';

export interface HealthResponse {
  status: string;
  app_env: string;
  demo_mode: boolean;
  providers: Partial<Record<ProviderKey, ProviderStatus>> & Record<string, ProviderStatus | undefined>;
  change_stream?: { active: boolean; detail?: string | null } | null;
}

// ---------------------------------------------------------------- tenants

export type TenantProfile = 'AUTONOMY' | 'CONSERVATIVE';

export interface TenantPolicy {
  policy_id?: string;
  autonomous_reallocation_limit_cents: number;
  refunds_require_approval?: boolean;
  ambiguous_evidence_requires_approval?: boolean;
  can_cancel_pending_reminders?: boolean;
  approver_role: string;
  version?: number;
  updated_at?: string;
  [key: string]: unknown;
}

export interface Tenant {
  tenant_id: string;
  name: string;
  profile: TenantProfile;
  state_version: number;
  policy: TenantPolicy;
  seeded?: boolean;
}

// ---------------------------------------------------------------- ledger

export type InvoiceStatus = 'OPEN' | 'OVERDUE' | 'PAID' | 'PARTIALLY_PAID';

export interface Invoice {
  invoice_id: string;
  customer_id: string;
  customer_name: string;
  original_amount_cents: number;
  outstanding_amount_cents: number;
  currency: string;
  issue_date: string;
  due_date: string;
  status: InvoiceStatus;
  days_past_due: number;
  version: number;
}

export type PaymentStatus = 'APPLIED' | 'UNAPPLIED' | 'PARTIALLY_APPLIED';

export interface Payment {
  payment_id: string;
  customer_id: string;
  amount_cents: number;
  currency: string;
  received_at: string;
  original_memo: string;
  allocated_cents: number;
  unapplied_cents: number;
  status: PaymentStatus;
}

export type AllocationKind = 'APPLICATION' | 'REVERSAL';
export type AllocationStatus = 'ACTIVE' | 'REVERSED' | 'POSTED';

export interface Allocation {
  allocation_id: string;
  payment_id: string;
  invoice_id: string;
  amount_cents: number;
  kind: AllocationKind;
  status: AllocationStatus;
  reversal_of: string | null;
  reversed_by: string | null;
  incident_id: string | null;
  created_by: string;
  created_at: string;
}

export type JournalEntryType =
  | 'INVOICE_ISSUED'
  | 'PAYMENT_RECEIPT'
  | 'PAYMENT_APPLICATION'
  | 'APPLICATION_REVERSAL'
  | 'REFUND';

export interface JournalLine {
  account: string;
  amount_cents: number;
}

export interface JournalEntry {
  journal_entry_id: string;
  entry_type: JournalEntryType;
  debit_lines: JournalLine[];
  credit_lines: JournalLine[];
  currency?: string;
  reference_payment_id?: string | null;
  reference_invoice_id?: string | null;
  compensates_entry_id?: string | null;
  incident_id?: string | null;
  created_at?: string;
  idempotency_key?: string;
}

export type CollectionStatus = 'PENDING' | 'CANCELED' | 'SENT';

export interface CollectionAction {
  collection_action_id: string;
  invoice_id: string;
  customer_id: string;
  action_type: string;
  status: CollectionStatus;
  scheduled_for: string;
  amount_cents: number;
  created_by: string;
  canceled_by_incident: string | null;
  message_preview: string;
}

export type ForecastBasis = 'OVERDUE_RISK' | 'DUE_DATE';

export interface ForecastLine {
  invoice_id: string;
  expected_date: string;
  amount_cents: number;
  confidence_bps: number;
  weighted_cents: number;
  basis: ForecastBasis;
}

export interface ForecastBucket {
  label: string;
  amount_cents: number;
  weighted_cents: number;
}

export interface Forecast {
  forecast_id: string;
  version: number;
  generated_by: string;
  as_of: string;
  lines: ForecastLine[];
  total_expected_cents: number;
  weighted_expected_cents: number;
  buckets: ForecastBucket[];
}

export interface LedgerSummary {
  cash_received_cents: number;
  outstanding_receivables_cents: number;
  unapplied_cash_cents: number;
  misallocated_cents: number;
  incidents_total: number;
  incidents_open: number;
  human_interventions: number;
  lessons_learned: number;
  journal_entry_count: number;
  /** Optional extra reported by the backend. */
  ar_ledger_cents?: number;
}

export interface Ledger {
  tenant_id: string;
  state_version: number;
  as_of: string;
  invoices: Invoice[];
  payments: Payment[];
  allocations: Allocation[];
  journal_entries: JournalEntry[];
  collection_actions: CollectionAction[];
  forecast: Forecast | null;
  /** Previous forecasts, newest first. */
  forecast_history: Forecast[];
  summary: LedgerSummary;
}

// ---------------------------------------------------------------- dependency graph

export type DependencyNodeType =
  | 'memory'
  | 'evidence'
  | 'agent_action'
  | 'allocation'
  | 'invoice'
  | 'payment'
  | 'journal_entry'
  | 'collection_action'
  | 'forecast'
  | 'incident'
  | 'recovery'
  | 'lesson';

export type DependencyNodeStatus = 'normal' | 'affected' | 'invalidated' | 'pending' | 'repaired' | 'evidence';
export type DependencyEdgeStatus = 'normal' | 'affected' | 'repaired';

export interface DependencyNode {
  id: string;
  type: DependencyNodeType;
  label: string;
  subtitle?: string | null;
  status: DependencyNodeStatus;
  data: Record<string, unknown>;
}

export interface DependencyEdge {
  id: string;
  source: string;
  target: string;
  relationship: string;
  status: DependencyEdgeStatus;
}

export interface DependencyGraph {
  nodes: DependencyNode[];
  edges: DependencyEdge[];
  root_ids: string[];
  traversal?: { method: string; max_depth: number; visited: number } | null;
  incident_id?: string | null;
}

// ---------------------------------------------------------------- incidents

export type IncidentStatus =
  | 'DETECTED'
  | 'INVESTIGATING'
  | 'IMPACT_TRACED'
  | 'PLANNING'
  | 'SIMULATING'
  | 'VALIDATING'
  | 'EXECUTING'
  | 'AWAITING_APPROVAL'
  | 'MEMORY_UPDATING'
  | 'RECOVERED'
  | 'FAILED'
  | 'STALE_STATE'
  | 'INSUFFICIENT_EVIDENCE'
  | 'REJECTED'
  | 'MEMORY_SYNC_PENDING';

export type PolicyDecision = 'AUTO_EXECUTE' | 'REQUEST_CLARIFICATION' | 'REQUIRE_APPROVAL' | 'DENY';

export interface StageHistoryEntry {
  status: IncidentStatus;
  at: string;
}

export interface Incident {
  incident_id: string;
  tenant_id: string;
  incident_type: string;
  status: IncidentStatus;
  payment_id: string;
  wrong_invoice_id: string;
  correct_invoice_id: string;
  root_memory_ids: string[];
  evidence_ids: string[];
  affected_entity_ids: string[];
  misallocated_amount_cents: number;
  selected_plan_id: string | null;
  base_state_version: number;
  policy_decision: PolicyDecision | null;
  stage_history: StageHistoryEntry[];
  created_at: string;
  resolved_at: string | null;
  // Optional extras (not in the v1 contract, reported by the backend when available)
  detected_via?: string | null;
  approval_id?: string | null;
  contradiction?: Contradiction | null;
  planner?: ReasonerInfo | null;
}

export interface ReasonerInfo {
  provider: string;
  mode: ProviderMode;
  model?: string | null;
  duration_ms?: number | null;
  fallback?: boolean | null;
}

export interface EvidenceContent {
  payment_id?: string;
  customer_id?: string;
  invoice_id?: string;
  amount_cents?: number;
  currency?: string;
  note?: string;
  [key: string]: unknown;
}

export interface Evidence {
  evidence_id: string;
  source_type: 'BANK_REMITTANCE' | 'PAYMENT_MEMO' | string;
  source_identifier: string;
  verified: boolean;
  verification: string;
  content: EvidenceContent;
  content_hash: string;
  received_at: string;
}

export type MemoryStatus = 'ACTIVE' | 'UNVERIFIED' | 'SUPERSEDED' | 'INVALID';

export interface RetrievedMemory {
  memory_id: string;
  content: string;
  status: MemoryStatus | string;
  provider: string;
  score?: number | null;
}

export interface Contradiction {
  field: string;
  current_value: string;
  verified_value: string;
}

export interface Investigation {
  provider: string;
  mode: ProviderMode;
  summary: string;
  suspected_cause: string;
  suspected_memory_ids: string[];
  contradiction: Contradiction | null;
  retrieved_memories: RetrievedMemory[];
  uncertainties: string[];
  // Optional extras
  confidence?: string | number | null;
  model?: string | null;
  fallback?: boolean | null;
  fallback_error?: string | null;
  supporting_evidence_ids?: string[];
  memory_provider?: string | null;
  memory_mode?: ProviderMode | null;
}

export type ImpactClass =
  | 'MISALLOCATED_AMOUNT'
  | 'INCORRECT_STATUS'
  | 'ACCOUNTING_ENTRY'
  | 'PENDING_ACTION'
  | 'INCORRECT_FORECAST';

export interface BlastRadiusItem {
  node_id: string;
  type: DependencyNodeType | string;
  label: string;
  impact_class: ImpactClass | string;
  amount_cents: number;
  path: string[];
}

export interface BlastRadius {
  root_node_ids: string[];
  affected: BlastRadiusItem[];
  misallocated_amount_cents: number;
  potential_exposure_cents: number;
  realized_loss_cents: number;
  forecast_impact?: {
    before_weighted_cents: number;
    corrected_weighted_cents: number;
    timing_shift?: string | null;
  } | null;
  naive_sum_cents: number;
  dedup_basis: string;
  traversal_method: string;
  max_depth?: number;
}

export type PlanOperationType =
  | 'REVERSE_ALLOCATION'
  | 'APPLY_PAYMENT'
  | 'CANCEL_PENDING_REMINDER'
  | 'RECALCULATE_FORECAST'
  | 'REQUEST_CLARIFICATION'
  | 'REQUEST_APPROVAL'
  | 'PROPOSE_REFUND';

export interface PlanOperation {
  type: PlanOperationType | string;
  allocation_id?: string | null;
  payment_id?: string | null;
  invoice_id?: string | null;
  amount_cents?: number | null;
  collection_action_id?: string | null;
  reason?: string | null;
}

export type ValidationSeverity = 'HARD' | 'APPROVAL' | 'INFO';

export interface ValidationResult {
  code: string;
  description: string;
  passed: boolean;
  severity: ValidationSeverity;
  detail?: string | null;
}

export type PlanVerdict = 'PASS' | 'FAIL' | 'REVIEW';
export type PlanStatus = 'CANDIDATE' | 'REJECTED' | 'SELECTED' | 'EXECUTED' | 'AWAITING_APPROVAL' | 'NOT_SELECTED';

export interface InvoiceDiff {
  invoice_id: string;
  before: { outstanding_amount_cents: number; status: InvoiceStatus | string };
  after: { outstanding_amount_cents: number; status: InvoiceStatus | string };
}

export interface CollectionDiff {
  collection_action_id: string;
  before: CollectionStatus | string;
  after: CollectionStatus | string;
}

export interface PlanDiff {
  invoices: InvoiceDiff[];
  cash_before_cents: number;
  cash_after_cents: number;
  ar_before_cents: number;
  ar_after_cents: number;
  unapplied_before_cents: number;
  unapplied_after_cents: number;
  payment_allocated_after_cents: number;
  collections: CollectionDiff[];
  forecast_before_weighted_cents: number;
  forecast_after_weighted_cents: number;
  journal_entries_added: Array<Pick<JournalEntry, 'journal_entry_id' | 'entry_type' | 'debit_lines' | 'credit_lines'>>;
  external_cash_movement_cents: number;
}

export interface RecoveryPlan {
  plan_id: string;
  incident_id: string;
  label: string;
  strategy_name: string;
  source: 'gemini' | 'template' | string;
  rationale: string;
  operations: PlanOperation[];
  plan_hash: string;
  base_snapshot_hash: string;
  simulation_provider: 'archil' | 'local-subprocess' | string;
  simulation_mode: ProviderMode;
  sandbox_id: string | null;
  baseline_id: string | null;
  validation_results: ValidationResult[];
  hard_failures: number;
  verdict: PlanVerdict | null;
  diff: PlanDiff | null;
  estimated_cost_cents: number;
  cost_breakdown: Array<{ item: string; cents: number }>;
  requires_approval: boolean;
  approval_reasons: string[];
  status: PlanStatus;
  execution_duration_ms: number | null;
  result_state_hash: string | null;
  authoritative_check: { reexecuted: boolean; result_hash_match: boolean | null } | null;
  uncertainties: string[];
  supporting_evidence_ids: string[];
  suspected_memory_ids: string[];
  // Optional extras
  sandbox_error?: string | null;
  failed_checks?: string[];
  policy_decision?: PolicyDecision | null;
  strategy_class?: string | null;
}

export interface PolicyEvaluation {
  decision: PolicyDecision;
  plan_id: string | null;
  reasons: string[];
  tenant_policy: TenantPolicy;
  preferences_retrieved: Array<{ memory_id: string; content: string; advisory_only: boolean }>;
  // Optional extras
  approver_role?: string | null;
  amount_cents?: number | null;
  selection_explanation?: { explanation?: string; rejected?: string[] } | string | null;
  explainer?: ReasonerInfo | null;
  decision_gate?: DecisionGateResult | null;
  deterministic_decision?: PolicyDecision | null;
}

export interface DecisionGateResult {
  evaluated: boolean;
  provider: string;
  mode: string;
  model?: string;
  latency_ms?: number;
  within_policy_probability?: number;
  route?: string | null;
  route_confidence?: number;
  route_probabilities?: Record<string, number>;
  calibration_note?: string;
  escalated?: boolean;
  escalation_reason?: string | null;
  detail?: string;
}

export type ApprovalStatus = 'PENDING' | 'APPROVED' | 'REJECTED' | 'EXPIRED' | 'CONSUMED';
export type FeedbackType = 'ONE_TIME_APPROVAL' | 'FACTUAL_CORRECTION' | 'NOTIFICATION_PREFERENCE';

export interface Approval {
  approval_id: string;
  tenant_id: string;
  incident_id: string;
  plan_id: string;
  plan_hash: string;
  state_version: number;
  amount_cents: number;
  required_role: string;
  status: ApprovalStatus;
  expires_at: string;
  created_at: string;
  question: string;
  reasons: string[];
  expected_outcome: string[];
  decided_by: string | null;
  decided_at: string | null;
  feedback_type: FeedbackType | null;
}

export interface ExecutionResult {
  status: 'COMMITTED' | 'ALREADY_COMMITTED' | 'FAILED';
  transaction: string;
  state_version_before: number;
  state_version_after: number;
  journal_entries_added: string[];
  allocations_added: string[];
  collection_actions_canceled: string[];
  forecast_id: string | null;
  committed_at: string | null;
  duration_ms: number | null;
  result_state_hash: string | null;
  sandbox_hash_match: boolean | null;
  allocations_reversed?: string[];
  plan_id?: string | null;
  approval_id?: string | null;
}

export interface MemoryUpdate {
  status: 'SYNCED' | 'SYNCED_PARTIAL' | 'PENDING' | 'FAILED';
  provider: string;
  mode: ProviderMode;
  lesson_memory_id: string;
  lesson: string;
  superseded_memory_ids: string[];
  improve_called: boolean;
  attempts: number;
  last_error: string | null;
  // Optional extras
  improve_status?: string | null;
  improve_detail?: string | null;
  dataset?: string | null;
  reference?: string | null;
}

export interface IncidentDetail {
  incident: Incident;
  evidence: Evidence[];
  investigation: Investigation | null;
  blast_radius: BlastRadius | null;
  plans: RecoveryPlan[];
  policy: PolicyEvaluation | null;
  approval: Approval | null;
  execution: ExecutionResult | null;
  memory_update: MemoryUpdate | null;
}

// ---------------------------------------------------------------- events

export type AgentName = 'rewind' | 'accounting' | 'collections' | 'treasury' | 'policy' | 'human' | 'system';
export type EventLevel = 'info' | 'success' | 'warning' | 'error';

export interface AgentEvent {
  seq: number;
  event_id: string;
  tenant_id: string;
  incident_id: string | null;
  ts: string;
  stage: IncidentStatus | null;
  agent: AgentName | string;
  type: string;
  title: string;
  detail: string;
  level: EventLevel;
  data: Record<string, unknown>;
}

// ---------------------------------------------------------------- memory

export type MemoryType = 'HEURISTIC' | 'LESSON' | 'PREFERENCE';
export type SyncStatus = 'SYNCED' | 'PENDING' | 'FAILED';

export interface MemoryRecord {
  memory_id: string;
  tenant_id: string;
  customer_id: string | null;
  memory_type: MemoryType;
  content: string;
  status: MemoryStatus;
  superseded_by: string | null;
  scope: { customer_id?: string; applies_to?: string; [key: string]: unknown } | null;
  source_evidence_ids: string[];
  incident_id: string | null;
  cognee_dataset: string | null;
  cognee_reference: string | null;
  sync_status: SyncStatus;
  can_authorize: boolean;
  version: number;
  created_at: string;
  // Optional extras
  last_sync_error?: string | null;
  sync_mode?: ProviderMode | null;
  sync_provider?: string | null;
  verified?: boolean | null;
}

export interface MemoryOutboxItem {
  outbox_id: string;
  status: 'PENDING' | 'DONE' | 'FAILED';
  retry_count: number;
  last_error: string | null;
  incident_id: string | null;
  kind?: string;
  created_at?: string;
  updated_at?: string;
}

export interface MemoryResponse {
  provider: { name: string; mode: ProviderMode; dataset: string | null };
  records: MemoryRecord[];
  outbox: MemoryOutboxItem[];
  latest_learning_test: LearningTestResult | null;
}

// ---------------------------------------------------------------- learning test

export interface LearningDecision {
  decision: 'APPLY' | 'HOLD_UNAPPLIED' | string;
  invoice_id: string | null;
  correct: boolean;
  memory_ids_used: string[];
  rationale: string;
}

export interface RewindLearningDecision extends LearningDecision {
  ignored_memory_ids: string[];
  evidence_ids_used: string[];
  requested_clarification: boolean;
  committed: boolean;
}

export interface LearningCase {
  case_id: string;
  description: string;
  payment: { payment_id: string; amount_cents: number; original_memo: string };
  candidate_invoices: Array<{ invoice_id: string; amount_cents: number; due_date: string }>;
  baseline: LearningDecision;
  rewind: RewindLearningDecision;
  retrieved_memories: RetrievedMemory[];
  expected_invoice_id: string | null;
}

export interface LearningTestResult {
  run_id: string;
  tenant_id: string;
  session_id: string;
  memory_provider: string;
  memory_mode: ProviderMode;
  reasoning_provider: string;
  cases: LearningCase[];
  summary: { baseline_correct: number; rewind_correct: number; cases: number };
  created_at: string;
}

// ---------------------------------------------------------------- metrics

export interface Metrics {
  tenant_id: string;
  financial: {
    cash_received_cents: number;
    outstanding_receivables_cents: number;
    misallocated_cents: number;
    amount_corrected_cents: number;
  };
  behavior: {
    incidents_total: number;
    incidents_recovered: number;
    autonomous_recoveries: number;
    human_interventions: number;
    plans_simulated: number;
    plans_rejected_by_invariants: number;
    lessons_learned: number;
    learning_tests: number;
    learning_correct_rate_baseline: number | null;
    learning_correct_rate_rewind: number | null;
  };
  benchmark: unknown;
}

// ---------------------------------------------------------------- POST responses

export interface ResetResponse {
  ok: boolean;
  tenants: string[];
}

export interface CreateIncidentResponse {
  payment_id: string;
  allocation_id: string;
  agent_actions: unknown[];
  state_version: number;
}

export interface SubmitEvidenceResponse {
  evidence_id: string;
  incident_id: string | null;
  detection: 'change_stream' | 'direct' | string;
}

export interface ApprovalDecisionResponse {
  approval: Approval;
  incident: Incident;
}

export interface ApproveRequest {
  tenant_id: string;
  approved_by: string;
  feedback_type: FeedbackType;
  note: string;
}

export interface RejectRequest {
  tenant_id: string;
  rejected_by: string;
  reason: string;
}

export type MemorySyncResponse = Record<string, unknown>;
