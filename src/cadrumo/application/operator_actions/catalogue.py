"""Canonical declarations for operator next actions.

An entry states only the stable action identifier, its canonical result-schema
command key, and where a later verdict may obtain each named argument.  Adding
an action means appending one :class:`ActionCatalogueEntry` literal to
:data:`OPERATOR_ACTION_CATALOGUE`; applicability remains with the application
guard and live command/input resolution remains with the operator-surface
projection.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.identifier_grammar import FIELD_KEY_PATTERN, NamespacedId
from ...core.json_contract import ResolvedActionReference, ResolvedNoticeAction
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import ActionArgumentSource


class ActionArgumentBindingSpecification(BaseModel):
    """Declare how an application outcome may materialise one target argument.

    This is deliberately distinct from the value-bearing
    :class:`~cadrumo.application.operator_actions.models.ActionArgumentBinding` on a
    verdict.  It admits a source strategy but contains neither a runtime value
    nor a resolution status.
    """

    model_config = STRICT_FROZEN_CONFIG

    argument_name: str = Field(pattern=FIELD_KEY_PATTERN, min_length=1, max_length=128)
    source: ActionArgumentSource
    source_key: str = Field(pattern=FIELD_KEY_PATTERN, min_length=1, max_length=256)
    source_evidence_id: NamespacedId | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_evidence_requirement(self) -> ActionArgumentBindingSpecification:
        """Require an exact evidence identity only for evidence-derived arguments."""
        if self.source is ActionArgumentSource.CONDITION_EVIDENCE:
            if self.source_evidence_id is None:
                raise ValueError("condition-evidence argument specifications require source_evidence_id")
        elif self.source_evidence_id is not None:
            raise ValueError("only condition-evidence argument specifications can carry source_evidence_id")
        return self


class ActionCatalogueEntry(BaseModel):
    """One stable next action projected to a canonical command-schema key."""

    model_config = STRICT_FROZEN_CONFIG

    action_id: NamespacedId
    target_command_key: str = Field(pattern=FIELD_KEY_PATTERN, min_length=1, max_length=256)
    argument_specifications: tuple[ActionArgumentBindingSpecification, ...] = ()
    materialisable_without_arguments: bool = False
    """Whether the live target executes with none of the declared arguments bound.

    A declared argument specification states how a producer *may* materialise
    one target argument; it does not state that the target requires it. For a
    few actions every declared argument is optional on the live verb, so a
    producer that holds none of them still names an executable command. Those
    entries set this to ``True`` and :func:`next_action` materialises them with
    no bindings.

    The default is ``False``: an action whose declared arguments address a
    specific subject (a transaction, a work unit, a calculation revision)
    cannot be reduced to a bare verb without handing the operator a command
    that does not reach their case. The claim is not self-certifying - a gate
    on the live command surface checks that every entry carrying it declares no
    required input.
    """

    @field_validator("argument_specifications")
    @classmethod
    @pydantic_validation_boundary
    def _unique_source_specifications(
        cls,
        value: tuple[ActionArgumentBindingSpecification, ...],
    ) -> tuple[ActionArgumentBindingSpecification, ...]:
        """Refuse only a duplicated full source strategy for one target argument.

        A successful notice can honestly materialise one canonical argument from
        more than one declared provenance.  For example, a work-unit address
        may come from a verified condition evidence record or from the concrete
        verdict context of a successful operation.  The resolver matches the
        producer binding against this full tuple, so merely sharing an argument
        name is not ambiguous.
        """
        identities = tuple(
            (item.argument_name, item.source, item.source_key, item.source_evidence_id) for item in value
        )
        if len(set(identities)) != len(identities):
            raise ValueError("action argument source specifications must be unique")
        return tuple(
            sorted(
                value,
                key=lambda item: (
                    item.argument_name,
                    item.source.value,
                    item.source_key,
                    item.source_evidence_id or "",
                ),
            ),
        )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _argument_free_claim_has_arguments_to_waive(self) -> ActionCatalogueEntry:
        """Refuse the waiver on an entry that declares no argument at all."""
        if self.materialisable_without_arguments and not self.argument_specifications:
            raise ValueError(
                "materialisable_without_arguments declares nothing on an action without argument specifications",
            )
        return self


class ActionCatalogue(BaseModel):
    """Immutable deterministic action-id registry with fail-closed lookup."""

    model_config = STRICT_FROZEN_CONFIG

    entries: tuple[ActionCatalogueEntry, ...] = Field(min_length=1)

    @field_validator("entries")
    @classmethod
    @pydantic_validation_boundary
    def _unique_action_ids(
        cls,
        value: tuple[ActionCatalogueEntry, ...],
    ) -> tuple[ActionCatalogueEntry, ...]:
        """Canonicalise entries and reject a second declaration for one action."""
        action_ids = tuple(entry.action_id for entry in value)
        if len(set(action_ids)) != len(action_ids):
            raise ValueError("operator action catalogue action IDs must be unique")
        return tuple(sorted(value, key=lambda entry: entry.action_id))

    def lookup(self, action_id: str) -> ActionCatalogueEntry:
        """Return the one declaration for ``action_id`` or fail closed."""
        for entry in self.entries:
            if entry.action_id == action_id:
                return entry
        raise KeyError(f"unknown operator action ID: {action_id!r}")


def build_action_catalogue(entries: Iterable[ActionCatalogueEntry]) -> ActionCatalogue:
    """Construct a deterministic catalogue from declarations supplied by one owner."""
    return ActionCatalogue(entries=tuple(entries))


OPERATOR_ACTION_CATALOGUE = build_action_catalogue(
    (
        ActionCatalogueEntry(
            action_id="operator.auth.configure",
            target_command_key="config.auth.configure",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="provider",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="provider",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="file",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="file",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.auth.diagnostics.view",
            target_command_key="config.auth.diagnostics.view",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="diagnostic_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="diagnostic_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.auth.login",
            target_command_key="config.auth.login",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="provider",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="provider",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.diagnostics.secure_objects.quarantine",
            target_command_key="config.repair.quarantine",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="yes",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="yes",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.diagnostics.repair",
            target_command_key="config.repair",
        ),
        ActionCatalogueEntry(
            action_id="operator.diagnostics.workflow.reset_progress",
            target_command_key="config.repair.reset_progress",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="yes",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="yes",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.arrendamiento",
            target_command_key="config.profile.arrendamiento.list",
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.arrendamiento.add",
            target_command_key="config.profile.arrendamiento.add",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="value",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="value",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.arrendamiento.edit",
            target_command_key="config.profile.arrendamiento.edit",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="row",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="row",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="value",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="value",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.arrendamiento.remove",
            target_command_key="config.profile.arrendamiento.remove",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="row",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="row",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.ascendiente",
            target_command_key="config.profile.ascendiente.list",
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.ascendiente.edit",
            target_command_key="config.profile.ascendiente.edit",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="index",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="index",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="ascendiente",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="ascendiente",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.descendiente",
            target_command_key="config.profile.descendiente.list",
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.create",
            target_command_key="config.profile.create",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="profile_name",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="profile_name",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.login",
            target_command_key="config.login",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="name",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="name",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.logout",
            target_command_key="config.logout",
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.repair_clear_active",
            target_command_key="config.repair.profile",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="clear_active",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="clear_active",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="profile",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="profile",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="yes",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="yes",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.repair_active_pointer",
            target_command_key="config.repair.profile",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="clear_active",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="clear_active",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="yes",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="yes",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.complete_setup",
            target_command_key="config.profile.complete_setup",
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.finish_create",
            target_command_key="config.profile.finish_create",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="name",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="name",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.edit",
            target_command_key="config.profile.edit",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="profile_name",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="profile_name",
                ),
            ),
            # The verb edits the active profile when no name is given, so a
            # producer that does not hold one still names a reachable command.
            materialisable_without_arguments=True,
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.inmueble.add",
            target_command_key="config.profile.inmueble.add",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="value",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="value",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.inmueble.edit",
            target_command_key="config.profile.inmueble.edit",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="row",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="row",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="value",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="value",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.list",
            target_command_key="config.profile.list",
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.status",
            target_command_key="config.profile.status",
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.account.add",
            target_command_key="ledger.account.add",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="holding",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="holding",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="label",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="label",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.link",
            target_command_key="ledger.link",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="transaction_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="transaction_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="invoice_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="invoice_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.invoice.update.operation_type",
            target_command_key="ledger.invoice.update",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="invoice_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="invoice_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="operation_type",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="operation_type",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.invoice.update.fx_rate",
            target_command_key="ledger.invoice.update",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="invoice_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="invoice_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="fx_rate",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="fx_rate",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.counterparty.filing_name",
            target_command_key="ledger.counterparty.filing_name",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="tax_identifier",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="tax_identifier",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="country_code",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="country_code",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="kind",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="kind",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.evidence.review.list",
            target_command_key="ledger.evidence.review.list",
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.classify",
            target_command_key="ledger.classify",
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.classify.movement",
            target_command_key="ledger.classify",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="transaction_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="transaction_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.classify.irpf_category",
            target_command_key="ledger.classify",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="irpf_category",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="irpf_category",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="transaction_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="transaction_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.review",
            target_command_key="ledger.review",
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.actividad_asset.correct_revision",
            target_command_key="ledger.actividad_asset.correct",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="revision_json",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="revision_json",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.prorrata.list",
            target_command_key="ledger.prorrata.list",
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.prorrata.seed",
            target_command_key="ledger.prorrata.seed",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="ejercicio",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="ejercicio",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.amend_wizard",
            target_command_key="modelo.work.amend_wizard",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.inventory.movement.claim",
            target_command_key="ledger.inventory.movement.claim",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="actividad_id",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="actividad_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="correction_id",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="correction_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="ledger_row",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="ledger_row",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="movement_id",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="movement_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.ledger.preflight",
            target_command_key="ledger.preflight",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.live.filed.pull",
            target_command_key="app.live.filed.pull",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="modelos",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="modelos",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.filing_record.import",
            target_command_key="modelo.filing_record.import",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="evidence_kind",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="evidence_kind",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.filing_record.list",
            target_command_key="modelo.filing_record.list",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="modelo",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="modelo",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.list",
            target_command_key="modelo.work.list",
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.create",
            target_command_key="modelo.work.create",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="modelo",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="modelo",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.iva_wallet.seed",
            target_command_key="modelo.iva_wallet.seed",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="amount",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="amount",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="filing_year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="filing_year",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.iva_wallet.override",
            target_command_key="modelo.iva_wallet.override",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="amount",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="amount",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="evidence_locator",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="evidence_locator",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="filing_year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="filing_year",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="reason",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="reason",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.amend",
            target_command_key="modelo.work.amend",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="from_filing_record_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="filing_record_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="kind",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="kind",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="reason",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="reason",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.file",
            target_command_key="modelo.work.file",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.revisions",
            target_command_key="modelo.work.revisions",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.live.filed.pull_all",
            target_command_key="app.live.filed.pull_all",
        ),
        ActionCatalogueEntry(
            action_id="operator.live.notifications.list",
            target_command_key="app.live.notifications.list",
        ),
        ActionCatalogueEntry(
            action_id="operator.storage.init",
            target_command_key="config.storage.init",
        ),
        ActionCatalogueEntry(
            action_id="operator.overview.status",
            target_command_key="overview.status",
        ),
        ActionCatalogueEntry(
            action_id="operator.overview.explain",
            target_command_key="overview.explain",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="modelo",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="modelo",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.bindings.list",
            target_command_key="modelo.bindings.list",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="modelo",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="modelo",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.casillas",
            target_command_key="modelo.casillas",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="modelo",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="modelo",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.describe",
            target_command_key="modelo.describe",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="modelo",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="modelo",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.export",
            target_command_key="modelo.export",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="modelo",
                    source=ActionArgumentSource.CONDITION_EVIDENCE,
                    source_key="modelo",
                    source_evidence_id="workflow.deadline.window",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="output",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="output",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.CONDITION_EVIDENCE,
                    source_key="period_code",
                    source_evidence_id="workflow.deadline.window",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.CONDITION_EVIDENCE,
                    source_key="filing_year",
                    source_evidence_id="workflow.deadline.window",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.calculate",
            target_command_key="modelo.work.calculate",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.CONDITION_EVIDENCE,
                    source_key="work_unit_id",
                    source_evidence_id="workflow.work_unit.addressing",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.calculate_joint_return",
            target_command_key="modelo.work.calculate",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="joint_return_elected",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="joint_return_elected",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.attest_prior_carries",
            target_command_key="modelo.work.attest_prior_carries",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.attest_work_income",
            target_command_key="modelo.work.attest_work_income",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.override",
            target_command_key="modelo.work.override",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="binding_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="binding_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="value",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="value",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.set_value",
            target_command_key="modelo.work.set_value",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="casilla_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="casilla_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="value",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="value",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.attest_prior_value",
            target_command_key="modelo.work.attest_prior_value",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="binding_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="binding_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="modelo",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="modelo",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="value",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="value",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.attest_m303_exonerado_390",
            target_command_key="modelo.work.attest_m303_exonerado_390",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="observed_at",
                    source=ActionArgumentSource.REQUEST_CONTEXT,
                    source_key="observed_at",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="period",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="period",
                ),
                ActionArgumentBindingSpecification(
                    argument_name="year",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="year",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.verify",
            target_command_key="modelo.work.verify",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.work.status",
            target_command_key="modelo.work.status",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="work_unit_id",
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="work_unit_id",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.modelo.verification_report.list",
            target_command_key="modelo.verification_report.list",
            argument_specifications=(
                ActionArgumentBindingSpecification(
                    argument_name="calculation_revision_id",
                    source=ActionArgumentSource.CONDITION_EVIDENCE,
                    source_key="calculation_revision_id",
                    source_evidence_id="workflow.calculation_revision.addressing",
                ),
            ),
        ),
        ActionCatalogueEntry(
            action_id="operator.profile.archive.reconcile",
            target_command_key="config.profile.archive.reconcile",
        ),
    ),
)
"""Initial evidence-grounded actions for profile and workflow migrations.

