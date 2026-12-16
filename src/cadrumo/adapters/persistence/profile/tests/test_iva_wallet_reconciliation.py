"""Behavioral tests for IVA compensation wallet reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import cache
from pathlib import Path

import pytest
from pydantic import AnyHttpUrl, ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.outbound.aeat.sede.schema import IvaCompensationWalletObservation, IvaCompensationWalletRow
from cadrumo.adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile, isolated_two_bucket_runtime
from cadrumo.application.aggregation.source_mesh import CalculationSourceContext
from cadrumo.application.calculations.binding_prefill import (
    BindingPrefillReport,
    extract_modelo_303_local_iva_compensation_recurrence,
)
from cadrumo.application.calculations.iva_wallet_reconciliation import (
    IvaWalletDecisionSourceResolver,
    reconcile_modelo_303_iva_compensation,
)
from cadrumo.core.aggregation import BindingSourceKind
from cadrumo.core.errors.error_codes import build_error_envelope
from cadrumo.core.external_constants import load_external_constants
from cadrumo.core.iva_compensation_provenance import IvaCompensationStateProvenance
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.schema_references import RegistrySnapshotRef
from cadrumo.domain.iva_compensation.carry_forward import IvaCompensationPeriodState
from cadrumo.domain.iva_compensation.errors import IvaCompensationReconciliationInputError, IvaWalletReconciliationError
from cadrumo.domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationDecisionReason,
    IvaCompensationOverride,
    IvaCompensationWalletObservationProtocol,
    reconcile_iva_compensation_wallet,
)

from .published_authority_support import published_authority_operation

_EXTERNAL = load_external_constants()
WALLET_URL = f"{_EXTERNAL.aeat.domains.sede}{_EXTERNAL.aeat.sede_paths.iva_compensation_wallet}"

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


_NOW = datetime(2026, 5, 19, 10, 0, 0, tzinfo=UTC)
_BUCKET_ID = "35353535-3535-4353-8353-353535353535"
#: Checksum-valid synthetic NIFs. ``IvaCompensationPeriodState.taxpayer_nif``
#: is a ``SubjectTaxId``, so a placeholder label is refused at the boundary
#: and these fixtures must carry real identifier shapes.
_TAXPAYER_REF = "12345678Z"
_OTHER_TAXPAYER_REF = "X0001502F"


@cache
def _m303_snapshot_ref(filing_year: int, period: str) -> RegistrySnapshotRef:
    return published_authority_operation().snapshot("303", filing_year=filing_year, period=period).snapshot_ref


def _local_recurrence_source(
    amount: Decimal,
    *,
    filing_year: int = 2026,
    period: str = "2T",
) -> IvaCompensationAuthoritySource:
    return IvaCompensationAuthoritySource(
        source_kind="local_recurrence",
        amount=amount,
        source_locator="local-recurrence:modelo-303-compensacion-pendiente-anteriores",
        captured_at=_NOW,
        source_modelo="303",
        source_filing_year=filing_year,
        source_periods=(Period.from_year_and_code(filing_year, period),),
        registry_snapshot_refs=(_m303_snapshot_ref(filing_year, period),),
    )


def _save_positive_second_quarter_filing() -> None:
    """Record a local 2026 2T M303 filing with a positive result and nothing pending."""
    IvaCompensationHistoryRepository().save_period(
        IvaCompensationPeriodState(
            provenance=IvaCompensationStateProvenance.APP_FILING,
            taxpayer_nif=_TAXPAYER_REF,
            filing_year=2026,
            period=Period.from_year_and_code(2026, "2T"),
            registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
            presented_at=datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
            prior_pending_amount=Decimal("0"),
            applied_amount=Decimal("0"),
            pending_for_later_amount=Decimal("0"),
            period_result_amount=Decimal("399"),
            final_result_amount=Decimal("399"),
            generated_amount=Decimal("0"),
            available_end_amount=Decimal("0"),
            source_observation_key="303:2026:2T:positive-local-filing",
        ),
    )


def test_registry_derived_authority_source_requires_exact_period_coordinates() -> None:
    with pytest.raises(ValidationError, match="coordinates"):
        IvaCompensationAuthoritySource(
            source_kind="local_recurrence",
            amount=Decimal("10"),
            source_locator="binding:local-recurrence",
            captured_at=_NOW,
            source_modelo="303",
            source_filing_year=2026,
            source_periods=(Period.from_year_and_code(2026, "1T"),),
            registry_snapshot_refs=(),
        )


def test_local_recurrence_amount_requires_matching_stamped_authority_source() -> None:
    valid = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=None,
        local_recurrence_amount=Decimal("10"),
        local_recurrence_source=_local_recurrence_source(Decimal("10"), period="1T"),
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )
    payload = valid.model_dump()
    payload["authority_sources"] = ()
    payload["source_registry_snapshot_refs"] = ()

    with pytest.raises(ValidationError, match="local_recurrence_amount"):
        type(valid).model_validate(payload)


def test_sede_observation_satisfies_the_domain_wallet_protocol() -> None:
    """The Sede adapter observation structurally satisfies the domain wallet port the
    reconciliation logic consumes, so the domain never imports the adapter."""
    wallet = _wallet(Decimal("100.00"))
    assert isinstance(wallet, IvaCompensationWalletObservationProtocol)


def _wallet(amount: Decimal, *, captured_at: datetime = _NOW) -> IvaCompensationWalletObservation:
    return IvaCompensationWalletObservation(
        taxpayer_nif=_TAXPAYER_REF,
        authenticated_identity=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        rows=(
            IvaCompensationWalletRow(
                generation_year=2026,
                generation_period=Period.from_year_and_code(2026, "1T"),
                generated_amount=amount,
                applied_amount=Decimal("0"),
                pending_amount=amount,
                raw_label="2026 1T",
            ),
        ),
        total_pending=amount,
        source_url=AnyHttpUrl(WALLET_URL),
        captured_at=captured_at,
        raw_sha256="a" * 64,
    )


def test_wallet_match_selects_aeat_wallet_and_keeps_local_as_corroboration() -> None:
    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=_wallet(Decimal("1200")),
        local_recurrence_amount=Decimal("1200"),
        local_recurrence_source=_local_recurrence_source(Decimal("1200")),
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "aeat_wallet"
    assert decision.selected_amount == Decimal("1200")
    assert decision.wallet_amount == Decimal("1200")
    assert decision.local_recurrence_amount == Decimal("1200")
    assert {source.source_kind for source in decision.authority_sources} == {
        "aeat_wallet",
        "local_recurrence",
    }
    assert decision.divergence == "match"
    assert decision.blocked is False


def test_iva_wallet_decision_source_resolver_emits_modelo_303_binding_and_provenance() -> None:
    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=_wallet(Decimal("1200")),
        local_recurrence_amount=Decimal("1200"),
        local_recurrence_source=_local_recurrence_source(Decimal("1200")),
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )
    snapshot = published_authority_operation().snapshot("303", filing_year=2026, period="2T")

    with bundled_indexed_authority().operation() as operation:
        resolution = IvaWalletDecisionSourceResolver(decision).resolve(
            CalculationSourceContext(
                bucket_id=_BUCKET_ID,
                modelo="303",
                filing_year=2026,
                period=Period.from_year_and_code(2026, "2T"),
                revision=snapshot.revision,
                operation=operation,
            ),
        )

    assert resolution.binding_values == {"modelo-303-compensacion-pendiente-anteriores": Decimal("1200")}
    assert resolution.owned_sources == (BindingSourceKind.IVA_WALLET_DECISION,)
    assert {item.contributor_source_kind for item in resolution.provenance} == {
        "iva_wallet_decision",
        "aeat_wallet",
        "local_recurrence",
    }
    assert {item.source_ref for item in resolution.provenance} >= {
        str(WALLET_URL),
        "local-recurrence:modelo-303-compensacion-pendiente-anteriores",
    }


def test_wallet_without_local_history_is_authoritative_but_not_cross_verified() -> None:
    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=_wallet(Decimal("1200")),
        local_recurrence_amount=None,
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "aeat_wallet"
    assert decision.selected_amount == Decimal("1200")
    assert decision.local_recurrence_amount is None
    assert decision.divergence == "wallet_only"
    assert decision.blocked is False


def test_wallet_higher_than_local_blocks_automatic_output() -> None:
    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=_wallet(Decimal("1200")),
        local_recurrence_amount=Decimal("800"),
        local_recurrence_source=_local_recurrence_source(Decimal("800")),
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "missing"
    assert decision.selected_amount is None
    assert decision.divergence == "wallet_higher"
    assert decision.blocked is True


def test_wallet_lower_than_local_blocks_automatic_output() -> None:
    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=_wallet(Decimal("400")),
        local_recurrence_amount=Decimal("800"),
        local_recurrence_source=_local_recurrence_source(Decimal("800")),
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "missing"
    assert decision.divergence == "wallet_lower"
    assert decision.blocked is True


def test_missing_wallet_records_local_recurrence_but_blocks_automatic_output() -> None:
    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=None,
        local_recurrence_amount=Decimal("800"),
        local_recurrence_source=_local_recurrence_source(Decimal("800")),
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "local_recurrence"
    assert decision.selected_amount == Decimal("800")
    assert decision.divergence == "wallet_missing"
    assert decision.blocked is True


def test_missing_wallet_with_aeat_filed_history_is_explicit_filed_history_only_authority() -> None:
    filed_history_source = IvaCompensationAuthoritySource(
        source_kind="filed_history_observation",
        amount=Decimal("800"),
        source_locator="303:2025:4T",
        captured_at=_NOW,
        source_modelo="303",
        source_filing_year=2025,
        source_periods=(Period.from_year_and_code(2025, "4T"),),
        registry_snapshot_refs=(_m303_snapshot_ref(2025, "4T"),),
    )

    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=None,
        local_recurrence_amount=Decimal("800"),
        local_recurrence_source=filed_history_source,
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "filed_history"
    assert decision.selected_amount == Decimal("800")
    assert decision.divergence == "filed_history_only"
    assert decision.blocked is True
    assert {source.source_kind for source in decision.authority_sources} == {
        "local_recurrence",
        "filed_history_observation",
    }
    assert filed_history_source in decision.authority_sources


def test_missing_wallet_with_zero_aeat_filed_history_is_non_blocking_zero_authority() -> None:
    filed_history_source = IvaCompensationAuthoritySource(
        source_kind="filed_history_observation",
        amount=Decimal("0"),
        source_locator="303:2026:2T",
        captured_at=_NOW,
        source_modelo="303",
        source_filing_year=2026,
        source_periods=(Period.from_year_and_code(2026, "2T"),),
        registry_snapshot_refs=(_m303_snapshot_ref(2026, "2T"),),
    )

    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "3T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "3T"),
        wallet=None,
        local_recurrence_amount=Decimal("0"),
        local_recurrence_source=filed_history_source,
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "filed_history"
    assert decision.selected_amount == Decimal("0")
    assert decision.divergence == "filed_history_zero"
    assert decision.blocked is False
    assert {source.source_kind for source in decision.authority_sources} == {
        "local_recurrence",
        "filed_history_observation",
    }
    assert filed_history_source in decision.authority_sources


def test_modelo_303_reconciliation_auto_zeroes_from_positive_prior_local_filing(
    tmp_path: Path,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path):
        _save_positive_second_quarter_filing()
        snapshot = published_authority_operation().snapshot("303", filing_year=2026, period="3T")
        repository = CalculationObservationRepository()
        with bundled_indexed_authority().operation() as operation:
            decision_repository = IvaWalletDecisionRepository(operation=operation)
        with bundled_indexed_authority().operation() as operation:
            local_recurrence, prefill_report = extract_modelo_303_local_iva_compensation_recurrence(
                snapshot,
                repository=repository,
                captured_at=_NOW,
                iva_history_repository=IvaCompensationHistoryRepository(),
                operation=operation,
            )

            report = reconcile_modelo_303_iva_compensation(
                snapshot,
                taxpayer_nif=_TAXPAYER_REF,
                wallet=None,
                repository=repository,
                decision_repository=decision_repository,
                decided_at=_NOW,
                local_recurrence=local_recurrence,
                prefill_report=prefill_report,
                operation=operation,
            )

    assert report.decision.selected_authority == "filed_history"
    assert report.decision.selected_amount == Decimal("0")
    assert report.decision.local_recurrence_amount == Decimal("0")
    assert report.decision.divergence == "filed_history_zero"
    assert report.decision.blocked is False
    assert report.prefill_report.binding_values["modelo-303-compensacion-pendiente-anteriores"] == Decimal("0")
    assert {source.source_kind for source in report.decision.authority_sources} == {
        "local_recurrence",
        "filed_history_observation",
    }


def test_disabled_generic_recurrence_producer_contributes_nothing_to_the_returned_report(
    tmp_path: Path,
) -> None:
    """A producer the caller switched off must not shape the artefact it receives.

    The seeded history below is exactly what the sibling test above proves the
    generic reconstruction DOES find and DOES publish on the returned
    ``prefill_report``. A caller that disables it — because it supplies a
    stricter recurrence the generic path would undercut — must therefore get an
    empty report, not the same one with only the amount ignored.

    The two producers are not substitutable, so the selection must happen before
    the work rather than after it. Running the generic reconstruction regardless
    and discarding only its recurrence left its report reaching the caller, and
    spent a repository read plus a full history reconstruction on the one path
    that had just declared the producer must have no authority.
    """
    with isolated_runtime_profile(tmp_path=tmp_path):
        _save_positive_second_quarter_filing()
        snapshot = published_authority_operation().snapshot("303", filing_year=2026, period="3T")
        repository = CalculationObservationRepository()

        with bundled_indexed_authority().operation() as operation:
            report = reconcile_modelo_303_iva_compensation(
                snapshot,
                taxpayer_nif=_TAXPAYER_REF,
                wallet=None,
                repository=repository,
                decision_repository=IvaWalletDecisionRepository(operation=operation),
                decided_at=_NOW,
                local_recurrence=None,
                prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
                operation=operation,
            )

    assert dict(report.prefill_report.binding_values) == {}, (
        "the generic recurrence producer was switched off and still published binding values on the "
        "returned report, so the caller receives an artefact shaped by a producer it disabled"
    )
    assert report.prefill_report.prefilled == ()
    assert report.prefill_report.unsatisfied == ()


def test_modelo_303_reconciliation_refuses_explicit_decision_repository_from_foreign_encrypted_bucket(
    tmp_path: Path,
) -> None:
    """A wallet decision cannot leave the observation repository's encrypted bucket."""
    with isolated_two_bucket_runtime(tmp_path=tmp_path) as runtime:
        snapshot = published_authority_operation().snapshot("303", filing_year=2026, period="2T")
        observation_repository = CalculationObservationRepository(objects=runtime.primary.repository)
        with bundled_indexed_authority().operation() as operation:
            foreign_decision_repository = IvaWalletDecisionRepository(
                objects=runtime.secondary.repository, operation=operation
            )

        with (
            pytest.raises(IvaCompensationReconciliationInputError) as excinfo,
            bundled_indexed_authority().operation() as operation,
        ):
            reconcile_modelo_303_iva_compensation(
                snapshot,
                taxpayer_nif=_TAXPAYER_REF,
                wallet=_wallet(Decimal("1200")),
                repository=observation_repository,
                decision_repository=foreign_decision_repository,
                decided_at=_NOW,
                local_recurrence=None,
                prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
                operation=operation,
            )

        assert str(excinfo.value) == "application.calculations.iva_wallet.errors.decision_repository_backend_split"

        with bundled_indexed_authority().operation() as operation:
            assert (
                IvaWalletDecisionRepository(objects=runtime.primary.repository, operation=operation).load_decision(
                    _TAXPAYER_REF,
                    Period.from_year_and_code(2026, "2T"),
                )
                is None
            )
        with runtime.switch_to_secondary():
            assert (
                foreign_decision_repository.load_decision(
                    _TAXPAYER_REF,
                    Period.from_year_and_code(2026, "2T"),
                )
                is None
            )


