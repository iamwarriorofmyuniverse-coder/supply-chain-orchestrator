"use client";

import { useState } from "react";
import { Check, FileWarning, ShieldAlert, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { formatCurrency } from "@/lib/utils";
import type { PendingApprovalRecord } from "@/types/supply-chain";

interface HitlApprovalQueueProps {
  approvals: PendingApprovalRecord[];
  onDecision: (
    threadId: string,
    decision: "APPROVED" | "REJECTED",
    reviewerId: string,
  ) => Promise<void>;
}

export function HitlApprovalQueue({
  approvals,
  onDecision,
}: HitlApprovalQueueProps) {
  const [reviewerId, setReviewerId] = useState("ops_director");
  const [busyId, setBusyId] = useState<string | null>(null);

  const pending = approvals.filter((a) => a.status === "PENDING_APPROVAL");
  const resolved = approvals.filter((a) => a.status !== "PENDING_APPROVAL").slice(0, 4);

  const handleAction = async (
    item: PendingApprovalRecord,
    decision: "APPROVED" | "REJECTED",
  ) => {
    if (!item.thread_id) return;
    setBusyId(item.approval_id);
    try {
      await onDecision(item.thread_id, decision, reviewerId.trim() || "ops_director");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <Card className="flex min-w-0 flex-col">
      <CardHeader className="gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-[var(--tone-warning-text)]" />
            <CardTitle>HITL Approval Queue</CardTitle>
          </div>
          <Badge variant={pending.length > 0 ? "warning" : "success"}>
            {pending.length} Pending
          </Badge>
        </div>
        <CardDescription>
          Purchase orders exceeding $5,000 require explicit human sign-off before execution.
        </CardDescription>
        <div className="flex items-center gap-2 pt-1">
          <label
            htmlFor="reviewer-id-input"
            className="shrink-0 text-xs font-medium text-[var(--muted-foreground)]"
          >
            Reviewer ID:
          </label>
          <input
            id="reviewer-id-input"
            type="text"
            value={reviewerId}
            onChange={(e) => setReviewerId(e.target.value)}
            className="h-8 min-w-0 flex-1 rounded-md border border-[var(--border)] bg-[var(--surface-input)] px-2.5 text-xs text-[var(--foreground)] focus:border-[var(--ring-focus)] focus:bg-[var(--card)] focus:outline-none"
          />
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        {pending.length === 0 ? (
          <div className="rounded-lg border border-dashed border-[var(--border)] bg-[var(--surface-subtle)] p-6 text-center">
            <FileWarning className="mx-auto mb-2 h-7 w-7 text-[var(--muted-foreground)]" />
            <p className="text-sm font-medium text-[var(--foreground)]">No pending HITL approvals</p>
            <p className="mt-1 text-xs text-[var(--muted-foreground)]">
              High-value purchase orders (&gt; $5,000) drafted during audits appear here.
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            {pending.map((item) => {
              const isBusy = busyId === item.approval_id;
              return (
                <div
                  key={item.approval_id}
                  data-testid={`approval-card-${item.approval_id}`}
                  className="rounded-xl border border-[var(--tone-warning-border)] bg-[var(--tone-warning-bg)] p-3.5 shadow-2xs"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono text-xs font-semibold text-[var(--foreground)]">
                          {item.po_reference}
                        </span>
                        <Badge variant="warning">{item.shipping_mode}</Badge>
                        {item.requires_executive_signoff ? (
                          <Badge variant="critical">Exec Sign-Off</Badge>
                        ) : null}
                      </div>
                      <p className="mt-1 truncate text-sm font-semibold text-[var(--foreground)]">
                        {item.sku_id} · {item.part_name}
                      </p>
                      <p className="text-xs text-[var(--muted-foreground)]">
                        Supplier: {item.supplier_name} ({item.supplier_id})
                      </p>
                    </div>
                    <div className="shrink-0 text-right">
                      <p className="text-lg font-bold tabular-nums text-[var(--foreground)]">
                        {formatCurrency(item.estimated_total_usd)}
                      </p>
                      <p className="text-xs text-[var(--muted-foreground)]">
                        {item.quantity} units @ {formatCurrency(item.unit_price_usd)}
                      </p>
                    </div>
                  </div>

                  <p className="mt-2.5 rounded-md bg-[var(--card)] p-2 text-xs text-[var(--foreground-soft)] ring-1 ring-[var(--border)]">
                    {item.justification}
                  </p>

                  {item.policy_notes.length > 0 ? (
                    <ul className="mt-2 space-y-1 text-[11px] text-[var(--tone-warning-text)]">
                      {item.policy_notes.map((note) => (
                        <li key={note}>• {note}</li>
                      ))}
                    </ul>
                  ) : null}

                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      variant="success"
                      disabled={isBusy || !item.thread_id}
                      onClick={() => void handleAction(item, "APPROVED")}
                      className="flex-1"
                    >
                      <Check className="h-3.5 w-3.5" />
                      Approve PO
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={isBusy || !item.thread_id}
                      onClick={() => void handleAction(item, "REJECTED")}
                      className="flex-1 border-[var(--tone-critical-border)] text-[var(--tone-critical-text)] hover:bg-[var(--tone-critical-bg)]"
                    >
                      <X className="h-3.5 w-3.5" />
                      Reject
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {resolved.length > 0 ? (
          <div className="border-t border-[var(--border-subtle)] pt-3">
            <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
              Recent Decisions
            </p>
            <div className="space-y-2">
              {resolved.map((item) => (
                <div
                  key={item.approval_id}
                  className="flex items-center justify-between gap-2 rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)] px-3 py-2 text-xs"
                >
                  <div className="min-w-0">
                    <p className="truncate font-medium text-[var(--foreground)]">
                      {item.po_reference} · {item.sku_id}
                    </p>
                    <p className="truncate text-[var(--muted-foreground)]">
                      {formatCurrency(item.estimated_total_usd)} · by {item.reviewer_id ?? "reviewer"}
                    </p>
                  </div>
                  <Badge variant={item.status === "APPROVED" ? "success" : "critical"}>
                    {item.status}
                  </Badge>
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
