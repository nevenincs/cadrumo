"""What the invoice ledger answers about each payer fact, kept encrypted with the invoices.

A payer fact the registry declares answered by a modelo's declared-record count
(a :class:`~cadrumo.domain.calculations.registry.applicability_payer_facts.PayerFactLedgerSource`)
is decided from that modelo's own resolution of the invoice catalogue. The
answer a calendar needs from a resolution is small: the declared-record count,
whether the resolver raised a diagnostic, whether it observed any operation,
or that the source modelo refused the profile. :class:`PayerFactAnswer` holds
exactly that, and :func:`derivation_of` turns it into the three-state
derivation. The live read and the stored answers go through the same two
functions, so an answer read back decides a fact exactly as the resolution it
was taken from.

:class:`StoredPayerFactAnswers` keeps every supported filing year's answers
with what they were computed from: the authority's logical generation, a
digest of the profile record and the invoice store's revision. Each is the
state the answers were actually computed from, so answers stored after any of
them moved are never current: a reader uses them only while all three match,
and otherwise resolves live and asks for a refresh. No ledger-derived value is
kept anywhere but inside the encrypted object.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from ...core.hashing import content_hash_hex
from ...core.logging import get_logger
from ...core.period import Period
from ...domain.calculations.registry.applicability_models import LedgerPayerFactDerivation
from ...domain.calculations.registry.applicability_payer_facts import (
    PayerFactLedgerSource,
    PayerFactProjection,
    resolve_payer_fact_catalogue,
)
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.ids import BindingId
from ...domain.deadlines.errors import ProfileError
from ..aggregation.source_mesh import CalculationSourceContext, CalculationSourceResolution
from ..invoices.source_resolver import InvoiceCatalogueSourceResolver
from ..invoices.source_resolver_ports import InvoiceSourceResolverPorts
from ..modelo.work_profile import ModeloWorkProfile

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ...domain.user_profile.values import UserProfileRecord

_LOGGER = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class PayerFactAnswer:
    """What one source modelo's resolution of a filing year shows about a payer fact.

    Attributes:
        record_count: The declared-record count the source binding resolved
            to; ``None`` when the resolution gave the binding no value.
        diagnosed: Whether the resolution reported any diagnostic, meaning an
            operation was withheld or could not be classified.
        observed: Whether the resolution observed at least one operation.
        profile_refused: Whether the source modelo refused the profile, which
            leaves the ledger's answer unknown.
    """

    record_count: Decimal | None
    diagnosed: bool
    observed: bool
    profile_refused: bool = False


PROFILE_REFUSED: Final = PayerFactAnswer(record_count=None, diagnosed=False, observed=False, profile_refused=True)


@dataclass(frozen=True, slots=True)
class StoredPayerFactAnswers:
    """Every supported filing year's payer-fact answers and what they were computed from.

    Attributes:
        logical_generation: The authority's logical generation.
        profile_digest: :func:`profile_answer_digest` of the profile record.
        invoice_revision: The invoice store's revision the catalogue was read at.
        years: The answers per filing year, by payer fact token; a fact whose
            source modelo does not admit a year is absent from it.
    """

    logical_generation: str
    profile_digest: str
    invoice_revision: str
    years: Mapping[int, Mapping[str, PayerFactAnswer]]


class PayerFactAnswerStore(Protocol):
    """The encrypted custody of one profile's stored payer-fact answers."""

    def read(self) -> StoredPayerFactAnswers | None:
        """Return the stored answers, or ``None`` when none are stored."""
        ...

    def store(self, answers: StoredPayerFactAnswers) -> None:
        """Replace the stored answers with ``answers``."""
        ...


@runtime_checkable
class RevisionedInvoiceCatalogue(Protocol):
    """The invoice store's revision and a catalogue read consistent with one."""

    def load_revision(self) -> str:
        """Return the store's revision without decrypting any invoice."""
        ...

    def load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[InvoiceCatalogue, str]:
        """Return the catalogue and the revision it was read at."""
        ...


def profile_answer_digest(record: UserProfileRecord) -> str:
    """Return the digest naming the profile record answers were computed with; any change of it changes this.

    ``record`` is the :class:`~cadrumo.domain.user_profile.values.UserProfileRecord` the answers are computed with.
    """
    return content_hash_hex(record.model_dump(mode="json"))


