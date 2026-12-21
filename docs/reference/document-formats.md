# Document formats

What each intake channel accepts. The source of truth is [`app/schemas/documents.py`](../../app/schemas/documents.py).

All intake is JSON. A file or a request body may hold one document `{...}`, a list `[{...}, ...]`, or `{"documents": [...]}`. Models: [`app/schemas/documents.py`](../../app/schemas/documents.py).

## Channels

| | ERP (internal) | External |
|---|---|---|
| Screen | `/erp` | `/intake` |
| API | `POST /api/v1/internal/intake/files` · `/json` | `POST /api/v1/intake/files` · `/json` |
| Sender | Orvane's ERP export | Suppliers, mailboxes, anything outside |
| `document_type` | **Required** | Optional hint |
| Unknown keys | **Error** | Dropped and listed in the audit; the raw payload is kept |
| LLM | Never | Guardrail; classification and extraction only when no schema fits |
| Types | SUPPLIER, SUPPLIER_CONTACT, ITEM, UOM_CONVERSION, MATCHING_RULE, USER, PO, GR, CONTRACT, CONTRACT_AMENDMENT | INVOICE, EMAIL. Anything else is evidence only |

The endpoint decides the channel, and the channel is part of the content hash. A document cannot claim to be from the ERP.

## Value formats

| Kind | Rule | Example |
|---|---|---|
| Numbers | JSON numbers or strings such as `"1,200.50"`. Booleans, NaN and Infinity are refused. Quantities are never negative. | `119888.00` |
| Document numbers | ≤ 60 chars: letters, digits, `/ _ . # -`, at most 3 spaces, must contain a digit | `DF/2026/1101` |
| Codes (supplier, SKU, rule) | Letters, digits, `_`, `-` | `SUP-101`, `FST-M12-BOLT` |
| Dates / timestamps | ISO 8601 | `2026-12-02`, `2026-12-01T10:15:00+05:30` |
| Currency | 3 letters | `INR` |
| Bank account / IFSC / tax ID | 6–30 digits / `AAAA0XXXXXX` / 5–50 alphanumerics | `50200041827731` / `HDFC0001234` / `27AAECD4821K1Z5` |

## External documents

**INVOICE**

```jsonc
{
  "document_type": "INVOICE",                  // optional hint on the external channel
  "invoice_number": "DF/2026/1101",            // required
  "invoice_date": "2026-12-02",                // required
  "supplier_name": "Deccan Fasteners Pvt Ltd", // required
  "supplier_code": "SUP-101",                  // optional: supplier found by code, then tax ID
  "supplier_tax_id": "27AAECD4821K1Z5",
  "bank_account": "50200041827731",            // compared with master; never applied
  "ifsc_code": "HDFC0001234",
  "contact_email": "accounts@deccanfasteners.example",
  "po_number": "PO-2026-4101",
  "original_invoice_number": null,             // set on a corrected invoice
  "currency": "INR",                           // required
  "subtotal": 101600,                          // required
  "freight_amount": 0,
  "tax_amount": 18288,
  "total_amount": 119888,                      // required
  "payment_terms_days": 30,                    // required
  "lines": [                                   // required, 1–500
    { "line_number": 1, "po_line_number": 1, "sku": "FST-M12-BOLT",
      "description": "Hex head bolt M12 x 50 mm", "quantity": 6000, "uom": "EA",
      "unit_price": 12.4, "tax_rate": 18, "line_amount": 74400 }
  ]
}
```

**EMAIL**: required `message_id`, `from`, `to`, `body`, `received_at`; optional `thread_id`, `subject`.

## ERP documents

Every ERP document needs `"document_type"` and no extra keys. Sending the same business key again creates a new version.

| Type | Required | Optional | Needs first |
|---|---|---|---|
| `USER` | `name`, `email`, `role` (AP_APPROVER, BUYER, WAREHOUSE_USER, SUPPLIER_MASTER, AUDITOR) | `is_active` | |
| `SUPPLIER` | `supplier_code`, `supplier_name`, `tax_id`, `bank_account`, `ifsc_code`, `beneficiary_name`, `payment_terms_days` | `status` | |
| `SUPPLIER_CONTACT` | `supplier_code`, `contact_name`, `email` | `phone`, `is_verified`, `is_active` | supplier |
| `ITEM` | `sku`, `item_name`, `base_uom` | `description` | |
| `UOM_CONVERSION` | `sku`, `from_uom`, `to_uom`, `conversion_factor` (> 0) | | item |
| `MATCHING_RULE` | `rule_code`, `rule_description`, `effective_from` | `rule_parameters`, `is_active` | |
| `CONTRACT` | `contract_number`, `supplier_code`, `effective_from`, `effective_to`, `currency`, `payment_terms_days`, `lines[]` (`sku`, `agreed_unit_price`, `uom`) | `minimum_order_value`, `terms_and_conditions`, `status`; per line `minimum_order_quantity`, `order_multiple`, `payment_terms_days` | supplier, items |
| `CONTRACT_AMENDMENT` | `contract_number`, `sku`, `revised_unit_price`, `effective_from`, `reason`, `approved_by_email`, `approved_at` | `effective_to`, `status` (PENDING, APPROVED, REJECTED) | contract with that item, active user |
| `PO` | `po_number`, `supplier_code`, `buyer_email`, `order_date`, `currency`, `total_amount`, `payment_terms_days`, `lines[]` (`line_number`, `sku`, `quantity`, `uom`, `unit_price`, `line_amount`) | `freight_amount`, `status`; per line `contract_number`, `tax_rate`, `payment_terms_days` | supplier, active buyer, items |
| `GR` | `gr_number`, `po_number`, `receipt_date`, `lines[]` (`po_line_number`, `received_quantity`, `uom`) | `status`; per line `rejected_quantity`, `returned_quantity` | PO and its lines |

Matching rules the checks read: `PRICE_TOLERANCE` (`max_pct`, `max_amount`), `QUANTITY_TOLERANCE` (`max_pct`, 0 for Orvane), `FREIGHT_APPROVAL`, `NEAR_DUPLICATE_INVOICE`, `GR_BEFORE_INVOICE`.

---

[← Documentation index](../README.md) · [Project README](../../README.md)
