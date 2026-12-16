"""Where a counterparty is established, asked once and remembered against the entity.

Establishment is a property of the ENTITY, not of the invoice. A supplier in
Las Palmas is in Las Palmas on every document they ever send, so a pipeline that
carries the answer per invoice asks the same question every month and stores
four hundred copies of one fact.

That matters here because of what the paper does not say. A domestic Spanish
invoice routinely prints a bare ``B``-CIF, no country line, and a five-digit
postal code that France, Germany and Italy also use — so the printed evidence
establishes neither party's IVA territory, and the three Spanish territories
(peninsula and Balearics under LIVA, Canarias under IGIC, Ceuta and Melilla
under IPSI) are treated differently by law. The honest answer on that population
is to ask. The reason asking is viable rather than exhausting is this module:
**one question per counterparty whose paper is non-decisive, never one per
invoice.**

**An absent fact is never a territory.** There is no branch here that produces
the registry-projected mainland token — or any other projected scope — from
the absence of a record. The peninsula is the majority population, so a default
there would pass every test written by someone with mainland fixtures while
silently placing Canarian and Ceutan parties inside a territory their operations
are not subject to. Absence returns nothing and the caller asks.

**Identity is the canonical tax identifier, and nothing else.** The key is a
digest of :func:`~application.ledger.identity_roles.canonical_identity_token` — the same
authority the counterparty-role resolver already verifies candidates through, so
a printed ``ESB-1234567-4``, ``ES B12345674`` and ``B12345674`` all address one
record rather than three. A name is deliberately not identity: two unrelated
companies share one, and keying on it would hand one entity's territory to
another. An unverifiable identifier yields no key at all, which is the
conservative direction — no record is written and no record is found, so the
operator is asked again rather than answered wrongly.

**A stored fact never silently overrides the document, and the document never
silently overrides a stored fact.** Where a later document's printed evidence
resolves a territory and it disagrees with what the operator confirmed, that is
a real signal — a confirmed-Canarian party printing a French country code is
either a different entity, a changed establishment, or a mistaken assertion —
and none of the three is settled by preferring one side. The resolution carries
a :class:`CounterpartyEstablishmentContradiction` and NO fact, so a caller
cannot proceed on either value by accident.

See Also:
    :class:`~application.ledger.classification_assembly.DeclaredFacts`
        The one channel a supplied fact reaches the criteria assembly through.
        This module produces a member of it and opens no second route.
    :func:`~application.ledger.identity_roles.canonical_identity_token`
        The identifier authority the counterparty key is derived from.
    :class:`~domain.iva.schema.IvaTerritorialScope`
        The territory a confirmed fact carries.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, ValidationError, ValidationInfo, field_validator, model_validator

from ...core.classifier_input_source import ClassifierInputSource
from ...core.errors.hierarchy import CadrumoError, pydantic_validation_boundary
from ...core.hashing import sha256_hex
from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.time.clock import now, today_madrid
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_boundary import (
    authority_from_context,
    require_explicit_authority,
    validate_governed_model,
)
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ine_provincia_catalogue import is_ine_provincia_code
from ...domain.filing.declared_party_name import DeclaredPartyFilingName, DeclaredPartyKind, DeclaredPartyNameRendering
from ...domain.iva.classification import require_iva_territorial_scope
from ...domain.iva.schema import EUMemberState, IvaTerritorialScope
from .classification_assembly import DeclaredFact
from .counterparty_establishment_ports import CounterpartyEstablishmentRepositoryProtocol
from .preconditions import LedgerPreconditionCondition, LedgerPreconditionErrorMixin, ledger_no_recovery_verdict

if TYPE_CHECKING:
    from typing import Self

__all__ = [
    "ConfirmedCounterpartyFacts",
    "ConfirmedCounterpartyFactsInputError",
    "ConfirmedCounterpartyResolution",
    "CounterpartyConfirmationOutcomeV1",
    "CounterpartyEstablishmentConflictError",
    "CounterpartyEstablishmentContradiction",
    "CounterpartyFilingNameInputError",
    "confirm_counterparty_establishment",
    "confirmed_counterparty_facts_key",
    "declared_filing_name_from_parts",
    "forget_confirmed_counterparty_facts",
    "record_confirmed_counterparty_facts",
    "record_counterparty_filing_name",
    "record_counterparty_provincia",
    "resolve_confirmed_counterparty_facts",
    "stated_counterparty_filing_name",
    "stated_counterparty_provincia",
]


def _canonical_identity_token(
    value: str,
    *,
    country_code: str | None,
    operation: PinnedAuthorityOperation,
) -> str | None:
    """Return the canonical identifier, deferring the import to call time.

    ``_identity_roles`` reaches the draft and grounding modules, which import
    each other, so importing it at module scope makes this module's import order
    decide whether that pair resolves. The deferral is the sanctioned cycle
    break and changes only WHEN the owning module executes: the symbol keeps its
    one home and one import path.
    """
    from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
    from .identity_roles import canonical_identity_token

    with validating_governed_facts(operation):
        return canonical_identity_token(value, country_code=country_code, operation=operation)


class ConfirmedCounterpartyFactsInputError(LedgerPreconditionErrorMixin, CadrumoError):
    """Raised when a counterparty establishment assertion is not storable."""


class CounterpartyEstablishmentConflictError(CadrumoError):
    """Raised when an assertion contradicts the one already confirmed for a counterparty."""


class CounterpartyFilingNameInputError(LedgerPreconditionErrorMixin, CadrumoError):
    """Raised when a stated party filing name is not one the record designs can take."""


def confirmed_counterparty_facts_key(
    tax_identifier: str,
    *,
    country_code: str | None = None,
    operation: PinnedAuthorityOperation,
) -> str | None:
    """Return the record key for a counterparty, or ``None`` when it has no identity.

    The key is the SHA-256 of the canonical identifier rather than the
    identifier itself, because it becomes the storage object key and an object
    key sits outside the encrypted payload: addressing a record by a real
    counterparty NIF would put a taxpayer's trading partner in the clear.

    Returning ``None`` for an identifier that does not verify is the whole
    treatment of that case. There is no fallback key derived from the raw
    string: two different unverifiable readings of one page would collide under
    it, and the collision would silently share one entity's territory with
    another.

    Args:
        tax_identifier: The counterparty's identifier as printed.
        country_code: The country the identifier is stated under, when the
            document says. ``None`` asks the identifier's own prefix, matching
            the identifier authority — an unqualified identifier on a Spanish
            invoice is Spanish, a prefixed intra-community one names its own
            Member State, and a foreign one printed without its prefix simply
            does not verify.

            That distinction is load-bearing here rather than cosmetic. While
            the absence defaulted to Spain, a foreign counterparty whose
            document printed a prefixed IVA number and no address country got
            no key at all — so no confirmed establishment fact could be stored
            for them and none could be retrieved, disabling the ladder's
            remembered-fact rung for exactly the population the
            intra-community and export treatment exists for.
        operation: The caller's pinned authority operation used to verify the
            identifier.

    Returns:
        The 64-character key, or ``None`` when the identifier does not verify.
    """
    token = _canonical_identity_token(tax_identifier, country_code=country_code, operation=operation)
    if token is None:
        return None
    return sha256_hex(token.encode())


class ConfirmedCounterpartyFacts(BaseModel):
    """One confirmed statement of where a counterparty is established.

    Attributes:
        counterparty_key: The record key, derived from the canonical
            identifier. Clock-free: the same counterparty always addresses the
            same record, so a retry finds the existing one rather than minting a
            second.
        canonical_tax_identifier: The identifier in its canonical form, held
            inside the encrypted payload. Kept so an operator reviewing the
            store sees whom each record is about — the key alone is a digest.
        territorial_scope: The territory the operator confirmed.
        source: Who established it. Constrained to
            :attr:`~core.classifier_input_source.ClassifierInputSource.OPERATOR_ASSERTION`: the ladder's
            earlier rungs read printed evidence per document and are re-read per
            document, so a document-sourced value cached here would answer as an
            assertion and take the contradiction channel offline.
        asserted_by: The operator identity that confirmed it.
        asserted_at: When it was confirmed. A last-seen body field, never folded
            into the key.
        identification_state: The Member State that IVA-identifies this
            counterparty, when the operator has confirmed one. A DIFFERENT fact
            from :attr:`territorial_scope`, which is where the party is: Ley
            37/1992 art. 25 exempts on the registration, arts. 69-70 govern the
            place, and the two diverge in real trade. Neither is ever read for
            the other.

            ``None`` means unanswered, never "identified nowhere" and above all
            never "identified in Spain". A decision needing it refuses with a
            review item rather than reading the territory beside it.
        note: What the operator relied on, in their own words. Empty when they
            said nothing.
        provincia_code: The INE code of the province of the counterparty's
            domicilio fiscal, when the person has stated it. An answer of its
            own: Modelo 347 declares it for a Spanish declarado, and it is
            never derived from the identifier or read for the territory.
        declared_filing_name: The name the person states this party is filed
            under in an informative return, in the parts the record designs
            name. Never derived from document text: an invoice's printed name
            is display only and reaches an export only once it is stated here.
        filing_name_asserted_by: Who stated the filing name. Its own
            attribution, because the name is stated by a separate act, often
            long after the establishment answers.
        filing_name_asserted_at: When the filing name was stated.
    """

    model_config = STRICT_FROZEN_CONFIG

    counterparty_key: ContentDigest
    canonical_tax_identifier: str = Field(min_length=1)
    territorial_scope: IvaTerritorialScope | None = None
    identification_state: EUMemberState | None = None
    source: ClassifierInputSource
    asserted_by: str = Field(min_length=1)
    asserted_at: datetime
    note: str = ""
    provincia_code: str | None = None
    declared_filing_name: DeclaredPartyFilingName | None = None
    filing_name_asserted_by: str | None = Field(default=None, min_length=1)
    filing_name_asserted_at: datetime | None = None

    @field_validator("territorial_scope", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _project_territorial_scope(cls, value: object, info: ValidationInfo) -> object:
        """Project a stored scope text into its registry token under the decoding operation.

        A strict token is never built from text by the model itself, so a stored
        scope decodes only when the reader supplies a pinned operation in the
        validation context; without one the text stays unprojected and the
        field refuses it.
        """
        authority = authority_from_context(info.context)
        if (
            isinstance(value, str)
            and not isinstance(value, IvaTerritorialScope)
            and isinstance(authority, PinnedAuthorityOperation)
        ):
            return require_iva_territorial_scope(value, effective_date=today_madrid(), operation=authority)
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate provincia code, territorial scope, and identification state against ``authority``."""
        selected = require_explicit_authority(authority, subject="ConfirmedCounterpartyFacts")
        if self.provincia_code is not None and not is_ine_provincia_code(self.provincia_code, authority=selected):
            raise ValueError(f"{self.provincia_code!r} is not a provincia code the INE catalogue declares")
        if self.territorial_scope is not None:
            if not isinstance(selected, PinnedAuthorityOperation):
                raise ValueError(
                    "counterparty territorial-scope projection requires a published generation-pinned authority"
                )
            require_iva_territorial_scope(
                self.territorial_scope.value,
                effective_date=today_madrid(),
                operation=selected,
            )
        if self.identification_state is not None:
            self.identification_state.validate_governed_facts(selected)
        return self

    @model_validator(mode="after")
    def _only_an_operator_may_confirm(self) -> Self:
        """Refuse a fact this store is not the home for.

        ``source`` is required rather than defaulted so a persisted record
        states its provenance explicitly, and it is constrained rather than free
        so the store cannot quietly become a cache of document readings.

        A document-sourced territory is rung one or two of the ladder, re-read
        from each document's own page; remembering one here would answer later
        documents as though an operator had confirmed it, and would take the
        contradiction channel offline for exactly the population it protects.

        The identification axis inherits that rule, and inherits it MORE
        strongly rather than merely by symmetry. Ingestion reads identification
        TERMINALLY from a printed IVA prefix -- read once and treated as
        settled, with no later rung to revise it -- so a document-read
        identification cached here would answer every subsequent document as
        though an operator had confirmed the registration. That registration is
        the claim Ley 37/1992 art. 25 exempts on, so the value this store must
        refuse is precisely the one an exemption turns on.

        Do not relax this to "any source" for the identification axis. A second
        axis with weaker provenance rules than the one beside it would let the
        store answer as an assertion something no operator ever asserted.
        """
        if self.source is not ClassifierInputSource.OPERATOR_ASSERTION:
            raise ValueError(
                f"a counterparty establishment fact is confirmed by an operator, not by "
                f"{self.source.value}: document evidence is re-read per document rather than remembered",
            )
        return self

    @classmethod
    def create(
        cls,
        *,
        tax_identifier: str,
        asserted_by: str,
        territorial_scope: IvaTerritorialScope | None = None,
        identification_state: EUMemberState | None = None,
        country_code: str | None = None,
        note: str = "",
        asserted_at: datetime | None = None,
        provincia_code: str | None = None,
        declared_filing_name: DeclaredPartyFilingName | None = None,
        operation: PinnedAuthorityOperation,
    ) -> Self:
        """Build a fact for one counterparty, refusing an identifier with no identity.

        Raises:
            ConfirmedCounterpartyFactsInputError: When the identifier does not
                verify, so there is nothing stable to key the fact to.
        """
        token = _canonical_identity_token(tax_identifier, country_code=country_code, operation=operation)
        if token is None:
            raise ConfirmedCounterpartyFactsInputError(
                translated_message="errors.refused.refused_ledger_counterparty_establishment_input",
                context={"tax_identifier": tax_identifier, "country_code": country_code},
                precondition_verdict=ledger_no_recovery_verdict(
                    LedgerPreconditionCondition.COUNTERPARTY_IDENTIFIER_VALID,
                    facts={"counterparty_identifier_valid": False},
                ),
            )
        stamped_at = asserted_at or now()
        named = declared_filing_name is not None
        return validate_governed_model(
            cls(
                counterparty_key=sha256_hex(token.encode()),
                canonical_tax_identifier=token,
                territorial_scope=territorial_scope,
                identification_state=identification_state,
                source=ClassifierInputSource.OPERATOR_ASSERTION,
                asserted_by=asserted_by,
                asserted_at=stamped_at,
                note=note,
                provincia_code=provincia_code,
                declared_filing_name=declared_filing_name,
                filing_name_asserted_by=asserted_by if named else None,
                filing_name_asserted_at=stamped_at if named else None,
            ),
            authority=operation,
        )

    @model_validator(mode="after")
    def _answers_at_least_one_question(self) -> ConfirmedCounterpartyFacts:
        """Refuse a record that confirms nothing.

        Both axes are optional because they are independent -- an operator may
        know which State IVA-identifies a counterparty without knowing where it
        is established, and the reverse. Neither answered is not a narrower
        assertion, it is an empty one, and an empty record is worse than no
        record: it addresses a counterparty, occupies the key, and answers every
        later question with silence that reads as a confirmed absence.
        """
        if (
            self.territorial_scope is None
            and self.identification_state is None
            and self.provincia_code is None
            and self.declared_filing_name is None
        ):
            message = (
                "a confirmed counterparty record must answer at least one of the "
                "territorial scope, the identification state, the provincia or the filing name"
            )
            raise ValueError(message)
        return self

    @model_validator(mode="after")
    def _a_filing_name_carries_its_attribution(self) -> ConfirmedCounterpartyFacts:
        """Keep a stated filing name together with who stated it and when.

        A name without its attribution would reach an export as a statement
        nobody can be shown to have made; an attribution without a name would
        record a statement that was never made.
        """
        named = self.declared_filing_name is not None
        if (self.filing_name_asserted_by is not None) != named or (self.filing_name_asserted_at is not None) != named:
            raise ValueError("a stated filing name carries who stated it and when, and nothing else does")
        return self

    @property
    def declared_fact(self) -> DeclaredFact[IvaTerritorialScope] | None:
        """Return this fact in the form the criteria assembly consumes, or ``None``.

        The value and its attribution travel together, so a classification
        standing on a remembered assertion records that an operator said so —
        not that a document did.

        ``None`` when the operator answered the identification and left the
        territory open. That is a question NOT ASKED, and it must reach the
        assembly as a missing input rather than as any territory: the mainland is
        the majority answer, so a default here would be invisible in testing
        while placing Canarian and Ceutan counterparties inside a territory their
        operations are not subject to.
        """
        if self.territorial_scope is None:
            return None
        return DeclaredFact[IvaTerritorialScope](value=self.territorial_scope, source=self.source)

    @property
    def declared_identification(self) -> DeclaredFact[EUMemberState] | None:
        """Return the confirmed identification in the assembly's channel, or ``None``.

        ``None`` when the operator has not answered it. A caller must not read
        that as an answer -- it is the absence the review item exists for.
        """
        if self.identification_state is None:
            return None
        return DeclaredFact[EUMemberState](value=self.identification_state, source=self.source)


