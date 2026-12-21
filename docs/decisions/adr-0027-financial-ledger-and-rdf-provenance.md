# ADR-0027 — Financial ledger and RDF provenance

Accepted on 2026-12-19 for IT-84.

## Decision

SQLite is the authoritative financial store. GraphDB holds a derived RDF
representation for tracing financial relationships. Only the financial
services acting on SQLite may issue, consume, reserve or restore credits.
An RDF statement cannot authorize a financial change.

## Scope of IT-84R1S1

An authorized internal caller supplies a ledger event ID and an isolated
RDF graph. The projection reads a committed SQLite snapshot, checks the
issuance against its lot, purchase and accepted quote, and emits selected
facts with deterministic identifiers. The original quantity comes from
the issuance even if the available balance has changed. The amount in
cents comes from the accepted quote matched at capture. Historical
documents remain unchanged. IS-7 governs access to the derived evidence.

## Synchronization proposal for IT-84R2

Publish after commit using the authoritative event identity. If GraphDB
is unavailable, keep the SQLite commit intact, make incomplete provenance
visible and retry from SQLite without replaying a financial operation.
Reconcile against the ledger before reporting the projection as current.
The publication mechanism, retry tracking and outage handling remain
separate implementation decisions. This scenario tests in-memory RDF only.
