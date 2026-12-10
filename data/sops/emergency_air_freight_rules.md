# SOP-LOG-003: Emergency Air-Freight & Expedited Logistics Rules

**Document ID:** `SOP-LOG-003`  
**Category:** `AIR_FREIGHT`  
**Effective Date:** 2026-03-01  
**Owner:** Global Logistics & Manufacturing Continuity

## 1. Eligibility for Emergency Air Freight (`EMERGENCY_AIR`)
Because emergency air charter and priority air cargo carry a 3x–5x freight cost premium over `STANDARD_GROUND`, `EMERGENCY_AIR` may **only** be selected when ALL of the following hold:
1. The SKU priority tier is `CRITICAL` or `HIGH` (`STANDARD` parts are ineligible for air freight and must use `STANDARD_GROUND` or `EXPEDITED_TRUCK`).
2. Net projected `days_of_supply` at the warehouse is strictly **below `3.0` days**, OR an active upstream PO is delayed by `>= 4 days` creating an imminent stockout before standard lead time.
3. An open incident or documented justification explains the production impact.

## 2. Executive Sign-Off & Surcharge Caps for Air Freight
- Any purchase order specifying `shipping_mode = EMERGENCY_AIR` **automatically requires executive sign-off** (`requires_executive_signoff = true`) if estimated order value exceeds **`$5,000.00`** (stricter than the standard `$15,000.00` ground threshold).
- Air-freight surcharges exceeding **25%** of merchandise value require VP of Operations escalation.

## 3. Expedited Ground (`EXPEDITED_TRUCK`) Alternative
When `days_of_supply` is between **`3.0` and `7.0` days** for `HIGH` or `CRITICAL` domestic components, planners should select `EXPEDITED_TRUCK` instead of `EMERGENCY_AIR` to balance lead-time reduction against freight margin erosion.
