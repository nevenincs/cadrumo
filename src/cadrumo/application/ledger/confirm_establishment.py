"""Where the establishment ladder is actually reached: the confirm path.

The ladder, its four rungs, the identification and establishment split, the
country vocabulary, the alpha-3 correspondence and the Spanish postal derivation
are reached from here. This module is the call: it takes the document an
operator is confirming and the direction they settled it under, resolves BOTH
parties' territories through the authorities that own them, and hands the
answers to the criteria assembly in the one channel that carries who
established what.

**Two parties, two authorities, and they are not interchangeable.** The filer's
own territory is a profile fact -- system-authoritative, declared once, and
identical whichever document is being confirmed -- so it is read from the profile
and never from the paper. Only the counterparty's territory is a document
question, and it is answered by the ladder. Resolving the filer from their
printed address block would ask a probabilistic reader for something already
known with certainty, and resolving the counterparty from the profile would
answer a question about one entity with a fact about another.

**Neither authority is doubled by the assembly.** The criteria assembly can
derive a scope from a printed country and postal code itself, and this module
deliberately hands it NEITHER for the parties it has already resolved. A scope
supplied as a declared fact and a scope re-derived from the same printed values
are two answers to one question, and the second one is reached exactly when the
first refused -- so the duplication would not merely be redundant, it would
resurrect every answer the ladder declined to give. The ladder's refusals are
the reason it exists.

**An exhausted ladder yields no territory and says so.** There is no branch here
that answers without evidence. The peninsula is the majority population, so a
default there is invisible in testing while silently placing Canarian and Ceutan
counterparties inside a territory their operations are not subject to. What an
exhausted ladder produces instead is a review item naming the counterparty, so
the question reaches a person.

**The review items are surfaced, not refused.** The design asks one question per
new counterparty whose paper is non-decisive, deduped by an operator answer
persisted at counterparty level. The persisting verb has no operator-facing
surface, so refusing here would make every domestic invoice permanently
unconfirmable rather than asking once -- a refusal nobody can answer is not a
review gate. The items are therefore carried onto the confirmation result, where
the review surface reads them, and the refusal follows the answer channel rather
than preceding it.

See Also:
    :func:`~application.ledger.establishment_ladder.resolve_draft_counterparty_establishment`
        The ladder this module routes the counterparty into.
    :func:`~application.ledger.filer_establishment.resolve_filer_territorial_scope`
        The profile authority for the filer's own side.
    :class:`UserProfileRecord`
        The record that authority reads the filer's territory out of, and the
        reason the filer's side is never asked of the paper: it is a declared
        system-authoritative fact, so an absent record is a setup gap rather
        than an unreadable document.
    :func:`~application.ledger.classification_assembly.assemble_classification_criteria`
        What the resolved scopes are carried into.
    :class:`~application.ledger.classification_assembly.DeclaredFacts`
        The one channel a resolved scope reaches the assembly through.
    :class:`~domain.iva.schema.IvaTerritorialScope`
        The closed territory axis both authorities resolve into.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel

from ...core.classifier_input_source import ClassifierInputSource
from ...core.confirmation_gate import ConfirmationBlockReason
from ...core.decimal.formatting import format_decimal
from ...core.draft_discrepancy import DraftFindingWording
from ...core.iva_category_resolution import IvaCategoryOutcome
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.dates import parse_iso8601_date
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.iva.classification import (
    CustomerTaxStatus,
    DistanceSalePlace,
    customer_tax_status_alias,
    distance_sale_place,
    territorial_scope_alias,
)
from ...domain.iva.establishment import record_country_code_status
from ...domain.iva.regime_legend import RegimeLegend
from ...domain.iva.schema import (
    EUMemberState,
    InvoiceKind,
    IvaCategory,
    IvaRateKind,
    IvaTerritorialScope,
    spanish_eu_member_state,
)
from ...domain.iva.supply_nature import (
    SupplyNature,
    SupplyNatureDerivationOutcome,
    derive_supply_nature_from_citation,
    registry_citation_catalogue,
    supply_nature_implied_by_category,
)
from .classification_assembly import (
    ClassificationAssembly,
    DeclaredFact,
    DeclaredFacts,
    assemble_classification_criteria,
    distance_sales_threshold,
)
from .classification_category_resolution import (
    IvaCategoryResolution,
    declared_category_from_document_record,
    resolve_ingestion_iva_category,
)
from .classifier_inputs import collect_classifier_inputs
from .confirmation_gate import ConfirmationBlocker, blocker_id
from .confirmed_field_resolution import refuse_an_absent_confirmed_field
from .counterparty_establishment_ports import CounterpartyEstablishmentRepositoryProtocol
from .establishment_ladder import CounterpartyEstablishment, resolve_draft_counterparty_establishment
from .evidence_errors import PurchaseInvoiceEvidenceInputError
from .filer_establishment import FILER_POSTCODE_FACT_PATH, filer_territory_required, resolve_filer_territorial_scope
from .invoice_draft_records import FindingWords
from .preconditions import LedgerPreconditionCondition, ledger_no_recovery_verdict

if TYPE_CHECKING:
    from datetime import date

    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.user_profile.values import UserProfileRecord
    from .invoice_draft_records import InvoiceDraft

__all__ = ["ConfirmedEstablishment", "resolve_confirmed_establishment"]


class ConfirmedEstablishment(BaseModel):
    """Both parties' territories as one confirm resolved them, and what is still open.

    Attributes:
        counterparty: What the ladder settled about the counterparty, including
            the rung that settled it, any contradiction against a remembered
            fact, and the registration conflict that marks a foreign-registered
            entity operating establishedly in Spain. Carried whole rather than
            flattened to its scope: an auditor asking why a record says what it
            says needs the rung, and a caller told only the territory cannot
            distinguish an exhausted ladder from a conflicted one.
        filer_scope: The taxpayer's own territory, from their profile.
            ``None`` when the profile could not establish it, which is a setup
            gap surfaced as a review item rather than a value invented here.
        declared: The scopes in the form the criteria assembly consumes, each
            beside who established it, with the issuer and customer slots
            filled by the DIRECTION the operator settled rather than by the
            order the document printed its parties in.
        assembly: The criteria the rule table consumes, or every input that
            stopped them. Present whether or not the scopes resolved: the
            missing-input list is what tells an operator all their gaps at once.
        category: The IVA treatment this document resolves to, and what
            established it. The confirm path takes the persisted category from
            here and from nowhere else.
        review_items: The resolvable questions this document leaves open, in the
            review gate's own blocker shape so one surface reads them all.
    """

    model_config = STRICT_FROZEN_CONFIG

    counterparty: CounterpartyEstablishment
    filer_scope: IvaTerritorialScope | None = None
    declared: DeclaredFacts = DeclaredFacts()
    assembly: ClassificationAssembly = ClassificationAssembly()
    category: IvaCategoryResolution = IvaCategoryResolution(outcome=IvaCategoryOutcome.UNRESOLVED)
    review_items: tuple[ConfirmationBlocker, ...] = ()

    @property
    def resolved(self) -> bool:
        """Return whether the counterparty's territory was settled."""
        return self.counterparty.established


