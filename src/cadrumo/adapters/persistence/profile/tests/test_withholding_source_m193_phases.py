"""Modelo 193's annual withholding source composes its manual window with capital disclosure phases.

Captured movable-capital allocations live in the Modelo 123 retención window.
The annual Modelo 193 source reads that store through every year up to the
filing year, materialises the pending and settled-prior-accrual phases, and
adds their annual detail to the manual 193 window. Real encrypted store, real
producer, real resolver and the published authority's 193 revision.

A capital capture is anchored to the ledger payment, so every captured
allocation carries its settlement event: "unpaid at year end" is a coupon
exigible in December of the last closed exercise and collected the next January,
which is PENDING in the accrual year's source and SETTLED_PRIOR_ACCRUAL in the
next year's source.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.profile.percepciones_observations import PercepcionObservationRepositoryAdapter
from cadrumo.adapters.persistence.profile.retencion_observations import RetencionObservationRepositoryAdapter
from cadrumo.adapters.persistence.profile.tests.ledger_capital_support import (
    CAPITAL_GROSS,
    CAPITAL_HOLDER_NIF,
    CAPITAL_IRPF,
    CAPITAL_YEAR,
    MANUAL_HOLDER_NIF,
    capital_payment,
    capital_pending_payment,
    capital_request,
    manual_capital_row,
    seed_manual_percepcion_window,
    withholding_producer,
)
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.errors import AggregationValidationError
from cadrumo.application.aggregation.ledger_payment_withholding import (
    LedgerPaymentWithholdingCapture,
    build_ledger_payment_withholding_capture,
)
from cadrumo.application.aggregation.m193_phase_materialization import (
    Modelo193PhaseAmountField,
    Modelo193PhaseMaterializationError,
    Modelo193PhaseRow,
    materialize_modelo_193_disclosure_phases,
)
from cadrumo.application.aggregation.percepciones_observations_repository import PercepcionObservationPorts
from cadrumo.application.aggregation.retencion_observations_repository import RetencionObservationPorts
from cadrumo.application.aggregation.retenciones import Modelo193NonpaymentCause, Modelo193PendingPaymentEvidence
from cadrumo.application.aggregation.source_mesh import (
    CalculationSourceContext,
    CalculationSourceProvenance,
    CalculationSourceResolution,
)
from cadrumo.application.aggregation.tests.withholding_filer_profile_support import (
    LARGE_COMPANY_FACTS,
    published_pending_disclosure_years,
    quarterly_filer_cadence,
    quarterly_filer_cadence_for,
    withholding_work_profile,
)
from cadrumo.application.aggregation.withholding_filing_cadence import WithholdingFilingCadenceError
from cadrumo.application.aggregation.withholding_source import WithholdingSourceResolver
from cadrumo.core.aggregation import AggregationCaptureKind, BindingSourceKind, CalculationSourceLineageRole
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.withholding_bindings import WithholdingObservation
from cadrumo.domain.user_profile.values import UserProfileFact

from .....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from .retencion_observation_authoring import replace_retencion_observations


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

# The coupon accrues in the shared fixture's exercise, whose selected Modelo 193
# edition grounds the pending disclosure, and is collected in the following one.
_GROUNDED_ACCRUAL_EXERCISE = CAPITAL_YEAR
_COLLECTION_EXERCISE = _GROUNDED_ACCRUAL_EXERCISE + 1
_PENDING_NIF = "999999999"
_COUPON_ALLOCATION_ID = f"coupon-allocation-{_GROUNDED_ACCRUAL_EXERCISE}-06"
_NIF_BINDING = "modelo-193-perceptor-row-nif"
_PENDIENTE_BINDING = "modelo-193-perceptor-row-pendiente"
_ACCRUAL_YEAR_BINDING = "modelo-193-perceptor-row-ejercicio-devengo"
_PERCIBIDO_BINDING = "modelo-193-perceptor-row-percibido"
_RETENCION_BINDING = "modelo-193-perceptor-row-retencion"
_COLLISION_KEY = "aggregation.retenciones.errors.m193_phase_allocation_collision"
_UNRESOLVED_AMOUNTS = "m193_settled_row_amounts_unresolved_authority"


def _capture(capture: LedgerPaymentWithholdingCapture, objects: SecureObjectRepository) -> None:
    assert (
        withholding_producer(objects).capture(
            capture.command, cadence=quarterly_filer_cadence_for(capture.command), authority=_pinned_operation()
        )
        is not None
    )


def _collected_next_year(coupon: str = "") -> tuple[str, LedgerPaymentWithholdingCapture]:
    """A key B coupon exigible 15 December of the accrual exercise that the holder collected on 20 January of the next year.

    ``coupon`` distinguishes a second coupon's identities from the first's.
    """
    paid_on = date(_COLLECTION_EXERCISE, 1, 20)
    transaction = capital_payment(provider_id=f"coupon-{_GROUNDED_ACCRUAL_EXERCISE}-12{coupon}", booked_date=paid_on)
    distinct = (
        {
            "allocation_id": f"{_COUPON_ALLOCATION_ID}{coupon}",
            "idempotency_key": f"coupon-capture-{_GROUNDED_ACCRUAL_EXERCISE}-12{coupon}",
            "exigibility_event_id": f"coupon-exigible-{_GROUNDED_ACCRUAL_EXERCISE}-12{coupon}",
        }
        if coupon
        else {}
    )
    request = capital_request(
        transaction,
        payment_event_id=f"coupon-payment-{_COLLECTION_EXERCISE}-01{coupon}",
        exigibility_occurred_on=date(_GROUNDED_ACCRUAL_EXERCISE, 12, 15),
        modelo_193_pending_payment=capital_pending_payment(transaction, transaction_date=paid_on),
        **distinct,
    )
    capture = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="c" * 64,
        request=request,
        applicable_year=_GROUNDED_ACCRUAL_EXERCISE,
        cadence=quarterly_filer_cadence(_GROUNDED_ACCRUAL_EXERCISE),
        authority=_pinned_operation(),
    )
    return transaction.transaction_id, capture


def _collected_same_year() -> LedgerPaymentWithholdingCapture:
    """A coupon exigible 30 June and paid 2 July of the accrual exercise, with no pending evidence."""
    transaction = capital_payment()
    return build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="c" * 64,
        request=capital_request(transaction),
        applicable_year=_GROUNDED_ACCRUAL_EXERCISE,
        cadence=quarterly_filer_cadence(_GROUNDED_ACCRUAL_EXERCISE),
        authority=_pinned_operation(),
    )


def _manual_row(*, source_id: str, source_allocation_id: str) -> WithholdingObservation:
    """A hand-declared key B 193 row for a second, synthetic holder."""
    return manual_capital_row(
        filing_year=_GROUNDED_ACCRUAL_EXERCISE,
        source_id=source_id,
        source_allocation_id=source_allocation_id,
    )


def _persist_manual(objects: SecureObjectRepository, row: WithholdingObservation) -> None:
    seed_manual_percepcion_window(objects, filing_year=_GROUNDED_ACCRUAL_EXERCISE, observations=[row])


def _resolve(
    objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
    *,
    bucket_id: str,
    filing_year: int,
    facts: tuple[UserProfileFact, ...] = (),
) -> CalculationSourceResolution:
    resolver = WithholdingSourceResolver(
        ports=PercepcionObservationPorts(repository=PercepcionObservationRepositoryAdapter(objects=objects)),
        retencion_ports=RetencionObservationPorts(repository=RetencionObservationRepositoryAdapter(objects=objects)),
    )
    snapshot = operation.snapshot("193", filing_year=filing_year, period="0A")
    return resolver.resolve(
        CalculationSourceContext(
            bucket_id=bucket_id,
            modelo="193",
            filing_year=filing_year,
            period=Period.from_year_and_code(filing_year, "0A"),
            revision=snapshot.revision,
            profile=withholding_work_profile(operation, facts=facts, profile_id=bucket_id),
            operation=operation,
        )
    )


def _row_values(resolution: CalculationSourceResolution, binding_id: str) -> list[str]:
    """Return one binding's row values in row order, rendered for comparison."""
    return [
        str(value)
        for (bound_id, _index), value in sorted(resolution.row_binding_values.items(), key=lambda item: item[0][1])
        if bound_id == binding_id
    ]


