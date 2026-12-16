"""The persisted approval basis is grounded and its checksum is verified at the encrypted boundary.

Two contracts on the approval metadata a draft carries once approved:

* ``ModeloApprovalBasis`` holds eight stale-detection fingerprints and a version.
  Every one was an unconstrained ``str``, so a blank, short, over-long,
  uppercase or non-hex value persisted and read back as if it were a
  content-addressed claim.

* ``approve_draft`` computes ``review_checksum`` over the basis, but
  ``refresh_review_status`` only checked that the checksum was *present* and
  then compared the basis fields, never re-deriving the checksum from the basis
  it had just loaded. A persisted approved draft whose checksum was replaced
  therefore stayed ``APROBADO`` while its aggregate claim was false.

The grounding assertion below reads the shapes off a genuinely approved draft
rather than assuming them: seven fingerprints are SHA-256 hex-64, while
``draft_payload_fingerprint`` carries the draft's own 16-character content
address, so the eight are deliberately NOT one uniform type. The remaining
cases prove that approval metadata survives encrypted persistence and that a
tampered aggregate checksum is refused after reload.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import override

import pytest

from cadrumo.adapters.persistence.profile.filing_drafts import ModeloDraftRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.observations_repository import (
    CalculationObservationStorageProtocol,
    ObservationEnvelopePayload,
    ObservationLayers,
    ObservationOverride,
    ObservationSourceKind,
    PriorDomiciliationElectionProjection,
    ResultDispositionProjection,
)
from cadrumo.application.filing.draft_review import (
    approve_draft,
    compute_review_checksum,
    refresh_review_status,
)
from cadrumo.application.filing.draft_review_ports import DraftReviewPorts
from cadrumo.application.filing.runtime import build_runtime_schema_provider
from cadrumo.application.filing.tests.filing_support import (
    build_registry_filing_draft_from_decimals,
    empty_prior_filing_observations_fingerprint,
    empty_profile_activity_fingerprint,
)
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.observed_header_fact import ObservedHeaderFact
from cadrumo.core.period import Period
from cadrumo.core.secure_object_write import SecureObjectWrite
from cadrumo.domain.calculations.registry.authority import (
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from cadrumo.domain.calculations.registry.bindings import RegistryModeloObservation
from cadrumo.domain.calculations.registry.ids import RevisionId
from cadrumo.domain.filing.schema import APPROVAL_BASIS_VERSION, ModeloDraft
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.modelos.filing_kind_evidence import ObservedFilingKind
from cadrumo.domain.submission.models import ModeloDraftStatus
from cadrumo.domain.transactions.date_partition import LedgerDatePartition
from cadrumo.domain.transactions.models import TransactionCatalogue
from cadrumo.domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "3f8c21a4-9d0e-4b77-8c1a-5e2b7d904f16"
_Q1_2026 = Period.from_year_and_code(2026, "1T")

_M130_INGRESOS_CASILLA: CasillaId = validated_casilla_id("01", surface="_M130_INGRESOS_CASILLA")
_M130_GASTOS_PREVIOS_CASILLA: CasillaId = validated_casilla_id(
    "gastos-deducibles-previos", surface="_M130_GASTOS_PREVIOS_CASILLA"
)
# The normal modality keeps box 02 equal to the supplied expenses, with no art. 30.2.ª provision.
_M130_NORMAL_MODALITY = {"modelo-130-estimacion-directa-modalidad": "directa_normal"}
_M130_PAGOS_PREVIOS_CASILLA: CasillaId = validated_casilla_id("05", surface="_M130_PAGOS_PREVIOS_CASILLA")
_M130_RETENCIONES_CASILLA: CasillaId = validated_casilla_id("06", surface="_M130_RETENCIONES_CASILLA")
_M130_AGRARIAN_VOLUME_CASILLA: CasillaId = validated_casilla_id("08", surface="_M130_AGRARIAN_VOLUME_CASILLA")
_M130_AGRARIAN_WITHHELD_CASILLA: CasillaId = validated_casilla_id("10", surface="_M130_AGRARIAN_WITHHELD_CASILLA")
_M130_HOME_DEDUCTION_CASILLA: CasillaId = validated_casilla_id("16", surface="_M130_HOME_DEDUCTION_CASILLA")
_M130_PRIOR_RETURN_CASILLA: CasillaId = validated_casilla_id("18", surface="_M130_PRIOR_RETURN_CASILLA")

_CASILLA_INPUTS: dict[CasillaId, str] = {
    _M130_INGRESOS_CASILLA: "12500.00",
    _M130_GASTOS_PREVIOS_CASILLA: "3500.00",
    _M130_PAGOS_PREVIOS_CASILLA: "250.00",
    _M130_RETENCIONES_CASILLA: "100.00",
    _M130_AGRARIAN_VOLUME_CASILLA: "2000.00",
    _M130_AGRARIAN_WITHHELD_CASILLA: "10.00",
    _M130_HOME_DEDUCTION_CASILLA: "0.00",
    _M130_PRIOR_RETURN_CASILLA: "0.00",
}
_BINDING_INPUTS = {
    "irpf.previous_year_economic_activity_net_income": "13000.00",
    "modelo-130-pagos-fraccionados-anteriores": "250.00",
    "modelo-130-resultados-negativos-anteriores": "0.00",
}

_DIGEST_FIELDS = (
    "draft_review_fingerprint",
    "transaction_catalogue_fingerprint",
    "invoice_catalogue_fingerprint",
    "prior_filing_observations_fingerprint",
    "profile_activity_fingerprint",
    "category_profiles_fingerprint",
    "schema_formula_fingerprint",
)


def _ready_draft(*, operation: PinnedAuthorityOperation) -> ModeloDraft:
    return build_registry_filing_draft_from_decimals(
        modelo="130",
        period=_Q1_2026,
        operation=operation,
        casilla_decimals=_CASILLA_INPUTS,
        binding_decimals=_BINDING_INPUTS,
        text_binding_values=_M130_NORMAL_MODALITY,
        status=ModeloDraftStatus.LISTO_PARA_PRESENTAR,
    )


class _EmptyTransactionRepository(InMemoryLedgerReads):
    """Keep unrelated catalogue state deterministic for review integration cases."""

    @property
    def bucket_id(self) -> str:
        return _BUCKET_ID

    @staticmethod
    def exists(*, operation: PinnedAuthorityOperation) -> bool:
        return False

    @staticmethod
    @override
    def load(*, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return TransactionCatalogue()

    @staticmethod
    @override
    def load_for_date_range(start: date, end: date, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        del start, end
        return TransactionCatalogue()

    @staticmethod
    def load_by_ids(transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        del transaction_ids
        return TransactionCatalogue()

    @staticmethod
    def partition_by_date_range(start: date, end: date, *, operation: PinnedAuthorityOperation) -> LedgerDatePartition:
        del start, end
        return LedgerDatePartition(
            in_window=TransactionCatalogue(),
            out_of_window=(),
            out_of_window_summary=None,
            index_complete=True,
        )

    @staticmethod
    def save(catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        del catalogue


class _EmptyInvoiceRepository:
    """Keep unrelated invoice state deterministic for review integration cases."""

    @property
    def bucket_id(self) -> str:
        return _BUCKET_ID

    @staticmethod
    def exists() -> bool:
        return False

    @staticmethod
    def load(*, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return InvoiceCatalogue()

    @staticmethod
    def save(catalogue: InvoiceCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        del catalogue


class _EmptyObservationRepository:
    """Unused observation capability because the tests supply its digest."""

    def load_observation(self, modelo: str, period: Period) -> ObservationEnvelopePayload | None:
        del modelo, period
        return None

    def iter_modelo(self, modelo: str) -> Iterator[ObservationEnvelopePayload]:
        del modelo
        return iter(())

    def iter_records(self) -> Iterator[ObservationEnvelopePayload]:
        return iter(())

    def load_observation_layers(
        self,
        modelo: str,
        period: Period,
        *,
        member_nif: str | None = None,
    ) -> ObservationLayers:
        return ObservationLayers(
            modelo=modelo,
            filing_year=period.filing_year,
            period=period.registry_token,
            member_nif=member_nif,
        )

    def promote_pending_local(
        self,
        modelo: str,
        period: Period,
        *,
        member_nif: str | None = None,
        source_kind: ObservationSourceKind,
        source_metadata: Mapping[str, str],
        captured_at: datetime,
        operation: PinnedAuthorityOperation,
    ) -> tuple[SecureObjectWrite, ...]:
        del modelo, period, member_nif, source_kind, source_metadata, captured_at, operation
        return ()

    def clear_pending_local(
        self,
        modelo: str,
        period: Period,
        *,
        member_nif: str | None = None,
        replacement_official: ObservationEnvelopePayload | None = None,
    ) -> tuple[SecureObjectWrite, ...]:
        del modelo, period, member_nif, replacement_official
        return ()

    def prepare_observation_envelope(
        self,
        observation: RegistryModeloObservation,
        *,
        source_kind: ObservationSourceKind | str,
        stamped_revision_id: RevisionId,
        captured_at: datetime | None = None,
        member_nif: str | None = None,
        source_metadata: Mapping[str, str] | None = None,
        source_headers: tuple[ObservedHeaderFact, ...] = (),
        result_disposition: ResultDispositionProjection | None = None,
        prior_domiciliation_election: PriorDomiciliationElectionProjection | None = None,
        override: ObservationOverride | None = None,
        filing_kind: ObservedFilingKind | None = None,
        operation: PinnedAuthorityOperation,
    ) -> ObservationEnvelopePayload:
        del (
            observation,
            source_kind,
            stamped_revision_id,
            captured_at,
            member_nif,
            source_metadata,
            source_headers,
            result_disposition,
            prior_domiciliation_election,
            override,
            filing_kind,
        )
        raise AssertionError("approval-basis observation fake does not prepare envelopes")

    @staticmethod
    def save(payload: ObservationEnvelopePayload) -> None:
        del payload

    @staticmethod
    def to_secure_object_write(payload: ObservationEnvelopePayload) -> SecureObjectWrite:
        del payload
        raise AssertionError("approval-basis observation fake does not support secure-object writes")

    @property
    def secure_object_repository(self) -> CalculationObservationStorageProtocol:
        return _EmptyObservationStorage()


class _EmptyObservationStorage:
    """Atomic storage capability that is unreachable in these digest-only tests."""

    @staticmethod
    def apply_batch(writes: tuple[SecureObjectWrite, ...]) -> None:
        del writes
        raise AssertionError("approval-basis observation storage is not writable")

    @property
    def engine(self) -> object:
        return self


class _EmptyProfileRepository:
    """Unused profile capability because the tests supply its digest."""

    @staticmethod
    def load_path_values(*, bucket_id: str) -> Mapping[str, str] | None:
        del bucket_id
        return None


def _draft_review_ports(bucket_id: str) -> DraftReviewPorts:
    """Bind review to the real draft adapter and deterministic unrelated fakes."""
    return DraftReviewPorts(
        transaction_repository=_EmptyTransactionRepository(),
        invoice_repository=_EmptyInvoiceRepository(),
        observation_repository=_EmptyObservationRepository(),
        profile_repository=_EmptyProfileRepository(),
        draft_repository=ModeloDraftRepository(bucket_id=bucket_id),
    )


def _approve(bucket_id: str, *, operation: PinnedAuthorityOperation) -> ModeloDraft:
    """Approve a real registry-backed draft through the production path."""
    schema_provider = build_runtime_schema_provider(
        modelos=("130",),
        filing_year=_Q1_2026.filing_year,
        period=_Q1_2026,
        operation=operation,
    )
    return approve_draft(
        _ready_draft(operation=operation),
        bucket_id=bucket_id,
        approved_by="operator",
        schema_provider=schema_provider,
        ports=_draft_review_ports(bucket_id),
        prior_filing_observations_fingerprint=empty_prior_filing_observations_fingerprint(),
        profile_activity_fingerprint=empty_profile_activity_fingerprint(),
        operation=operation,
    )


def test_real_approval_basis_has_the_shapes_this_module_pins(tmp_path: Path) -> None:
    """Read the fingerprint shapes off a genuinely approved draft.

    This is the grounding for the constraints below: it establishes empirically
    that seven fields are SHA-256 hex-64 while ``draft_payload_fingerprint``
    carries the draft's 16-character content address. A uniform hex-64 rule
    across all eight would refuse a value the approval path actually writes.
    """
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
        bundled_indexed_authority().operation() as _authority_operation_for_test,
    ):
        approved = _approve(profile.bucket_id, operation=_authority_operation_for_test)

    basis = approved.approval_basis
    assert basis is not None
    assert basis.version == APPROVAL_BASIS_VERSION

    assert basis.draft_payload_fingerprint == approved.draft_id
    assert len(basis.draft_payload_fingerprint) == 16

    for field in _DIGEST_FIELDS:
        value = getattr(basis, field)
        assert len(value) == 64, f"{field} is not a hex-64 digest: {value!r}"
        assert value == value.lower()
        assert all(character in "0123456789abcdef" for character in value)


def test_tampered_review_checksum_is_refused_on_refresh(tmp_path: Path) -> None:
    """A persisted approved draft whose checksum was replaced must not stay approved.

    The whole point of ``review_checksum`` is to be an aggregate claim over the
    basis. ``refresh_review_status`` checked only that it was present, so a
    draft with every basis field unchanged and an all-zero checksum refreshed
    to ``APROBADO`` — the tamper survived the reload unchallenged.

    The probe uses the real encrypted repository: approve, persist, replace only
    the checksum, reload through the production read path, refresh.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        with (
            isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
            bundled_indexed_authority().operation() as operation,
        ):
            schema_provider = build_runtime_schema_provider(
                modelos=("130",),
                filing_year=_Q1_2026.filing_year,
                period=_Q1_2026,
                operation=operation,
            )
            approved = _approve(profile.bucket_id, operation=_authority_operation_for_test)
            assert approved.status is ModeloDraftStatus.APROBADO
            assert approved.review_checksum is not None

            repository = ModeloDraftRepository(bucket_id=profile.bucket_id)
            # Only the checksum moves; every basis field and the draft's own
            # content address stay exactly as approved.
            repository.save(approved.model_copy(update={"review_checksum": "0" * 64}))

            reloaded = repository.load(approved.draft_id)
            assert reloaded is not None
            assert reloaded.approval_basis == approved.approval_basis

            refreshed = refresh_review_status(
                reloaded,
                bucket_id=profile.bucket_id,
                schema_provider=schema_provider,
                ports=_draft_review_ports(profile.bucket_id),
                prior_filing_observations_fingerprint=empty_prior_filing_observations_fingerprint(),
                profile_activity_fingerprint=empty_profile_activity_fingerprint(),
                operation=_authority_operation_for_test,
            )

        assert refreshed.status is not ModeloDraftStatus.APROBADO