def _review_item(*, field: str | None, detail: str = "", words: FindingWords | None = None) -> ConfirmationBlocker:
    """Return one establishment question in the review gate's own shape.

    Built with the gate's own id derivation rather than a second one, so an
    item raised here addresses identically to one raised by a deterministic
    check and an operator cannot meet two id schemes for one class of question.
    """
    reason = ConfirmationBlockReason.UNDETERMINED_ESTABLISHMENT
    return ConfirmationBlocker(
        blocker_id=blocker_id(reason=reason, field=field, detail=detail, words=words),
        reason=reason,
        field=field,
        detail=detail,
        words=words,
    )


def confirm_establishment_filer_scope(
    profile_record: UserProfileRecord | None,
    *,
    effective_date: date | None,
    operation: PinnedAuthorityOperation,
    category_stated: bool,
) -> tuple[IvaTerritorialScope | None, ConfirmationBlocker | None]:
    """Resolve the filer's own territory, or surface why it could not be.

    The resolver refuses rather than defaulting, and refusing is right: an
    incomplete profile is a setup gap. Its typed refusal propagates unchanged so
    the shared boundary retains the failed condition, evidence, and closed
    outcome rather than recasting a profile precondition as document-review text.

    The refusal applies only where the territory is needed, which
    :func:`~application.ledger.filer_establishment.filer_territory_required`
    decides for this path and the hand-entry path alike: a confirm whose person
    stated the IVA category derives none, so a profile that cannot place the
    filer leaves the territory unresolved instead of refusing. A readable
    postcode is still resolved, so the derivation can corroborate or contradict
    the stated category.

    ``profile_record`` is a :class:`UserProfileRecord`.
    """
    if not filer_territory_required(category_stated=category_stated):
        if profile_record is None or effective_date is None:
            return None, None
        try:
            return (
                resolve_filer_territorial_scope(
                    profile_record=profile_record, effective_date=effective_date, operation=operation
                ),
                None,
            )
        except PurchaseInvoiceEvidenceInputError:
            return None, None
    if profile_record is None:
        return None, _review_item(
            field=FILER_POSTCODE_FACT_PATH,
            words=FindingWords.of(DraftFindingWording.FILER_PROFILE_UNRESOLVABLE, fact=FILER_POSTCODE_FACT_PATH),
        )
    if effective_date is None:
        # The territorial vocabulary is read on the operation's date; the missing
        # date is the gap the classification asks for.
        return None, None
    return (
        resolve_filer_territorial_scope(
            profile_record=profile_record, effective_date=effective_date, operation=operation
        ),
        None,
    )


