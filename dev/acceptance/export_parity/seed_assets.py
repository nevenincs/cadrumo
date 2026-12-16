"""Canonical assets stage for installed export-parity seeding."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import cast

from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .scenario import (
    ActivityAsset,
    scenario_assets,
)
from .seed_contracts import SeedError
from .seed_inputs import (
    money,
)
from .seed_state import SeedState


class AssetSeedStage(SeedState):
    """Own the installed seed assets behavior."""

    def _prior_invoice(self, asset: ActivityAsset, *, stage: str) -> str:
        """Register the purchase invoice of a carried-in asset, as ``ledger evidence add`` does for any invoice."""
        key = f"evidence:prior-{asset.asset_id}"
        known = self.receipt.identifiers.get(key)
        if known is not None:
            return known
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        path = self.artifact_dir / f"prior-{asset.asset_id}.pdf"
        path.write_bytes(text_pdf_bytes((f"synthetic export-parity prior purchase invoice {asset.asset_id}",)))
        added = self._result(
            ("app", "ledger", "evidence", "add", str(path), "--supplier", "Synthetic prior supplier SL"),
            stage=f"{stage}.evidence",
        )
        evidence_id = self._remember(key, added["evidence_id"])
        self.receipt.save(self.receipt_path)
        return evidence_id

    def _prior_acquisition(self, asset: ActivityAsset, *, stage: str) -> str:
        """Record the payment of a carried-in asset on its in-service date, holding its purchase invoice.

        The register needs a ledger row, and the invoice that row holds is the one its creation fingerprints.
        """
        description = f"Synthetic prior acquisition {asset.asset_id}"
        existing = self._stored_transaction(description)
        if existing is not None:
            return existing
        evidence_id = self._prior_invoice(asset, stage=stage)
        iva = asset.basis * Decimal("0.21")
        added = self._result(
            (
                "app",
                "ledger",
                "add",
                "--date",
                asset.in_service.isoformat(),
                "--amount",
                money(asset.basis + iva),
                "--direction",
                "OUTGOING",
                "--description",
                description,
                "--classification",
                "BUSINESS",
                "--taxable-base",
                money(asset.basis),
                "--iva-rate",
                "0.21",
                "--iva-amount",
                money(iva),
                "--purchase-invoice-evidence-id",
                evidence_id,
            ),
            stage=f"{stage}.acquisition",
        )
        return str(added["transaction_id"])

    def _offered_acquisition(self, transaction_id: str, *, stage: str) -> dict[str, str]:
        """The acquisition lineage the register offers for a payment: its held invoice and that invoice's digest."""
        listed = self._result(
            ("app", "ledger", "actividad-asset", "acquisition-candidates"), stage=f"{stage}.candidates"
        )
        candidates = cast("list[dict[str, object]]", listed.get("candidates") or [])
        offered = next((item for item in candidates if item.get("transaction_id") == transaction_id), None)
        if offered is None:
            raise SeedError(f"{stage}: the register does not offer the asset's payment as an acquisition")
        evidence_id, fingerprint = offered.get("invoice_evidence_id"), offered.get("evidence_fingerprint")
        if not isinstance(evidence_id, str) or not isinstance(fingerprint, str):
            raise SeedError(f"{stage}: the register offers the asset's payment without its purchase invoice")
        return {
            "observed_transaction_id": transaction_id,
            "invoice_evidence_id": evidence_id,
            "evidence_fingerprint": fingerprint,
        }

    def _asset(self, asset: ActivityAsset, *, carried_in: bool = False) -> None:
        """Register one asset; a carried-in asset predates the store and brings its accumulated history."""
        stage = f"asset.{asset.asset_id}"
        if carried_in:
            # Acquired before the first seeded year: the register still names a ledger payment,
            # so that payment is recorded on its own date first.
            transaction_id = self._prior_acquisition(asset, stage=stage)
        else:
            transaction_id = self.receipt.identifiers[f"tx:asset-{asset.asset_id}"]
        accumulated = sum(
            (asset.charge_for(year) for year in range(asset.in_service.year, self.first_year)), Decimal("0")
        )
        revision = {
            "asset_id": asset.asset_id,
            "revision_number": 1,
            "acquisition": self._offered_acquisition(transaction_id, stage=stage),
            "acquisition_shape": "primary_purchase",
            "asset_kind": asset.kind,
            "basis": {
                "stage": "business_allocated",
                "basis_amount": money(asset.basis),
                "non_deductible_iva": "0.00",
                "prior_allocation_provenance": "synthetic export-parity allocation",
            },
            "in_service_date": asset.in_service.isoformat(),
            "opening_history": {
                "status": "known",
                "accumulated_amount": money(accumulated),
                **({"covered_through_tax_year": self.first_year - 1} if accumulated else {}),
            },
            "acquired_condition": "new",
            "amortization": {"regime": "normal", "method": asset.method, "authority_class_key": asset.class_key},
        }
        self._result(
            ("app", "ledger", "actividad-asset", "create", "--asset-stdin"),
            stage=stage,
            stdin_payload=json.dumps(
                {"revision": revision, "descriptor": {"name": "Parity element"}}, separators=(",", ":")
            ),
        )
        if asset.is_iva_investment_good and not carried_in:
            self._result(
                (
                    "app",
                    "ledger",
                    "bienes-inversion",
                    "declare",
                    asset.asset_id,
                    "--description",
                    f"Synthetic {asset.asset_id}",
                    "--acquisition-year",
                    str(asset.in_service.year),
                    "--acquisition-ledger-id",
                    transaction_id,
                    "--cuota-soportada",
                    money(asset.basis * Decimal("0.21")),
                    "--prorrata-inicial",
                    "100",
                    "--kind",
                    "mueble",
                ),
                stage=f"{stage}.bienes_inversion",
            )

    def amortization(self, year: int, *, authority: GovernedFactSource) -> None:
        """Forecast and claim each registered asset's charge for ``year``, as the operator would."""
        stage = f"amortization:{year}"
        if not self._stage(stage):
            return
        settled = True
        for asset in scenario_assets(authority=authority):
            if asset.in_service.year > year or not self._pending(f"claim-{asset.asset_id}-{year}"):
                continue
            settled &= self._attempt(lambda asset=asset: self._claim(asset, year))
        if settled:
            self._done(stage)

    def _claim(self, asset: ActivityAsset, year: int) -> None:
        stage = f"amortization:{year}.{asset.asset_id}"
        covered_from = max(asset.in_service, date(year, 1, 1))
        forecast = self._result(
            (
                "app",
                "ledger",
                "actividad-asset",
                "forecast",
                asset.asset_id,
                "--covered-from",
                covered_from.isoformat(),
                "--covered-until",
                date(year + 1, 1, 1).isoformat(),
            ),
            stage=f"{stage}.forecast",
        )
        claimed = self._result(
            (
                "app",
                "ledger",
                "actividad-asset",
                "claim",
                json.dumps(forecast, separators=(",", ":")),
            ),
            stage=f"{stage}.claim",
        )
        claim = claimed.get("claim")
        self._remember(f"claim:{asset.asset_id}:{year}", claim.get("claim_id", "") if isinstance(claim, dict) else "")
        self._complete(f"claim-{asset.asset_id}-{year}")
