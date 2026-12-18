# Canonical WhalezChain Asset Identity v1

Status: CANONICAL IDENTITY / NO MONETARY CLAIM
Date: 2026-10-08

| Symbol | Canonical product identity | Technical role class |
| --- | --- | --- |
| WHZ | Whalez-Mint | ecosystem_policy_unit |
| PTN | Plutonium | platform_trade_note |
| PRN | Plutoranium | platform_receipt_note |

The technical role class is an engineering, governance, and audit descriptor. It does not replace the canonical product identity.

This identity registry does not establish market price, external liquidity, custody, redemption, settlement, exchange listing, or jurisdictional eligibility.

Those are separate production gates and must be proven independently.

## Coordinated read-only catalog release

The Chain Engine registry, the loopback public catalog, and Chain Web must be deployed together. The catalog accepts only the canonical registry response and returns the three non-financial asset identities. Chain Web recomputes the digest of the fixed public identity projection and requires SHA-256 `564a29a673ac3d9e706040f08a13c1b45854296d910d4b6cf12f25677df217a8`. The old unhyphenated WHZ name and its legacy digest are rejected, not silently relabeled.

The catalog is a loopback-only service when deployed under its supervisor. The optional engine and catalog port settings accept only decimal TCP ports; they do not allow arbitrary upstream hosts. Deploying this read-only contract does not enable balance, custody, price, mint, settlement, or production finality claims. A rolling release must verify the new services together before replacing legacy consumers, and must restore the previous matching set if any gate fails.