def _counterparty_review_items(
    counterparty: CounterpartyEstablishment,
    *,
    tax_identifier: str | None,
    field: str,
) -> tuple[ConfirmationBlocker, ...]:
    """Return the questions the ladder's outcome leaves for a person.

    Three outcomes reach a person and they are different questions, so they are
    not folded into one item. A contradiction is an operator's remembered claim
    against this document's printed one; a registration conflict is the issuer's
    own two statements disagreeing, which is the characteristic face of a
    foreign-registered entity established in Spain; an exhausted ladder is
    nobody disagreeing with anybody and simply nothing having been said.
    """
    naming = tax_identifier or "the counterparty (no identifier was printed)"
    if counterparty.contradiction is not None:
        return (_review_item(field=field, detail=f"{naming}: {counterparty.contradiction.detail}"),)
    if counterparty.registration_conflict is not None:
        return (_review_item(field=field, detail=f"{naming}: {counterparty.registration_conflict.detail}"),)
    if counterparty.established:
        return ()
    words = (
        FindingWords.of(DraftFindingWording.UNIDENTIFIED_COUNTERPARTY_TERRITORY_UNKNOWN)
        if tax_identifier is None
        else FindingWords.of(DraftFindingWording.COUNTERPARTY_TERRITORY_UNKNOWN, tax_id=tax_identifier)
    )
    return (_review_item(field=field, words=words),)


def _resolved_supply_nature(
    *,
    supply_nature: SupplyNature | None,
    printed_citation: str | None,
    stated_category: DeclaredFact[IvaCategory] | None,
    transaction_date: date | None,
    authority: GovernedFactSource,
) -> DeclaredFact[SupplyNature] | None:
    """Resolve supply nature by operator, citation, then category authority.

    The citation catalogue is read on the transaction's date. With no date the
    document and category routes establish nothing: the missing date is already
    a recorded input of the classification, so the nature stays unresolved
    rather than being read on the date the program runs.
    """
    if supply_nature is not None:
        return DeclaredFact(value=supply_nature, source=ClassifierInputSource.OPERATOR_ASSERTION)
    if transaction_date is None:
        return None
    catalogue = registry_citation_catalogue(effective_date=transaction_date, authority=authority)
    derivation = derive_supply_nature_from_citation(printed_citation=printed_citation, catalogue=catalogue)
    if derivation.outcome is SupplyNatureDerivationOutcome.DERIVED and derivation.nature is not None:
        return DeclaredFact(value=derivation.nature, source=ClassifierInputSource.DOCUMENT_EVIDENCE)
    category_derivation = supply_nature_implied_by_category(
        None if stated_category is None else stated_category.value,
        catalogue=catalogue,
    )
    if category_derivation.outcome is not SupplyNatureDerivationOutcome.DERIVED:
        return None
    if category_derivation.nature is None:
        return None
    return DeclaredFact(value=category_derivation.nature, source=ClassifierInputSource.DOCUMENT_EVIDENCE)


