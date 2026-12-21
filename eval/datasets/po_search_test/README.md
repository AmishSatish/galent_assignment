# po_search_test: invoices without a PO number

Synthetic data only. An add-on to `orvane25`: load `orvane25` first, because these files use its suppliers, items and contracts.

None of the invoices has a PO number or a SKU. The system must find the right purchase order from the supplier, the item description, the quantity, the price and the dates. It ranks candidates and **links nothing by itself**: a person clicks **Link to this PO** on one, and the three-way match then runs again.

## Load order

| Step | Screen | Upload | Wait for |
|---|---|---|---|
| 1 | ERP data | `erp/01_new_pos_and_receipts.json` | finished (4 POs, 4 goods receipts) |
| 2 | External data | everything in `external/` | all invoices matched |

## New purchase orders

| PO | Supplier | Item | Ordered | Received |
|---|---|---|---|---|
| PO-2026-4131 | SUP-103 Konkan Coatings | PNT-EPX-GRY epoxy primer grey | 60 PAIL @ ₹8,200 | 60 PAIL, 8 Dec |
| PO-2026-4133 | SUP-102 Aravalli Steel | STL-TMT-12 TMT rod 12 mm | 4 MT @ ₹68,500 | 4,000 KG, 9 Dec |
| PO-2026-4134 | SUP-102 Aravalli Steel | STL-TMT-16 TMT rod **16 mm** (decoy for P3) | 4 MT @ ₹64,000 | 4 MT, 9 Dec |
| PO-2026-4135 | SUP-105 Nilgiri Electricals | CBL-4C-10 armoured cable 4C × 10 sqmm | 5 ROLL @ ₹26,400 | 500 M, 10 Dec |

## Cases

| Case | Invoice | Description on the invoice | Expected top candidate | What it shows |
|---|---|---|---|---|
| P1 | KC/2026/0171, ₹5,80,560 | "Epoxy zinc phosphate primer, two pack, grey", 60 PAIL | **PO-2026-4131** | Matching on reworded description alone. Older Konkan epoxy POs rank lower: 60 pails do not fit what is left on them |
| P2 | NE/INV/2026/634, ₹1,55,760 | "Armoured copper cable 4 core x 10 sq mm", 5 ROLL | **PO-2026-4135** | Older 10 sqmm cable POs may also appear. The 4C × **6** sqmm POs never do: the sizes differ |
| P3 | ASW/1352, ₹3,23,320 | "TMT bar 12mm Fe500D", 4 MT | **PO-2026-4133** | Size trap: PO-2026-4134 (16 mm, same supplier, similar wording) must **not** be listed. Older 12 mm POs may appear lower, marked down on price or remaining quantity |
| P4 | MBC-2690, ₹85,550 | "Taper roller bearing 32210", 50 EA | **none** | Orvane never ordered this item: no candidates, nothing invented |

The label (STRONG or POSSIBLE) depends on what has already been billed against older POs in your database, so only the top candidate is predicted.

## Where to look

Review queue → **Invoices → Needs PO**. Each invoice shows the ranked candidates with their score, reasons and line-by-line mapping. The audit log has a `PO_CANDIDATES_FOUND` entry for each.

## Correct human decision

| Case | Decision |
|---|---|
| P1 | Link PO-2026-4131; it re-matches CLEAN; approve ₹5,80,560 |
| P2 | Link PO-2026-4135; it re-matches CLEAN; approve ₹1,55,760 |
| P3 | Link PO-2026-4133; it re-matches CLEAN; approve ₹3,23,320 |
| P4 | Do not link. Route to the buyer or ask the supplier which order this is for |

## Cost

Each invoice gets one low-cost guardrail check (Claude Haiku) at intake, about ₹0.05 for all four. The agent runs only if you trigger it on a case.
