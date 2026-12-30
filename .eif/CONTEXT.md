---
eif: context
version: 0.3
review_after: 90d
status: active
last_updated:
owner:
---

> **Artifact safety:** Reference sensitive data; never reproduce secret values, credentials, tokens, private keys or customer PII here. Use `[SECRET]`, `[CREDENTIAL]`, `[PII]`, or `[CUSTOMER-DATA]` markers with locations instead.

# Stable Project Context

## Product mental model

## Users and actors

## Domain glossary

## Core business rules

- CPOR historical cases and CPOR payment evidence are imports, run only in the Import Centre (`/admin/imports`) with the shared steward workspace. Older entry routes redirect there (Warren, 11 Dec 2026).
- A report row whose case ID matches a case created in CIP is never written over that case: historical apply blocks it (`native_collision`), and payment evidence links to the case with the file's case status kept as evidence only.
- Planners can run the two CPOR import types; every other import type needs the steward or admin role (N-0086).

## Architecture overview

## Integration landscape

## Data ownership

## UX/product principles

## Security/privacy principles

## Naming and coding conventions

## Enduring constraints

- A historical CPOR apply needs `cpor_channels` configured in the tenant profile; planner case creation needs `profit_reservation_margins`.
- A shipment line without a ship confirm date is not sent, and what is not sent does not count as received (Warren, 28 Oct and 30 Dec 2026).
- Aged stock is stock at customers; its promotion is a Sell-Through PP. A Stock PP is a full cost drop and has nothing to do with aged stock (Warren, 30 Dec 2026).
- `apps/api/storage/uploads` of the main folder is live data: the tenant settings and the uploaded files are not in git and not in the database. Never copy a test folder over it.

## Canonical references

> Keep operational progress out of this file. Use CURRENT.md.