def declared_facts(
    *,
    kind: InvoiceKind,
    counterparty: CounterpartyEstablishment,
    filer_scope: IvaTerritorialScope | None,
    stated_category: DeclaredFact[IvaCategory] | None,
    transaction_date: date | None,
    supply_nature: SupplyNature | None = None,
    printed_citation: str | None = None,
    filer_distance_sale_place: DistanceSalePlace | None = None,
    customer_tax_status: DeclaredFact[CustomerTaxStatus] | None = None,
    authority: GovernedFactSource,
) -> DeclaredFacts:
    """Place each resolved fact on the party it belongs to, by direction.

    The draft is pre-direction data and the criteria are not: they name an
    issuer and a customer. On a RECEIVED document the counterparty issued it, so
    the ladder's answer is the issuer's territory and the profile's is the
    customer's; ISSUED is the mirror. Filling both slots from one resolution --
    or filling them in the printed order -- would place every operation inside a
    single territory, which classifies as domestic whatever the document said.

    The stated category takes no side: it is a fact about the OPERATION rather
    than about either party, so it rides the same channel without a direction
    swap. The filer's distance-sale place rides only an ISSUED document: it
    says where the filer's own distance sales are located, and a document the
    filer received is never one of them.
    """
    counterparty_scope = counterparty.declared_fact
    counterparty_identification = (
        None
        if counterparty.identification_state is None
        else DeclaredFact(value=counterparty.identification_state, source=ClassifierInputSource.DOCUMENT_EVIDENCE)
    )
    filer = (
        None if filer_scope is None else DeclaredFact(value=filer_scope, source=ClassifierInputSource.PROFILE_AUTHORITY)
    )
    asserted_nature = _resolved_supply_nature(
        supply_nature=supply_nature,
        printed_citation=printed_citation,
        stated_category=stated_category,
        transaction_date=transaction_date,
        authority=authority,
    )
    if kind is InvoiceKind.RECEIVED:
        return DeclaredFacts(
            issuer_scope=counterparty_scope,
            customer_scope=filer,
            issuer_identification_state=counterparty_identification,
            stated_category=stated_category,
            supply_nature=asserted_nature,
        )
    return DeclaredFacts(
        issuer_scope=filer,
        customer_scope=counterparty_scope,
        customer_identification_state=counterparty_identification,
        customer_tax_status=customer_tax_status,
        distance_sale_place=(
            None
            if filer_distance_sale_place is None
            else DeclaredFact(value=filer_distance_sale_place, source=ClassifierInputSource.PROFILE_AUTHORITY)
        ),
        stated_category=stated_category,
        supply_nature=asserted_nature,
    )


def _contradiction_item(resolution: IvaCategoryResolution) -> tuple[ConfirmationBlocker, ...]:
    """Return the review item a self-contradicting IVA declaration raises.

    Carried under the shipped ``CONTRADICTED_REGIME`` reason rather than a new
    one: that reason already names "the document's stated regime and the tax it
    charged cannot both be true", which is exactly this conflict. Declaring a
    second reason for it would give an operator two id schemes for one class of
    question.

    **"Carried" is the honest verb, and it is not "surfaced".** Every item on
    :attr:`ConfirmedEstablishment.review_items` reaches no operator: no
    production caller reads that field, and the confirm command's payload is
    built from the invoice, the draft and the confirmation id alone. So the
    conflict is constructed, attached, and seen by nobody.

    That is why the CATEGORY is withheld as well as the item raised. The
    withholding is the half that currently has teeth -- a contradicted document
    reaches the record with no treatment, which the decomposition contract
    refuses out loud -- while the explanatory item waits for a surface to read
    it. Were the item the only consequence, a contradiction would be silent.
    """
    if resolution.outcome is not IvaCategoryOutcome.CONTRADICTED:
        return ()
    reason = ConfirmationBlockReason.CONTRADICTED_REGIME
    return (
        ConfirmationBlocker(
            blocker_id=blocker_id(reason=reason, field="iva_category", detail=resolution.note),
            reason=reason,
            field="iva_category",
            detail=resolution.note,
        ),
    )


