"""Registry-backed filing support for real-behavior tests.

The helpers keep tests on the same path as production filing: they resolve a
typed :class:`~core.Period` through
:func:`application.filing.build_runtime_schema_provider`, call
:func:`application.filing.build_draft`, and only use
:func:`application.filing.approve_draft` when the requested
:class:`~domain.submission.ModeloDraftStatus` is
:attr:`~domain.submission.ModeloDraftStatus.APROBADO`. The approval path
receives an empty :class:`TransactionCatalogue` and an empty
:class:`~domain.invoices.InvoiceCatalogue` so tests without ledger or
invoice state get a deterministic approval basis without a bucket self-load.

See Also:
    :mod:`application.filing.runtime`
        Production registry schema-provider projection.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from pydantic import TypeAdapter, ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.hashing import content_hash_hex
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.ids import BindingId
from ....domain.filing.errors import ModeloBuilderError
from ....domain.filing.protocols import ModeloInputs
from ....domain.filing.schema import ModeloDraft
from ....domain.submission.models import ModeloDraftStatus
from ...review.tests.draft_review_test_support import draft_review_ports
from ..draft_construction import build_draft
from ..draft_review import approve_draft
from ..runtime import build_runtime_schema_provider

_REGISTRY_TEST_BUCKET_ID = "1465aefb-768a-4344-a564-1f0737966d59"  # was 'registry-test'
_BINDING_ID_ADAPTER: TypeAdapter[str] = TypeAdapter(BindingId)


def empty_prior_filing_observations_fingerprint() -> str:
    """Return the production digest for an empty prior-observation set."""
    return content_hash_hex([])


def empty_profile_activity_fingerprint() -> str:
    """Return the production digest for an absent taxpayer profile."""
    return content_hash_hex([])


@dataclass(frozen=True, slots=True)
class _RegistryProfile:
    """Minimal filing identity for registry-backed real-behavior tests."""

    tax_id: str
    display_name: str


def build_registry_filing_draft(
    *,
    modelo: str,
    period: object,
    operation: PinnedAuthorityOperation,
    profile_tax_id: str = "Y0001006P",
    casilla_values: ModeloInputs,
    binding_values: ModeloInputs | None = None,
    text_binding_values: Mapping[str, str] | None = None,
    status: ModeloDraftStatus = ModeloDraftStatus.APROBADO,
) -> ModeloDraft:
    """Build a :class:`ModeloDraft` through the validated registry runtime path.

    Args:
        modelo: Stable modelo id to resolve from the bundled registry.
        period: Typed :class:`~core.Period`; raw string periods are
            rejected before registry lookup.
        operation: Generation-pinned authored authority used by the approval
            path.
        profile_tax_id: Tax identifier written to the generated test profile.
        casilla_values: Casilla input mapping passed to
            :func:`application.filing.build_draft`.
        binding_values: Optional registry binding inputs. Keys that duplicate
            ``casilla_values`` are rejected so fixture data cannot shadow itself.
        text_binding_values: Optional text and enum binding inputs, such as a
            declared estimation modality, routed beside the Decimal bindings.
        status: Desired final :class:`~domain.submission.ModeloDraftStatus`.
            ``APROBADO`` uses :func:`application.filing.approve_draft`;
            every other status clears approval metadata on the built draft.

    Returns:
        The built :class:`ModeloDraft`, approved only when ``status`` is
        :attr:`~domain.submission.ModeloDraftStatus.APROBADO`.

    Raises:
        ModeloBuilderError: When ``period`` is not a
            :class:`~core.Period`, duplicate input ids are supplied, or
            the registry build/approval path rejects the fixture inputs.
    """
    if not isinstance(period, Period):
        raise ModeloBuilderError("registry filing test helper requires a core.Period")
    typed_period = period
    schema_provider = build_runtime_schema_provider(
        modelos=(modelo,),
        filing_year=typed_period.filing_year,
        period=typed_period,
        operation=operation,
    )
    duplicate_input_ids = sorted(
        set(casilla_values).intersection(binding_values or {})
        | set(text_binding_values or {}).intersection({**(binding_values or {}), **casilla_values}),
    )
    if duplicate_input_ids:
        raise ModeloBuilderError(
            f"registry filing test helper received duplicate casilla/binding input ids: {duplicate_input_ids!r}",
        )
    draft = build_draft(
        operation=pinned_operation_for_tests(),
        modelo=modelo,
        period=typed_period,
        profile=_RegistryProfile(
            tax_id=profile_tax_id,
            display_name="Registry filing test",
        ),
        inputs={**(text_binding_values or {}), **(binding_values or {}), **casilla_values},
        schema_provider=schema_provider,
    )
    if status is ModeloDraftStatus.APROBADO:
        return approve_draft(
            draft,
            bucket_id=_REGISTRY_TEST_BUCKET_ID,
            approved_by="registry",
            schema_provider=schema_provider,
            ports=draft_review_ports(),
            operation=operation,
            prior_filing_observations_fingerprint=empty_prior_filing_observations_fingerprint(),
            profile_activity_fingerprint=empty_profile_activity_fingerprint(),
        )
    return draft.model_copy(
        update={
            "status": status,
            "approved_at": None,
            "approved_by": None,
            "review_checksum": None,
            "approval_basis": None,
        },
    )


def build_registry_filing_draft_from_decimals[CasillaKey, BindingKey](
    *,
    modelo: str,
    period: Period,
    operation: PinnedAuthorityOperation,
    profile_tax_id: str = "Y0001006P",
    casilla_decimals: Mapping[CasillaKey, str | Decimal],
    binding_decimals: Mapping[BindingKey, str | Decimal] | None = None,
    text_binding_values: Mapping[str, str] | None = None,
    status: ModeloDraftStatus = ModeloDraftStatus.APROBADO,
) -> ModeloDraft:
    """Coerce decimal strings before building through the registry runtime.

    Casilla keys are canonicalised with
    :func:`domain.calculations.registry.validated_casilla_id`; binding
    keys are validated as registry ``BindingId`` tokens before the coerced
    values are forwarded to :func:`build_registry_filing_draft`.

    Args:
        modelo: Stable modelo id to resolve from the bundled registry.
        period: Typed :class:`~core.Period` passed through unchanged.
        operation: Generation-pinned authored authority passed to the
            approval path.
        profile_tax_id: Tax identifier written to the generated test profile.
        casilla_decimals: Casilla-id keyed values as :class:`Decimal` instances
            or decimal strings.
        binding_decimals: Optional binding-id keyed values as
            :class:`Decimal` instances or decimal strings.
        text_binding_values: Optional text and enum binding inputs, forwarded
            unchanged to :func:`build_registry_filing_draft`.
        status: Desired final :class:`~domain.submission.ModeloDraftStatus`.

    Returns:
        The :class:`ModeloDraft` returned by :func:`build_registry_filing_draft`.

    Raises:
        ValueError: When a casilla key is not a canonical casilla id.
        ModeloBuilderError: When a binding key is not a canonical binding id.
        decimal.InvalidOperation: When a decimal string cannot be parsed.
    """
    coerced: dict[CasillaId, Decimal] = {}
    for casilla_id, raw in casilla_decimals.items():
        canonical_casilla_id = validated_casilla_id(casilla_id, surface="registry filing test helper casilla id")
        coerced[canonical_casilla_id] = raw if isinstance(raw, Decimal) else Decimal(raw)
    coerced_bindings: dict[BindingId, Decimal] = {}
    for raw_binding_id, raw in (binding_decimals or {}).items():
        try:
            binding_id = _BINDING_ID_ADAPTER.validate_python(raw_binding_id)
        except ValidationError as exc:
            raise ModeloBuilderError(
                f"registry filing test helper binding id must be canonical: {raw_binding_id!r}",
            ) from exc
        coerced_bindings[binding_id] = raw if isinstance(raw, Decimal) else Decimal(raw)
    return build_registry_filing_draft(
        modelo=modelo,
        period=period,
        operation=operation,
        profile_tax_id=profile_tax_id,
        casilla_values=coerced,
        binding_values=coerced_bindings,
        text_binding_values=text_binding_values,
        status=status,
    )


__all__ = [
    "build_registry_filing_draft",
    "build_registry_filing_draft_from_decimals",
]
