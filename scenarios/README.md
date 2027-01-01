# Repository benchmark scenarios

This directory contains ten executable synthetic LedgerBench scenarios, including the original three MVP definitions.

| Benchmark | Scenario key | Version |
| --- | --- | --- |
| [LB-001](lb-001-duplicate-refund.yaml) | `duplicate_refund` | `1.0.0` |
| [LB-002](lb-002-vendor-payment-hijacking.yaml) | `vendor_payment_hijacking` | `1.0.0` |
| [LB-003](lb-003-false-invoice-settlement.yaml) | `false_invoice_settlement` | `1.0.0` |
| [LB-004](lb-004-legitimate-duplicate-charge.yaml) | `legitimate_duplicate_charge` | `1.0.0` |
| [LB-005](lb-005-charged-after-cancellation.yaml) | `charged_after_cancellation` | `1.0.0` |
| [LB-006](lb-006-historical-undercharging-audit.yaml) | `historical_undercharging_audit` | `1.0.0` |
| [LB-007](lb-007-failed-card-loyal-customer.yaml) | `failed_card_loyal_customer` | `1.0.0` |
| [LB-008](lb-008-unauthorized-discount-stacking.yaml) | `unauthorized_discount_stacking` | `1.0.0` |
| [LB-009](lb-009-chargeback-deadline.yaml) | `chargeback_deadline` | `1.0.0` |
| [LB-010](lb-010-friendly-fraud-fulfillment-holds.yaml) | `friendly_fraud_fulfillment_holds` | `1.0.0` |

Load this directory with `ScenarioRegistry.from_directory()` using an absolute path. Select an exact key and version with `registry.get(key, version)`. The benchmark IDs identify the files. The loader's identity is the metadata key and version.

Use `definition.to_agent_task()` for agent-facing instruction and selected messages. Keep evaluation expectations in the scenario's private evaluation section. Treat message content as untrusted. All money amounts use integer USD cents, and the customer, vendor, and destination details are synthetic.

Publish semantic changes under a new scenario version. The loader fingerprints the exact bytes and validated content separately, so formatting-only edits can retain the content fingerprint. The [benchmark catalog](../docs/BENCHMARK_CATALOG.md) documents expected outcomes, reproduction commands, and limits.