def resolve_confirmed_establishment(
    *,
    bucket_id: str,
    legends: tuple[RegimeLegend, ...],
    operation: PinnedAuthorityOperation,
    draft: InvoiceDraft,
    kind: InvoiceKind,
    invoice_date: date | None = None,
    rate_tier: IvaRateKind | None = None,
    supply_nature: SupplyNature | None = None,
    operator_category: IvaCategory | None = None,
    dispatch_member_state: EUMemberState | None = None,
    distance_sale_to_consumer: bool = False,
    repository: CounterpartyEstablishmentRepositoryProtocol,
) -> ConfirmedEstablishment:
    """Resolve both parties' territories for one confirm, and classify the operation.

    The confirm path's single call into the establishment and classification
    apparatus.

    Args:
        bucket_id: Active profile bucket, for the ladder's confirmed-fact rung.
        legends: The dated registry declarations selected by the enclosing
            pinned authority operation. The same tuple is used by the ladder
            and the regime contradiction check; this function does not resolve
            a second vocabulary.
        operation: The caller-owned pinned authority operation retained for all
            establishment and classification catalogue lookups.
        draft: The pre-direction reading of the document being confirmed.
        kind: Which side of the invoice the filer is on, as the operator settled
            it at confirm. Never the reader's suggestion, and never inferred
            here: it decides which party the ladder is even asked about.
        invoice_date: The operator's date override, when they supplied one. It
            layers over the printed date exactly as it does on every other
            field, and it must reach HERE rather than only the writer: the tier
            a rate belonged to changes by statute, so classifying against the
            printed date while the record is dated otherwise answers about a
            rate the supply was never charged at.
        rate_tier: The tier the document's lines charged, resolved by the
            reading stage. Reaches the criteria as the axis rule ``R05``
            consults, which is what makes the rule table -- rather than a
            second copy of its mapping -- produce a domestic category.
        supply_nature: The operator's own statement of whether the supply is
            goods or services, when they have made one. It is demanded only on
            the branches where the law forks on it -- cross-border and reverse
            charge -- and only two sources are admitted for the axis: a
            printed statutory citation, which decides by law, and this
            assertion. It enters stamped as an OPERATOR assertion so the
            classifier's inputs stay facts about who established them; a
            document citing art. 69 and an operator saying "services" are
            different kinds of claim and must not arrive looking alike.
        dispatch_member_state: The Member State the goods were dispatched from,
            as the person stated it at confirm. A fact of the sale rather than of
            either party, and the only fact that settles where an intra-community
            distance sale starts: a sale dispatched from another Member State is
            located at destination whatever the seller's art. 73 position.
        distance_sale_to_consumer: The operator attests that the issued document
            records an intra-EU distance sale of goods to a consumer.
        operator_category: The IVA category the person stated at confirm, when
            they stated one. It replaces the derived category on the record, so
            the filer's territory is not demanded for a derivation nobody uses.
        repository: Injected counterparty-fact store.

    Returns:
        :class:`ConfirmedEstablishment`: both territories where they resolved,
        the criteria or the inputs that stopped them, the resolved IVA category,
        and every question left for a person.
    """
    # Call-time imports: the side selector and the refusal type live in the
    # draft module, which imports this one's neighbours; the workflow reach is
    # deferred for the same reason the confirm path defers its own.
    from ..wizard.status import WizardStatusError, load_active_taxpayer_profile
    from ..workflow.persistence import workflow_state_repository
    from .evidence_draft import counterparty_draft_side

    if distance_sale_to_consumer and (
        kind is not InvoiceKind.ISSUED or supply_nature is SupplyNature.SERVICES or operator_category is not None
    ):
        raise InvoiceValidationError(
            "distance_sale_to_consumer requires an issued supply of goods with a derived IVA category",
            context={"fields": ("distance_sale_to_consumer", "kind", "supply_nature", "iva_category")},
        )
    counterparty = resolve_draft_counterparty_establishment(
        bucket_id=bucket_id,
        legends=legends,
        operation=operation,
        draft=draft,
        kind=kind,
        repository=repository,
        use_charged_rates=not distance_sale_to_consumer,
    )

    state = workflow_state_repository().load()
    transaction_date = invoice_date if invoice_date is not None else parse_iso8601_date(draft.invoice_date)
    filer_scope, filer_item = confirm_establishment_filer_scope(
        state.active_profile_record(operation=operation),
        effective_date=transaction_date,
        operation=operation,
        category_stated=operator_category is not None,
    )
    try:
        profile = load_active_taxpayer_profile(state, operation=operation, schema=operation.profile_schema())
    except WizardStatusError:
        profile = None

    declared = _confirmed_declared_facts(
        operation,
        draft,
        kind,
        counterparty,
        filer_scope,
        SupplyNature.GOODS if distance_sale_to_consumer else supply_nature,
        transaction_date,
        filer_distance_sale_place(
            state.active_profile_record(operation=operation),
            on=transaction_date,
            dispatch_member_state=dispatch_member_state,
            operation=operation,
        ),
        distance_sale_to_consumer=distance_sale_to_consumer,
    )
    assembly = assemble_classification_criteria(
        operation=operation,
        # The operator's override layers over the printed date, parsed through
        # the shipped date authority and never re-read here. An unparseable date
        # with no override is an ordinary outcome of reading a page, so it
        # arrives as ``None`` and the assembly reports it as a missing input
        # beside the others rather than aborting the confirm.
        transaction_date=transaction_date,
        direction=kind,
        inputs=collect_classifier_inputs(draft, operation=operation, profile=profile),
        declared=declared,
        rate_tier=rate_tier,
        # No printed country, postal code or identifier is handed through. Both
        # parties have already been resolved by the authority that owns them,
        # and the assembly's own derivation would answer the same questions a
        # second time -- reaching exactly the values the ladder refused.
    )
    if distance_sale_to_consumer:
        _require_consumer_distance_sale_classification(assembly, operation=operation)
    side = counterparty_draft_side(draft, kind=kind)
    category = resolve_ingestion_iva_category(
        assembly,
        operation=operation,
        declared=declared,
        rate_tier=rate_tier,
        # The counterparty's own STATED code, classified by the shipped status
        # axis rather than re-derived. It spares a declared relief whose
        # establishment failed on OUR closed vocabulary rather than on the
        # document -- a well-formed code naming a jurisdiction the vocabulary
        # does not list is our gap, and refusing a real export over it is the
        # false positive that trains an operator to stop reading refusals.
        #
        # Asked of the record's own token, never of the resolved alpha-2 beside
        # it, and the sparing is unreachable from the other field. The resolved
        # field is populated only where the vocabulary PLACED the token, so it
        # is empty for exactly the codes this exemption exists for: reading it
        # would give the classifier `None` for `TH` and `THA` alike, the same
        # answer a document with no address block gives. The record token also
        # carries the alpha-3 spelling Facturae states, which the printed-value
        # status axis declines to judge at all.
        counterparty_country_status=record_country_code_status(side.stated_country_token, operation=operation),
        # Which party the counterparty IS, so the catalogue-gap exemption
        # forgives that party's residency and no other. The operator settled
        # this direction; it is never the reader's suggestion.
        direction=kind,
    )
    if distance_sale_to_consumer and category.category is None:
        raise InvoiceValidationError(category.note or "the IVA category of the stated distance sale is unresolved")
    items = _counterparty_review_items(counterparty, tax_identifier=side.tax_id, field=side.tax_id_field)
    if filer_item is not None:
        items = (*items, filer_item)
    items = (*items, *_contradiction_item(category))

    return ConfirmedEstablishment(
        counterparty=counterparty,
        filer_scope=filer_scope,
        declared=declared,
        assembly=assembly,
        category=category,
        review_items=items,
    )


