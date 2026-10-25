# Project Scope (Locked)

**Status:** Locked for development  
**Date locked:** 2026-10-22  
**Sources:** Trading Bot Requirements final; PROJECT DEVELOPMENT AGREEMENT (Sara Farooq / RAFLAY–DELOVINA)

## Decision

| Platform | In scope? | Priority | Notes |
|----------|-----------|----------|-------|
| **Quotex** (binary options) | Yes | **P0 — contractual** | Official project title under the agreement. Acceptance (>95% measured accuracy) applies here first. |
| **Exness** (forex MT5 EA) | Yes | **P1 — requirements checklist** | Delivered as separate bot per requirements PDF. |
| **Binance** (crypto) | Yes | **P1 — requirements checklist** | Spot market only for v1 (safer default). Futures deferred unless owner requests. |

**Rationale:** Both source documents were provided as “what to build.” The agreement governs Quotex delivery, fee ($1900), deadline (20 Jan 2027), and accuracy acceptance. The requirements PDF is the technical checklist for three bots. Development proceeds as:

1. **Phase A (Nov–mid Dec 2026):** Quotex bot to demo-ready + accuracy protocol evidence  
2. **Phase B (Dec 2026–Jan 2027):** Exness EA + Binance Spot bot + shared docs/reports  
3. **Handover:** 20 Jan 2027 before 12:00 — full package for all in-scope bots

## Out of scope (v1)

- Guaranteed live profit or guaranteed live win rate  
- Quotex official API (does not exist)  
- Binance Futures / high leverage (unless change-controlled later)  
- Bypassing platform security, captchas, or account restrictions  
- Hard-coded live credentials in source  

## Contract anchors (Quotex)

- Owner: Sara Farooq (RAFLAY / DELOVINA)  
- Developers: Areeba Hafeez, Muhammad Ahmad  
- Fee: 1900 USD (payment per signed agreement terms)  
- Deadline: 20 January 2027, before 12:00  
- Acceptance: >95% measured accuracy under [ACCURACY_PROTOCOL.md](ACCURACY_PROTOCOL.md)  

## Change control

Any change to platforms, accuracy definition, fee, or deadline requires written approval by both parties (per agreement).
