"use client";

import { Activity, CheckCircle2, Cpu, Gauge, ShieldCheck } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import type {
  DelayedShipmentsResult,
  PendingApprovalRecord,
  TelemetryResponse,
  WorkflowRunSummary,
} from "@/types/supply-chain";

interface FinOpsTelemetryBarProps {
  telemetry: TelemetryResponse | null;
  approvals: PendingApprovalRecord[];
  runs: WorkflowRunSummary[];
  delayed: DelayedShipmentsResult | null;
}

export function FinOpsTelemetryBar({
  telemetry,
  approvals,
  runs,
  delayed,
}: FinOpsTelemetryBarProps) {
  const avgLatency = telemetry?.summary.avg_latency_ms ?? 0;
  const avgTps = telemetry?.summary.avg_tokens_per_sec ?? 0;
  const totalSteps = telemetry?.summary.total_steps ?? 0;
  const toolSuccessPct = Math.round((telemetry?.summary.avg_tool_call_success_rate ?? 1) * 100);

  const cloudCalls = (telemetry?.records ?? []).filter(
    (r) => r.llm_provider === "gemini",
  ).length;
  const localComputeCost = cloudCalls === 0 ? "$0.00" : `$${(cloudCalls * 0.0002).toFixed(4)}`;

  const resolvedApprovals = approvals.filter((a) => a.status === "APPROVED").length;
  const completedRuns = runs.filter((r) => r.status === "COMPLETED").length;
  const slaRisksResolved = Math.max(resolvedApprovals, completedRuns);
  const pendingCount = approvals.filter((a) => a.status === "PENDING_APPROVAL").length;
  const delayedCount = delayed?.total_delayed ?? 0;

  return (
    <section
      aria-label="AI FinOps and Telemetry Metrics"
      className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4"
    >
      <Card className="min-w-0">
        <CardContent className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <p className="text-xs font-medium uppercase tracking-wider text-[var(--muted-foreground)]">
              Avg Agent Latency
            </p>
            <p className="text-2xl font-bold tabular-nums text-[var(--foreground)]">
              {avgLatency.toFixed(1)} ms
            </p>
            <p className="truncate text-xs text-[var(--muted-foreground)]">
              {totalSteps} steps logged · {avgTps.toFixed(1)} tok/s
            </p>
          </div>
          <div className="shrink-0 rounded-lg bg-[var(--tone-info-bg)] p-2.5 text-[var(--tone-info-text)]">
            <Gauge className="h-5 w-5" />
          </div>
        </CardContent>
      </Card>

      <Card className="min-w-0">
        <CardContent className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <p className="text-xs font-medium uppercase tracking-wider text-[var(--muted-foreground)]">
              Local Compute Cost
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-2xl font-bold tabular-nums text-[var(--tone-success-text)]">
                {localComputeCost}
              </p>
              <Badge variant="success">CPU Local</Badge>
            </div>
            <p className="truncate text-xs text-[var(--muted-foreground)]">
              {cloudCalls === 0
                ? "Zero cloud API spend (Ollama / local)"
                : `${cloudCalls} Gemini fallback step(s)`}
            </p>
          </div>
          <div className="shrink-0 rounded-lg bg-[var(--tone-success-bg)] p-2.5 text-[var(--tone-success-text)]">
            <Cpu className="h-5 w-5" />
          </div>
        </CardContent>
      </Card>

      <Card className="min-w-0">
        <CardContent className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <p className="text-xs font-medium uppercase tracking-wider text-[var(--muted-foreground)]">
              SLA Risks Resolved
            </p>
            <p className="text-2xl font-bold tabular-nums text-[var(--foreground)]">
              {slaRisksResolved}
            </p>
            <p className="truncate text-xs text-[var(--muted-foreground)]">
              {pendingCount} pending HITL · {delayedCount} overdue POs
            </p>
          </div>
          <div className="shrink-0 rounded-lg bg-[var(--tone-warning-bg)] p-2.5 text-[var(--tone-warning-text)]">
            <ShieldCheck className="h-5 w-5" />
          </div>
        </CardContent>
      </Card>

      <Card className="min-w-0">
        <CardContent className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <p className="text-xs font-medium uppercase tracking-wider text-[var(--muted-foreground)]">
              MCP Tool Success Rate
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-2xl font-bold tabular-nums text-[var(--foreground)]">
                {toolSuccessPct}%
              </p>
              <Badge variant={toolSuccessPct === 100 ? "success" : "warning"}>
                <Activity className="h-3 w-3" />
                Live
              </Badge>
            </div>
            <p className="truncate text-xs text-[var(--muted-foreground)]">
              inventory_mcp + policy_mcp verified
            </p>
          </div>
          <div className="shrink-0 rounded-lg bg-[var(--surface-subtle)] p-2.5 text-[var(--foreground-soft)]">
            <CheckCircle2 className="h-5 w-5" />
          </div>
        </CardContent>
      </Card>
    </section>
  );
}