The catalogue expands only as an owned producer-to-projection slice introduces
another canonical action.  It does not infer actions from command strings and
does not make external-environment remediation appear executable.
"""


def lookup_action(action_id: str) -> ActionCatalogueEntry:
    """Look up one declared operator action in the canonical catalogue."""
    return OPERATOR_ACTION_CATALOGUE.lookup(action_id)


def next_action(action_id: str) -> ResolvedNoticeAction:
    """Resolve a zero-argument action into a fully materialised notice action.

    Forward guidance on a SUCCESS path used to be a literal ``aeat ...`` string
    inside a locale message. That is untestable and rots silently: renaming a
    verb sweeps the registrations and leaves four translated catalogues naming a
    command that no longer exists, handing the operator - frequently an
    non-interactive caller - an instruction it cannot recover from.

    Resolution runs through :func:`lookup_action`, which fails closed on an
    unknown id, so the command key comes from the catalogue rather than from
    prose and a renamed action raises here instead of shipping.

    This lives beside the catalogue rather than in the CLI transport because the
    application layer also emits such notices; a CLI-owned helper would force an
    application module to import ``entrypoints``, against the layer direction.

    An entry that declares argument specifications is refused here, because a
    bare verb would not reach the subject those arguments address. The
    exception is an entry marked
    :attr:`ActionCatalogueEntry.materialisable_without_arguments`, whose live
    target declares every one of them optional.

    Args:
        action_id: A namespaced id declared in the operator action catalogue.

    Returns:
        The fully materialised action to attach as ``Notice(action=...)``.

    Raises:
        KeyError: ``action_id`` is not declared in the catalogue.
        ValueError: the entry needs argument bindings this call cannot supply.
    """
    entry = lookup_action(action_id)
    if entry.argument_specifications and not entry.materialisable_without_arguments:
        raise ValueError(
            f"notice action requires materialised argument bindings: {entry.action_id}",
        )
    return ResolvedNoticeAction(
        action=ResolvedActionReference(
            action_id=entry.action_id,
            target_command_key=entry.target_command_key,
        ),
    )


__all__ = [
    "OPERATOR_ACTION_CATALOGUE",
    "ActionArgumentBindingSpecification",
    "ActionCatalogue",
    "ActionCatalogueEntry",
    "build_action_catalogue",
    "lookup_action",
    "next_action",
]
