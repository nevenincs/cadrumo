"""Typed IVA component models and the registry projection boundary.

Concrete category/component rows are canonical registry data. This module
retains only opaque registry tokens, validation models, generic component
calculations, and the explicit boundary that accepts a registry-projected
catalogue.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import Field, ValidationInfo, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.registry_token import StrictRegistryToken
from ...core.type_guards import is_object_mapping
from ..calculations.registry.governed_fact_boundary import answer_for_authority_edition
from ..calculations.registry.governed_fact_scope import (
    GovernedFactSource,
)
from ..calculations.registry.iva_category_catalogue import (
    resolve_iva_category_catalogue,
)
from .component_fact_projection import (
    COMPONENT_CATALOGUE_FACT_ID,
    component_vocabulary_from_entries,
    cuota_settlement_catalogue_from_entries,
    resolve_component_catalogue_entries,
)
from .component_row_projection import (
    category_projection_from_entries,
    project_component_catalogue,
)
from .errors import IvaValidationError
from .schema import (
    InvoiceKind,
    IvaCategory,
    IvaStrictFrozen,
    RegistryLegalRef,
)


class IvaComponentPresence(StrictRegistryToken):
    """Registry-projected component-presence token."""

    _vocabulary_label = "IVA component-presence"
    _refusal_error = IvaValidationError


class IvaRetencionExpectation(StrictRegistryToken):
    """Registry-projected retención-expectation token."""

    _vocabulary_label = "IVA retención-expectation"
    _refusal_error = IvaValidationError


class IvaRetencionRole(StrictRegistryToken):
    """Registry-projected retención-role token."""

    _vocabulary_label = "IVA retención-role"
    _refusal_error = IvaValidationError


class IvaKindApplicability(StrictRegistryToken):
    """Registry-projected category/kind applicability token."""

    _vocabulary_label = "IVA kind-applicability"
    _refusal_error = IvaValidationError


class IvaCuotaSettlement(str):
    """Opaque registry-projected IVA cuota-settlement token.

    Membership and legal semantics are selected from fact 0084.  This type
    carries only the token shape; production rows are accepted through the
    typed 0084 projection below.
    """

    __slots__ = ()

    @classmethod
    def __get_pydantic_core_schema__(cls, _source_type: object, _handler: object) -> object:
        """Expose the opaque token as a non-empty string to Pydantic."""
        from pydantic_core import core_schema

        return core_schema.no_info_after_validator_function(cls, core_schema.str_schema(min_length=1))

    @property
    def value(self) -> str:
        """Return the opaque token for string-oriented serialization."""
        return str(self)


@dataclass(frozen=True, slots=True)
class IvaCuotaSettlementDefinition:
    """One registry-declared cuota-settlement token and its semantics."""

    token: IvaCuotaSettlement
    description: str
    legal_ref: str


@dataclass(frozen=True, slots=True)
class IvaCuotaSettlementCatalogue:
    """Typed projection of the dated 0084 cuota-settlement vocabulary."""

    definitions: tuple[IvaCuotaSettlementDefinition, ...]
    no_settlement_token: IvaCuotaSettlement

    @property
    def all_settlements(self) -> frozenset[IvaCuotaSettlement]:
        """Return every settlement token declared by the selected authority."""
        return frozenset(definition.token for definition in self.definitions)

    def require(self, value: object) -> IvaCuotaSettlement:
        """Validate one opaque settlement token against the selected authority."""
        if isinstance(value, IvaCuotaSettlement):
            token = value
        elif isinstance(value, str):
            token = IvaCuotaSettlement(value.strip())
        else:
            raise IvaValidationError("IVA cuota settlement must be a string token")
        if not str(token):
            raise IvaValidationError("IVA cuota settlement token must not be blank")
        if token not in self.all_settlements:
            raise IvaValidationError(
                f"IVA cuota settlement {str(token)!r} is not declared by the facts registry",
            )
        return token


@dataclass(frozen=True, slots=True)
class IvaComponentVocabulary:
    """Typed membership projection for the four component axes in fact 0084."""

    component_presence: frozenset[IvaComponentPresence]
    retencion_expectation: frozenset[IvaRetencionExpectation]
    retencion_role: frozenset[IvaRetencionRole]
    kind_applicability: frozenset[IvaKindApplicability]

    @staticmethod
    def _require[IvaRegistryTokenT: StrictRegistryToken](
        value: object,
        token_type: type[IvaRegistryTokenT],
        declared: frozenset[IvaRegistryTokenT],
        label: str,
    ) -> IvaRegistryTokenT:
        if isinstance(value, token_type):
            token = value
        elif isinstance(value, str):
            raw = value.strip()
            if not raw:
                raise IvaValidationError(f"{label} must be a non-empty string")
            try:
                token = token_type.from_registry(raw)
            except (TypeError, ValueError) as exc:
                raise IvaValidationError(f"{label} must be a non-empty string") from exc
        else:
            raise IvaValidationError(f"{label} must be a string token")
        if token not in declared:
            raise IvaValidationError(f"{label} {str(token)!r} is not declared by fact 0084")
        return token

    def require_component_presence(self, value: object) -> IvaComponentPresence:
        """Validate and return one component-presence token."""
        return self._require(
            value,
            IvaComponentPresence,
            self.component_presence,
            "IVA component-presence token",
        )

    def require_retencion_expectation(self, value: object) -> IvaRetencionExpectation:
        """Validate and return one retencion-expectation token."""
        return self._require(
            value,
            IvaRetencionExpectation,
            self.retencion_expectation,
            "IVA retención-expectation token",
        )

    def require_retencion_role(self, value: object) -> IvaRetencionRole:
        """Validate and return one retencion-role token."""
        return self._require(
            value,
            IvaRetencionRole,
            self.retencion_role,
            "IVA retención-role token",
        )

    def require_kind_applicability(self, value: object) -> IvaKindApplicability:
        """Validate and return one kind-applicability token."""
        return self._require(
            value,
            IvaKindApplicability,
            self.kind_applicability,
            "IVA kind-applicability token",
        )


class IvaGroundingConfidence(StrEnum):
    """How well a declared component expectation is grounded in legal text.

    This is the honesty marker. An expectation the author could not bottom out
    must be declared ``UNGROUNDED`` rather than stated as if verified: an
    unmarked guess in a legal table is worse than a gap, because the next
    reader treats it as confirmed.
    """

    BUNDLED_CORPUS = "bundled_corpus"
    """Verified against a provision present in the bundled legal catalogue and
    named in :attr:`IvaCategoryComponents.legal_refs`."""

    LIVE_SOURCE_ONLY = "live_source_only"
    """Verified against live BOE/AEAT consolidated text, but the binding
    provision is not yet bundled. The provision is named in
    :attr:`IvaCategoryComponents.pending_legal_refs`."""

    REASONED = "reasoned"
    """Inferred from bundled provisions; no bundled provision states it
    directly. Not a measured claim."""

    UNGROUNDED = "ungrounded"
    """No legal basis established — a declared gap, not an assertion."""


class IvaCategoryComponents(IvaStrictFrozen):
    """One Axis-A row: which components an operation in ``category`` has.

    A row is keyed by the PAIR (``category``, ``kind``). Category alone cannot
    express the retención role, which inverts with direction — the same
    withheld euro is the taxpayer's credit on an invoice they issued and their
    liability to AEAT on one they received — and cannot express that several
    categories are one-directional by law.

    Attributes:
        category: The IVA situation this row describes.
        kind: Which side of the operation the taxpayer is on. Half the key.
        applicability: Whether this (category, kind) pair describes an
            operation that can occur at all.
        retencion_role: Whose money a retención here is. Validated against
            ``kind`` and ``retencion`` rather than trusted, so a row cannot
            declare a credit on a received invoice.
        base: Whether a taxable base (contraprestación) exists.
        cuota: Whether an IVA cuota exists.
        cuota_settlement: Who settles the cuota, and where.
        cuota_grounding: Grounding confidence for the cuota columns.
        recargo: Whether a recargo de equivalencia may exist.
        recargo_grounding: Grounding confidence for the recargo column.
        retencion: Whether an IRPF retención is expected.
        retencion_grounding: Grounding confidence for the retención column.
        retencion_note: Carve-outs and caveats behind the retención
            expectation. Required whenever the retención grounding is anything
            other than :attr:`IvaGroundingConfidence.BUNDLED_CORPUS`, so a
            weakly-grounded expectation can never travel without its caveat.
        legal_refs: Registry legal-reference ids backing the row. Every id
            resolves in the bundled legal catalogue.
        pending_legal_refs: Registry legal-reference ids for provisions
            verified against live BOE/AEAT but not yet bundled. Every id here
            is expected *not* to resolve; bundling one reds the gate so the
            author promotes it into :attr:`legal_refs`.
    """

    category: IvaCategory
    kind: InvoiceKind
    applicability: IvaKindApplicability
    retencion_role: IvaRetencionRole
    base: IvaComponentPresence
    cuota: IvaComponentPresence
    cuota_settlement: IvaCuotaSettlement
    cuota_grounding: IvaGroundingConfidence
    recargo: IvaComponentPresence
    recargo_grounding: IvaGroundingConfidence
    retencion: IvaRetencionExpectation
    retencion_grounding: IvaGroundingConfidence
    retencion_note: str = Field(default="")
    legal_refs: tuple[RegistryLegalRef, ...] = Field(default=())
    pending_legal_refs: tuple[RegistryLegalRef, ...] = Field(default=())

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_row(self, info: ValidationInfo) -> IvaCategoryComponents:
        """Enforce the internal coherence the table's readers rely on."""
        label = f"IvaCategoryComponents[{self.category.value}/{self.kind.value}]"
        component_vocabulary: IvaComponentVocabulary | None = None
        if is_object_mapping(info.context):
            context_vocabulary = info.context.get("component_vocabulary")
            if isinstance(context_vocabulary, IvaComponentVocabulary):
                component_vocabulary = context_vocabulary
        if component_vocabulary is None:
            raise IvaValidationError(
                f"{label}: component vocabulary must be projected from fact 0084 before row validation",
            )
        self._validate_retencion_role(label, component_vocabulary)
        self._validate_applicability(label, component_vocabulary)
        self._validate_reference_integrity(label)
        no_settlement_token: IvaCuotaSettlement | None = None
        if is_object_mapping(info.context):
            context_token = info.context.get("cuota_settlement_no_token")
            if isinstance(context_token, IvaCuotaSettlement):
                no_settlement_token = context_token
            elif isinstance(context_token, str):
                no_settlement_token = IvaCuotaSettlement(context_token)
        if no_settlement_token is None:
            raise IvaValidationError(
                f"{label}: the no-settlement token must be projected from the dated cuota-settlement "
                "catalogue before row validation",
            )
        self._validate_cuota_settlement(
            label,
            component_vocabulary=component_vocabulary,
            no_settlement_token=no_settlement_token,
        )
        self._validate_retencion_notes(label, component_vocabulary)
        self._validate_grounding_references(label)
        return self

    def _validate_reference_integrity(self, label: str) -> None:
        """Refuse duplicate or cross-state legal-reference declarations."""
        if len(set(self.legal_refs)) != len(self.legal_refs):
            raise IvaValidationError(f"{label}: legal_refs must be unique")
        if len(set(self.pending_legal_refs)) != len(self.pending_legal_refs):
            raise IvaValidationError(f"{label}: pending_legal_refs must be unique")
        if set(self.legal_refs) & set(self.pending_legal_refs):
            raise IvaValidationError(
                f"{label}: a legal ref cannot be both bundled and pending",
            )

    def _validate_cuota_settlement(
        self,
        label: str,
        *,
        component_vocabulary: IvaComponentVocabulary,
        no_settlement_token: IvaCuotaSettlement,
    ) -> None:
        """Refuse a cuota whose declared settlement disagrees with its presence."""
        no_settlement = no_settlement_token
        zero_by_law = component_vocabulary.require_component_presence("zero_by_law")
        cuota = component_vocabulary.require_component_presence(self.cuota)
        if (cuota == zero_by_law) != (self.cuota_settlement == no_settlement):
            raise IvaValidationError(
                f"{label}: a zero-by-law cuota must declare the registry's no-settlement token, and vice versa",
            )

    def _validate_retencion_notes(self, label: str, component_vocabulary: IvaComponentVocabulary) -> None:
        """Require caveats for weakly grounded or default retención expectations."""
        if self.retencion_grounding is not IvaGroundingConfidence.BUNDLED_CORPUS and not self.retencion_note.strip():
            raise IvaValidationError(
                f"{label}: retención grounding {self.retencion_grounding.value!r} "
                "requires a retencion_note stating the caveat",
            )
        # A NOT_EXPECTED expectation needs its note no matter how well grounded,
        # because grounding it does not make it unconditional. RIRPF art. 76.1
        # carries two carve-outs that restore the obligation (letra c, a payer
        # with a Spanish permanent establishment; letra d, rendimientos del
        # trabajo and the TRLIRNR art. 24.2 deducible-gasto rendimientos), so an
        # undisclosed "no retención" reads as a prohibition when it is only a
        # default. Keying this on the EXPECTATION rather than on the grounding
        # is deliberate: bundling the provision must not be able to switch the
        # disclosure off, which is exactly what happened when these rows were
        # promoted from live-source-only to bundled-corpus.
        not_expected = component_vocabulary.require_retencion_expectation("not_expected")
        retencion = component_vocabulary.require_retencion_expectation(self.retencion)
        if retencion == not_expected and not self.retencion_note.strip():
            raise IvaValidationError(
                f"{label}: a not-expected retención requires a retencion_note stating the "
                "carve-outs under which the obligation nevertheless arises",
            )

    def _validate_grounding_references(self, label: str) -> None:
        """Require every grounding claim to carry the reference set it names."""
        for name, grounding in (
            ("cuota", self.cuota_grounding),
            ("recargo", self.recargo_grounding),
            ("retencion", self.retencion_grounding),
        ):
            if grounding is IvaGroundingConfidence.LIVE_SOURCE_ONLY and not self.pending_legal_refs:
                raise IvaValidationError(
                    f"{label}: {name} grounding is live-source-only but no pending_legal_refs "
                    "names the unbundled provision",
                )
            if grounding is IvaGroundingConfidence.BUNDLED_CORPUS and not self.legal_refs:
                raise IvaValidationError(
                    f"{label}: {name} grounding claims bundled corpus but the row cites no legal_refs",
                )

    def _validate_retencion_role(self, label: str, component_vocabulary: IvaComponentVocabulary) -> None:
        """Refuse a retención role that contradicts the row's kind or expectation.

        The role is a function of the kind whenever a retención can arise at
        all: an ISSUED invoice is withheld FROM the taxpayer (credit), a
        RECEIVED one is withheld BY them (liability). Declaring it explicitly
        keeps the table readable; checking it here means the declaration cannot
        be wrong, so a consumer may trust the column without re-deriving it.
        """
        expected_by_kind = {
            InvoiceKind.ISSUED: component_vocabulary.require_retencion_role("taxpayer_credit"),
            InvoiceKind.RECEIVED: component_vocabulary.require_retencion_role("taxpayer_liability"),
        }[self.kind]
        expectation = component_vocabulary.require_retencion_expectation(self.retencion)
        required = {
            component_vocabulary.require_retencion_expectation("expected"): expected_by_kind,
            component_vocabulary.require_retencion_expectation("possible"): expected_by_kind,
            component_vocabulary.require_retencion_expectation(
                "not_expected"
            ): component_vocabulary.require_retencion_role("none"),
            component_vocabulary.require_retencion_expectation("unknown"): component_vocabulary.require_retencion_role(
                "unknown"
            ),
        }[expectation]
        role = component_vocabulary.require_retencion_role(self.retencion_role)
        if role != required:
            raise IvaValidationError(
                f"{label}: retención expectation {str(expectation)!r} on a "
                f"{self.kind.value!r} invoice requires role {required.value!r}, "
                f"got {role.value!r}",
            )

    def _validate_applicability(self, label: str, component_vocabulary: IvaComponentVocabulary) -> None:
        """Refuse a non-arising row that still asserts component expectations.

        A pair that cannot occur has nothing to describe, so asserting a
        required base or a settled cuota on it would be a claim about an
        operation that does not exist. The note is mandatory because the only
        useful thing such a row carries is which category IS this kind's
        counterpart.
        """
        does_not_arise = component_vocabulary.require_kind_applicability("does_not_arise")
        applicability = component_vocabulary.require_kind_applicability(self.applicability)
        if applicability != does_not_arise:
            return
        unknown_presence = component_vocabulary.require_component_presence("unknown")
        asserted = [
            name
            for name, value in (
                ("base", self.base),
                ("cuota", self.cuota),
                ("recargo", self.recargo),
            )
            if component_vocabulary.require_component_presence(value) != unknown_presence
        ]
        if asserted:
            raise IvaValidationError(
                f"{label}: pair does not arise, so it cannot assert {sorted(asserted)!r}; "
                "declare every component UNKNOWN",
            )
        if component_vocabulary.require_retencion_expectation(self.retencion) != (
            component_vocabulary.require_retencion_expectation("unknown")
        ):
            raise IvaValidationError(
                f"{label}: pair does not arise, so its retención expectation must be UNKNOWN",
            )
        if not self.retencion_note.strip():
            raise IvaValidationError(
                f"{label}: a non-arising pair must name the category that is this kind's counterpart",
            )


