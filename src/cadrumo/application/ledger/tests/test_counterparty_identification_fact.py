"""The counterparty row remembers an IVA identification, once, for every document.

Ley 37/1992 art. 25 exempts an intra-community supply on the acquirer's IVA
IDENTIFICATION in another Member State. That is a stable fact about an entity,
not about a page, so asking it per document would put the same question to the
operator on every invoice and every manual row for the same counterparty.

It joins the row that already remembers where the counterparty is ESTABLISHED,
which is a different fact: arts. 69-70 govern the place, art. 25 the
registration, and the two diverge in real trade. Both live on one record so one
operator interaction settles both, and neither is ever read for the other.

The write rules are asymmetric between the axes in exactly one respect, and it
is not a softening: an identification arriving where none is stored ANSWERS a
second question rather than replacing an answer, so it is written through. A
DIFFERENT one refuses like any other contradiction, and a call supplying none
leaves a stored answer standing -- ``None`` is an unasked question, and reading
it as an answer would let a note correction silently withdraw the registration.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.iva.classification import resolve_iva_classification_catalogue
from ....domain.iva.schema import EUMemberState, IvaTerritorialScope
from ..counterparty_establishment import (
    CounterpartyEstablishmentConflictError,
    forget_confirmed_counterparty_facts,
    record_confirmed_counterparty_facts,
    resolve_confirmed_counterparty_facts,
)
from ..counterparty_establishment_ports import CounterpartyEstablishmentRepositoryProtocol
from .counterparty_establishment_support import InMemoryCounterpartyEstablishmentRepository

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "36363636-3636-4636-8636-363636363636"
_ASSERTED_AT = datetime(2026, 4, 17, 11, 5, tzinfo=UTC)
_CIF = "B00015016"
_DEFAULT_SCOPE = IvaTerritorialScope.from_registry("es_mainland")


@pytest.fixture
def repository() -> CounterpartyEstablishmentRepositoryProtocol:
    """Return a fresh inward capability for each policy test."""
    return InMemoryCounterpartyEstablishmentRepository()


def _confirm(
    repository: CounterpartyEstablishmentRepositoryProtocol,
    *,
    operation: PinnedAuthorityOperation,
    scope: IvaTerritorialScope = _DEFAULT_SCOPE,
    identification_state: EUMemberState | None = None,
    note: str = "",
):
    return record_confirmed_counterparty_facts(
        bucket_id=_BUCKET_ID,
        tax_identifier=_CIF,
        territorial_scope=scope,
        asserted_by="operator@example.test",
        identification_state=identification_state,
        note=note,
        asserted_at=_ASSERTED_AT,
        repository=repository,
        operation=operation,
    )


def _resolve(repository: CounterpartyEstablishmentRepositoryProtocol, *, operation: PinnedAuthorityOperation):
    return resolve_confirmed_counterparty_facts(
        bucket_id=_BUCKET_ID,
        tax_identifier=_CIF,
        repository=repository,
        operation=operation,
    )


def test_one_answer_serves_every_later_read(
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    """The row's whole justification: asked once, answered for every document after.

    The establishment is Spanish and the identification German -- the divergent
    pair art. 25 turns on, and the case a single-axis row could not hold at all.
    """
    _confirm(
        repository,
        operation=operation,
        scope=IvaTerritorialScope.from_registry("es_mainland"),
        identification_state=EUMemberState.from_registry("de"),
    )

    for _ in range(3):
        resolution = _resolve(repository, operation=operation)
        assert resolution.identification is not None
        assert resolution.identification.value == EUMemberState.from_registry("de")
        assert resolution.fact is not None
        assert resolution.fact.value == IvaTerritorialScope.from_registry("es_mainland")


def test_an_unanswered_identification_resolves_to_nothing(
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    """Absence is absence: a confirmed TERRITORY never supplies a registration.

    The territory here is a perfectly good non-Spanish one. A row that read it
    across would hand back an identification the operator never gave, which is
    the substitution the whole axis exists to prevent.
    """
    _confirm(repository, operation=operation, scope=IvaTerritorialScope.from_registry("eu_member"))

    resolution = _resolve(repository, operation=operation)
    assert resolution.fact is not None
    assert resolution.identification is None


def test_no_territory_ever_produces_an_identification(*, operation: PinnedAuthorityOperation) -> None:
    """Sweep every registry-projected territory, not just a convenient one.

    A cross-reading would most plausibly be written for one territory -- the EU
    member case -- so checking that case alone could pass while another leaked.
    """
    for scope in resolve_iva_classification_catalogue(_ON_DATE, operation=operation).territorial_scopes:
        # A confirmed territory cannot be replaced in place, so each territory
        # is confirmed against its own store.
        repository = InMemoryCounterpartyEstablishmentRepository()
        _confirm(repository, operation=operation, scope=scope)
        assert _resolve(repository, operation=operation).identification is None


def test_answering_the_identification_later_is_an_addition_not_a_conflict(
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    """A second question answered later must not read as overwriting the first.

    The operator confirms the territory from the document in front of them and
    learns the registration afterwards. Refusing that would force a withdraw
    plus a re-confirm to record a fact that contradicts nothing.
    """
    first = _confirm(repository, operation=operation, scope=IvaTerritorialScope.from_registry("es_mainland"))
    assert first.identification_state is None

    second = _confirm(
        repository,
        operation=operation,
        scope=IvaTerritorialScope.from_registry("es_mainland"),
        identification_state=EUMemberState.from_registry("de"),
    )

    assert second.identification_state == EUMemberState.from_registry("de")
    # The original attribution survives: answering a further question is not a
    # fresh confirmation of the first one.
    assert second.asserted_at == first.asserted_at
    assert _resolve(repository, operation=operation).identification is not None


def test_a_different_identification_refuses_and_names_both_values(
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    """Replacing a confirmed registration takes the withdraw path, like a territory."""
    _confirm(repository, operation=operation, identification_state=EUMemberState.from_registry("de"))

    with pytest.raises(CounterpartyEstablishmentConflictError) as raised:
        _confirm(repository, operation=operation, identification_state=EUMemberState.from_registry("fr"))

    context = raised.value.context or {}
    assert context["confirmed_identification_state"] == EUMemberState.from_registry("de").value
    assert context["asserted_identification_state"] == EUMemberState.from_registry("fr").value
    # The stored answer is untouched by the refused call.
    resolved = _resolve(repository, operation=operation).identification
    assert resolved is not None
    assert resolved.value == EUMemberState.from_registry("de")


def test_a_retry_omitting_the_identification_does_not_withdraw_it(
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    """The silent-erasure case, which is the one that would move money.

    A caller correcting only the note supplies no identification. Treating that
    ``None`` as "identified nowhere" would drop the registration and turn every
    later intra-community supply for this counterparty into a refusal -- an
    over-declaration nobody asked for and nothing would report.
    """
    _confirm(repository, operation=operation, identification_state=EUMemberState.from_registry("de"))

    _confirm(repository, operation=operation, note="corrected the reference on the confirmation call")

    resolved = _resolve(repository, operation=operation).identification
    assert resolved is not None
    assert resolved.value == EUMemberState.from_registry("de")


def test_withdrawing_removes_both_axes_together(
    repository: CounterpartyEstablishmentRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    """Withdrawal is about the entity, so it cannot leave half a record standing."""
    _confirm(repository, operation=operation, identification_state=EUMemberState.from_registry("de"))

    assert forget_confirmed_counterparty_facts(
        bucket_id=_BUCKET_ID,
        tax_identifier=_CIF,
        repository=repository,
        operation=operation,
    )

    resolution = _resolve(repository, operation=operation)
    assert resolution.fact is None
    assert resolution.identification is None
