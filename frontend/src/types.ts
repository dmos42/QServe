export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };

export interface RoleAssignment {
  role: string;
  permissions: string[];
  site_id: string | null;
  domain: string | null;
  expires_at: string | null;
}

export interface User {
  id: string;
  username: string;
  email?: string | null;
  mfa_enabled?: boolean;
  display_name: string;
  language: 'fr' | 'en';
  is_external: boolean;
  expires_at: string | null;
  roles: RoleAssignment[];
}

export interface PublicKey {
  algorithm: 'Ed25519';
  key_id: string;
  value: string;
}

export interface OfflineGrant {
  payload: {
    grant_id: string;
    user: User;
    device_id: string;
    offline_allowed?: boolean;
    issued_at: string;
    expires_at: string;
    server_time: string;
    key_id: string;
  };
  signature: string;
}

export interface LoginResponse {
  access_token: string;
  refresh_token: string;
  token_type: 'bearer';
  expires_in: number;
  user: User;
  offline_grant: OfflineGrant;
  server_time: string;
  public_key: PublicKey;
  public_keys?: PublicKey[];
}

export interface Site {
  id: string;
  code: string;
  name: string;
}

export interface Asset {
  id: string;
  site_id: string;
  parent_id: string | null;
  asset_type: string;
  code: string;
  name: string;
  domain: string;
  qualification_status: string;
  qualification_due_at: string | null;
  calibration_valid_until: string | null;
  requalification_months?: number | null;
  risk_class?: 'low' | 'medium' | 'high' | 'critical' | null;
  alert_thresholds?: number[];
  attributes: Record<string, JsonValue>;
  version: number;
  deleted_at?: string | null;
}

export interface AcceptanceRule {
  operator?: 'eq' | 'neq' | 'gt' | 'gte' | 'lt' | 'lte' | 'between' | 'contains';
  value?: JsonValue;
  min?: number;
  max?: number;
  expression?: string;
}

export interface FieldOption {
  value: string;
  labels: { fr: string; en: string };
}

export interface FieldColumn {
  key: string;
  type: 'text' | 'number' | 'date' | 'boolean' | 'list';
  labels: { fr: string; en: string };
  options?: FieldOption[];
}

export interface FieldPrefill {
  source: 'asset' | 'parent' | 'site';
  field: 'code' | 'name' | 'domain' | 'asset_type' | 'attribute';
  attribute?: string;
}

export interface ProtocolStep {
  key: string;
  type: 'text' | 'number' | 'date' | 'boolean' | 'photo' | 'attachment' | 'table' | 'list';
  labels: { fr: string; en: string };
  acceptance?: AcceptanceRule;
  requires_second_operator?: boolean;
  prefill?: FieldPrefill;
  options?: FieldOption[];
  columns?: FieldColumn[];
}

export interface ProtocolContent {
  steps: ProtocolStep[];
  instrument_policy?: 'block' | 'warning';
  execution_order?: 'free' | 'sequential';
  report?: {
    title: { fr: string; en: string };
    introduction: { fr: string; en: string };
  };
}

export interface Protocol {
  id: string;
  code: string;
  template_id: string;
  template_version: number;
  workflow_id?: string | null;
  workflow_snapshot?: Record<string, JsonValue> | null;
  workflow_hash?: string | null;
  asset_id: string;
  site_id: string;
  domain: string;
  status: string;
  version: number;
  content: ProtocolContent;
  prefill_values?: Record<string, JsonValue>;
  content_hash: string;
  created_by: string;
  current_step: number;
  requalification_months: number | null;
  suspension_reason?: string | null;
  time_review_required?: boolean;
  started_at?: string | null;
  closed_at?: string | null;
}

export interface Template {
  id: string;
  code: string;
  version: number;
  domain: string;
  status: string;
  content: ProtocolContent;
  content_hash: string;
}

export interface OfflinePackagePayload {
  package_id: string;
  user_id: string;
  device_id: string;
  protocol: Protocol;
  template: Template;
  asset: Asset;
  instruments: Asset[];
  issued_at: string;
  expires_at: string;
  server_time: string;
  key_id: string;
}

export interface SignedPackage {
  payload: OfflinePackagePayload;
  signature: string;
  public_key: PublicKey;
  public_keys?: PublicKey[];
}

export interface SyncEvent {
  id: string;
  entity_type: 'result' | 'deviation' | 'protocol';
  entity_id: string;
  base_version: number;
  payload: Record<string, JsonValue>;
  device_time: string;
  previous_client_hash: string;
  client_hash: string;
}

export interface SyncReceipt {
  batch_id: string;
  status: 'accepted' | 'conflict' | 'rejected';
  accepted_event_ids: string[];
  resource_map: Record<string, { entity_type: string; server_id: string }>;
  failures: Array<{ code: string; detail?: string; current_version?: number; entity_id?: string; conflicts?: unknown[] }>;
  device_last_hash: string;
  server_time: string;
  key_id: string;
  receipt_signature: string;
  replayed?: boolean;
}

export interface LocalResult {
  cacheId: string;
  protocolId: string;
  stepKey: string;
  version: number;
  value: JsonValue;
  acceptanceStatus: string;
  correctionReason: string | null;
  eventId: string;
  serverId: string | null;
  synced: boolean;
  conflict: boolean;
  cancelled?: boolean;
}

export interface ConclusionProposal {
  code: string;
  label: string;
  incomplete_steps: string[];
  non_conformant_steps: string[];
  open_deviation_ids: string[];
}

