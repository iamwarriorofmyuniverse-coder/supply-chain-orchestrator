"use client";

import { useState } from "react";
import { BookOpen, ClockAlert, PackageSearch, Play } from "lucide-react";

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
import type {
  DelayedShipmentRecord,
  SopDocument,
  StockItemRecord,
} from "@/types/supply-chain";

interface InventoryShipmentsPanelProps {
  inventory: StockItemRecord[];
  shipments: DelayedShipmentRecord[];
  sops: SopDocument[];
  onQuickAudit: (skuId: string) => void;
}

export function InventoryShipmentsPanel({
  inventory,
  shipments,
  sops,
  onQuickAudit,
}: InventoryShipmentsPanelProps) {
  const [activeTab, setActiveTab] = useState<"inventory" | "shipments" | "sops">("inventory");

  return (
    <Card className="min-w-0">
      <CardHeader className="gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <CardTitle>Supply Chain Operations Ledger</CardTitle>
          <CardDescription>
            Live SQLite inventory thresholds, delayed supplier POs, and indexed Markdown SOPs.
          </CardDescription>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <Button
            size="sm"
            variant={activeTab === "inventory" ? "default" : "outline"}
            onClick={() => setActiveTab("inventory")}
          >
            <PackageSearch className="h-3.5 w-3.5" />
            Inventory ({inventory.length})
          </Button>
          <Button
            size="sm"
            variant={activeTab === "shipments" ? "default" : "outline"}
            onClick={() => setActiveTab("shipments")}
          >
            <ClockAlert className="h-3.5 w-3.5" />
            Delayed POs ({shipments.length})
          </Button>
          <Button
            size="sm"
            variant={activeTab === "sops" ? "default" : "outline"}
            onClick={() => setActiveTab("sops")}
          >
            <BookOpen className="h-3.5 w-3.5" />
            SOPs ({sops.length})
          </Button>
        </div>
      </CardHeader>

      <CardContent>
        {activeTab === "inventory" ? (
          <div className="w-full overflow-x-auto">
            <table className="w-full min-w-[680px] text-left text-xs">
              <thead>
                <tr className="border-b border-[var(--border)] text-[var(--muted-foreground)]">
                  <th className="pb-2.5 font-semibold">SKU</th>
                  <th className="pb-2.5 font-semibold">Part Name</th>
                  <th className="pb-2.5 font-semibold">Tier</th>
                  <th className="pb-2.5 font-semibold">Warehouse</th>
                  <th className="pb-2.5 text-right font-semibold">Available</th>
                  <th className="pb-2.5 text-right font-semibold">Reorder Pt</th>
                  <th className="pb-2.5 text-right font-semibold">Unit Cost</th>
                  <th className="pb-2.5 text-right font-semibold">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {inventory.slice(0, 12).map((item) => (
                  <tr key={item.sku_id} className="hover:bg-[var(--surface-hover)]">
                    <td className="py-2.5 font-mono font-semibold text-[var(--foreground)]">
                      {item.sku_id}
                    </td>
                    <td className="py-2.5 text-[var(--foreground-soft)]">{item.part_name}</td>
                    <td className="py-2.5">
                      <Badge
                        variant={
                          item.priority_tier === "CRITICAL"
                            ? "critical"
                            : item.priority_tier === "HIGH"
                              ? "warning"
                              : "default"
                        }
                      >
                        {item.priority_tier}
                      </Badge>
                    </td>
                    <td className="py-2.5 text-[var(--muted-foreground)]">{item.warehouse_id}</td>
                    <td className="py-2.5 text-right font-mono tabular-nums">
                      <span
                        className={
                          item.below_reorder_point
                            ? "font-bold text-[var(--tone-critical-text)]"
                            : "text-[var(--foreground-soft)]"
                        }
                      >
                        {item.available_qty}
                      </span>
                    </td>
                    <td className="py-2.5 text-right font-mono tabular-nums text-[var(--muted-foreground)]">
                      {item.reorder_point}
                    </td>
                    <td className="py-2.5 text-right font-mono tabular-nums text-[var(--foreground-soft)]">
                      {formatCurrency(item.unit_cost_usd)}
                    </td>
                    <td className="py-2.5 text-right">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => onQuickAudit(item.sku_id)}
                      >
                        <Play className="h-3 w-3" />
                        Audit
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}

        {activeTab === "shipments" ? (
          <div className="w-full overflow-x-auto">
            <table className="w-full min-w-[680px] text-left text-xs">
              <thead>
                <tr className="border-b border-[var(--border)] text-[var(--muted-foreground)]">
                  <th className="pb-2.5 font-semibold">PO ID</th>
                  <th className="pb-2.5 font-semibold">SKU</th>
                  <th className="pb-2.5 font-semibold">Supplier</th>
                  <th className="pb-2.5 font-semibold">Priority</th>
                  <th className="pb-2.5 text-right font-semibold">Delayed</th>
                  <th className="pb-2.5 text-right font-semibold">At-Risk Value</th>
                  <th className="pb-2.5 text-right font-semibold">Est. SLA Penalty</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {shipments.map((s) => (
                  <tr key={s.po_id} className="hover:bg-[var(--surface-hover)]">
                    <td className="py-2.5 font-mono font-semibold text-[var(--foreground)]">
                      {s.po_id}
                    </td>
                    <td className="py-2.5 font-mono text-[var(--foreground-soft)]">{s.sku_id}</td>
                    <td className="py-2.5 text-[var(--foreground-soft)]">
                      {s.supplier_name} ({s.supplier_tier})
                    </td>
                    <td className="py-2.5">
                      <Badge
                        variant={s.priority_tier === "CRITICAL" ? "critical" : "warning"}
                      >
                        {s.priority_tier}
                      </Badge>
                    </td>
                    <td className="py-2.5 text-right font-mono font-bold text-[var(--tone-critical-text)]">
                      {s.days_delayed}d
                    </td>
                    <td className="py-2.5 text-right font-mono tabular-nums text-[var(--foreground)]">
                      {formatCurrency(s.total_cost_usd)}
                    </td>
                    <td className="py-2.5 text-right font-mono tabular-nums text-[var(--tone-warning-text)]">
                      {formatCurrency(s.estimated_penalty_usd)} ({s.sla_penalty_pct}%)
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}

        {activeTab === "sops" ? (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {sops.map((doc) => (
              <div
                key={doc.file_name}
                className="flex flex-col rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)] p-3.5"
              >
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="truncate font-mono text-xs font-semibold text-[var(--foreground)]">
                    {doc.file_name}
                  </span>
                  <Badge>{doc.size_bytes} B</Badge>
                </div>
                <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap font-sans text-xs leading-relaxed text-[var(--muted-foreground)]">
                  {doc.content}
                </pre>
              </div>
            ))}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
