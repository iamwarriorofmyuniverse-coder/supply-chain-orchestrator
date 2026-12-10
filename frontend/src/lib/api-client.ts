import type {
  AgentStreamEvent,
  AuditTriggerAccepted,
  DelayedShipmentsResult,
  HealthResponse,
  PendingApprovalRecord,
  SopDocument,
  StockCheckResult,
  TelemetryResponse,
  WorkflowRunSummary,
} from "@/types/supply-chain";

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL;
  if (configured && configured.trim().length > 0) {
    return configured.replace(/\/$/, "");
  }
  if (typeof window !== "undefined") {
    const host = window.location.hostname || "127.0.0.1";
    return `http://${host}:8000`;
  }
  return "http://127.0.0.1:8000";
}

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${getApiBaseUrl()}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(`API ${res.status}: ${detail}`);
  }
  return (await res.json()) as T;
}

export const supplyChainApi = {
  getHealth: () => fetchJson<HealthResponse>("/health"),
  getInventory: (lowStockOnly = false) =>
    fetchJson<StockCheckResult>(
      `/api/v1/inventory?low_stock_only=${lowStockOnly ? "true" : "false"}&limit=50`,
    ),
  getDelayedShipments: () => fetchJson<DelayedShipmentsResult>("/api/v1/shipments/delayed"),
  getApprovals: () =>
    fetchJson<{ approvals: PendingApprovalRecord[]; total_count: number }>("/api/v1/approvals"),
  getTelemetry: () => fetchJson<TelemetryResponse>("/api/v1/telemetry?limit=100"),
  getRuns: () =>
    fetchJson<{ runs: WorkflowRunSummary[]; total_count: number }>("/api/v1/audits?limit=25"),
  getSops: () =>
    fetchJson<{ documents: SopDocument[]; total_count: number }>("/api/v1/sops"),
  triggerAudit: (prompt: string, skuId?: string | null) =>
    fetchJson<AuditTriggerAccepted>("/api/v1/audits", {
      method: "POST",
      body: JSON.stringify({ prompt, sku_id: skuId || null }),
    }),
  submitDecision: (
    threadId: string,
    decision: "APPROVED" | "REJECTED",
    reviewerId: string,
    comment?: string,
  ) =>
    fetchJson<Record<string, unknown>>(`/api/v1/approvals/${threadId}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision, reviewer_id: reviewerId, comment: comment || null }),
    }),
};

export function subscribeAuditStream(
  threadId: string,
  onEvent: (event: AgentStreamEvent) => void,
  onTerminal: () => void,
  onError: (err: string) => void,
): () => void {
  const source = new EventSource(`${getApiBaseUrl()}/api/v1/audits/${threadId}/stream`);
  const eventTypes: AgentStreamEvent["event_type"][] = [
    "run_started",
    "agent_thought",
    "tool_call",
    "hitl_interrupt",
    "run_resumed",
    "run_completed",
    "run_error",
  ];

  const handleMessage = (raw: MessageEvent<string>) => {
    try {
      const parsed = JSON.parse(raw.data) as AgentStreamEvent;
      onEvent(parsed);
      if (
        parsed.event_type === "hitl_interrupt" ||
        parsed.event_type === "run_completed" ||
        parsed.event_type === "run_error"
      ) {
        source.close();
        onTerminal();
      }
    } catch (exc) {
      onError(exc instanceof Error ? exc.message : "Malformed SSE payload");
    }
  };

  for (const typeName of eventTypes) {
    source.addEventListener(typeName, handleMessage as EventListener);
  }

  source.onerror = () => {
    if (source.readyState === EventSource.CLOSED) return;
    source.close();
    onTerminal();
  };

  return () => {
    source.close();
  };
}