class CounterpartyEstablishmentContradiction(BaseModel):
    """A later document's territory evidence disagreeing with the confirmed fact.

    Carried rather than resolved. The stored value is an operator's claim about
    an entity and the printed value is an issuer's claim about one document, and
    a disagreement is one of three things — a different entity behind a reused
    identifier, an establishment that moved, or an assertion made in error. None
    is settled by preferring a side, so both are shown and a human decides.

    Attributes:
        counterparty_key: The record the disagreement is about.
        canonical_tax_identifier: Whom, in readable form.
        confirmed_scope: What the operator confirmed for this counterparty.
        evidenced_scope: What this document's printed evidence resolved to.
        detail: The disagreement in words, for the operator-facing finding.
    """

    model_config = STRICT_FROZEN_CONFIG

    counterparty_key: ContentDigest
    canonical_tax_identifier: str = Field(min_length=1)
    confirmed_scope: IvaTerritorialScope
    evidenced_scope: IvaTerritorialScope
    detail: str = Field(min_length=1)


class ConfirmedCounterpartyResolution(BaseModel):
    """What the store had to say about one counterparty on one document.

    Three states, and "probably" is not one of them: a usable fact, a
    contradiction, or neither. The two populated fields are mutually exclusive
    by construction — a contradicted resolution carries no fact, so a caller
    reading ``fact`` cannot proceed on a value the evidence disputes.

    Attributes:
        fact: The remembered assertion, in the channel the assembly consumes.
            ``None`` when nothing was confirmed for this counterparty, when the
            identifier had no identity, or when the evidence contradicts it.
        identification: The confirmed Member State of IVA identification, in the
            same channel. ``None`` when the operator has not answered it, which
            is independent of whether the territory was answered -- the two are
            different questions about the same entity and either may stand
            alone. A caller must not read this ``None`` as "identified nowhere".
        contradiction: The disagreement, when there is one.
    """

    model_config = STRICT_FROZEN_CONFIG

    fact: DeclaredFact[IvaTerritorialScope] | None = None
    identification: DeclaredFact[EUMemberState] | None = None
    contradiction: CounterpartyEstablishmentContradiction | None = None

    @property
    def contradicted(self) -> bool:
        """Return whether the evidence disputes the confirmed fact."""
        return self.contradiction is not None


