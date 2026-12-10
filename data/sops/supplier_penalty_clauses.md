# SOP-SLA-002: Supplier SLA Performance & Late-Delivery Penalty Clauses

**Document ID:** `SOP-SLA-002`  
**Category:** `PENALTY`  
**Effective Date:** 2026-02-01  
**Owner:** Supplier Quality & Legal Operations

## 1. Late-Delivery Grace Period & Financial Penalties
Contracted suppliers are bound by the `expected_delivery_at` date recorded on each approved Purchase Order:
- **Grace Period:** Up to **1 calendar day** past `expected_delivery_at` for `STANDARD` parts; **0 grace days** for `CRITICAL` manufacturing parts.
- **Standard Penalty Formula:** Suppliers incur the contracted `sla_penalty_pct` on the delayed PO's `total_cost_usd` (typically **2.0% to 5.0%** baseline, scaling by severity up to a **15.0% contractual cap**).
- **Critical Line-Down Clause:** If a `CRITICAL` SKU shipment is delayed by `>= 5 days` and causes assembly-line buffer depletion (`available_qty <= safety_stock`), Procurement must issue a formal Cure Notice and log a `CRITICAL` incident.

## 2. Supplier Probation & Failover Triggers
On-time delivery performance (`on_time_rate`) is evaluated over a rolling 90-day window:
- **Healthy Standing:** `on_time_rate >= 0.92` (`ACTIVE`).
- **Probation Trigger:** `on_time_rate < 0.90` or `>= 3` late shipments in 30 days places the supplier in `PROBATION` status.
- **Automatic Backup Failover:** When a `PRIMARY` supplier has an active `DELAYED` order `>= 4 days` overdue for a `CRITICAL` or `HIGH` SKU, planners should route emergency replenishment to a qualified `BACKUP` or `SPOT` supplier.

## 3. Blocked Supplier Policy
Suppliers in `BLOCKED` status (due to unresolved quality holds, counterfeit alerts, or chronic SLA breach below `0.75` on-time rate) cannot receive new purchase orders until reinstated by Supplier Quality Engineering.