def test_untampered_approved_draft_survives_refresh(tmp_path: Path) -> None:
    """Positive control: an intact approval still refreshes to APROBADO.

    Without it the tamper test would also pass if refresh simply demoted every
    draft it was handed.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        with (
            isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
            bundled_indexed_authority().operation() as operation,
        ):
            schema_provider = build_runtime_schema_provider(
                modelos=("130",),
                filing_year=_Q1_2026.filing_year,
                period=_Q1_2026,
                operation=operation,
            )
            approved = _approve(profile.bucket_id, operation=_authority_operation_for_test)
            repository = ModeloDraftRepository(bucket_id=profile.bucket_id)
            repository.save(approved)

            reloaded = repository.load(approved.draft_id)
            assert reloaded is not None

            refreshed = refresh_review_status(
                reloaded,
                bucket_id=profile.bucket_id,
                schema_provider=schema_provider,
                ports=_draft_review_ports(profile.bucket_id),
                prior_filing_observations_fingerprint=empty_prior_filing_observations_fingerprint(),
                profile_activity_fingerprint=empty_profile_activity_fingerprint(),
                operation=_authority_operation_for_test,
            )

        assert refreshed.status is ModeloDraftStatus.APROBADO
        assert approved.approval_basis is not None
        assert refreshed.review_checksum == compute_review_checksum(approved.approval_basis)


def test_approved_at_is_utc(tmp_path: Path) -> None:
    """The approval instant a real approval stamps is UTC-aware."""
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
        bundled_indexed_authority().operation() as _authority_operation_for_test,
    ):
        approved = _approve(profile.bucket_id, operation=_authority_operation_for_test)

    assert approved.approved_at is not None
    assert approved.approved_at.tzinfo is not None
    assert approved.approved_at.utcoffset() == datetime.now(UTC).utcoffset()