def _raise_scope_conflict(
    existing: ConfirmedCounterpartyFacts,
    asserted: ConfirmedCounterpartyFacts,
) -> None:
    """Refuse replacing an already-confirmed territorial scope."""
    existing_scope = existing.territorial_scope
    asserted_scope = asserted.territorial_scope
    if existing_scope is None or asserted_scope is None or existing_scope == asserted_scope:
        return
    raise CounterpartyEstablishmentConflictError(
        translated_message="errors.refused.refused_ledger_counterparty_establishment_conflict",
        context={
            "canonical_tax_identifier": existing.canonical_tax_identifier,
            "confirmed_scope": existing_scope.value,
            "asserted_scope": asserted_scope.value,
        },
    )


def _raise_identification_conflict(
    existing: ConfirmedCounterpartyFacts,
    asserted: ConfirmedCounterpartyFacts,
) -> None:
    """Refuse replacing an already-confirmed IVA identification state."""
    existing_state = existing.identification_state
    asserted_state = asserted.identification_state
    if existing_state is None or asserted_state is None or existing_state == asserted_state:
        return
    raise CounterpartyEstablishmentConflictError(
        translated_message="errors.refused.refused_ledger_counterparty_establishment_conflict",
        context={
            "canonical_tax_identifier": existing.canonical_tax_identifier,
            "confirmed_identification_state": existing_state.value,
            "asserted_identification_state": asserted_state.value,
        },
    )