def answer_of_resolution(
    resolution: CalculationSourceResolution, *, record_count_binding: BindingId
) -> PayerFactAnswer:
    """Return what ``resolution`` shows about a fact answered by ``record_count_binding``."""
    return PayerFactAnswer(
        record_count=resolution.binding_values.get(record_count_binding),
        diagnosed=bool(resolution.diagnostics),
        observed=bool(resolution.provenance),
    )


def derivation_of(answer: PayerFactAnswer, *, year_ended: bool) -> LedgerPayerFactDerivation:
    """Read a payer fact off one source modelo's answer for a filing year.

    A count above zero is a derived yes on the observed operations alone: a
    record the resolver had to withhold cannot remove an observed record
    except through a rectifying invoice, and a mistaken yes surfaces as a
    visible disagreement rather than a silent suppression. A zero count is a
    derived no only when the ledger is complete for the year: the year has
    ended, the resolver observed at least one operation and reported no
    diagnostic, since a diagnostic means an operation was withheld or could
    not be classified. Anything else, a refused profile included, is unknown.
    """
    count = answer.record_count
    if answer.profile_refused or count is None:
        return LedgerPayerFactDerivation.UNKNOWN
    if count > 0:
        return LedgerPayerFactDerivation.DERIVED_YES
    if not year_ended or answer.diagnosed or not answer.observed:
        return LedgerPayerFactDerivation.UNKNOWN
    return LedgerPayerFactDerivation.DERIVED_NO


def ledger_source_answer(
    fact: PayerFactProjection,
    source: PayerFactLedgerSource,
    resolver: InvoiceCatalogueSourceResolver,
    *,
    bucket_id: str,
    filing_year: int,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile | None,
) -> PayerFactAnswer | None:
    """Resolve a fact's source modelo for one year; ``None`` outside that modelo's supported years.

    Raises:
        RegistryValidationError: The source modelo's revision for the year does
            not declare the source's record-count binding.
    """
    support = operation.supported_filing_years()
    if not support.admits_filing_year(filing_year):
        return None
    revision = operation.revision_for_context(source.modelo, filing_year=filing_year, period=source.period)
    if all(binding.id != source.record_count_binding for binding in revision.bindings):
        raise RegistryValidationError(
            f"payer fact {fact.token!r} ledger source names binding {source.record_count_binding!r}, which "
            f"modelo {source.modelo.value!r} revision {revision.id!r} does not declare",
        )
    try:
        resolution = resolver.resolve(
            validate_governed_model(
                CalculationSourceContext(
                    bucket_id=bucket_id,
                    modelo=source.modelo.value,
                    filing_year=filing_year,
                    period=Period.from_year_and_code(filing_year, source.period),
                    revision=revision,
                    profile=profile,
                    operation=operation,
                ),
                authority=operation,
            ),
        )
    except ProfileError:
        # The source modelo's own calculation will not read a profile that leaves
        # a question it depends on unanswered, so the ledger shows nothing yet; the
        # profile answer still decides the fact, and the read names the question.
        _LOGGER.info(
            "ledger payer fact left unknown: its source modelo refuses the profile",
            extra={"payer_fact": fact.token, "modelo": source.modelo.value, "filing_year": filing_year},
        )
        return PROFILE_REFUSED
    return answer_of_resolution(resolution, record_count_binding=source.record_count_binding)


def ledger_answers_for_year(
    filing_year: int,
    *,
    bucket_id: str,
    invoice_source_ports: InvoiceSourceResolverPorts,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile,
) -> dict[str, PayerFactAnswer]:
    """Resolve every payer fact the year's catalogue answers from a ledger source, by token.

    A year outside the registry's supported filing years, or outside a source
    modelo's, gives no answer for it.
    """
    answers: dict[str, PayerFactAnswer] = {}
    if not operation.supported_filing_years().admits_filing_year(filing_year):
        return answers
    resolver = InvoiceCatalogueSourceResolver(ports=invoice_source_ports)
    with validating_governed_facts(operation):
        for fact in resolve_payer_fact_catalogue(effective_date=date(filing_year, 12, 31), authority=operation):
            source = fact.ledger_source
            if fact.records_source is not None or source is None:
                continue
            answer = ledger_source_answer(
                fact,
                source,
                resolver,
                bucket_id=bucket_id,
                filing_year=filing_year,
                operation=operation,
                profile=profile,
            )
            if answer is not None:
                answers[fact.token] = answer
    return answers


