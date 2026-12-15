"""Declaring, listing and removing Modelo 360 solicitudes through the operation's own action logic.

The registers are held in memory behind the same protocols the worker binds;
every account number is a synthetic published example.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import Context
from typing import get_args
from uuid import UUID

import pydantic
import pytest

from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability

from ....core.filing_year import FOUR_DIGIT_YEAR_FIRST, FOUR_DIGIT_YEAR_LAST
from ....core.operations import OperationFrontendProjection, profile_operation_subject
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.form_codes import resolve_form_codes
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.own_accounts import (
    OwnAccountHolding,
    OwnAccountRegister,
    OwnBankAccountDetails,
)
from ...filing.producer_snapshot_m360 import (
    M360AmbitoEstablecimiento,
    M360CausaPresentacion,
    M360NivelCalidadDatos,
    M360TitularEnCalidadDe,
    Modelo360CuentaTitularFacts,
    Modelo360EstablecimientoFacts,
    Modelo360OwnAccountChoice,
    Modelo360ProfileFacts,
    Modelo360RepresentanteFacts,
    Modelo360SolicitanteFacts,
    Modelo360SolicitudEntry,
    Modelo360SolicitudFacts,
    Modelo360SolicitudRegister,
)
from ...ledger.own_account_ports import OwnAccountRepositoryProtocol
from ...operations.access_resolution import (
    OperationAccessContext,
    ResolvedOperationAccess,
    resolve_operation_access,
)
from ...operations.models import OperationRequest
from ...operations.registry import OperationRegistry
from ..m360_solicitud_input import Modelo360ProfileInput
from ..m360_solicitud_operation import (
    Modelo360RepresentanteAccountInput,
    Modelo360SolicitudAction,
    Modelo360SolicitudRefusedError,
    Modelo360SolicitudRepositoryProtocol,
    Modelo360SolicitudRequest,
    apply_solicitud_request,
    build_modelo_360_solicitud_definition,
    build_modelo_360_solicitud_registration,
    solicitud_period,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_DESTINATION = UUID("5aa00000-0000-4000-8000-0000000000ab")
_ES_IBAN = "ES9121000418450200051332"
_DE_IBAN = "DE89370400440532013000"


class _Solicitudes:
    def __init__(self) -> None:
        self.register = Modelo360SolicitudRegister()

    def load(self, *, authority: GovernedFactSource) -> Modelo360SolicitudRegister:
        del authority
        return self.register

    def declare(self, entry: Modelo360SolicitudEntry, *, authority: GovernedFactSource) -> Modelo360SolicitudRegister:
        del authority
        self.register = self.register.with_entry(entry)
        return self.register

    def remove(self, period: Period, *, authority: GovernedFactSource) -> Modelo360SolicitudRegister:
        del authority
        self.register = Modelo360SolicitudRegister(
            entries=tuple(entry for entry in self.register.entries if entry.period != period)
        )
        return self.register


def _own_accounts(*, bic: str = "CAIXESBBXXX", closed: bool = False) -> Callable[[], OwnAccountRegister]:
    register = OwnAccountRegister().with_new_account(
        OwnBankAccountDetails(label="nómina", holding=OwnAccountHolding.TITULAR, iban=_ES_IBAN, swift_bic=bic)
    )
    if closed:
        from datetime import date

        register = register.with_closed_account("acc-01", date(_YEAR, 6, 30))
    return lambda: register


def _facts(holder: M360TitularEnCalidadDe) -> Modelo360ProfileInput:
    representante = (
        Modelo360RepresentanteFacts(tax_id="00000000T", full_name="ASESORES PRUEBA SL")
        if holder is M360TitularEnCalidadDe.REPRESENTANTE
        else None
    )
    facts = Modelo360ProfileFacts(
        solicitud=Modelo360SolicitudFacts(
            nivel_calidad_datos=M360NivelCalidadDatos.MAXIMA,
            pais_destino="FR",
            causa_presentacion=M360CausaPresentacion.INICIAL,
        ),
        solicitante=Modelo360SolicitanteFacts(
            email="solicitante@example.es",
            establecimiento=Modelo360EstablecimientoFacts(ambito=M360AmbitoEstablecimiento.TERRITORIO_COMUN),
        ),
        representante=representante,
        cuenta=Modelo360CuentaTitularFacts(titular_nombre="TITULAR PRUEBA", titular_en_calidad_de=holder, divisa="EUR"),
    )
    return Modelo360ProfileInput.model_validate(facts.model_dump())


def _declare_own(year: int = _YEAR) -> Modelo360SolicitudRequest:
    return Modelo360SolicitudRequest(
        profile_id=_PROFILE,
        action="declare",
        filing_year=year,
        facts=_facts(M360TitularEnCalidadDe.SOLICITANTE),
        own_account_id="acc-01",
    )


def test_the_public_request_parses_and_composes_without_an_authority_scope() -> None:
    encoded = _declare_own().model_dump_json()

    def unscoped() -> Modelo360SolicitudRequest:
        definition = build_modelo_360_solicitud_definition(_unused_solicitudes, _unused_own_accounts)
        build_modelo_360_solicitud_registration(definition)
        return Modelo360SolicitudRequest.model_validate_json(encoded)

    assert Context().run(unscoped).model_dump_json() == encoded


def test_a_solicitante_solicitud_references_its_own_account_and_lists_masked(
    operation: PinnedAuthorityOperation,
) -> None:
    solicitudes = _Solicitudes()

    declared = apply_solicitud_request(
        _declare_own(), repository=solicitudes, own_accounts=_own_accounts(), authority=operation
    )

    assert declared.changed is True
    entry = solicitudes.register.entry_for(solicitud_period(_YEAR))
    assert entry is not None
    assert entry.account == Modelo360OwnAccountChoice(own_account_id="acc-01")
    (row,) = declared.solicitudes
    assert (row.filing_year, row.account_kind, row.own_account_id, row.masked_iban) == (
        _YEAR,
        "own_account",
        "acc-01",
        None,
    )
    listed = apply_solicitud_request(
        Modelo360SolicitudRequest(profile_id=_PROFILE, action="list"),
        repository=solicitudes,
        own_accounts=_own_accounts(),
        authority=operation,
    )
    assert listed.solicitudes == declared.solicitudes
    assert listed.changed is False
    again = apply_solicitud_request(
        _declare_own(), repository=solicitudes, own_accounts=_own_accounts(), authority=operation
    )
    assert again.changed is False


def test_a_representante_account_is_embedded_and_shown_only_by_its_mask(operation: PinnedAuthorityOperation) -> None:
    solicitudes = _Solicitudes()
    request = Modelo360SolicitudRequest(
        profile_id=_PROFILE,
        action="declare",
        filing_year=_YEAR,
        facts=_facts(M360TitularEnCalidadDe.REPRESENTANTE),
        representante_account=Modelo360RepresentanteAccountInput(iban=_DE_IBAN, swift_bic="COBADEFFXXX"),
    )

    result = apply_solicitud_request(request, repository=solicitudes, own_accounts=_own_accounts(), authority=operation)

    (row,) = result.solicitudes
    assert (row.account_kind, row.masked_iban, row.has_representante) == ("representante", "DE ···· 3000", True)
    assert _DE_IBAN not in result.model_dump_json()
    assert "ASESORES" not in result.model_dump_json()


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("solicitud", "nivel_calidad_datos", "unknown-quality"),
        ("solicitud", "pais_destino", "GR"),
        ("solicitante", "email", "invalid-email"),
        ("cuenta", "titular_en_calidad_de", "unknown-holder"),
    ],
)
def test_public_input_is_validated_as_governed_facts_before_writing(
    section: str, field: str, value: str, operation: PinnedAuthorityOperation
) -> None:
    request = _declare_own()
    document = request.model_dump()
    document["facts"][section][field] = value
    entered = Modelo360SolicitudRequest.model_validate(document)
    solicitudes = _Solicitudes()

    with pytest.raises(Modelo360SolicitudRefusedError) as refused:
        apply_solicitud_request(entered, repository=solicitudes, own_accounts=_own_accounts(), authority=operation)

    assert refused.value.translated_message == "errors.refused.refused_modelo_360_solicitud"
    assert value not in str(refused.value)
    assert solicitudes.register == Modelo360SolicitudRegister()


def test_facts_wider_than_the_pinned_form_declares_are_refused_before_writing(
    operation: PinnedAuthorityOperation,
) -> None:
    """The plain request admits the email; the entry is refused only against the pinned form's width."""
    limit = resolve_form_codes("form-row-codes", authority=operation).integer("m360.email_max")
    domain = "@example.test"
    document = _declare_own().model_dump()
    document["facts"]["solicitante"]["email"] = "x" * (limit - len(domain) + 1) + domain
    entered = Modelo360SolicitudRequest.model_validate(document)
    solicitudes = _Solicitudes()

    with pytest.raises(Modelo360SolicitudRefusedError) as refused:
        apply_solicitud_request(entered, repository=solicitudes, own_accounts=_own_accounts(), authority=operation)

    assert refused.value.translated_message == "errors.refused.refused_modelo_360_solicitud"
    assert solicitudes.register == Modelo360SolicitudRegister()

    document["facts"]["solicitante"]["email"] = "x" * (limit - len(domain)) + domain
    fitting = Modelo360SolicitudRequest.model_validate(document)
    declared = apply_solicitud_request(
        fitting, repository=solicitudes, own_accounts=_own_accounts(), authority=operation
    )
    assert declared.changed is True


