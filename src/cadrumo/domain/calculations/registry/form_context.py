"""Resolve the form context declared by a :class:`ModeloRevision`."""

from __future__ import annotations

from typing import Final

from ....core.filing_projection_ref import (
    M303Exonerado390ActivityProjectionRef,
    M303Exonerado390OperacionesTercerosProjectionRef,
)
from ..export_field_kind import CasillaFieldKind
from .authority import PinnedAuthorityOperation
from .binding_value_contract import BindingValueChannel
from .errors import RegistryValidationError
from .export import derive_export_layouts_from_bindings
from .export_semantics import ExportDraftAttribute
from .governed_fact_scope import GovernedFactSource
from .schema import ModeloRevision
from .schema_exports import ExportFieldDefinition
from .schema_form_layouts import FormContextFieldBlock, FormFieldChoice

FORM_CONTEXT_DRAFT_ATTRIBUTES: Final = frozenset(
    {
        ExportDraftAttribute.FILING_YEAR,
        ExportDraftAttribute.PERIOD_CODE,
        ExportDraftAttribute.PERIOD_START_DATE,
        ExportDraftAttribute.PERIOD_END_DATE,
    }
)


def resolve_form_context_field(
    revision: ModeloRevision, block: FormContextFieldBlock, *, authority: GovernedFactSource | None = None
) -> ExportFieldDefinition:
    """Resolve a :class:`ModeloRevision` context address, refusing ambiguous or unsupported fields.

    With ``authority`` the pinned authority ``revision`` was read from, the field is resolved once
    while that authority lives, for that very revision and block.
    """
    if not isinstance(authority, PinnedAuthorityOperation):
        return _resolved_context_field(revision, block)
    key = (
        resolve_form_context_field,
        revision.id,
        block.export_layout_id,
        block.export_record_id,
        block.export_field_id,
    )
    resolved_revision, resolved_block, field = authority.remembered_answer(
        key, lambda: (revision, block, _resolved_context_field(revision, block))
    )
    # The coordinates name the published revision; another revision object under them, such as one read
    # from elsewhere, is resolved on its own.
    if resolved_revision is revision and resolved_block is block:
        return field
    return _resolved_context_field(revision, block)


def _resolved_context_field(revision: ModeloRevision, block: FormContextFieldBlock) -> ExportFieldDefinition:
    field = _context_field(revision, block)
    _require_context_choices(field, block)
    if field.kind is CasillaFieldKind.BINDING:
        _require_context_binding(revision, field)
        return field
    if _supported_context_field(field):
        return field
    raise RegistryValidationError("form context requires a filing producer or supported filing coordinate")


def _context_field(revision: ModeloRevision, block: FormContextFieldBlock) -> ExportFieldDefinition:
    """Resolve one scalar export address before validating its presentation choices."""
    matches = [
        (record, field)
        for layout in derive_export_layouts_from_bindings(revision)
        if layout.id == block.export_layout_id
        for record in layout.records
        if record.id == block.export_record_id
        for field in record.fields
        if field.id == block.export_field_id
    ]
    if len(matches) != 1:
        raise RegistryValidationError("form context must address exactly one declared export field")
    record, field = matches[0]
    if record.repeat is not None:
        raise RegistryValidationError("scalar form context cannot address a repeating export record")
    return field


def _require_context_choices(field: ExportFieldDefinition, block: FormContextFieldBlock) -> None:
    """Require choices to cover the header producer's exact closed value domain."""
    if block.choices and (
        field.kind is not CasillaFieldKind.HEADER
        or field.producer_key is None
        or not (field.allowed_values is not None and field.allowed_values)
        or {choice.value for choice in block.choices} != set(field.allowed_values)
    ):
        raise RegistryValidationError("context choices must cover the exact closed domain of a header producer")


def _require_context_binding(revision: ModeloRevision, field: ExportFieldDefinition) -> None:
    """Select the whole scalar semantic value rather than one fixed-width fragment."""
    bindings = [binding for binding in revision.bindings if binding.id == field.binding]
    if len(bindings) != 1 or bindings[0].value.channel is BindingValueChannel.ROW_SET:
        raise RegistryValidationError("form context requires one declared scalar binding")


def _supported_context_field(field: ExportFieldDefinition) -> bool:
    """Recognise the declared filing producer and supported filing coordinate sources."""
    if field.kind is CasillaFieldKind.HEADER and field.producer_key is not None:
        return True
    if field.kind is CasillaFieldKind.PROJECTION and isinstance(
        field.projection_ref,
        (M303Exonerado390ActivityProjectionRef, M303Exonerado390OperacionesTercerosProjectionRef),
    ):
        return True
    return field.kind is CasillaFieldKind.DRAFT and field.draft_attribute in FORM_CONTEXT_DRAFT_ATTRIBUTES


def form_context_choice(block: FormContextFieldBlock, value: object) -> FormFieldChoice | None:
    """Select only an explicitly declared code; missing facts remain unknown."""
    if not block.choices or value is None:
        return None
    if isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
        for choice in block.choices:
            if choice.value == str(value):
                return choice
    raise RegistryValidationError("form context value is outside its declared choice domain")