def compute_payer_fact_answers(
    invoice_source_ports: InvoiceSourceResolverPorts,
    *,
    invoice_revision: str,
    record: UserProfileRecord,
    operation: PinnedAuthorityOperation,
) -> StoredPayerFactAnswers:
    """Resolve every supported filing year's payer-fact answers from the catalogue read at ``invoice_revision``.

    ``record`` is the :class:`~cadrumo.domain.user_profile.values.UserProfileRecord` the answers are computed with, and
    the catalogue is the :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue` read at ``invoice_revision``.
    """
    profile = ModeloWorkProfile(record=record, profile_decode_context=operation.profile_decode_context())
    return StoredPayerFactAnswers(
        logical_generation=operation.generation.logical_generation,
        profile_digest=profile_answer_digest(record),
        invoice_revision=invoice_revision,
        years={
            filing_year: ledger_answers_for_year(
                filing_year,
                bucket_id=record.profile_id,
                invoice_source_ports=invoice_source_ports,
                operation=operation,
                profile=profile,
            )
            for filing_year in operation.supported_filing_years().years
        },
    )


def stale_reason(
    stored: StoredPayerFactAnswers | None,
    *,
    operation: PinnedAuthorityOperation,
    record: UserProfileRecord,
    invoice_revision: str,
) -> str | None:
    """Say why ``stored`` cannot answer for the current state, or ``None`` when it can.

    ``record`` is the current :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    if stored is None:
        return "none stored"
    if stored.invoice_revision != invoice_revision:
        return "the invoices changed since"
    if stored.logical_generation != operation.generation.logical_generation:
        return "another authority generation"
    if stored.profile_digest != profile_answer_digest(record):
        return "the profile changed since"
    return None


def current_payer_fact_answers(
    store: PayerFactAnswerStore,
    *,
    operation: PinnedAuthorityOperation,
    record: UserProfileRecord,
    invoice_revision: str,
) -> StoredPayerFactAnswers | None:
    """Return the stored answers when they answer for exactly this state, else ``None``, logging why.

    ``record`` is the current :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    stored = store.read()
    reason = stale_reason(stored, operation=operation, record=record, invoice_revision=invoice_revision)
    if reason is None:
        return stored
    _LOGGER.info("payer facts read from the invoices: their stored answers are not current", extra={"reason": reason})
    return None


def refresh_payer_fact_answers(
    *,
    store: PayerFactAnswerStore,
    invoices: RevisionedInvoiceCatalogue,
    load_record: Callable[[], UserProfileRecord],
    operation: PinnedAuthorityOperation,
    going_on: Callable[[], bool] = lambda: True,
) -> bool:
    """Compute and store the answers for the store's current state; return whether anything was stored.

    Nothing is computed when the stored answers are already current, or when
    ``going_on`` says to stop. The answers carry the revision, profile and
    generation they were computed from, so answers stored after a later write
    simply read as not current.

    ``load_record`` reads the current :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    from .applicability_evidence import loaded_invoice_source_ports

    record = load_record()
    if (
        stale_reason(store.read(), operation=operation, record=record, invoice_revision=invoices.load_revision())
        is None
    ):
        return False
    if not going_on():
        return False
    catalogue, revision = invoices.load_revisioned(operation=operation)
    if not going_on():
        return False
    answers = compute_payer_fact_answers(
        loaded_invoice_source_ports(catalogue), invoice_revision=revision, record=record, operation=operation
    )
    store.store(answers)
    _LOGGER.info("payer fact answers stored", extra={"filing_years": len(answers.years)})
    return True


__all__ = [
    "PROFILE_REFUSED",
    "PayerFactAnswer",
    "PayerFactAnswerStore",
    "RevisionedInvoiceCatalogue",
    "StoredPayerFactAnswers",
    "answer_of_resolution",
    "compute_payer_fact_answers",
    "current_payer_fact_answers",
    "derivation_of",
    "ledger_answers_for_year",
    "ledger_source_answer",
    "profile_answer_digest",
    "refresh_payer_fact_answers",
    "stale_reason",
]
