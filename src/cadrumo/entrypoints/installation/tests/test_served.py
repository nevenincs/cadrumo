"""The served catalogue is the runtime's act table with its wording, and an outcome serves what the TUI shows."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cadrumo_client.contracts.installation_requests import (
    INSTALLATION_ACT_CONTRACTS,
    InstallationAct,
    InstallationFailed,
    InstallationRefused,
)

from ....application.operations.error_detail import OperationErrorDetailKind, OperationErrorDetailV1
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ..acts import ActFieldKind, ActInputError, offered_act
from ..door import ActFailed, ActRefused
from ..presentation import present_outcome
from ..served import installation_catalogue, invalid_outcome, served_outcome
from ..texts import act_label, field_label, worded_in

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_the_catalogue_offers_every_act_of_the_runtime_table_once_with_its_derived_form() -> None:
    catalogue = installation_catalogue()

    offers = [offer for family in catalogue.families for offer in family.acts]
    assert sorted(offer.act for offer in offers) == sorted(INSTALLATION_ACT_CONTRACTS)
    for offer in offers:
        offered = offered_act(offer.act)
        contract = INSTALLATION_ACT_CONTRACTS[offer.act]
        assert offer.label == act_label(offer.act)
        assert offer.reads_only is not contract.facts.changes_records
        assert offer.asks_confirmation is offered.asks_confirmation
        assert (offer.takes_passphrase, offer.delivers_secret) == (contract.takes_secret, contract.delivers_secret)
        served_names = [field.name for field in offer.fields]
        assert [(field.name, field.kind, field.required) for field in offer.fields] == [
            (field.name, field.kind, field.required) for field in offered.fields if field.name in served_names
        ]
        assert all(field.label == field_label(field.name) for field in offer.fields)
    reclaim = next(offer for offer in offers if offer.act is InstallationAct.STORAGE_RECLAIM)
    assert reclaim.asks_confirmation and not reclaim.reads_only
    area = next(field for field in reclaim.fields if field.name == "area")
    assert area.kind is ActFieldKind.CHOICE and "cache" in [choice.value for choice in area.choices]
    enrol = next(offer for offer in offers if offer.act is InstallationAct.RECOVERY_ENROLL)
    assert enrol.takes_passphrase and enrol.delivers_secret


def test_the_catalogue_is_worded_in_the_language_in_use() -> None:
    with worded_in(OutputLanguage.ES.value):
        spanish = installation_catalogue()
    with worded_in(OutputLanguage.EN.value):
        english = installation_catalogue()

    assert spanish.language is OutputLanguage.ES and english.language is OutputLanguage.EN
    assert spanish.words.title != english.words.title
    with worded_in(OutputLanguage.ES.value):
        assert spanish.words.title == tr("tui.installation.title")
        assert spanish.families[0].acts[0].label == act_label(spanish.families[0].acts[0].act)


def _detail() -> OperationErrorDetailV1:
    return OperationErrorDetailV1(
        kind=OperationErrorDetailKind.REGISTERED_ERROR,
        error_code="REFUSED_STORAGE_RECLAIM_UNCONFIRMED",
        message_key=None,
        context=(),
        precondition_verdict_json=None,
        refusal_words="Nothing was removed.",
        refusal_words_language=OutputLanguage.EN,
    )


def test_a_refused_preview_serves_its_status_and_sentence_but_no_change() -> None:
    contract = INSTALLATION_ACT_CONTRACTS[InstallationAct.STORAGE_RECLAIM]
    refused = InstallationRefused(
        request_id=uuid4(),
        runtime_boot_id=uuid4(),
        connection_id=uuid4(),
        act=InstallationAct.STORAGE_RECLAIM,
        detail=_detail(),
    )

    outcome = served_outcome(
        present_outcome(ActRefused(refused), contract, preview=True),
        InstallationAct.STORAGE_RECLAIM,
        preview=True,
        may_have_changed_records=False,
    )

    assert outcome.stage == "preview" and outcome.tone == "warning"
    assert outcome.refusal_words == "Nothing was removed."
    assert outcome.status == tr("tui.installation.status.refused")
    assert "REFUSED_" not in outcome.model_dump_json()


def test_a_failed_reset_names_the_read_that_says_how_it_ended() -> None:
    contract = INSTALLATION_ACT_CONTRACTS[InstallationAct.RESET_START]
    failed = InstallationFailed(
        request_id=uuid4(), runtime_boot_id=uuid4(), connection_id=uuid4(), act=InstallationAct.RESET_START
    )

    outcome = served_outcome(
        present_outcome(ActFailed(failed, may_have_changed_records=True), contract),
        InstallationAct.RESET_START,
        preview=False,
        may_have_changed_records=True,
    )

    assert outcome.tone == "error" and outcome.may_have_changed_records
    assert outcome.outcome_read_by is not None
    assert outcome.outcome_read_by.act is InstallationAct.RESET_STATUS
    assert outcome.outcome_read_by.label == act_label(InstallationAct.RESET_STATUS)


def test_an_invalid_form_names_each_field_by_its_label() -> None:
    outcome = invalid_outcome(InstallationAct.STORAGE_RECLAIM, ActInputError(("area",)))

    assert outcome.stage == "invalid" and outcome.tone == "error"
    assert [(field.name, field.label) for field in outcome.invalid_fields] == [("area", field_label("area"))]
