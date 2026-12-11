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

## Canonical references

> Keep operational progress out of this file. Use CURRENT.md.