def _contributors(resolution: CalculationSourceResolution) -> tuple[CalculationSourceProvenance, ...]:
    return tuple(row for row in resolution.provenance if row.lineage_role is CalculationSourceLineageRole.CONTRIBUTOR)


def test_grounded_accrual_collected_next_exercise_is_pending_in_the_accrual_source(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The coupon appears once, under the prescribed pending recipient, with its amounts."""
    _source_id, capture = _collected_next_year()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _capture(capture, profile.repository)
        resolution = _resolve(
            profile.repository, authority_operation, bucket_id=profile.bucket_id, filing_year=_GROUNDED_ACCRUAL_EXERCISE
        )

    assert _row_values(resolution, _NIF_BINDING) == [_PENDING_NIF]
    assert _row_values(resolution, _PENDIENTE_BINDING) == ["X"]
    assert _row_values(resolution, _PERCIBIDO_BINDING) == [str(CAPITAL_GROSS)]
    assert _row_values(resolution, _RETENCION_BINDING) == [str(CAPITAL_IRPF)]
    assert resolution.diagnostics == ()
    primaries = {
        row.source_ref for row in resolution.provenance if row.lineage_role is CalculationSourceLineageRole.PRIMARY
    }
    (contributor,) = _contributors(resolution)
    assert contributor.parent_source_ref in primaries
    assert contributor.contributor_binding_source is BindingSourceKind.LEDGER_TRANSACTION
    assert (contributor.source_modelo, contributor.source_filing_year) == ("123", _GROUNDED_ACCRUAL_EXERCISE)
    assert contributor.source_ref.startswith("retencion:")


def test_the_same_allocation_is_settled_prior_accrual_in_the_collection_source(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The accrual-window allocation reaches the payment year under the actual holder and its accrual year."""
    _source_id, capture = _collected_next_year()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _capture(capture, profile.repository)
        resolution = _resolve(
            profile.repository, authority_operation, bucket_id=profile.bucket_id, filing_year=_COLLECTION_EXERCISE
        )

    assert _row_values(resolution, _NIF_BINDING) == [CAPITAL_HOLDER_NIF]
    assert _row_values(resolution, _ACCRUAL_YEAR_BINDING) == [f"{_GROUNDED_ACCRUAL_EXERCISE}"]
    assert _row_values(resolution, _PENDIENTE_BINDING) == []
    assert [diagnostic.reason for diagnostic in resolution.diagnostics] == [_UNRESOLVED_AMOUNTS]
    (contributor,) = _contributors(resolution)
    assert (contributor.source_modelo, contributor.source_filing_year) == ("123", _GROUNDED_ACCRUAL_EXERCISE)


def test_a_same_year_payment_gives_no_phase_row_and_keeps_the_empty_store_advisory(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A coupon collected in its own year is an ordinary 123 allocation, not a disclosure phase."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _capture(_collected_same_year(), profile.repository)
        accrual_year = _resolve(
            profile.repository, authority_operation, bucket_id=profile.bucket_id, filing_year=_GROUNDED_ACCRUAL_EXERCISE
        )
        next_year = _resolve(
            profile.repository, authority_operation, bucket_id=profile.bucket_id, filing_year=_COLLECTION_EXERCISE
        )

    for resolution in (accrual_year, next_year):
        assert resolution.row_binding_values == {}
        assert _contributors(resolution) == ()
        assert [diagnostic.source_kind for diagnostic in resolution.diagnostics] == ["withholding"]
        assert "materialised as zero" in resolution.diagnostics[0].message


@pytest.mark.usefixtures("authority_operation")
def test_key_c_cannot_carry_pending_payment_evidence() -> None:
    """Only keys A, B and D admit the pending treatment, so no key C phase row can be captured."""
    detail = capital_pending_payment(
        capital_payment(), transaction_date=date(_COLLECTION_EXERCISE, 1, 20)
    ).actual_recipient_detail

    with pytest.raises(ValidationError, match="perception_key"):
        Modelo193PendingPaymentEvidence.model_validate(
            {
                "perception_key": "C",
                "nonpayment_cause": Modelo193NonpaymentCause.HOLDER_NOT_PRESENTED_FOR_COLLECTION,
                "actual_recipient_detail": detail,
            }
        )


def test_a_manual_row_and_a_phase_row_compose_one_source(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The manual window and the materialised phase both reach the annual rows, each with its provenance."""
    _source_id, capture = _collected_next_year()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _capture(capture, profile.repository)
        _persist_manual(profile.repository, _manual_row(source_id="manual-coupon", source_allocation_id="manual-1"))
        resolution = _resolve(
            profile.repository, authority_operation, bucket_id=profile.bucket_id, filing_year=_GROUNDED_ACCRUAL_EXERCISE
        )

    assert sorted(_row_values(resolution, _NIF_BINDING)) == sorted([MANUAL_HOLDER_NIF, _PENDING_NIF])
    assert _row_values(resolution, _PENDIENTE_BINDING) == ["X"]
    assert resolution.diagnostics == ()
    primaries = [row for row in resolution.provenance if row.lineage_role is CalculationSourceLineageRole.PRIMARY]
    assert len(primaries) == 2
    assert len(_contributors(resolution)) == 1


def test_a_manual_row_declaring_a_captured_allocation_refuses(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The same allocation declared by hand and materialised from capture has two writers, so it refuses."""
    source_id, capture = _collected_next_year()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _capture(capture, profile.repository)
        _persist_manual(
            profile.repository, _manual_row(source_id=source_id, source_allocation_id=_COUPON_ALLOCATION_ID)
        )
        with pytest.raises(AggregationValidationError) as exc_info:
            _resolve(
                profile.repository,
                authority_operation,
                bucket_id=profile.bucket_id,
                filing_year=_GROUNDED_ACCRUAL_EXERCISE,
            )

    assert exc_info.value.translated_message == _COLLISION_KEY
    assert exc_info.value.context == {
        "modelo": "193",
        "filing_year": f"{_GROUNDED_ACCRUAL_EXERCISE}",
        "source_allocations": f"{source_id}/{_COUPON_ALLOCATION_ID}",
    }


def test_an_accrual_below_the_support_floor_carrying_pending_evidence_is_refused(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """No selected Modelo 193 edition grounds a pending disclosure below the floor, so it stops the floor-year source."""
    floor = authority_operation.supported_filing_years().floor
    below = floor - 1
    _source_id, capture = _collected_next_year()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _capture(capture, profile.repository)
        retenciones = RetencionObservationRepositoryAdapter(objects=profile.repository)
        (captured,) = retenciones.load_observations("123", Period.from_year_and_code(_GROUNDED_ACCRUAL_EXERCISE, "4T"))
        replace_retencion_observations(
            retenciones,
            modelo="123",
            filing_year=below,
            period=Period.from_year_and_code(below, "4T"),
            observations=[
                captured.model_copy(update={"source_object_id": f"coupon-{below}-12", "accrued_on": f"{below}-12-15"})
            ],
            source_kind=AggregationCaptureKind.AGGREGATE_PULL,
        )
        with pytest.raises(Modelo193PhaseMaterializationError) as exc_info:
            _resolve(profile.repository, authority_operation, bucket_id=profile.bucket_id, filing_year=floor)

    assert exc_info.value.refusal_code == "unsupported_accrual_year"


def test_each_settled_row_carries_one_unresolved_amount_advisory(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Two settled prior-accrual coupons give two advisories, each joined to its own allocation."""
    _first_id, first = _collected_next_year()
    _second_id, second = _collected_next_year("-b")
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _capture(first, profile.repository)
        _capture(second, profile.repository)
        resolution = _resolve(
            profile.repository, authority_operation, bucket_id=profile.bucket_id, filing_year=_COLLECTION_EXERCISE
        )

    assert _row_values(resolution, _RETENCION_BINDING) == [str(CAPITAL_IRPF + CAPITAL_IRPF)]
    advisories = resolution.diagnostics
    assert [diagnostic.reason for diagnostic in advisories] == [_UNRESOLVED_AMOUNTS, _UNRESOLVED_AMOUNTS]
    assert {diagnostic.source_ref for diagnostic in advisories} == {
        contributor.source_ref for contributor in _contributors(resolution)
    }
    for diagnostic in advisories:
        assert diagnostic.source_kind == BindingSourceKind.WITHHOLDING.value
        assert diagnostic.binding_source is BindingSourceKind.WITHHOLDING
        assert diagnostic.resolver_id == WithholdingSourceResolver.resolver_id
        assert diagnostic.binding_id is None
        assert diagnostic.remedy is not None
        for named in (
            f"Modelo 193 {_COLLECTION_EXERCISE}",
            f"accrued in {_GROUNDED_ACCRUAL_EXERCISE}",
            "captured capital withholding (Modelo 123 allocation, settled_prior_accrual disclosure phase)",
            "base retenciones e ingresos a cuenta (base_retenciones)",
            "retenciones e ingresos a cuenta (retencion_practicada)",
            f"declared in the {_GROUNDED_ACCRUAL_EXERCISE} Modelo 123.",
        ):
            assert named in diagnostic.message


@pytest.mark.usefixtures("authority_operation")
def test_the_settled_row_advisory_is_structured_on_the_phase_row(tmp_path: Path) -> None:
    """The materialised settled row names modelo, both years, both fields, source family and reason."""
    _source_id, capture = _collected_next_year()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _capture(capture, profile.repository)
        stored = RetencionObservationRepositoryAdapter(
            objects=profile.repository
        ).load_source_observations_through_year("123", _COLLECTION_EXERCISE)

    (pending,) = materialize_modelo_193_disclosure_phases(
        stored,
        filing_year=_GROUNDED_ACCRUAL_EXERCISE,
        pending_disclosure_years=published_pending_disclosure_years(),
        authority=_pinned_operation(),
    )
    (settled,) = materialize_modelo_193_disclosure_phases(
        stored,
        filing_year=_COLLECTION_EXERCISE,
        pending_disclosure_years=published_pending_disclosure_years(),
        authority=_pinned_operation(),
    )
    assert pending.amount_authority_advisory is None
    advisory = settled.amount_authority_advisory
    assert advisory is not None
    assert (advisory.reason, advisory.modelo, advisory.filing_year, advisory.accrual_year) == (
        _UNRESOLVED_AMOUNTS,
        "193",
        _COLLECTION_EXERCISE,
        _GROUNDED_ACCRUAL_EXERCISE,
    )
    assert advisory.affected_fields == (
        Modelo193PhaseAmountField.BASE_RETENCIONES,
        Modelo193PhaseAmountField.RETENCION_PRACTICADA,
    )
    assert (advisory.source_modelo, advisory.source_kind) == ("123", BindingSourceKind.LEDGER_TRANSACTION)

    fields = {name: getattr(settled, name) for name in Modelo193PhaseRow.model_fields}
    with pytest.raises(ValidationError, match="unresolved-amount advisory"):
        Modelo193PhaseRow.model_validate(fields | {"amount_authority_advisory": None})
    pending_fields = {name: getattr(pending, name) for name in Modelo193PhaseRow.model_fields}
    with pytest.raises(ValidationError, match="settled by the design"):
        Modelo193PhaseRow.model_validate(pending_fields | {"amount_authority_advisory": advisory})


def test_an_ordinary_manual_row_carries_no_unresolved_amount_advisory(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A hand-declared 193 row is not a disclosure phase, so its amounts raise no authority advisory."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _persist_manual(profile.repository, _manual_row(source_id="manual-coupon", source_allocation_id="manual-1"))
        resolution = _resolve(
            profile.repository, authority_operation, bucket_id=profile.bucket_id, filing_year=_GROUNDED_ACCRUAL_EXERCISE
        )

    assert _row_values(resolution, _NIF_BINDING) == [MANUAL_HOLDER_NIF]
    assert resolution.diagnostics == ()


def test_a_large_company_193_source_refuses_instead_of_a_quarterly_only_total(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A large company files Modelo 123 monthly, so its 193 source names the unscheduled quarters and refuses."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _persist_manual(profile.repository, _manual_row(source_id="manual-coupon", source_allocation_id="manual-1"))
        with pytest.raises(WithholdingFilingCadenceError) as raised:
            _resolve(
                profile.repository,
                authority_operation,
                bucket_id=profile.bucket_id,
                filing_year=_GROUNDED_ACCRUAL_EXERCISE,
                facts=LARGE_COMPANY_FACTS,
            )

    assert raised.value.refusal_code == "withholding_annual_source_not_quarterly"
    assert raised.value.context == {
        "annual_modelo": "193",
        "modelo": "123",
        "filing_year": f"{_GROUNDED_ACCRUAL_EXERCISE}",
        "unscheduled_quarters": "1T|2T|3T|4T",
        "scheduled_periods": "|".join(f"{month:02d}" for month in range(1, 13)),
        "monthly_windows_supported": False,
    }