def test_modelo_303_reconciliation_persists_explicit_same_bucket_decision_repository_round_trip(
    tmp_path: Path,
) -> None:
    """An explicit repository sharing the active encrypted bucket keeps the decision readable."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        observation_repository = CalculationObservationRepository(objects=profile.repository)
        with bundled_indexed_authority().operation() as operation:
            decision_repository = IvaWalletDecisionRepository(objects=profile.repository, operation=operation)
        snapshot = published_authority_operation().snapshot("303", filing_year=2026, period="2T")

        with bundled_indexed_authority().operation() as operation:
            report = reconcile_modelo_303_iva_compensation(
                snapshot,
                taxpayer_nif=_TAXPAYER_REF,
                wallet=_wallet(Decimal("1200")),
                repository=observation_repository,
                decision_repository=decision_repository,
                decided_at=_NOW,
                local_recurrence=None,
                prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
                operation=operation,
            )

        assert (
            decision_repository.load_decision(
                _TAXPAYER_REF,
                Period.from_year_and_code(2026, "2T"),
            )
            == report.decision
        )


def test_stale_wallet_records_local_recurrence_but_blocks_automatic_output() -> None:
    stale = _wallet(Decimal("1200"), captured_at=_NOW - timedelta(days=40))
    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=stale,
        local_recurrence_amount=Decimal("800"),
        local_recurrence_source=_local_recurrence_source(Decimal("800")),
        decided_at=_NOW,
        max_wallet_age_days=31,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "local_recurrence"
    assert decision.selected_amount == Decimal("800")
    assert decision.wallet_amount == Decimal("1200")
    assert decision.divergence == "wallet_stale"
    assert decision.stale_wallet is True
    assert decision.blocked is True


def test_taxpayer_override_selects_override_with_wallet_and_local_context() -> None:
    override = IvaCompensationOverride(
        amount=Decimal("1000"),
        operator_explanation="Operator reviewed AEAT wallet and rectificativa evidence.",
        evidence_locator="operator-note:iva-wallet-review-2026-2T",
        recorded_at=_NOW,
    )

    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "2T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
        wallet=_wallet(Decimal("1200")),
        local_recurrence_amount=Decimal("800"),
        local_recurrence_source=_local_recurrence_source(Decimal("800")),
        override=override,
        decided_at=_NOW,
        authority=pinned_operation_for_tests(),
    )

    assert decision.selected_authority == "taxpayer_override"
    assert decision.selected_amount == Decimal("1000")
    assert decision.wallet_amount == Decimal("1200")
    assert decision.local_recurrence_amount == Decimal("800")
    assert decision.override_amount == Decimal("1000")
    assert {source.source_kind for source in decision.authority_sources} == {
        "aeat_wallet",
        "local_recurrence",
        "taxpayer_override",
    }
    assert decision.divergence == "override"
    assert decision.blocked is False


def test_public_wallet_reconciliation_refuses_mismatched_wallet_target() -> None:
    wallet = _wallet(Decimal("1200")).model_copy(update={"target_period": "1T"})

    with pytest.raises(IvaCompensationReconciliationInputError) as excinfo:
        reconcile_iva_compensation_wallet(
            taxpayer_nif=_TAXPAYER_REF,
            target_year=2026,
            target_period=Period.from_year_and_code(2026, "2T"),
            target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
            wallet=wallet,
            local_recurrence_amount=Decimal("1200"),
            local_recurrence_source=_local_recurrence_source(Decimal("1200")),
            decided_at=_NOW,
            authority=pinned_operation_for_tests(),
        )

    assert str(excinfo.value) == "errors.refused.reconciliation_evidence_invalid"
    context = excinfo.value.context or {}
    assert context["wallet_target_period"] != context["snapshot_target_period"]


def test_public_wallet_reconciliation_refuses_mismatched_wallet_taxpayer() -> None:
    wallet = _wallet(Decimal("1200")).model_copy(update={"taxpayer_nif": _OTHER_TAXPAYER_REF})

    with pytest.raises(IvaCompensationReconciliationInputError) as excinfo:
        reconcile_iva_compensation_wallet(
            taxpayer_nif=_TAXPAYER_REF,
            target_year=2026,
            target_period=Period.from_year_and_code(2026, "2T"),
            target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
            wallet=wallet,
            local_recurrence_amount=Decimal("1200"),
            local_recurrence_source=_local_recurrence_source(Decimal("1200")),
            decided_at=_NOW,
            authority=pinned_operation_for_tests(),
        )

    assert str(excinfo.value) == "errors.refused.reconciliation_evidence_invalid"
    assert (excinfo.value.context or {})["taxpayer_matches_request"] is False


# ---------------------------------------------------------------------------
# contract — IvaWalletReconciliationError registry and raise-site coverage
# ---------------------------------------------------------------------------


def test_iva_wallet_reconciliation_error_round_trips_through_build_error_envelope() -> None:
    exc = IvaWalletReconciliationError("max_wallet_age_days must be non-negative")
    envelope = build_error_envelope(exc, trace_id=None)
    assert envelope.code == "REFUSED_IVA_WALLET_RECONCILIATION_INVARIANT"
    assert envelope.retryable is False
    assert envelope.action is None


def test_negative_max_wallet_age_days_raises_iva_wallet_reconciliation_error() -> None:
    """Negative max_wallet_age_days violates the staleness-predicate precondition.

    The staleness helper is exercised by supplying a fresh wallet with a
    negative age limit so the guard is reached.  The expected raise is the
    typed CoreError subclass, not a bare ValueError.
    """

    with pytest.raises(IvaWalletReconciliationError) as excinfo:
        reconcile_iva_compensation_wallet(
            taxpayer_nif=_TAXPAYER_REF,
            target_year=2026,
            target_period=Period.from_year_and_code(2026, "2T"),
            target_registry_snapshot_ref=_m303_snapshot_ref(2026, "2T"),
            wallet=_wallet(Decimal("1200")),
            local_recurrence_amount=Decimal("1200"),
            local_recurrence_source=_local_recurrence_source(Decimal("1200")),
            decided_at=_NOW,
            max_wallet_age_days=-1,
            authority=pinned_operation_for_tests(),
        )

    assert str(excinfo.value) == "errors.refused.refused_iva_wallet_reconciliation_invariant"
    assert (excinfo.value.context or {})["non_negative"] is False


# ---------------------------------------------------------------------------
# first_period_zero divergence — LIVA art. 99.5 grounding
# ---------------------------------------------------------------------------


def _wallet_for_period(
    amount: Decimal,
    period: str,
    *,
    captured_at: datetime = _NOW,
) -> IvaCompensationWalletObservation:
    return IvaCompensationWalletObservation(
        taxpayer_nif=_TAXPAYER_REF,
        authenticated_identity=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, period),
        rows=(
            IvaCompensationWalletRow(
                generation_year=2025,
                generation_period=Period.from_year_and_code(2025, "4T"),
                generated_amount=amount,
                applied_amount=Decimal("0"),
                pending_amount=amount,
                raw_label="2025 4T",
            ),
        )
        if amount > Decimal("0")
        else (),
        total_pending=amount,
        source_url=AnyHttpUrl(WALLET_URL),
        captured_at=captured_at,
        raw_sha256="b" * 64,
    )


def test_first_period_zero_with_aeat_wallet_zero_is_non_blocking() -> None:
    """AEAT wallet showing zero for the first registered IVA period is non-blocking.

    Under LIVA art. 99.5 there is no prior compensation balance for the first
    period; zero is legally certain.  The decision must select aeat_wallet with
    first_period_zero divergence and blocked=False.
    """

    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "1T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "1T"),
        wallet=_wallet_for_period(Decimal("0"), "1T"),
        local_recurrence_amount=None,
        decided_at=_NOW,
        is_first_iva_period=True,
        authority=pinned_operation_for_tests(),
    )

    assert decision.divergence == "first_period_zero"
    assert decision.selected_authority == "aeat_wallet"
    assert decision.selected_amount == Decimal("0")
    assert decision.blocked is False
    assert decision.reason_identity is IvaCompensationDecisionReason.FIRST_PERIOD_ZERO_AEAT_WALLET


def test_first_period_zero_with_seeded_zero_local_record_is_non_blocking() -> None:
    """A seeded-zero local recurrence for the first IVA period is non-blocking.

    When no AEAT wallet is available but a seeded-zero compensation state exists
    for the first registered period, the decision must be non-blocking with
    first_period_zero divergence under LIVA art. 99.5.
    """

    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "1T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "1T"),
        wallet=None,
        local_recurrence_amount=Decimal("0"),
        decided_at=_NOW,
        is_first_iva_period=True,
        authority=pinned_operation_for_tests(),
    )

    assert decision.divergence == "first_period_zero"
    assert decision.selected_authority == "local_recurrence"
    assert decision.selected_amount == Decimal("0")
    assert decision.blocked is False
    assert decision.reason_identity is IvaCompensationDecisionReason.FIRST_PERIOD_ZERO_LOCAL_RECURRENCE


def test_first_period_flag_does_not_suppress_non_zero_wallet_divergence() -> None:
    """is_first_iva_period=True must not suppress a non-zero wallet value.

    If the AEAT wallet shows a non-zero balance even though the caller marked
    the period as the first, the standard divergence logic applies — the
    non-zero value must be reconciled through the normal authority path.
    """

    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "1T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "1T"),
        wallet=_wallet_for_period(Decimal("500"), "1T"),
        local_recurrence_amount=None,
        decided_at=_NOW,
        is_first_iva_period=True,
        authority=pinned_operation_for_tests(),
    )

    assert decision.divergence == "wallet_only"
    assert decision.selected_authority == "aeat_wallet"
    assert decision.selected_amount == Decimal("500")
    assert decision.blocked is False


def test_first_period_flag_does_not_suppress_stale_wallet() -> None:
    """A stale wallet is not promoted to non-blocking by is_first_iva_period.

    The first_period_zero path only applies to a fresh wallet showing zero.
    A stale wallet must still route through the staleness branch regardless
    of the first-period flag.
    """

    stale = _wallet_for_period(Decimal("0"), "1T", captured_at=_NOW - timedelta(days=40))

    decision = reconcile_iva_compensation_wallet(
        taxpayer_nif=_TAXPAYER_REF,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, "1T"),
        target_registry_snapshot_ref=_m303_snapshot_ref(2026, "1T"),
        wallet=stale,
        local_recurrence_amount=None,
        decided_at=_NOW,
        max_wallet_age_days=31,
        is_first_iva_period=True,
        authority=pinned_operation_for_tests(),
    )

    assert decision.divergence == "wallet_stale"
    assert decision.blocked is True
