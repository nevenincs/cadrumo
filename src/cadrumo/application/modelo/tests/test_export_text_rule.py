"""The record design's text rule and encoding reach modelo.export through the shared renderer.

A record that declares ``upper_unaccented`` (DR347 states it) writes its names
upper-case without vowel accents and keeps Ñ; a character the record cannot
write refuses the export with served words, naming the field and the
character, never dropping it. DR303 states that alphanumeric fields admit only letters,
numbers and blanks: its names are written as given, and a hyphen, comma or full
stop refuses the export with the slot's form label, the character and the door
to the profile facts the name is composed from.
"""

from __future__ import annotations

import pytest

from cadrumo.application.modelo.export_contracts import ModeloExportCommand
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot

from ....application.operations.error_detail import build_operation_error_detail
from ....application.operations.next_step import (
    OperationOpenProfileFieldStepV1,
    error_further_steps,
    error_next_step,
)
from ....core.errors.error_codes import (
    ErrorCategory,
    get_registered_error_code,
    public_error_context,
    resolve_error_message,
)
from ....core.external_constants import OutputLanguage
from ....core.filing_producer_key import FilingProducerKey
from ....core.operator_action_enums import NoRecoveryOutcome
from ....domain.calculations.registry.fixed_width_codec import ExportAlphanumericText
from ....domain.calculations.registry.schema_exports import ExportFieldDefinition, ExportRecordDefinition
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.filing.errors import FilingExportUnrepresentableCharacterError
from ....domain.user_profile.values import compose_legal_full_name
from ...cli_exception_preconditions import nested_terminal_precondition_verdict
from ...filing.record_field_renderer import format_field
from ..export import export_write_failure
from ..export_contracts import ModeloExportUnrepresentableCharacterError

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_FILING_YEAR = filing_year_envelope().horizon
_NAME_BINDING = "modelo-347-contraparte-row-nombre"


def _published_record(modelo: str, period: str, record_type: str) -> ExportRecordDefinition:
    snapshot = published_snapshot(modelo, filing_year=_FILING_YEAR, period=period)
    (record,) = (
        record
        for layout in snapshot.revision.export_layouts
        for record in layout.records
        if record.record_type == record_type
    )
    return record


def _m347_declarado() -> tuple[ExportRecordDefinition, ExportFieldDefinition]:
    """The published declarado record, which declares the rule DR347 states for it."""
    record = _published_record("347", "0A", "declarado")
    assert record.alphanumeric_text == ExportAlphanumericText.UPPER_UNACCENTED
    assert record.alphanumeric_text_source_ref is not None
    assert {record.alphanumeric_text_source_ref} == {ref for field in record.fields for ref in field.source_refs}
    (field,) = (field for field in record.fields if field.binding == _NAME_BINDING)
    assert (field.offset, field.length) == (36, 40)
    return record, field


def test_a_dr347_name_is_written_upper_case_without_accents_keeping_the_enye() -> None:
    record, field = _m347_declarado()

    rendered = format_field(field, "Muñoz Ibáñez, José Ángel", record=record)

    assert rendered == "MUÑOZ IBAÑEZ, JOSE ANGEL".ljust(40)


@pytest.mark.parametrize("locale", ["es", "ca", "en", "hu"])
def test_a_character_the_record_cannot_write_refuses_the_export_with_words(locale: str) -> None:
    record, field = _m347_declarado()
    name = "Dvořák Taller"
    command = ModeloExportCommand.model_construct(calculation_revision_id="revision-1")

    with pytest.raises(FilingExportUnrepresentableCharacterError) as refused:
        format_field(field, name, record=record)
    failure = export_write_failure(command, refused.value.in_record(record.record_type))

    assert isinstance(failure, ModeloExportUnrepresentableCharacterError)
    registered = get_registered_error_code(failure)
    assert (registered.code, registered.category) == (
        "REFUSED_MODELO_EXPORT_UNREPRESENTABLE_CHARACTER",
        ErrorCategory.REFUSED,
    )
    message = resolve_error_message(failure, locale=locale)
    for shown in ("DVOŘAK TALLER", "Ř", "U+0158", "36-75", "declarado"):
        assert shown in message
    verdict = nested_terminal_precondition_verdict(failure)
    assert verdict is not None
    assert verdict.no_recovery_outcome is NoRecoveryOutcome.OPERATOR_DECISION
    assert nested_terminal_precondition_verdict(refused.value) is not None
    detail = build_operation_error_detail(failure)
    assert detail is not None
    assert detail.error_code == "REFUSED_MODELO_EXPORT_UNREPRESENTABLE_CHARACTER"
    assert detail.refusal_words is not None
    assert "DVOŘAK" not in detail.refusal_words
    assert "field_value" not in {entry.key for entry in detail.context}
    for shown in (field.id, "U+0158"):
        assert shown in detail.refusal_words


def _m303_name_field() -> tuple[ExportRecordDefinition, ExportFieldDefinition]:
    """The published declaration record and the slot DR303 reads the taxpayer's full name from."""
    record = _published_record("303", "1T", "declaracion")
    assert record.alphanumeric_text == ExportAlphanumericText.LETTERS_DIGITS_BLANKS
    (field,) = (field for field in record.fields if field.producer_key == FilingProducerKey.TAXPAYER_FULL_NAME)
    assert (field.offset, field.length) == (23, 80)
    return record, field


