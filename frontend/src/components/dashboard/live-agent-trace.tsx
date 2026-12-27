"use client";

import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Loader2,
  Play,
  Terminal,
  Wrench,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { formatTime } from "@/lib/utils";
import type { AgentStreamEvent, StockItemRecord } from "@/types/supply-chain";

interface LiveAgentTraceProps {
  prompt: string;
  onPromptChange: (val: string) => void;
  selectedSku: string;
  onSelectedSkuChange: (sku: string) => void;
  inventoryItems: StockItemRecord[];
  events: AgentStreamEvent[];
  activeThreadId: string | null;
  streamState: "IDLE" | "STREAMING" | "AWAITING_APPROVAL" | "COMPLETED" | "ERROR";
  onTriggerAudit: () => void;
  submitting: boolean;
}

const PIPELINE_STAGES = [
  { id: "auditor", label: "Auditor" },
  { id: "compliance", label: "Compliance" },
  { id: "action", label: "Action" },
  { id: "hitl_gate", label: "HITL Gate" },
];

function getLatestAgent(events: AgentStreamEvent[]): string {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (ev && ev.agent_name !== "orchestrator") {
      return ev.agent_name;
    }
  }
  return "";
}

export function LiveAgentTrace({
  prompt,
  onPromptChange,
  selectedSku,
  onSelectedSkuChange,
  inventoryItems,
  events,
  activeThreadId,
  streamState,
  onTriggerAudit,
  submitting,
}: LiveAgentTraceProps) {
  const currentAgent = getLatestAgent(events);
  const lowStockChoices = inventoryItems.filter((i) => i.below_reorder_point);

  return (
    <Card className="flex min-w-0 flex-col">
      <CardHeader className="gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Terminal className="h-4 w-4 text-[var(--foreground-soft)]" />
            <CardTitle>Live Agent Trace Panel</CardTitle>
          </div>
          <div className="flex items-center gap-2">
            {activeThreadId ? (
              <span className="rounded bg-[var(--muted)] px-2 py-0.5 font-mono text-xs text-[var(--muted-foreground)]">
                {activeThreadId}
              </span>
            ) : null}
            <Badge
              variant={
                streamState === "STREAMING"
                  ? "info"
                  : streamState === "AWAITING_APPROVAL"
                    ? "warning"
                    : streamState === "COMPLETED"
                      ? "success"
                      : streamState === "ERROR"
                        ? "critical"
                        : "default"
              }
            >
              {streamState === "STREAMING" ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : null}
              {streamState}
            </Badge>
          </div>
        </div>
        <CardDescription>
          Real-time SSE stream of LangGraph reasoning steps, MCP tool invocations, and HITL interrupts.
        </CardDescription>

        {/* Audit Trigger Controls */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            onTriggerAudit();
          }}
          className="mt-1 flex flex-col gap-2 sm:flex-row"
        >
          <input
            type="text"
            aria-label="Audit prompt"
            value={prompt}
            onChange={(e) => onPromptChange(e.target.value)}
            placeholder="Describe supply chain disruption to audit..."
            className="h-9 min-w-0 flex-1 rounded-lg border border-[var(--border)] bg-[var(--surface-input)] px-3 text-sm text-[var(--foreground)] placeholder:text-[var(--muted-foreground)] focus:border-[var(--ring-focus)] focus:bg-[var(--card)] focus:outline-none"
          />
          <select
            aria-label="Target SKU"
            value={selectedSku}
            onChange={(e) => onSelectedSkuChange(e.target.value)}
            className="h-9 rounded-lg border border-[var(--border)] bg-[var(--card)] px-2.5 text-sm text-[var(--foreground)] focus:border-[var(--ring-focus)] focus:outline-none sm:w-48"
          >
            <option value="">Auto-Scan Low Stock</option>
            {lowStockChoices.map((sku) => (
              <option key={sku.sku_id} value={sku.sku_id}>
                {sku.sku_id} ({sku.priority_tier})
              </option>
            ))}
          </select>
          <Button
            type="submit"
            disabled={submitting || prompt.trim().length < 5}
            className="shrink-0"
          >
            {submitting ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Play className="h-4 w-4" />
            )}
            Run Audit
          </Button>
        </form>

        {/* Pipeline Stage Stepper */}
        <div className="flex flex-wrap items-center gap-2 pt-1">
          {PIPELINE_STAGES.map((stage, idx) => {
            const isActive = currentAgent === stage.id;
            const stageReached =
              events.some((ev) => ev.agent_name === stage.id) || isActive;
            return (
              <div key={stage.id} className="flex items-center gap-1.5">
                <span
                  className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium ${
                    isActive && streamState === "STREAMING"
                      ? "bg-[var(--tone-info-solid)] text-white"
                      : isActive && streamState === "AWAITING_APPROVAL"
                        ? "bg-[var(--tone-warning-solid)] text-white"
                        : stageReached
                          ? "bg-[var(--tone-success-bg)] text-[var(--tone-success-text)] ring-1 ring-[var(--tone-success-border)]"
                          : "bg-[var(--muted)] text-[var(--muted-foreground)]"
                  }`}
                >
                  {stage.label}
                </span>
                {idx < PIPELINE_STAGES.length - 1 ? (
                  <span className="text-xs text-[var(--muted-foreground)]">→</span>
                ) : null}
              </div>
            );
          })}
        </div>
      </CardHeader>

      <CardContent className="flex-1">
        {events.length === 0 ? (
          <div className="flex h-64 flex-col items-center justify-center rounded-lg border border-dashed border-[var(--border)] bg-[var(--surface-subtle)] p-6 text-center">
            <Bot className="mb-2 h-8 w-8 text-[var(--muted-foreground)]" />
            <p className="text-sm font-medium text-[var(--foreground)]">
              Ready to orchestrate MCP supply chain audit
            </p>
            <p className="mt-1 max-w-md text-xs text-[var(--muted-foreground)]">
              Select a SKU (such as <code className="font-mono">SKU-IGBT-102</code>) or run a
              full warehouse scan to watch Auditor, Compliance, and Action agents execute live.
            </p>
          </div>
        ) : (
          <div
            data-testid="agent-trace-feed"
            className="max-h-96 space-y-2.5 overflow-y-auto pr-1"
          >
            {events.map((ev, index) => {
              const toolName =
                typeof ev.data.tool === "string" ? ev.data.tool : null;
              const serverName =
                typeof ev.data.server === "string" ? ev.data.server : null;
              const isInterrupt = ev.event_type === "hitl_interrupt";
              const isTool = ev.event_type === "tool_call";
              const isComplete = ev.event_type === "run_completed";

              return (
                <div
                  key={`${ev.timestamp}-${index}`}
                  className={`rounded-lg border p-3 text-sm ${
                    isInterrupt
                      ? "border-[var(--tone-warning-border)] bg-[var(--tone-warning-bg)]"
                      : isTool
                        ? "border-[var(--border)] bg-[var(--surface-subtle)]"
                        : isComplete
                          ? "border-[var(--tone-success-border)] bg-[var(--tone-success-bg)]"
                          : "border-[var(--border)] bg-[var(--card)]"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge
                        variant={
                          isInterrupt
                            ? "warning"
                            : isComplete
                              ? "success"
                              : isTool
                                ? "default"
                                : "info"
                        }
                      >
                        {isInterrupt ? (
                          <AlertTriangle className="h-3 w-3" />
                        ) : isTool ? (
                          <Wrench className="h-3 w-3" />
                        ) : isComplete ? (
                          <CheckCircle2 className="h-3 w-3" />
                        ) : (
                          <Bot className="h-3 w-3" />
                        )}
                        {ev.agent_name}
                      </Badge>
                      {toolName ? (
                        <span className="rounded bg-[var(--muted)] px-2 py-0.5 font-mono text-xs text-[var(--foreground)]">
                          {serverName ? `${serverName}.` : ""}
                          {toolName}
                        </span>
                      ) : null}
                    </div>
                    <span className="font-mono text-[11px] text-[var(--muted-foreground)]">
                      {formatTime(ev.timestamp)}
                    </span>
                  </div>
                  <p className="mt-1.5 break-words text-xs leading-relaxed text-[var(--foreground-soft)]">
                    {ev.message}
                  </p>
                </div>
              );
            })}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