@pytest.mark.parametrize(
    ("own_accounts", "reason"),
    [
        (_own_accounts(bic=""), "account_bic_missing"),
        (_own_accounts(closed=True), "account_closed"),
        (lambda: OwnAccountRegister(), "account_unknown"),
    ],
)
def test_a_solicitante_account_must_be_open_registered_and_carry_its_bic(
    own_accounts: Callable[[], OwnAccountRegister], reason: str, operation: PinnedAuthorityOperation
) -> None:
    solicitudes = _Solicitudes()

    with pytest.raises(Modelo360SolicitudRefusedError) as raised:
        apply_solicitud_request(_declare_own(), repository=solicitudes, own_accounts=own_accounts, authority=operation)

    assert raised.value.translated_message == f"errors.refused.refused_modelo_360_solicitud_{reason}"
    assert solicitudes.register == Modelo360SolicitudRegister()


def test_facts_that_name_the_other_holder_and_an_invalid_account_are_refused(
    operation: PinnedAuthorityOperation,
) -> None:
    solicitudes = _Solicitudes()
    mismatched = Modelo360SolicitudRequest(
        profile_id=_PROFILE,
        action="declare",
        filing_year=_YEAR,
        facts=_facts(M360TitularEnCalidadDe.REPRESENTANTE),
        own_account_id="acc-01",
    )
    with pytest.raises(Modelo360SolicitudRefusedError) as holder:
        apply_solicitud_request(mismatched, repository=solicitudes, own_accounts=_own_accounts(), authority=operation)
    assert holder.value.translated_message == "errors.refused.refused_modelo_360_solicitud_holder_mismatch"

    broken = Modelo360SolicitudRequest(
        profile_id=_PROFILE,
        action="declare",
        filing_year=_YEAR,
        facts=_facts(M360TitularEnCalidadDe.REPRESENTANTE),
        representante_account=Modelo360RepresentanteAccountInput(iban=_DE_IBAN[:-1] + "1", swift_bic="COBADEFFXXX"),
    )
    with pytest.raises(Modelo360SolicitudRefusedError) as invalid:
        apply_solicitud_request(broken, repository=solicitudes, own_accounts=_own_accounts(), authority=operation)
    assert invalid.value.translated_message == "errors.refused.refused_modelo_360_solicitud_account_invalid"
    assert solicitudes.register == Modelo360SolicitudRegister()


