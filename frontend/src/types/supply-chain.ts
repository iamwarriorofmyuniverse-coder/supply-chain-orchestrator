export type PriorityTier = "CRITICAL" | "HIGH" | "STANDARD";
export type ShippingMode = "STANDARD_GROUND" | "EXPEDITED_TRUCK" | "EMERGENCY_AIR";
export type WorkflowStatus =
  | "RUNNING"
  | "AWAITING_APPROVAL"
  | "COMPLETED"
  | "REJECTED"
  | "FAILED";

export type StreamEventType =
  | "run_started"
  | "agent_thought"
  | "tool_call"
  | "hitl_interrupt"
  | "run_resumed"
  | "run_completed"
  | "run_error";

export interface HealthResponse {
  status: string;
  sqlite_connected: boolean;
  ollama_reachable: boolean;
  ollama_model: string;
  gemini_fallback_configured: boolean;
  gemini_model: string;
}

export interface StockItemRecord {
  sku_id: string;
  part_name: string;
  category: string;
  warehouse_id: string;
  priority_tier: PriorityTier;
  quantity_on_hand: number;
  reserved_qty: number;
  available_qty: number;
  reorder_point: number;
  safety_stock: number;
  avg_daily_demand: number;
  unit_cost_usd: number;
  primary_supplier_id: string;
  lead_time_days: number;
  below_reorder_point: boolean;
  updated_at: string;
}

export interface StockCheckResult {
  items: StockItemRecord[];
  total_count: number;
  low_stock_count: number;
}

export interface DelayedShipmentRecord {
  po_id: string;
  sku_id: string;
  part_name: string;
  supplier_id: string;
  supplier_name: string;
  supplier_tier: string;
  quantity: number;
  total_cost_usd: number;
  shipping_mode: ShippingMode;
  status: string;
  expected_delivery_at: string;
  days_delayed: number;
  priority_tier: PriorityTier;
  sla_penalty_pct: number;
  estimated_penalty_usd: number;
}

export interface DelayedShipmentsResult {
  shipments: DelayedShipmentRecord[];
  total_delayed: number;
  total_at_risk_usd: number;
}

export interface PendingApprovalRecord {
  approval_id: string;
  po_reference: string;
  sku_id: string;
  part_name: string;
  supplier_id: string;
  supplier_name: string;
  quantity: number;
  unit_price_usd: number;
  estimated_total_usd: number;
  shipping_mode: ShippingMode;
  urgency_level: string;
  requires_executive_signoff: boolean;
  justification: string;
  policy_notes: string[];
  requested_by: string;
  status: "PENDING_APPROVAL" | "APPROVED" | "REJECTED";
  created_at: string;
  reviewed_at: string | null;
  reviewer_id: string | null;
  thread_id: string | null;
}

export interface TelemetryRecord {
  telemetry_id: string;
  trace_id: string;
  thread_id: string;
  agent_name: string;
  llm_provider: string;
  model_name: string;
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  tokens_per_sec: number;
  tool_calls_total: number;
  tool_calls_succeeded: number;
  tool_call_success_rate: number;
  status: string;
  error_message: string | null;
  created_at: string;
}

export interface TelemetryResponse {
  records: TelemetryRecord[];
  summary: {
    total_steps: number;
    avg_latency_ms: number;
    avg_tokens_per_sec: number;
    avg_tool_call_success_rate: number;
  };
}

export interface WorkflowRunSummary {
  thread_id: string;
  trace_id: string;
  trigger_prompt: string;
  target_sku_id: string | null;
  status: WorkflowStatus;
  active_agent: string;
  approval_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface AgentStreamEvent {
  event_type: StreamEventType;
  thread_id: string;
  trace_id: string;
  agent_name: string;
  message: string;
  data: Record<string, unknown>;
  timestamp: string;
}

export interface AuditTriggerAccepted {
  thread_id: string;
  trace_id: string;
  status: string;
  stream_url: string;
}

export interface SopDocument {
  file_name: string;
  size_bytes: number;
  content: string;
}