export interface Report {
  id: string;
  protocol_id: string;
  version: number;
  language: string;
  status: string;
  pdf_sha256: string;
  manifest: Record<string, JsonValue>;
  proposed_conclusion?: ConclusionProposal | null;
  created_by: string;
  approved_by: string | null;
  approved_at: string | null;
  created_at: string;
}

export interface AuditEvent {
  id: number;
  event_id: string;
  occurred_at: string;
  user_id: string | null;
  site_id: string | null;
  domain?: string | null;
  entity_type: string;
  entity_id: string;
  action: string;
  old_value: unknown;
  new_value: unknown;
  reason: string | null;
  device_id: string | null;
  request_id?: string | null;
  details: unknown;
  previous_hash: string;
  hash: string;
}

export interface AuditPage {
  events: AuditEvent[];
  has_more: boolean;
  next_after: string | null;
}

export interface EncryptedPayload {
  version: 1;
  iv: string;
  data: string;
}

export interface WorkflowDefinition {
  id: string;
  code: string;
  version: number;
  domain: string;
  site_id: string | null;
  status: string;
  definition: Record<string, JsonValue>;
  content_hash: string;
  created_by: string;
  effective_at: string | null;
  retired_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowTask {
  id: string;
  protocol_id: string;
  protocol_code?: string;
  stage: string;
  step_key: string;
  position: number;
  assignee_id: string;
  status: string;
  mode: string;
  delegable: boolean;
  signature_required: boolean;
  definition: Record<string, JsonValue>;
  due_at: string | null;
  completed_at: string | null;
  completion_reason: string | null;
  version: number;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface Deviation {
  id: string;
  protocol_id: string;
  step_key: string | null;
  description: string;
  impact: Record<string, JsonValue>;
  justification: string;
  status: 'open' | 'approved' | 'rejected';
  version: number;
  external_reference: string | null;
  created_by: string;
  approved_by: string | null;
  approved_at: string | null;
  rejection_reason: string | null;
  due_at: string | null;
  is_overdue: boolean;
  created_at: string;
  updated_at: string;
}

export interface TaskStageMetrics {
  stage: string;
  total: number;
  pending: number;
  overdue: number;
  completed: number;
  average_completion_seconds: number | null;
}

export interface DeviationMetrics {
  by_status: Record<string, number>;
  by_domain: Record<string, Record<string, number>>;
  average_closure_seconds: number | null;
  overdue_open: number;
}

export interface DashboardData {
  generated_at: string;
  counts: {
    assets: number;
    protocols: number;
    open_deviations: number;
    requalification_due: number;
    calibration_due: number;
    pending_tasks: number;
    overdue_tasks: number;
    closed_deviations: number;
    overdue_deviations: number;
    by_status: Record<string, number>;
  };
  requalification: Asset[];
  calibration: Asset[];
  open_deviations: Deviation[];
  task_stages: TaskStageMetrics[];
  deviation_metrics: DeviationMetrics;
}

export interface NotificationItem {
  id: string;
  user_id: string;
  kind: string;
  title: string;
  body: string;
  status: string;
  dedupe_key: string | null;
  created_at: string;
  sent_at: string | null;
  read_at: string | null;
}

export interface ImportBatch {
  id: string;
  original_name: string;
  sha256: string;
  kind: string;
  mapping: Record<string, JsonValue>;
  status: string;
  total_rows: number;
  success_count: number;
  error_count: number;
  report: Record<string, JsonValue>;
  created_by: string;
  created_at: string;
}

export interface RawDataSet {
  id: string;
  protocol_id: string;
  result_id: string | null;
  attachment_id: string;
  format: string;
  unit: string;
  records_sha256: string;
  record_count: number;
  metadata: Record<string, JsonValue>;
  created_by: string;
  created_at: string;
}

export interface BackupRecord {
  id: string;
  kind: string;
  filename: string;
  sha256: string;
  size_bytes: number;
  status: string;
  details: Record<string, JsonValue>;
  created_by: string;
  created_at: string;
}

export interface MfaStatus {
  enabled: boolean;
  recovery_codes_remaining: number;
}

export interface MfaEnrollment {
  otpauth_url: string;
  manual_secret: string;
  qr_code_data_uri: string;
  status: MfaStatus;
}

export interface InspectionResult {
  id: string;
  step_key: string;
  version: number;
  acceptance_status: string;
}

export interface InspectionDeviation {
  id: string;
  step_key: string | null;
  description: string;
  status: string;
  version: number;
}

export interface InspectionTask {
  id: string;
  stage: string;
  step_key: string;
  status: string;
  due_at: string | null;
}

export interface InspectionAttachment {
  id: string;
  original_name: string;
  sha256: string;
}

export interface InspectionSignature {
  id: string;
  entity_type: string;
  entity_id: string;
  meaning: string;
  signer_id: string;
  signed_at: string;
}

export interface InspectionAuditEvent {
  id: number;
  event_id: string;
  entity_type: string;
  entity_id: string;
  action: string;
  occurred_at: string;
  hash: string;
}

export interface InspectionSnapshot {
  mode: string;
  protocol: Protocol;
  asset: Asset;
  template: Template;
  workflow: WorkflowDefinition | null;
  results: InspectionResult[];
  deviations: InspectionDeviation[];
  tasks: InspectionTask[];
  reports: Report[];
  attachments: InspectionAttachment[];
  signatures: InspectionSignature[];
  audit_trail: InspectionAuditEvent[];
}