def test_removal_drops_only_its_year_and_refuses_an_undeclared_one(operation: PinnedAuthorityOperation) -> None:
    solicitudes = _Solicitudes()
    for year in (_YEAR - 1, _YEAR):
        apply_solicitud_request(
            _declare_own(year), repository=solicitudes, own_accounts=_own_accounts(), authority=operation
        )

    removed = apply_solicitud_request(
        Modelo360SolicitudRequest(profile_id=_PROFILE, action="remove", filing_year=_YEAR - 1),
        repository=solicitudes,
        own_accounts=_own_accounts(),
        authority=operation,
    )

    assert removed.changed is True
    assert [row.filing_year for row in removed.solicitudes] == [_YEAR]
    with pytest.raises(Modelo360SolicitudRefusedError) as raised:
        apply_solicitud_request(
            Modelo360SolicitudRequest(profile_id=_PROFILE, action="remove", filing_year=_YEAR - 1),
            repository=solicitudes,
            own_accounts=_own_accounts(),
            authority=operation,
        )
    assert raised.value.translated_message == "errors.refused.refused_modelo_360_solicitud_undeclared"


def test_the_request_takes_exactly_the_fields_its_action_needs() -> None:
    with pytest.raises(pydantic.ValidationError):
        Modelo360SolicitudRequest(profile_id=_PROFILE, action="list", filing_year=_YEAR)
    with pytest.raises(pydantic.ValidationError):
        Modelo360SolicitudRequest(
            profile_id=_PROFILE,
            action="declare",
            filing_year=_YEAR,
            facts=_facts(M360TitularEnCalidadDe.SOLICITANTE),
            own_account_id="acc-01",
            representante_account=Modelo360RepresentanteAccountInput(iban=_DE_IBAN, swift_bic="COBADEFFXXX"),
        )
    with pytest.raises(pydantic.ValidationError):
        Modelo360SolicitudRequest(profile_id=_PROFILE, action="remove")