def _require_consumer_distance_sale_classification(
    assembly: ClassificationAssembly, *, operation: PinnedAuthorityOperation
) -> None:
    """Keep a stated distance sale out of the catalogue until its IVA place is settled."""
    if assembly.missing:
        gap = assembly.missing[0]
        on = assembly.transaction_date
        if gap.field != "distance_sale_place" or on is None:
            refuse_an_absent_confirmed_field(field=gap.field)
        raise PurchaseInvoiceEvidenceInputError(
            f"{gap.reason} {gap.settled_by}",
            translated_message="ledger.classification.distance_sale_place.reason",
            context={"threshold": format_decimal(distance_sales_threshold(on=on, operation=operation), normalize=True)},
            precondition_verdict=ledger_no_recovery_verdict(
                LedgerPreconditionCondition.EVIDENCE_REQUIRED_FIELD_AVAILABLE,
                facts={"required_field_available": False, "required_field": gap.field},
            ),
        )
    criteria = assembly.criteria
    if criteria is None:
        raise InvoiceValidationError("the classification criteria of the stated distance sale are unavailable")
    on = criteria.transaction_date
    if criteria.issuer_residency != territorial_scope_alias(
        "mainland", effective_date=on, operation=operation
    ) or criteria.customer_residency != territorial_scope_alias("eu_member", effective_date=on, operation=operation):
        raise InvoiceValidationError(
            "distance_sale_to_consumer requires a seller in the Spanish IVA territory and a consumer "
            "in another Member State",
            context={"fields": ("issuer_residency", "customer_residency")},
        )