ComponentCatalogue = Mapping[tuple[IvaCategory, InvoiceKind], IvaCategoryComponents]

CategoryProjectionName = Literal[
    "cuota_less_m303",
    "m303_base_out_of_scope",
    "received_outside_iva_scope",
    "received_undeclared_on_periodic_return",
    "evidence_exempt",
    "no_printed_tax",
    "cash_accounting_excluded",
]


def component_axis_membership[IvaRegistryTokenT: StrictRegistryToken](
    entries: Mapping[str, str],
    *,
    key: str,
    token_type: type[IvaRegistryTokenT],
    observed: set[str],
    label: str,
) -> frozenset[IvaRegistryTokenT]:
    order_text = entries.get(key)
    if order_text is None or not order_text.strip():
        raise IvaValidationError(f"IVA component mapping is missing {key!r}")
    raw_tokens = tuple(token.strip() for token in order_text.split(",") if token.strip())
    if not raw_tokens or len(raw_tokens) != len(set(raw_tokens)):
        raise IvaValidationError(f"{label} membership must contain unique non-empty tokens")
    if not observed.issubset(set(raw_tokens)):
        missing = sorted(observed - set(raw_tokens))
        raise IvaValidationError(f"{label} rows use undeclared tokens {missing!r}")
    return frozenset(token_type.from_registry(raw_token) for raw_token in raw_tokens)