@pytest.mark.parametrize("year", [FOUR_DIGIT_YEAR_FIRST - 1, FOUR_DIGIT_YEAR_LAST + 1])
def test_a_solicitud_cannot_select_a_value_not_written_as_a_year(year: int) -> None:
    """The request cannot accept a year that its persisted period refuses."""
    with pytest.raises(pydantic.ValidationError):
        Modelo360SolicitudRequest(profile_id=_PROFILE, action="remove", filing_year=year)


_CHANGES = ("declare", "remove")


def _unused_solicitudes(*, bucket_id: str) -> Modelo360SolicitudRepositoryProtocol:
    raise AssertionError(f"access resolution reached the solicitud register for {bucket_id}")


def _unused_own_accounts(*, bucket_id: str) -> OwnAccountRepositoryProtocol:
    raise AssertionError(f"access resolution reached the own-account register for {bucket_id}")


def _action_request(action: str) -> Modelo360SolicitudRequest:
    if action == "declare":
        return _declare_own()
    if action == "remove":
        return Modelo360SolicitudRequest(profile_id=_PROFILE, action="remove", filing_year=_YEAR)
    return Modelo360SolicitudRequest(profile_id=_PROFILE, action="list")


def _resolve(
    action: str, frontend: OperationFrontendProjection, access: AccessAction = AccessAction.SUBMIT
) -> ResolvedOperationAccess:
    """Ask the registered resolver, through the registry's own door, for one action on one frontend."""
    definition = build_modelo_360_solicitud_definition(_unused_solicitudes, _unused_own_accounts)
    registry = OperationRegistry(
        definitions=(definition,),
        public_registrations=(build_modelo_360_solicitud_registration(definition),),
    )
    payload = _action_request(action)
    assert payload.action == action
    request = OperationRequest[pydantic.BaseModel](
        definition_id=definition.definition_id,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=payload,
    )
    context = OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=_DESTINATION,
        action=access,
        frontend=frontend,
        contract=registry.lookup_public_contract(definition.definition_id),
        published_authority=Availability.AVAILABLE,
    )
    return resolve_operation_access(registry=registry, request=request, context=context)


def test_the_access_cases_cover_every_declared_action() -> None:
    assert {*_CHANGES, "list"} == set(get_args(Modelo360SolicitudAction))


@pytest.mark.parametrize("frontend", sorted(OperationFrontendProjection))
@pytest.mark.parametrize(
    "access",
    [AccessAction.SUBMIT, AccessAction.START, AccessAction.OBSERVE, AccessAction.RESULT],
)
@pytest.mark.parametrize("action", [*_CHANGES, "list"])
def test_every_frontend_is_admitted_to_every_action_under_one_policy_and_commits_only_a_change(
    action: str, access: AccessAction, frontend: OperationFrontendProjection
) -> None:
    resolved = _resolve(action, frontend, access)
    on_cli = _resolve(action, OperationFrontendProjection.CLI, access)

    assert resolved.request == on_cli.request.model_copy(update={"frontend": frontend})
    assert resolved.request.profile_id == _PROFILE
    assert resolved.policy == on_cli.policy
    assert (AccessAction.COMMIT in resolved.policy.actions) is (action in _CHANGES)
