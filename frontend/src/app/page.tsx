"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Boxes, Cpu, Database, RefreshCw } from "lucide-react";

import { FinOpsTelemetryBar } from "@/components/dashboard/finops-telemetry-bar";
import { HitlApprovalQueue } from "@/components/dashboard/hitl-approval-queue";
import { InventoryShipmentsPanel } from "@/components/dashboard/inventory-shipments-panel";
import { LiveAgentTrace } from "@/components/dashboard/live-agent-trace";
import { ThemeCustomizer } from "@/components/dashboard/theme-customizer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { subscribeAuditStream, supplyChainApi } from "@/lib/api-client";
import type {
  AgentStreamEvent,
  DelayedShipmentsResult,
  HealthResponse,
  PendingApprovalRecord,
  SopDocument,
  StockCheckResult,
  TelemetryResponse,
  WorkflowRunSummary,
} from "@/types/supply-chain";

export default function ControlTowerPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [inventory, setInventory] = useState<StockCheckResult | null>(null);
  const [delayed, setDelayed] = useState<DelayedShipmentsResult | null>(null);
  const [approvals, setApprovals] = useState<PendingApprovalRecord[]>([]);
  const [telemetry, setTelemetry] = useState<TelemetryResponse | null>(null);
  const [runs, setRuns] = useState<WorkflowRunSummary[]>([]);
  const [sops, setSops] = useState<SopDocument[]>([]);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  const [prompt, setPrompt] = useState(
    "Audit critical manufacturing stockout risks and overdue supplier shipments",
  );
  const [selectedSku, setSelectedSku] = useState<string>("SKU-IGBT-102");
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [events, setEvents] = useState<AgentStreamEvent[]>([]);
  const [streamState, setStreamState] = useState<
    "IDLE" | "STREAMING" | "AWAITING_APPROVAL" | "COMPLETED" | "ERROR"
  >("IDLE");
  const [submitting, setSubmitting] = useState(false);

  const cleanupRef = useRef<(() => void) | null>(null);

  const refreshDashboard = useCallback(async () => {
    try {
      const [h, inv, del, apr, tel, rns, sopRes] = await Promise.all([
        supplyChainApi.getHealth(),
        supplyChainApi.getInventory(false),
        supplyChainApi.getDelayedShipments(),
        supplyChainApi.getApprovals(),
        supplyChainApi.getTelemetry(),
        supplyChainApi.getRuns(),
        supplyChainApi.getSops(),
      ]);
      setHealth(h);
      setInventory(inv);
      setDelayed(del);
      setApprovals(apr.approvals);
      setTelemetry(tel);
      setRuns(rns.runs);
      setSops(sopRes.documents);
      setErrorBanner(null);
    } catch (err) {
      setErrorBanner(
        err instanceof Error ? err.message : "Failed to connect to FastAPI backend",
      );
    }
  }, []);

  useEffect(() => {
    let active = true;
    async function loadInitial() {
      try {
        const [h, inv, del, apr, tel, rns, sopRes] = await Promise.all([
          supplyChainApi.getHealth(),
          supplyChainApi.getInventory(false),
          supplyChainApi.getDelayedShipments(),
          supplyChainApi.getApprovals(),
          supplyChainApi.getTelemetry(),
          supplyChainApi.getRuns(),
          supplyChainApi.getSops(),
        ]);
        if (!active) return;
        setHealth(h);
        setInventory(inv);
        setDelayed(del);
        setApprovals(apr.approvals);
        setTelemetry(tel);
        setRuns(rns.runs);
        setSops(sopRes.documents);
        setErrorBanner(null);
      } catch (err) {
        if (!active) return;
        setErrorBanner(
          err instanceof Error ? err.message : "Failed to connect to FastAPI backend",
        );
      }
    }
    void loadInitial();
    return () => {
      active = false;
      cleanupRef.current?.();
    };
  }, []);

  const startAuditWorkflow = async (overrideSku?: string) => {
    cleanupRef.current?.();
    setSubmitting(true);
    setEvents([]);
    setStreamState("STREAMING");
    setErrorBanner(null);

    const skuToRun = overrideSku ?? selectedSku;
    if (overrideSku) {
      setSelectedSku(overrideSku);
      setPrompt(`Audit supply chain risk and replenishment plan for ${overrideSku}`);
    }

    try {
      const accepted = await supplyChainApi.triggerAudit(
        overrideSku
          ? `Audit supply chain risk and replenishment plan for ${overrideSku}`
          : prompt,
        skuToRun || null,
      );
      setActiveThreadId(accepted.thread_id);

      cleanupRef.current = subscribeAuditStream(
        accepted.thread_id,
        (ev) => {
          setEvents((prev) => [...prev, ev]);
          if (ev.event_type === "hitl_interrupt") {
            setStreamState("AWAITING_APPROVAL");
          } else if (ev.event_type === "run_completed") {
            setStreamState("COMPLETED");
          } else if (ev.event_type === "run_error") {
            setStreamState("ERROR");
          }
        },
        () => {
          void refreshDashboard();
        },
        (errMsg) => {
          setErrorBanner(errMsg);
          setStreamState("ERROR");
        },
      );
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to trigger audit");
      setStreamState("ERROR");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDecision = async (
    threadId: string,
    decision: "APPROVED" | "REJECTED",
    reviewerId: string,
  ) => {
    await supplyChainApi.submitDecision(threadId, decision, reviewerId);
    setStreamState("COMPLETED");
    setEvents((prev) => [
      ...prev,
      {
        event_type: "run_resumed",
        thread_id: threadId,
        trace_id: "",
        agent_name: "hitl_gate",
        message: `Manager '${reviewerId}' ${decision} purchase order.`,
        data: { decision },
        timestamp: new Date().toISOString(),
      },
    ]);
    await refreshDashboard();
  };

  return (
    <div className="min-h-screen w-full overflow-x-hidden bg-[var(--background)] text-[var(--foreground)]">
      <header className="sticky top-0 z-20 border-b border-[var(--border)] bg-[var(--surface-header)] backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex min-w-0 items-center gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)]">
              <Boxes className="h-5 w-5" />
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-base font-bold tracking-tight text-[var(--foreground)] sm:text-lg">
                Supply Chain Control Tower
              </h1>
              <p className="truncate text-xs text-[var(--muted-foreground)]">
                MCP Multi-Agent Inventory &amp; SLA Orchestrator
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={health?.sqlite_connected ? "success" : "critical"}>
              <Database className="h-3 w-3" />
              {health?.sqlite_connected ? "SQLite Ready" : "DB Offline"}
            </Badge>
            <Badge variant={health?.ollama_reachable ? "success" : "default"}>
              <Cpu className="h-3 w-3" />
              {health?.ollama_reachable
                ? `Ollama: ${health.ollama_model}`
                : "Local CPU Guardrail"}
            </Badge>
            <ThemeCustomizer />
            <Button
              size="sm"
              variant="outline"
              onClick={() => void refreshDashboard()}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </Button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6">
        {errorBanner ? (
          <div
            role="alert"
            className="rounded-lg border border-[var(--tone-critical-border)] bg-[var(--tone-critical-bg)] px-4 py-3 text-sm text-[var(--tone-critical-text)]"
          >
            {errorBanner}
          </div>
        ) : null}

        <FinOpsTelemetryBar
          telemetry={telemetry}
          approvals={approvals}
          runs={runs}
          delayed={delayed}
        />

        <section className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <div className="min-w-0 lg:col-span-7">
            <LiveAgentTrace
              prompt={prompt}
              onPromptChange={setPrompt}
              selectedSku={selectedSku}
              onSelectedSkuChange={setSelectedSku}
              inventoryItems={inventory?.items ?? []}
              events={events}
              activeThreadId={activeThreadId}
              streamState={streamState}
              onTriggerAudit={() => void startAuditWorkflow()}
              submitting={submitting}
            />
          </div>
          <div className="min-w-0 lg:col-span-5">
            <HitlApprovalQueue approvals={approvals} onDecision={handleDecision} />
          </div>
        </section>

        <InventoryShipmentsPanel
          inventory={inventory?.items ?? []}
          shipments={delayed?.shipments ?? []}
          sops={sops}
          onQuickAudit={(sku) => void startAuditWorkflow(sku)}
        />
      </main>
    </div>
  );
}
