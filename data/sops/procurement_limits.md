# SOP-PROC-001: Procurement Approval Limits & Authority Matrix

**Document ID:** `SOP-PROC-001`  
**Category:** `PROCUREMENT`  
**Effective Date:** 2026-01-15  
**Owner:** Global Supply Chain & Finance Governance

## 1. Automated Agent Drafting vs. Human Approval Gate
Autonomous orchestration agents are **strictly prohibited** from finalizing or transmitting binding Purchase Orders (POs) directly to external suppliers. Every agent-generated replenishment recommendation must be written to the `pending_approvals` queue with `status = PENDING_APPROVAL`, full cost estimates, and policy compliance notes.

## 2. Financial Approval Thresholds
Purchase order authorization follows tiered dollar-value thresholds based on `estimated_total_usd`:

| Tier | Order Value (`USD`) | Required Approver | Executive Sign-Off Flag |
| :--- | :--- | :--- | :--- |
| Tier 1 | `$0.01 – $4,999.99` | Supply Chain Planner / Buyer | `false` |
| Tier 2 | `$5,000.00 – $14,999.99` | Procurement Manager | `false` |
| Tier 3 | `$15,000.00 – $49,999.99` | Director of Supply Chain (Executive) | `true` |
| Tier 4 | `$50,000.00+` | VP of Operations & CFO Dual Sign-Off | `true` |

Any draft PO with `estimated_total_usd >= 15000.00` **must** set `requires_executive_signoff = true`.

## 3. Critical Manufacturing Part Dual-Sourcing Rule
For SKUs classified as `CRITICAL` priority tier:
- No single `PRIMARY` supplier may hold more than **75%** of rolling 90-day open PO volume if an active `BACKUP` supplier is qualified.
- Orders placed with suppliers in `PROBATION` status require explicit justification and Procurement Manager review regardless of dollar value.
- Orders to `BLOCKED` suppliers are automatically rejected by system validation.

## 4. Minimum Order Quantity (MOQ) & Split-Order Prohibition
Draft orders must satisfy the supplier's contracted `min_order_qty`. Splitting a single replenishment requirement into multiple smaller POs within a 48-hour window to bypass the `$15,000` executive threshold is a compliance violation.