def test_a_dr303_text_field_admits_letters_numbers_and_blanks_as_given() -> None:
    """DR303 Nota 2: alphanumeric fields admit letters, numbers and blanks; no case or accent rule."""
    record, field = _m303_name_field()
    value = "Peña García Núñez 2 SL"

    assert format_field(field, value, record=record) == value.ljust(field.length or 0)


def _synthetic_full_name(*, surnames: str, name: str) -> str:
    return compose_legal_full_name(surnames=surnames, name=name)


@pytest.mark.parametrize(
    ("surnames", "character"),
    [
        pytest.param("García-López", "-", id="hyphen"),
        pytest.param("Ejemplo, S.L.", ",", id="comma"),
        pytest.param("Ejemplo S.L.", ".", id="full-stop"),
        pytest.param("Lopez & Hijos", "&", id="ampersand"),
        pytest.param("O'Brien", "'", id="apostrophe"),
    ],
)
@pytest.mark.parametrize("locale", ["es", "ca", "en", "hu"])
def test_a_dr303_name_with_punctuation_refuses_the_export_with_its_label_character_and_door(
    surnames: str, character: str, locale: str
) -> None:
    record, field = _m303_name_field()
    command = ModeloExportCommand.model_construct(calculation_revision_id="revision-1")
    full_name = _synthetic_full_name(surnames=surnames, name="Ana")

    with pytest.raises(FilingExportUnrepresentableCharacterError) as refused:
        format_field(field, full_name, record=record)
    failure = export_write_failure(command, refused.value.in_record(record.record_type))

    assert isinstance(failure, ModeloExportUnrepresentableCharacterError)
    message = resolve_error_message(failure, locale=locale)
    for shown in ("Apellidos y nombre o Razón social", character, "23-102", "declaracion"):
        assert shown in message
    language = OutputLanguage(locale)
    step = error_next_step(failure, language)
    assert isinstance(step, OperationOpenProfileFieldStepV1)
    assert step.path == "identity.surnames"
    further = error_further_steps(failure, language)
    assert all(isinstance(entry, OperationOpenProfileFieldStepV1) for entry in further)
    assert {entry.path for entry in further if isinstance(entry, OperationOpenProfileFieldStepV1)} == {
        "identity.name",
        "identity.legal_name",
    }
    assert step.words


def test_a_dr303_name_is_never_stripped_or_replaced() -> None:
    record, field = _m303_name_field()

    with pytest.raises(FilingExportUnrepresentableCharacterError) as refused:
        format_field(field, "García-López Ana", record=record)

    assert refused.value.character == "-"
    assert refused.value.producer_key == FilingProducerKey.TAXPAYER_FULL_NAME.value


@pytest.mark.parametrize("locale", ["es", "ca", "en", "hu"])
def test_a_dr303_name_refusal_keeps_the_name_off_every_record_another_process_or_a_log_reads(locale: str) -> None:
    """The name shows only in the in-process words; the error's records carry field, label, position and code point."""
    field = ExportFieldDefinition.model_validate(
        {
            "id": "m303.header.full-name",
            "offset": 23,
            "length": 80,
            "kind": "header",
            "producer_key": FilingProducerKey.TAXPAYER_FULL_NAME,
            "data_type": "text",
            "required": True,
            "padding": "right_space",
            "justification": "left",
            "signed": False,
            "legal_refs": ("orden-eha-3786-2008:art-1",),
            "source_refs": ("aeat-dr-303-2026",),
        }
    )
    record = ExportRecordDefinition.model_validate(
        {
            "id": "m303-declaration",
            "record_type": "declaracion",
            "order": 0,
            "encoding": "iso-8859-1",
            "line_ending": "crlf",
            "alphanumeric_text": "letters_digits_blanks",
            "alphanumeric_text_source_ref": "aeat-dr-303-2026",
            "fields": (field,),
        }
    )
    command = ModeloExportCommand.model_construct(calculation_revision_id="revision-1")
    surnames = "Zzyzx-Qwertyuiop"
    full_name = _synthetic_full_name(surnames=surnames, name="Quxbaz")

    with pytest.raises(FilingExportUnrepresentableCharacterError) as refused:
        format_field(field, full_name, record=record)
    placed = refused.value.in_record(record.record_type)
    failure = export_write_failure(command, placed)

    assert isinstance(failure, ModeloExportUnrepresentableCharacterError)
    for secret in ("Zzyzx", "Qwertyuiop", "Quxbaz"):
        # What an exception logs: its message and arguments, and its causes.
        for error in (refused.value, placed, failure, refused.value.__cause__):
            assert error is not None
            assert secret not in str(error)
            assert secret not in repr(error)
            assert secret not in repr(error.args)
        # What a record kept for another process carries.
        assert secret not in repr(public_error_context(failure))
        assert secret not in repr(public_error_context(placed))
        detail = build_operation_error_detail(failure)
        assert detail is not None
        assert detail.refusal_words is not None
        assert secret not in detail.refusal_words
        assert secret not in repr(detail.context)
    context = public_error_context(failure)
    assert context is not None
    assert "field_value" not in context
    assert context["field_id"] == field.id
    assert context["code_point"] == "U+002D"
    # The person's own screen still gets the value in the served words.
    assert full_name in resolve_error_message(failure, locale=locale)