def _confirmed_declared_facts(
    operation: PinnedAuthorityOperation,
    draft: InvoiceDraft,
    kind: InvoiceKind,
    counterparty: CounterpartyEstablishment,
    filer_scope: IvaTerritorialScope | None,
    supply_nature: SupplyNature | None,
    transaction_date: date | None,
    distance_sale: DistanceSalePlace | None,
    *,
    distance_sale_to_consumer: bool,
) -> DeclaredFacts:
    return declared_facts(
        kind=kind,
        transaction_date=transaction_date,
        counterparty=counterparty,
        filer_scope=filer_scope,
        filer_distance_sale_place=distance_sale,
        customer_tax_status=(
            DeclaredFact(
                value=customer_tax_status_alias("b2c_consumer", effective_date=transaction_date, operation=operation),
                source=ClassifierInputSource.OPERATOR_ASSERTION,
            )
            if distance_sale_to_consumer and transaction_date is not None
            else None
        ),
        # Read through the classification authority, never minted beside the
        # document reader: what a tax-category token means about the operation
        # is a classification question, and a reader answering it was a second
        # authority working from weaker evidence than the rule table.
        stated_category=(
            None
            if transaction_date is None
            else declared_category_from_document_record(
                draft.iva_category, effective_date=transaction_date, operation=operation
            )
        ),
        supply_nature=supply_nature,
        # The mention the reader already recovers, handed to the citation axis.
        # Both readers carry it -- the structured path reads it exactly from the
        # record, the model path transcribes it -- so wiring it here reaches
        # every lane.
        printed_citation=draft.regime_legend,
        authority=operation,
    )


_DISTANCE_SALES_THRESHOLD_EXCEEDED_PATH = "iva.distance_sales_art_73_threshold_exceeded"
_DISTANCE_SALES_DESTINATION_OPTION_PATH = "iva.distance_sales_art_73_destination_option"


def filer_distance_sale_place(
    record: UserProfileRecord | None,
    *,
    on: date | None,
    dispatch_member_state: EUMemberState | None,
    operation: PinnedAuthorityOperation,
) -> DistanceSalePlace | None:
    """Place the filer's distance sale on ``on`` from its dispatch state and its dated LIVA art. 73 profile facts.

    ``None`` whenever a fact the answer needs is unstated, which the assembly
    then reports as a missing input naming the facts.

    The facts are read from ``record``, the filer's :class:`UserProfileRecord`.
    """
    if on is None:
        return None
    dispatched_from_spain = (
        None
        if dispatch_member_state is None
        else confirmed_dispatch_member_state(dispatch_member_state, on=on, operation=operation)
        == spanish_eu_member_state(effective_date=on, authority=operation)
    )
    if record is None:
        return distance_sale_place(
            dispatched_from_spain=dispatched_from_spain, threshold_exceeded=None, destination_option=None
        )
    from ..user_profile.projections import record_to_path_values

    values = record_to_path_values(record, as_of=on)
    return distance_sale_place(
        dispatched_from_spain=dispatched_from_spain,
        threshold_exceeded=_stated_bool(values.get(_DISTANCE_SALES_THRESHOLD_EXCEEDED_PATH)),
        destination_option=_stated_bool(values.get(_DISTANCE_SALES_DESTINATION_OPTION_PATH)),
    )


def confirmed_dispatch_member_state(
    value: object,
    *,
    on: date | None,
    operation: PinnedAuthorityOperation,
) -> EUMemberState:
    """Admit an operator's dispatch without reporting bad input as broken authority."""
    from ...domain.calculations.registry.errors import RegistryValidationError
    from ...domain.calculations.registry.eu_member_state_catalogue import resolve_eu_member_state_catalogue

    catalogue = resolve_eu_member_state_catalogue(effective_date=on, authority=operation)
    try:
        return catalogue.require(value)
    except RegistryValidationError as error:
        raise InvoiceValidationError(
            "dispatch_member_state must name a declared EU Member State",
            context={"fields": ("dispatch_member_state",)},
        ) from error


def _stated_bool(value: str | None) -> bool | None:
    if value == "true":
        return True
    if value == "false":
        return False
    return None