def registry_component_vocabulary(
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> IvaComponentVocabulary:
    """Resolve the four typed component-axis memberships from fact 0084."""
    # Read once per edition span: every row asks on its own devengo date.
    return answer_for_authority_edition(
        (COMPONENT_CATALOGUE_FACT_ID,), _edition_vocabulary, effective_date=effective_date, authority=authority
    )


def _edition_vocabulary(*, effective_date: date, authority: GovernedFactSource) -> IvaComponentVocabulary:
    return component_vocabulary_from_entries(
        resolve_component_catalogue_entries(effective_date=effective_date, authority=authority)
    )


def registry_component_presence_token(
    value: str,
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> IvaComponentPresence:
    """Resolve one component-presence token through the governed registry."""
    return registry_component_vocabulary(
        effective_date=effective_date,
        authority=authority,
    ).require_component_presence(value)


def registry_cuota_settlement_token(
    value: str,
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> IvaCuotaSettlement:
    """Resolve one cuota-settlement token through the governed registry."""
    entries = resolve_component_catalogue_entries(effective_date=effective_date, authority=authority)
    return cuota_settlement_catalogue_from_entries(entries).require(value)


def registry_retencion_role_token(
    value: str,
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> IvaRetencionRole:
    """Resolve one retencion-role token through the governed registry."""
    return registry_component_vocabulary(
        effective_date=effective_date,
        authority=authority,
    ).require_retencion_role(value)


def registry_kind_applicability_token(
    value: str,
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> IvaKindApplicability:
    """Resolve one kind-applicability token through the governed registry."""
    return registry_component_vocabulary(
        effective_date=effective_date,
        authority=authority,
    ).require_kind_applicability(value)


def registry_category_projection(
    projection: CategoryProjectionName,
    *,
    effective_date: date,
    authority: GovernedFactSource,
    kind: InvoiceKind | None = None,
) -> frozenset[IvaCategory]:
    """Resolve an explicit category membership projection from published 0084.

    ``kind`` asks for the categories the projection holds on that invoice side.
    Without it the answer is every category it holds on some side, which is
    what a consumer that cannot tell the side apart -- an invoice catalogue
    entry, the paper an extraction reads -- has to go by.

    There is intentionally no derived or Python-owned fallback. Missing,
    malformed, duplicate, or stale projection entries fail through
    :class:`IvaValidationError`.
    """
    return answer_for_authority_edition(
        (COMPONENT_CATALOGUE_FACT_ID,),
        _edition_category_projection,
        projection,
        kind,
        effective_date=effective_date,
        authority=authority,
    )


def _edition_category_projection(
    projection: CategoryProjectionName,
    kind: InvoiceKind | None,
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> frozenset[IvaCategory]:
    entries = resolve_component_catalogue_entries(
        effective_date=effective_date,
        authority=authority,
    )
    return category_projection_from_entries(
        entries,
        projection,
        resolve_iva_category_catalogue(effective_date=effective_date, authority=authority),
        kind=kind,
    )


def registry_component_catalogue(
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> ComponentCatalogue:
    """Return the Axis-A catalogue projected by the validated registry authority.

    Callers provide the governed authority explicitly; tests and review tooling
    can pass an isolated generation to inspect another projection without
    introducing a second source of row data.
    """
    return answer_for_authority_edition(
        (COMPONENT_CATALOGUE_FACT_ID,), project_component_catalogue, effective_date=effective_date, authority=authority
    )


def category_components(
    category: IvaCategory,
    kind: InvoiceKind,
    *,
    effective_date: date,
    authority: GovernedFactSource,
    component_catalogue: ComponentCatalogue | None = None,
) -> IvaCategoryComponents:
    """Return a registry-projected Axis-A row for ``category`` on ``kind``.

    ``kind`` is required, deliberately. A category-only accessor over a
    pair-keyed table would have to pick one of the two rows for any category
    whose sides differ, and would return the wrong one silently on a filing
    path — worse than the gap this key closes. Callers hold an invoice, so
    they hold its kind.

    Args:
        category: The declared IVA situation of the row being decomposed.
        kind: Whether the taxpayer issued or received the invoice.
        effective_date: The date the law selects the catalogue on: the
            operation's devengo date.
        authority: The governed authority that supplies the catalogue.
        component_catalogue: Optional already-projected Axis-A catalogue.

    Returns:
        The :class:`IvaCategoryComponents` row for the pair. A row whose
        ``applicability`` is
        the registry's ``does_not_arise`` applicability token is a real answer
        — the combination is not an operation — not a lookup failure.

    Raises:
        IvaValidationError: If no registry catalogue was supplied or it has
            no row for the pair.
    """
    if component_catalogue is None:
        component_catalogue = registry_component_catalogue(effective_date=effective_date, authority=authority)
    try:
        return component_catalogue[(category, kind)]
    except KeyError as exc:  # pragma: no cover - guarded by the completeness gate
        raise IvaValidationError(
            f"no Axis-A component expectations declared for IVA category "
            f"{category.value!r} on a {kind.value!r} invoice",
        ) from exc


def retencion_role_of_kind(
    kind: InvoiceKind,
    *,
    effective_date: date,
    authority: GovernedFactSource,
    component_catalogue: ComponentCatalogue | None = None,
) -> IvaRetencionRole | None:
    """Return the one retención role every arising ``kind`` row that admits a retención declares.

    An invoice whose IVA category is undeclared still has a kind, and a retención
    can arise only on a row that expects or admits one. When all such rows of the
    kind agree on whose money the retención is, that role is the answer whatever
    the category turns out to be. ``None`` when the rows disagree or none admits
    a retención, so the caller cannot read a role the table does not settle.
    """
    if component_catalogue is None:
        component_catalogue = registry_component_catalogue(effective_date=effective_date, authority=authority)
    vocabulary = registry_component_vocabulary(effective_date=effective_date, authority=authority)
    does_not_arise = vocabulary.require_kind_applicability("does_not_arise")
    admitting = {
        vocabulary.require_retencion_expectation("expected"),
        vocabulary.require_retencion_expectation("possible"),
    }
    roles = {
        vocabulary.require_retencion_role(row.retencion_role)
        for (_, row_kind), row in component_catalogue.items()
        if row_kind is kind
        and vocabulary.require_kind_applicability(row.applicability) != does_not_arise
        and vocabulary.require_retencion_expectation(row.retencion) in admitting
    }
    return next(iter(roles)) if len(roles) == 1 else None


def category_bears_taxable_base(
    category: IvaCategory,
    kind: InvoiceKind,
    *,
    effective_date: date,
    authority: GovernedFactSource,
    component_catalogue: ComponentCatalogue | None = None,
) -> bool:
    """Return ``True`` when a declared taxable base is legally required.

    Cuota-less is not substrate-less: an entrega intracomunitaria exenta and an
    IVA-exempt professional service both return ``True`` here even though they
    carry no cuota, which is why a base-less row in either category is
    ungrounded rather than legitimately empty.

    A non-arising pair returns ``False``: there is no operation to require a
    base of, and reporting a missing base on an impossible combination would
    be a second, misleading defect on top of the real one.

    Args:
        category: The declared IVA situation.
        kind: Whether the taxpayer issued or received the invoice.
        effective_date: The date the law selects the catalogue on: the
            operation's devengo date.
        authority: The pinned authority whose component catalogue decides the pair.
        component_catalogue: Optional already-projected Axis-A catalogue.

    Returns:
        ``True`` when the pair requires a taxable base.
    """
    row = category_components(
        category,
        kind,
        effective_date=effective_date,
        authority=authority,
        component_catalogue=component_catalogue,
    )
    return row.base == registry_component_presence_token("required", effective_date=effective_date, authority=authority)


def category_cuota_is_zero_by_law(
    category: IvaCategory,
    kind: InvoiceKind,
    *,
    effective_date: date,
    authority: GovernedFactSource,
    component_catalogue: ComponentCatalogue | None = None,
) -> bool:
    """Return ``True`` when the pair's IVA cuota is structurally zero.

    Consumed by the retención-inference precondition: a declared-exempt invoice
    has a *determinable* cuota (zero), so it can qualify for bounded inference
    even though no explicit ``iva_amount`` was recorded.

    The kind matters here rather than being incidental. A domestic
    reverse-charge invoice the taxpayer ISSUED carries no cuota (the recipient
    self-assesses), while one they RECEIVED carries a self-assessed cuota that
    is emphatically not zero.

    Args:
        category: The declared IVA situation.
        kind: Whether the taxpayer issued or received the invoice.
        effective_date: The date the law selects the catalogue on: the
            operation's devengo date.
        authority: The pinned authority whose component catalogue decides the pair.
        component_catalogue: Optional already-projected Axis-A catalogue.

    Returns:
        ``True`` when the cuota is zero by law for this pair.
    """
    row = category_components(
        category,
        kind,
        effective_date=effective_date,
        authority=authority,
        component_catalogue=component_catalogue,
    )
    return row.cuota == registry_component_presence_token(
        "zero_by_law", effective_date=effective_date, authority=authority
    )


__all__ = [
    "CategoryProjectionName",
    "ComponentCatalogue",
    "IvaCategoryComponents",
    "IvaComponentPresence",
    "IvaComponentVocabulary",
    "IvaCuotaSettlement",
    "IvaCuotaSettlementCatalogue",
    "IvaCuotaSettlementDefinition",
    "IvaGroundingConfidence",
    "IvaKindApplicability",
    "IvaRetencionExpectation",
    "IvaRetencionRole",
    "category_bears_taxable_base",
    "category_components",
    "category_cuota_is_zero_by_law",
    "registry_category_projection",
    "registry_component_catalogue",
    "registry_component_presence_token",
    "registry_component_vocabulary",
    "registry_cuota_settlement_token",
    "registry_kind_applicability_token",
    "registry_retencion_role_token",
    "retencion_role_of_kind",
]