def _merge_confirmed_counterparty_facts(
    repository: CounterpartyEstablishmentRepositoryProtocol,
    *,
    existing: ConfirmedCounterpartyFacts,
    asserted: ConfirmedCounterpartyFacts,
) -> ConfirmedCounterpartyFacts:
    """Apply one non-conflicting assertion while retaining stored answers."""
    _raise_scope_conflict(existing, asserted)
    _raise_identification_conflict(existing, asserted)
    added_identification = asserted.identification_state is not None and existing.identification_state is None
    added_territory = asserted.territorial_scope is not None and existing.territorial_scope is None
    if existing.note == asserted.note and not added_identification and not added_territory:
        return existing
    update: dict[str, object] = {"note": asserted.note}
    if added_identification:
        update["identification_state"] = asserted.identification_state
    if added_territory:
        update["territorial_scope"] = asserted.territorial_scope
    corrected = existing.model_copy(update=update)
    repository.save(corrected)
    return corrected


def record_confirmed_counterparty_facts(
    *,
    bucket_id: str,
    tax_identifier: str,
    asserted_by: str,
    territorial_scope: IvaTerritorialScope | None = None,
    identification_state: EUMemberState | None = None,
    country_code: str | None = None,
    note: str = "",
    asserted_at: datetime | None = None,
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> ConfirmedCounterpartyFacts:
    """Confirm where a counterparty is established, once, for every later document.

    Idempotent on the whole record rather than on the key alone. A retry
    carrying the same territory returns the STORED fact unchanged — the original
    ``asserted_at`` and ``asserted_by`` survive, because re-stamping them would
    make a repeated call look like a fresh confirmation. A call carrying a
    DIFFERENT territory refuses: overwriting would silently discard an answer
    the operator gave, and quietly reclassify every invoice already derived
    under it.

    The identification axis takes the same conflict rule, with one asymmetry
    that is not a softening. Supplying an identification where NONE is stored is
    an ADDITION -- the operator is answering a second question about the same
    entity, not replacing an answer -- so it is written through. Supplying a
    DIFFERENT one refuses exactly as a territory would. Supplying none leaves a
    stored answer standing, because ``None`` is an unasked question and reading
    it as "identified nowhere" would let a partial retry silently withdraw a
    fact art. 25 turns on.

    A same-key call differing only in ``note`` is a genuine correction of free
    prose and is written through, since no classification stands on it.

    Args:
        bucket_id: Active profile bucket.
        tax_identifier: The counterparty's identifier as printed.
        territorial_scope: The territory the operator confirms.
        asserted_by: Operator identity making the claim.
        identification_state: The Member State that IVA-identifies the
            counterparty, when the operator answers it. ``None`` does not
            answer the question and never erases a stored answer.
        country_code: The country the identifier is stated under, if any.
        note: What the operator relied on. Free prose, never consulted.
        asserted_at: Override clock, for deterministic tests.
        repository: Injected store.
        operation: The caller's pinned authority operation used to verify the
            identifier.

    Returns:
        The persisted fact, or the pre-existing one on an idempotent retry.

    Raises:
        ConfirmedCounterpartyFactsInputError: When the identifier does not verify.
        CounterpartyEstablishmentConflictError: When a different territory, or
            a different identification, is already confirmed for this
            counterparty.
    """
    fact = ConfirmedCounterpartyFacts.create(
        tax_identifier=tax_identifier,
        territorial_scope=territorial_scope,
        asserted_by=asserted_by,
        identification_state=identification_state,
        country_code=country_code,
        note=note,
        asserted_at=asserted_at,
        operation=operation,
    )
    existing = repository.load(fact.counterparty_key, operation=operation)
    if existing is not None:
        return _merge_confirmed_counterparty_facts(repository, existing=existing, asserted=fact)
    repository.save(fact)
    return fact


def record_counterparty_provincia(
    *,
    bucket_id: str,
    tax_identifier: str,
    provincia_code: str,
    asserted_by: str,
    country_code: str | None = None,
    asserted_at: datetime | None = None,
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> ConfirmedCounterpartyFacts:
    """State the province of a counterparty's domicilio fiscal, keeping every other answer.

    Unlike the establishment axes, a different provincia is not a conflict: a
    domicilio fiscal moves, and the person stating where it is now corrects the
    record. The same provincia again writes nothing, so a retry keeps the
    stored attribution.

    Raises:
        ConfirmedCounterpartyFactsInputError: When the identifier does not
            verify, or the INE catalogue declares no such provincia.
    """
    known = is_ine_provincia_code(provincia_code, authority=operation)
    if not known:
        raise ConfirmedCounterpartyFactsInputError(
            translated_message="errors.refused.refused_ledger_counterparty_provincia_input",
            context={"provincia_code": provincia_code},
            precondition_verdict=ledger_no_recovery_verdict(
                LedgerPreconditionCondition.COUNTERPARTY_PROVINCIA_KNOWN,
                facts={"counterparty_provincia_known": False},
            ),
        )
    stated = ConfirmedCounterpartyFacts.create(
        tax_identifier=tax_identifier,
        asserted_by=asserted_by,
        country_code=country_code,
        asserted_at=asserted_at,
        provincia_code=provincia_code,
        operation=operation,
    )
    existing = repository.load(stated.counterparty_key, operation=operation)
    if existing is None:
        repository.save(stated)
        return stated
    if existing.provincia_code == stated.provincia_code:
        return existing
    corrected = existing.model_copy(update={"provincia_code": stated.provincia_code})
    repository.save(corrected)
    return corrected


def declared_filing_name_from_parts(
    *,
    kind: str,
    primer_apellido: str | None = None,
    segundo_apellido: str | None = None,
    no_second_surname: bool = False,
    nombre: str | None = None,
    razon_social: str | None = None,
    renderings: tuple[tuple[int, str], ...] = (),
) -> DeclaredPartyFilingName:
    """Build the stated filing name from the parts the person supplied, or refuse it.

    The refusal names the rule the statement breaks and never the name parts
    themselves: they are a third party's name.

    Raises:
        CounterpartyFilingNameInputError: When the kind is unknown or the parts
            do not form a name the record designs can take.
    """
    try:
        return DeclaredPartyFilingName.model_validate(
            {
                "kind": DeclaredPartyKind(kind),
                "primer_apellido": primer_apellido,
                "segundo_apellido": segundo_apellido,
                "no_second_surname": no_second_surname,
                "nombre": nombre,
                "razon_social": razon_social,
                "renderings": tuple(DeclaredPartyNameRendering(width=width, text=text) for width, text in renderings),
            }
        )
    except (ValueError, ValidationError) as error:
        reasons = (
            "; ".join(str(detail["msg"]) for detail in error.errors(include_input=False))
            if isinstance(error, ValidationError)
            else "the party kind is a natural person or an entity"
        )
        raise CounterpartyFilingNameInputError(
            translated_message="errors.refused.refused_ledger_counterparty_filing_name_input",
            context={"reasons": reasons},
            precondition_verdict=ledger_no_recovery_verdict(
                LedgerPreconditionCondition.COUNTERPARTY_FILING_NAME_STATED,
                facts={"counterparty_filing_name_stated": False},
            ),
        ) from error


def record_counterparty_filing_name(
    *,
    bucket_id: str,
    tax_identifier: str,
    filing_name: DeclaredPartyFilingName,
    asserted_by: str,
    country_code: str | None = None,
    asserted_at: datetime | None = None,
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> ConfirmedCounterpartyFacts:
    """State the name a counterparty is filed under, keeping every other answer.

    Like the provincia, a different name is not a conflict: the person states
    or restates the name, including a shorter rendering for a narrower field,
    and the new statement replaces the old one with its own attribution. The
    same name again writes nothing, so a retry keeps the stored attribution.
    The establishment answers and their attribution are never touched.

    Raises:
        ConfirmedCounterpartyFactsInputError: When the identifier does not
            verify, so there is no party to hold the name.
    """
    stated = ConfirmedCounterpartyFacts.create(
        tax_identifier=tax_identifier,
        asserted_by=asserted_by,
        country_code=country_code,
        asserted_at=asserted_at,
        declared_filing_name=filing_name,
        operation=operation,
    )
    existing = repository.load(stated.counterparty_key, operation=operation)
    if existing is None:
        repository.save(stated)
        return stated
    if existing.declared_filing_name == filing_name:
        return existing
    corrected = existing.model_copy(
        update={
            "declared_filing_name": filing_name,
            "filing_name_asserted_by": stated.filing_name_asserted_by,
            "filing_name_asserted_at": stated.filing_name_asserted_at,
        }
    )
    repository.save(corrected)
    return corrected


def stated_counterparty_filing_name(
    tax_identifier: str,
    *,
    country_code: str | None = None,
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> ConfirmedCounterpartyFacts | None:
    """Return the record holding the filing name stated for a counterparty, or ``None`` when none is stated.

    The record rather than the bare name, so the attribution of the statement
    travels with it.
    """
    key = confirmed_counterparty_facts_key(tax_identifier, country_code=country_code, operation=operation)
    if key is None:
        return None
    stored = repository.load(key, operation=operation)
    return stored if stored is not None and stored.declared_filing_name is not None else None


def withdraw_counterparty_filing_name(
    *,
    bucket_id: str,
    tax_identifier: str,
    country_code: str | None = None,
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> tuple[bool, ConfirmedCounterpartyFacts | None]:
    """Withdraw only the filing name stated for a counterparty, keeping every other answer.

    Returns whether a name was held and removed, and the record that remains.
    A record whose only answer was the name has nothing left to confirm, so it
    is deleted with the name; any establishment or provincia answer, with its own
    attribution, stays exactly as stated. Withdrawing where no name is stated,
    or for an identifier that does not verify, writes nothing.
    """
    key = confirmed_counterparty_facts_key(tax_identifier, country_code=country_code, operation=operation)
    if key is None:
        return False, None
    existing = repository.load(key, operation=operation)
    if existing is None or existing.declared_filing_name is None:
        return False, existing
    keeps_other_answers = (
        existing.territorial_scope is not None
        or existing.identification_state is not None
        or existing.provincia_code is not None
    )
    if not keeps_other_answers:
        repository.delete(key)
        return True, None
    remaining = existing.model_copy(
        update={"declared_filing_name": None, "filing_name_asserted_by": None, "filing_name_asserted_at": None}
    )
    repository.save(remaining)
    return True, remaining


def stated_counterparty_provincia(
    tax_identifier: str,
    *,
    country_code: str | None = None,
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> str | None:
    """Return the provincia the person stated for a counterparty, or ``None`` when none is stated."""
    key = confirmed_counterparty_facts_key(tax_identifier, country_code=country_code, operation=operation)
    if key is None:
        return None
    stored = repository.load(key, operation=operation)
    return None if stored is None else stored.provincia_code


def forget_confirmed_counterparty_facts(
    *,
    bucket_id: str,
    tax_identifier: str,
    country_code: str | None = None,
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Withdraw a confirmed establishment fact, returning whether one was held.

    The sanctioned way to correct an assertion, and deliberately a separate act
    from making one: withdrawing states that the earlier answer was wrong, which
    an overwrite would have performed silently.
    """
    key = confirmed_counterparty_facts_key(tax_identifier, country_code=country_code, operation=operation)
    if key is None:
        return False
    return repository.delete(key)


def resolve_confirmed_counterparty_facts(
    *,
    bucket_id: str,
    tax_identifier: str | None,
    country_code: str | None = None,
    evidenced_scope: IvaTerritorialScope | None = None,
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> ConfirmedCounterpartyResolution:
    """Ask the store what is confirmed about this counterparty, and never guess.

    The last rung of the establishment ladder. It is consulted after the printed
    evidence has had its turn, so ``evidenced_scope`` is what those rungs
    produced: ``None`` when the paper settled nothing, which is the case this
    rung exists for.

    Every path that does not find a usable fact returns an EMPTY resolution.
    There is no territory-shaped default anywhere in this function, and the
    empty resolution is what makes the caller ask.

    Args:
        bucket_id: Active profile bucket.
        tax_identifier: The counterparty's identifier as printed, or ``None``
            when the document printed none. ``None`` resolves to nothing: a
            document with no counterparty identifier has no entity to remember
            anything about.
        country_code: The country the identifier is stated under, if any.
        evidenced_scope: What the printed evidence resolved to, when it
            resolved. Supplied so agreement can be recorded and disagreement
            surfaced; never used to write.
        repository: Injected store.
        operation: The caller's pinned authority operation used to verify the
            identifier.

    Returns:
        The fact, a contradiction, or neither.
    """
    if not (tax_identifier or "").strip():
        return ConfirmedCounterpartyResolution()
    key = confirmed_counterparty_facts_key(tax_identifier or "", country_code=country_code, operation=operation)
    if key is None:
        return ConfirmedCounterpartyResolution()

    stored = repository.load(key, operation=operation)
    if stored is None:
        return ConfirmedCounterpartyResolution()

    if (
        evidenced_scope is not None
        and stored.territorial_scope is not None
        and evidenced_scope != stored.territorial_scope
    ):
        return ConfirmedCounterpartyResolution(
            contradiction=CounterpartyEstablishmentContradiction(
                counterparty_key=stored.counterparty_key,
                canonical_tax_identifier=stored.canonical_tax_identifier,
                confirmed_scope=stored.territorial_scope,
                evidenced_scope=evidenced_scope,
                detail=(
                    f"{stored.canonical_tax_identifier} was confirmed as established in "
                    f"{stored.territorial_scope.value}, but this document's printed evidence places "
                    f"the same party in {evidenced_scope.value}; one of the two is wrong and "
                    f"neither may be preferred without a decision"
                ),
            ),
        )

    return ConfirmedCounterpartyResolution(
        fact=stored.declared_fact,
        identification=stored.declared_identification,
    )


class CounterpartyConfirmationOutcomeV1(BaseModel):
    """A confirmation and whether THIS call is the one that recorded it.

    The distinction is the whole point of an idempotent writer: a repeat must
    be able to say "your answer was already stored, by whom, and when" rather
    than reporting a fresh confirmation. Callers used to derive this by handing
    in their own timestamp and comparing it against the returned record, which
    made every surface reconstruct knowledge the writer already had.
    """

    model_config = STRICT_FROZEN_CONFIG

    facts: ConfirmedCounterpartyFacts
    recorded: bool


def confirm_counterparty_establishment(
    *,
    bucket_id: str,
    tax_identifier: str,
    asserted_by: str,
    territorial_scope: IvaTerritorialScope | None = None,
    identification_state: EUMemberState | None = None,
    country_code: str | None = None,
    note: str = "",
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> CounterpartyConfirmationOutcomeV1:
    """Confirm a counterparty's establishment and say whether this call wrote it.

    Refuses a call answering neither axis, then records through
    :func:`record_confirmed_counterparty_facts` and reports whether the stored
    record is the one this call supplied.

    The stamp is generated here rather than by the writer's own clock so the
    comparison has no check-then-act window: a pre-read would let a concurrent
    writer land between the read and the write, whereas comparing the returned
    stamp against the one handed in cannot, because the writer preserves the
    ORIGINAL stamp on a retry precisely so a repeat cannot look fresh.

    Args:
        bucket_id: The owning profile bucket.
        tax_identifier: The counterparty being confirmed.
        asserted_by: Who is answering.
        territorial_scope: Where the party is established, when answered.
        identification_state: Where it is IVA-identified, when answered.
        country_code: Country context for canonicalising the identifier.
        note: Free prose; carries no classification weight.
        repository: Required remembered-counterparty store capability.
        operation: The caller's pinned authority operation used to verify the
            identifier.

    Returns:
        The stored facts and whether this call recorded them.

    Raises:
        ConfirmedCounterpartyFactsInputError: When neither axis was answered.
    """
    if territorial_scope is None and identification_state is None:
        # Reuses the module's storability refusal rather than minting a
        # second code: an assertion answering neither axis is precisely an
        # assertion that is not storable.
        raise ConfirmedCounterpartyFactsInputError(
            f"confirming {tax_identifier} requires a territorial scope, an identification state, or both",
        )
    stamped_at = now()
    facts = record_confirmed_counterparty_facts(
        bucket_id=bucket_id,
        tax_identifier=tax_identifier,
        asserted_by=asserted_by,
        territorial_scope=territorial_scope,
        identification_state=identification_state,
        country_code=country_code,
        note=note,
        asserted_at=stamped_at,
        repository=repository,
        operation=operation,
    )
    return CounterpartyConfirmationOutcomeV1(facts=facts, recorded=facts.asserted_at == stamped_at)
