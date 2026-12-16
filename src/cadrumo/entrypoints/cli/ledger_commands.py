"""User-facing ledger and transaction management CLI commands.

Provides the ``aeat app ledger`` command group for importing, reviewing, and
exporting financial transaction data. Transaction records are accessed through
:class:`TransactionCatalogueRepository` and invoice
records through :class:`InvoiceCatalogueRepository`.
Lifecycle events are appended to the profile audit trail via
:class:`BucketEventHistoryRepository`. Mutation and read
verbs validate registered
:class:`OutputSchema` payloads and emit
:class:`SchemaEnvelope` documents through
:func:`emit_envelope` so CLI JSON stays aligned
with the registered ledger payload contracts.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

import typer
from pydantic import ValidationError

from cadrumo_client.commands.errors import CliRefusedBoundaryError

from ...application.ledger.classify_result_contracts import (
    LedgerClassifyOperationResult,
)
from ...application.ledger.eur_figures import EurFiguresEffect
from ...application.ledger.invoice_unlink import InvoiceUnlinkCause, InvoiceUnlinkRefusedError
from ...application.ledger.ledger_add_contracts import LedgerAddOperationResult
from ...application.ledger.models import (
    ManualLedgerTransactionPatch,
)
from ...core.errors.hierarchy import InternalInvariantError
from ...core.external_constants import DEFAULT_CURRENCY
from ...core.i18n.render import tr
from ...core.iva_deduction_fact import IvaDeductionFactKind
from ...core.json_contract import Notice, NoticeSeverity
from ...core.prorrata_exclusions import Art104TresExclusion
from ...domain.iva.schema import EUMemberState, IvaCategory
from ...domain.transactions.enums import (
    BusinessClassification,
    TransactionDirection,
    is_classified,
    takes_business_share,
)
from ...domain.transactions.errors import TransactionValidationError
from .common import bad, emit_envelope
from .date_parsing import parse_iso_date
from .decimal_parsing import parse_fraction, parse_optional_fraction
from .ledger_classify_cli import ledger_classify_bulk_csv, require_single_ledger_classification_request
from .ledger_lifecycle_cli import (
    ledger_archive,
    ledger_attach,
    ledger_merge,
    ledger_remove,
    ledger_reset,
    ledger_split,
    ledger_stash,
)
from .ledger_llm_cli import (
    LedgerLlmRouteArguments,
    dispatch_autosplit,
    ledger_classify_llm,
    ledger_operator_iva_derive,
    ledger_saturate_llm,
)
from .ledger_m210_classify_cli import M210LedgerClassifyOptions
from .ledger_rental_inputs import rental_link_patch_values
from .ledger_savings_inputs import savings_link_patch_values
from .ledger_support import (
    invoice_link_error_bad_parameter,
    ledger_transaction_validation_no_recovery,
    ledger_validation_bad,
    parse_amount_magnitude,
    parse_decimal_option,
    validate_business_pct_range,
)

if TYPE_CHECKING:
    from datetime import date

    from ...application.ledger.link_operation import LedgerLinkOperationResult

__all__ = [
    "ledger_archive",
    "ledger_attach",
    "ledger_merge",
    "ledger_remove",
    "ledger_reset",
    "ledger_split",
    "ledger_stash",
]


def _parse_optional_iso_date(raw: str | None, *, label: str) -> date | None:
    return parse_iso_date(raw, label=label) if raw is not None else None


def _patch_from_options(
    *, explicit: Mapping[str, object] | None = None, **values: object
) -> ManualLedgerTransactionPatch:
    """Build the patch from the options stated; ``explicit`` values are kept even when they clear a field."""
    return ManualLedgerTransactionPatch.model_validate(
        {**{key: value for key, value in values.items() if value is not None}, **(explicit or {})},
    )


def _require_add_assignable_classification(business_classification: BusinessClassification) -> None:
    """Refuse pipeline-owned states before constructing a manual add command."""
    if is_classified(business_classification) or business_classification is BusinessClassification.NOT_YET_PROCESSED:
        return
    raise bad(
        tr("cli.ledger.add.system_state_not_assignable", value=business_classification.value),
    )


def _manual_add_notices(
    *, result: LedgerAddOperationResult, idempotency_key: str | None
) -> tuple[list[Notice], list[str]]:
    """Project add advisories into the shared notice and text channels."""
    transaction = result.transaction
    if transaction is None:
        raise InternalInvariantError("ledger add notices require a successful transaction projection")
    normalized_idempotency_key = (
        idempotency_key.strip()
        if (idempotency_key is not None and idempotency_key) and idempotency_key.strip()
        else None
    )
    notices: list[Notice] = []
    extra_lines: list[str] = []
    if not result.bucket_event_ids:
        noop_message = tr(
            "cli.ledger.add.idempotent_noop",
            transaction_id=transaction.transaction_id,
        )
        notices.append(
            Notice(
                severity=NoticeSeverity.INFO,
                code="ledger.add.idempotent_noop",
                message=noop_message,
                context={
                    "transaction_id": transaction.transaction_id,
                    "idempotency_key": normalized_idempotency_key or "",
                },
            )
        )
        extra_lines.append(noop_message)
    if result.advisory_input_classification_inert:
        input_classification = result.advisory_input_classification
        if input_classification is None:
            raise InternalInvariantError("ledger add inert-classification advisory omitted its source token")
        ejercicio = int(transaction.booked_date[:4])
        inert_message = tr(
            "cli.ledger.add.input_classification_inert",
            ejercicio=ejercicio,
        )
        notices.append(
            Notice(
                severity=NoticeSeverity.WARNING,
                code="ledger.add.input_classification_inert",
                message=inert_message,
                context={
                    "ejercicio": str(ejercicio),
                    "input_classification": input_classification,
                    "sector_id": result.advisory_sector_id or "",
                },
            )
        )
        extra_lines.append(inert_message)
    _append_unmatched_sector_notice(result, notices, extra_lines)
    return notices, extra_lines


def ledger_add(
    ctx: typer.Context,
    booked_date: str,
    amount: str,
    direction: TransactionDirection,
    description: str,
    value_date: str | None = None,
    operation_date: str | None = None,
    accrual_date: str | None = None,
    currency: str = DEFAULT_CURRENCY,
    counterparty: str | None = None,
    business_classification: BusinessClassification = BusinessClassification.NOT_YET_PROCESSED,
    business_pct: str | None = None,
    category_id: str | None = None,
    taxable_base: str | None = None,
    iva_rate: str | None = None,
    iva_amount: str | None = None,
    taxable_base_eur: str | None = None,
    iva_amount_eur: str | None = None,
    recargo_amount_eur: str | None = None,
    iva_category: IvaCategory | None = None,
    deduction_fact_kind: IvaDeductionFactKind | None = None,
    investment_asset_id: str | None = None,
    iva_vehicle_use: str | None = None,
    regularized_year: str | None = None,
    counterparty_country: str | None = None,
    counterparty_identification_state: EUMemberState | None = None,
    recargo_amount: str | None = None,
    irpf_category: str | None = None,
    usage_ratio_id: str | None = None,
    prorrata_reference: str | None = None,
    art_104_tres_exclusion: Art104TresExclusion | None = None,
    input_classification: str | None = None,
    prorrata_sector: str | None = None,
    purchase_invoice_evidence_id: str | None = None,
    attachment_ids: tuple[str, ...] = (),
    notes: str = "",
    actor: str | None = None,
    idempotency_key: str | None = None,
    source_jurisdiction: str | None = None,
    account: str | None = None,
    arrendamiento: str | None = None,
    inmueble: str | None = None,
    gasto_inmobiliario: str | None = None,
    posicion: str | None = None,
    concepto_capital_mobiliario: str | None = None,
) -> None:
    """Create one manual ledger transaction through exact-profile operation custody."""
    _require_add_assignable_classification(business_classification)
    # The operation refuses the same input; this only names the accepted form in the operator's terms.
    parse_amount_magnitude(amount)
    from .operation_ledger_add import run_ledger_add

    try:
        result = run_ledger_add(
            ctx,
            booked_date=booked_date,
            amount=amount,
            direction=direction,
            description=description,
            value_date=value_date,
            operation_date=operation_date,
            accrual_date=accrual_date,
            currency=currency,
            counterparty=counterparty,
            business_classification=business_classification,
            business_pct=business_pct,
            category_id=category_id,
            taxable_base=taxable_base,
            iva_rate=iva_rate,
            iva_amount=iva_amount,
            taxable_base_eur=taxable_base_eur,
            iva_amount_eur=iva_amount_eur,
            recargo_amount_eur=recargo_amount_eur,
            iva_category=iva_category,
            deduction_fact_kind=deduction_fact_kind,
            investment_asset_id=investment_asset_id,
            iva_vehicle_use=iva_vehicle_use,
            regularized_year=regularized_year,
            counterparty_country=counterparty_country,
            counterparty_identification_state=counterparty_identification_state,
            recargo_amount=recargo_amount,
            irpf_category=irpf_category,
            usage_ratio_id=usage_ratio_id,
            prorrata_reference=prorrata_reference,
            art_104_tres_exclusion=art_104_tres_exclusion,
            input_classification=input_classification,
            prorrata_sector=prorrata_sector,
            purchase_invoice_evidence_id=purchase_invoice_evidence_id,
            attachment_ids=attachment_ids,
            notes=notes,
            actor=actor,
            idempotency_key=idempotency_key,
            source_jurisdiction=source_jurisdiction,
            own_account_id=account,
            arrendamiento=arrendamiento,
            inmueble=inmueble,
            gasto_inmobiliario=gasto_inmobiliario,
            posicion=posicion,
            concepto_capital_mobiliario=concepto_capital_mobiliario,
        )
    except ValidationError as exc:
        raise ledger_validation_bad(exc) from exc
    if result.transaction is None or result.review_status is None:
        raise InternalInvariantError("ledger add runtime returned no successful transaction projection")
    notices, extra_lines = _manual_add_notices(
        result=result,
        idempotency_key=idempotency_key,
    )

    from .ledger_results import LedgerAddResult, TransactionPayload

    transaction = result.transaction
    transaction_payload = TransactionPayload.model_validate(transaction.model_dump(mode="json"))
    output = LedgerAddResult.model_validate(
        {
            "bucket_id": str(result.profile_id),
            "transaction_id": transaction.transaction_id,
            "bucket_event_ids": list(result.bucket_event_ids),
            "review_status": result.review_status.value,
            "transaction": transaction_payload.model_dump(mode="json"),
        },
    )
    emit_envelope(
        ctx,
        command="ledger.add",
        result=output,
        lines=[
            f"{tr('cli.ledger.labels.id')}\t{transaction.transaction_id}",
            f"{tr('cli.ledger.labels.date')}\t{transaction.date}",
            f"{tr('cli.ledger.labels.amount')}\t{transaction.amount}",
            f"{tr('cli.ledger.labels.description')}\t{transaction.description}",
            f"{tr('cli.ledger.labels.review_status')}\t{result.review_status.value}",
            *extra_lines,
        ],
        notices=notices or None,
    )


def ledger_update(
    ctx: typer.Context,
    transaction_id: str,
    booked_date: str | None = None,
    value_date: str | None = None,
    operation_date: str | None = None,
    accrual_date: str | None = None,
    amount: str | None = None,
    direction: TransactionDirection | None = None,
    currency: str | None = None,
    counterparty: str | None = None,
    description: str | None = None,
    taxable_base: str | None = None,
    iva_rate: str | None = None,
    iva_amount: str | None = None,
    taxable_base_eur: str | None = None,
    iva_amount_eur: str | None = None,
    recargo_amount_eur: str | None = None,
    derive_eur_figures: bool = False,
    irpf_category: str | None = None,
    notes: str | None = None,
    group: str | None = None,
    account: str | None = None,
    actor: str | None = None,
) -> None:
    """Correct editable transaction facts through the exact-profile worker."""
    try:
        patch = _patch_from_options(
            booked_date=_parse_optional_iso_date(booked_date, label="date"),
            value_date=_parse_optional_iso_date(value_date, label="value-date"),
            operation_date=_parse_optional_iso_date(operation_date, label="operation-date"),
            accrual_date=_parse_optional_iso_date(accrual_date, label="accrual-date"),
            amount=parse_amount_magnitude(amount) if amount is not None else None,
            direction=direction,
            currency=currency,
            counterparty=counterparty,
            description=description,
            taxable_base=parse_decimal_option(taxable_base, label="taxable-base"),
            iva_rate=parse_optional_fraction(iva_rate, label="iva-rate"),
            iva_amount=parse_decimal_option(iva_amount, label="iva-amount"),
            taxable_base_eur=parse_decimal_option(taxable_base_eur, label="taxable-base-eur"),
            iva_amount_eur=parse_decimal_option(iva_amount_eur, label="iva-amount-eur"),
            recargo_amount_eur=parse_decimal_option(recargo_amount_eur, label="recargo-amount-eur"),
            derive_eur_figures=derive_eur_figures or None,
            irpf_category=irpf_category,
            notes=notes,
            group_label=group,
            own_account_id=account,
        )
    except ValidationError as exc:
        raise ledger_validation_bad(exc) from exc
    from .operation_ledger_update import run_ledger_update

    try:
        result = run_ledger_update(ctx, transaction_id=transaction_id, patch=patch, actor=actor)
    except ValidationError as exc:
        raise ledger_validation_bad(exc) from exc
    if result.outcome == "validation_error":
        details = "; ".join(result.validation_messages)
        raise bad(
            tr(
                "cli.ledger.errors.command_input_invalid",
                details=details or tr("cli.ledger.errors.command_input_invalid_fallback"),
            ),
        )
    transaction = result.transaction
    review_status = result.review_status
    if transaction is None or review_status is None:
        from cadrumo_client.contracts.contracts import RefusalCode, RefusalError

        raise RefusalError(RefusalCode.INVALID_FRAME)
    from .ledger_results import LedgerUpdateResult

    output_result = LedgerUpdateResult.model_validate(
        {
            "bucket_id": str(result.profile_id),
            "transaction_id": transaction.transaction_id,
            "bucket_event_ids": list(result.bucket_event_ids),
            "review_status": review_status,
            "transaction": transaction.model_dump(mode="json"),
            "eur_figures_effect": None if result.eur_figures_effect is None else result.eur_figures_effect.value,
        },
    )
    lines = [
        f"{tr('cli.ledger.labels.id')}\t{transaction.transaction_id}",
        f"{tr('cli.ledger.labels.date')}\t{transaction.date}",
        f"{tr('cli.ledger.labels.amount')}\t{transaction.amount}",
        f"{tr('cli.ledger.labels.description')}\t{transaction.description}",
        f"{tr('cli.ledger.labels.review_status')}\t{review_status}",
    ]
    if result.eur_figures_effect is EurFiguresEffect.REDERIVED:
        lines.append(tr("cli.ledger.eur_figures_effect.rederived"))
    elif result.eur_figures_effect is EurFiguresEffect.WITHDRAWN:
        lines.append(tr("cli.ledger.eur_figures_effect.withdrawn"))
    emit_envelope(ctx, command="ledger.update", result=output_result, lines=lines)


def _build_m210_classify_options(
    *,
    tipo_renta_code: str | None,
    gross_income_amount: str | None,
    applicable_rate: str | None,
    payer_mode: str | None,
    payer_id: str | None,
    asset_or_right_id: str | None,
) -> M210LedgerClassifyOptions:
    """Build the existing M210 option contract from the command arguments."""
    return M210LedgerClassifyOptions(
        tipo_renta_code=tipo_renta_code,
        gross_income_amount=gross_income_amount,
        applicable_rate=applicable_rate,
        payer_mode=payer_mode,
        payer_id=payer_id,
        asset_or_right_id=asset_or_right_id,
    )


def _dispatch_non_direct_classification_route(
    ctx: typer.Context,
    *,
    m210_options: M210LedgerClassifyOptions,
    transaction_id: str | None,
    classification: BusinessClassification | None,
    file: str | None,
    business_pct: str | None,
    apply: bool,
    actor: str | None,
    llm: bool,
    read_evidence: bool,
    saturate: bool,
    iva_category: IvaCategory | None,
    auto_split: bool,
    reject: bool,
    reason: str,
) -> bool:
    """Route LLM, evidence, autosplit, and M210-incompatible modes as one gate."""
    m210_options.refuse_non_direct_routes(
        llm_requested=llm,
        read_evidence=read_evidence,
        saturate=saturate,
        file=file,
        auto_split=auto_split,
    )
    if auto_split:
        dispatch_autosplit(
            ctx,
            transaction_id=transaction_id,
            classification=classification,
            file=file,
            apply=apply,
            actor=actor,
            read_evidence=read_evidence,
            reject=reject,
            reason=reason,
        )
        return True
    if llm or read_evidence:
        route_arguments: LedgerLlmRouteArguments = {
            "ctx": ctx,
            "transaction_id": transaction_id,
            "classification": classification,
            "file": file,
            "business_pct": business_pct,
            "apply": apply,
            "actor": actor,
            "read_evidence": read_evidence,
            "reject": reject,
            "reason": reason,
        }
        if saturate:
            ledger_saturate_llm(**route_arguments)
            return True
        ledger_classify_llm(**route_arguments)
        return True
    if saturate:
        ledger_operator_iva_derive(
            ctx,
            transaction_id=transaction_id,
            classification=classification,
            file=file,
            iva_category=iva_category,
            actor=actor,
        )
        return True
    return False


def _dispatch_bulk_classification_route(
    ctx: typer.Context,
    *,
    transaction_id: str | None,
    classification: BusinessClassification | None,
    file: str | None,
    actor: str | None,
) -> bool:
    """Run the existing CSV classifier when ``--file`` owns the request."""
    if file is None:
        return False
    ledger_classify_bulk_csv(
        ctx,
        transaction_id=transaction_id,
        classification=classification,
        file=file,
        actor=actor,
    )
    return True


def _require_classification_business_pct(
    classification: BusinessClassification,
    business_pct: str | None,
) -> None:
    """Enforce the domain classification/share coupling before patch validation."""
    if takes_business_share(classification) and business_pct is None:
        raise bad(tr("cli.ledger.classify.mixed_requires_business_pct"))
    if not takes_business_share(classification) and business_pct is not None:
        raise bad(tr("cli.ledger.classify.business_pct_requires_mixed"))


def _ledger_link_patch_values(
    ctx: typer.Context,
    rental: tuple[str | None, str | None, str | None],
    savings: tuple[str | None, str | None],
) -> dict[str, object]:
    """Return the explicitly given rental and savings link fields of a classify patch."""
    arrendamiento, inmueble, gasto_inmobiliario = rental
    posicion, concepto_capital_mobiliario = savings
    return {
        **rental_link_patch_values(
            ctx, arrendamiento=arrendamiento, inmueble=inmueble, gasto_inmobiliario=gasto_inmobiliario
        ),
        **savings_link_patch_values(ctx, posicion=posicion, concepto_capital_mobiliario=concepto_capital_mobiliario),
    }


def ledger_classify(
    ctx: typer.Context,
    transaction_id: str | None = None,
    classification: BusinessClassification | None = None,
    file: str | None = None,
    business_pct: str | None = None,
    category_id: str | None = None,
    taxable_base: str | None = None,
    iva_rate: str | None = None,
    iva_amount: str | None = None,
    recargo_amount: str | None = None,
    taxable_base_eur: str | None = None,
    iva_amount_eur: str | None = None,
    recargo_amount_eur: str | None = None,
    irpf_category: str | None = None,
    m210_tipo_renta_code: str | None = None,
    m210_gross_income_amount: str | None = None,
    m210_applicable_rate: str | None = None,
    m210_payer_mode: str | None = None,
    m210_payer_id: str | None = None,
    m210_asset_or_right_id: str | None = None,
    iva_category: IvaCategory | None = None,
    exemption_article: str | None = None,
    deduction_fact_kind: IvaDeductionFactKind | None = None,
    investment_asset_id: str | None = None,
    iva_vehicle_use: str | None = None,
    regularized_year: str | None = None,
    counterparty_country: str | None = None,
    counterparty_identification_state: EUMemberState | None = None,
    arrendamiento: str | None = None,
    inmueble: str | None = None,
    gasto_inmobiliario: str | None = None,
    posicion: str | None = None,
    concepto_capital_mobiliario: str | None = None,
    actor: str | None = None,
    reaffirm: bool = False,
    llm: bool = False,
    apply: bool = False,
    saturate: bool = False,
    read_evidence: bool = False,
    auto_split: bool = False,
    reject: bool = False,
    reason: str | None = None,
) -> None:
    """Classify one ledger transaction (positional id), via LLM (--llm), or in bulk (--file)."""
    m210_options = _build_m210_classify_options(
        tipo_renta_code=m210_tipo_renta_code,
        gross_income_amount=m210_gross_income_amount,
        applicable_rate=m210_applicable_rate,
        payer_mode=m210_payer_mode,
        payer_id=m210_payer_id,
        asset_or_right_id=m210_asset_or_right_id,
    )
    if _dispatch_non_direct_classification_route(
        ctx,
        m210_options=m210_options,
        transaction_id=transaction_id,
        classification=classification,
        file=file,
        business_pct=business_pct,
        apply=apply,
        actor=actor,
        llm=llm,
        read_evidence=read_evidence,
        saturate=saturate,
        iva_category=iva_category,
        auto_split=auto_split,
        reject=reject,
        reason=reason or "",
    ):
        return
    if file is not None and _dispatch_bulk_classification_route(
        ctx,
        transaction_id=transaction_id,
        classification=classification,
        file=file,
        actor=actor,
    ):
        return

    transaction_id, classification = require_single_ledger_classification_request(
        transaction_id=transaction_id,
        classification=classification,
        reason=reason,
    )
    # Category membership is resolved under the worker's pinned authority;
    # keep only the CLI's historical blank-as-omitted behavior here.
    normalized_category_id = category_id.strip() if category_id is not None else None
    validated_category_id = normalized_category_id or None
    _require_classification_business_pct(classification, business_pct)
    # A leaked `pydantic.ValidationError` (negative `--taxable-base`,
    # an illegal field combination) is otherwise wrapped by the generic
    # CLI boundary into "command input failed validation. Run config
    # repair" — a misleading hint, since `config repair` cannot fix a
    # bad CLI argument. Catch it here and surface the real validator
    # cause, matching the `ledger add` / `ledger review` treatment.
    try:
        parsed_business_pct = validate_business_pct_range(parse_optional_fraction(business_pct, label="business-pct"))
        patch = _patch_from_options(
            business_classification=classification,
            business_pct=parsed_business_pct,
            category_id=validated_category_id,
            taxable_base=parse_decimal_option(taxable_base, label="taxable-base"),
            iva_rate=parse_optional_fraction(iva_rate, label="iva-rate"),
            iva_amount=parse_decimal_option(iva_amount, label="iva-amount"),
            recargo_amount=parse_decimal_option(recargo_amount, label="recargo-amount"),
            taxable_base_eur=parse_decimal_option(taxable_base_eur, label="taxable-base-eur"),
            iva_amount_eur=parse_decimal_option(iva_amount_eur, label="iva-amount-eur"),
            recargo_amount_eur=parse_decimal_option(recargo_amount_eur, label="recargo-amount-eur"),
            irpf_category=irpf_category,
            iva_category=iva_category,
            exemption_article=exemption_article,
            deduction_fact_kind=deduction_fact_kind,
            investment_asset_id=investment_asset_id,
            iva_vehicle_use=iva_vehicle_use,
            regularized_year=regularized_year,
            counterparty_country=counterparty_country,
            counterparty_identification_state=counterparty_identification_state,
            explicit=_ledger_link_patch_values(
                ctx,
                (arrendamiento, inmueble, gasto_inmobiliario),
                (posicion, concepto_capital_mobiliario),
            ),
            notes=reason,
        )
        parsed_m210_gross_income_amount = parse_decimal_option(
            m210_options.gross_income_amount,
            label="m210-gross-income-amount",
        )
        parsed_m210_applicable_rate = parse_optional_fraction(
            m210_options.applicable_rate,
            label="m210-applicable-rate",
        )
    except ValidationError as exc:
        raise ledger_validation_bad(exc) from exc
    except TransactionValidationError as exc:
        raise ledger_transaction_validation_no_recovery(exc) from None
    from .operation_ledger_classify import run_ledger_classify

    try:
        result = run_ledger_classify(
            ctx,
            transaction_id=transaction_id,
            classification=classification,
            patch=patch,
            business_pct=parsed_business_pct,
            m210_tipo_renta_code=m210_options.tipo_renta_code,
            m210_gross_income_amount=parsed_m210_gross_income_amount,
            m210_applicable_rate=parsed_m210_applicable_rate,
            m210_payer_mode=m210_options.payer_mode,
            m210_payer_id=m210_options.payer_id,
            m210_asset_or_right_id=m210_options.asset_or_right_id,
            actor=actor,
            reaffirm=reaffirm,
        )
    except ValidationError as exc:
        raise ledger_validation_bad(exc) from exc
    _emit_single_classification(ctx, result, reaffirm, transaction_id=transaction_id)


def ledger_allocate(
    ctx: typer.Context,
    transaction_id: str,
    business_pct: str,
    category_id: str | None = None,
    usage_ratio_id: str | None = None,
    prorrata_reference: str | None = None,
    actor: str | None = None,
) -> None:
    """Record business/private proportionality through the exact-profile worker."""
    parsed_business_pct = parse_fraction(business_pct, label="business-pct")
    validate_business_pct_range(parsed_business_pct)
    from .operation_ledger_allocate import run_ledger_allocate

    projection = run_ledger_allocate(
        ctx,
        transaction_id=transaction_id,
        business_pct=parsed_business_pct,
        category_id=(category_id or "").strip() or None,
        usage_ratio_id=usage_ratio_id,
        prorrata_reference=prorrata_reference,
        actor=actor,
    )
    transaction = projection.transaction
    review_status = projection.review_status
    if transaction is None or review_status is None:
        raise InternalInvariantError("an allocated result carries its transaction and review status")
    from .ledger_results import LedgerAllocateResult

    result = LedgerAllocateResult.model_validate(
        {
            "bucket_id": str(projection.profile_id),
            "transaction_id": transaction.transaction_id,
            "bucket_event_ids": list(projection.bucket_event_ids),
            "review_status": review_status.value,
            "transaction": transaction.model_dump(mode="json"),
        },
    )
    emit_envelope(
        ctx,
        command="ledger.allocate",
        result=result,
        lines=[
            f"{tr('cli.ledger.labels.id')}\t{transaction.transaction_id}",
            f"{tr('cli.ledger.labels.date')}\t{transaction.date}",
            f"{tr('cli.ledger.labels.amount')}\t{transaction.amount}",
            f"{tr('cli.ledger.labels.description')}\t{transaction.description}",
            f"{tr('cli.ledger.labels.review_status')}\t{review_status.value}",
        ],
    )


def _link_refusal(outcome: LedgerLinkOperationResult) -> typer.BadParameter:
    """Map the closed worker refusal reason to its existing operator message."""
    reason = outcome.reason
    if reason == "ambiguous_invoice":
        return bad(
            tr(
                "application.invoices.lifecycle.errors.ambiguous_invoice_prefix",
                invoice_id=outcome.invoice_id,
                candidates=", ".join(outcome.candidate_invoice_ids),
            )
        )
    if reason == "cross_bucket_invoice":
        return bad(tr("cli.ledger.link.errors.cross_bucket_invoice"))
    if reason == "transaction_takes_no_invoice":
        return bad(tr("cli.ledger.link.errors.transaction_takes_no_invoice"))
    if reason == "missing_invoice":
        return bad(tr("cli.ledger.link.errors.invoice_not_found"))
    return invoice_link_error_bad_parameter()


def ledger_link(
    ctx: typer.Context,
    transaction_id: str,
    invoice_id: str,
    actor: str | None = None,
) -> None:
    """Bind a transaction to one reconciliation-catalogue invoice, atomically."""
    from .operation_ledger_export_link import link_ledger_invoice_for_cli

    outcome = link_ledger_invoice_for_cli(
        ctx,
        transaction_id=transaction_id,
        invoice_id=invoice_id,
        actor=actor,
    )
    if outcome.outcome == "refused":
        raise _link_refusal(outcome)
    projection = outcome.projection
    if projection is None:
        raise invoice_link_error_bad_parameter()

    payload: dict[str, object] = {
        "operation": "ledger.link",
        "bucket_id": projection.bucket_id,
        "transaction_id": projection.transaction_id,
        "invoice_id": projection.invoice_id,
        "actor": projection.actor,
    }
    lines = [
        "operation\tledger.link",
        f"bucket\t{projection.bucket_id}",
        f"transaction_id\t{projection.transaction_id}",
        f"actor\t{projection.actor}",
        f"invoice_id\t{projection.invoice_id}",
    ]
    from .ledger_results import LedgerLinkResult

    emit_envelope(
        ctx,
        command="ledger.link",
        result=LedgerLinkResult.model_validate(payload),
        lines=lines,
    )


def _unlink_refusal(error: InvoiceUnlinkRefusedError) -> typer.BadParameter:
    """Map the closed worker refusal cause to its operator message and next step."""
    cause = error.cause
    if cause is InvoiceUnlinkCause.LINK_NOT_FOUND:
        return bad(tr("cli.ledger.unlink.errors.link_not_found"))
    if cause is InvoiceUnlinkCause.TRANSACTION_CHANGED:
        return bad(tr("cli.ledger.unlink.errors.transaction_changed"))
    if cause is InvoiceUnlinkCause.INVOICE_CHANGED:
        return bad(tr("cli.ledger.unlink.errors.invoice_changed"))
    return bad(tr("cli.ledger.unlink.errors.finalized_calculation_reference"))


def ledger_unlink(
    ctx: typer.Context,
    transaction_id: str,
    invoice_id: str,
    actor: str | None = None,
) -> None:
    """Remove a transaction's link to one reconciliation-catalogue invoice; the history keeps both."""
    from .operation_ledger_unlink import unlink_ledger_invoice_for_cli

    try:
        unlinked = unlink_ledger_invoice_for_cli(
            ctx,
            transaction_id=transaction_id,
            invoice_id=invoice_id,
            actor=actor,
        )
    except InvoiceUnlinkRefusedError as refusal:
        raise _unlink_refusal(refusal) from refusal

    result = unlinked.result
    payload = {
        "operation": "ledger.unlink",
        "bucket_id": str(result.profile_id),
        "transaction_id": result.transaction_id,
        "invoice_id": result.invoice_id,
        "actor": result.actor,
        "invoice_linked_transaction_ids": list(result.invoice_linked_transaction_ids),
        "bucket_event_ids": list(result.bucket_event_ids),
    }
    lines = [
        "operation\tledger.unlink",
        f"bucket\t{result.profile_id}",
        f"transaction_id\t{result.transaction_id}",
        f"actor\t{result.actor}",
        f"invoice_id\t{result.invoice_id}",
    ]
    from .ledger_results import LedgerUnlinkResult

    emit_envelope(
        ctx,
        command="ledger.unlink",
        result=LedgerUnlinkResult.model_validate(payload),
        lines=lines,
    )


def _refuse_needs_withholding_category(transaction_id: str) -> CliRefusedBoundaryError:
    """Say what the movement is missing, and attach the command that supplies it.

    The sentence and its fix are the catalogue words the window serves for the
    same refusal; the command path and its inputs are resolved from the live
    command tree, never written here.
    """
    from ...application.ledger.classify_validation import needs_withholding_category_verdict
    from ...application.ledger.staged_check_words import BLOCKER_FIX_LOCALE_KEYS
    from ...domain.transactions.gross_validation import GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY
    from .common import attach_cli_policy_verdict

    refusal = tr(GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY)
    fix = tr(BLOCKER_FIX_LOCALE_KEYS["needs_withholding_category"])
    details = f"{refusal} {fix}"
    return attach_cli_policy_verdict(
        CliRefusedBoundaryError(
            translated_message="cli.ledger.errors.command_input_invalid",
            context={"details": details},
        ),
        verdict=needs_withholding_category_verdict(transaction_id=transaction_id),
    )


def _emit_single_classification(
    ctx: typer.Context, result: LedgerClassifyOperationResult, reaffirm: bool, *, transaction_id: str
) -> None:
    """Refuse an incomplete result before emitting its settled classification."""
    if result.outcome == "validation_error":
        if result.validation_kind == "needs_withholding_category":
            raise _refuse_needs_withholding_category(transaction_id)
        if result.validation_kind == "m210_incoming_only":
            raise bad(tr("cli.ledger.classify.m210_incoming_only"))
        if result.validation_kind == "m210_required_options":
            raise bad(tr("cli.ledger.classify.m210_required_options"))
        details = "; ".join(result.validation_messages)
        raise bad(
            tr(
                "cli.ledger.errors.command_input_invalid",
                details=details or tr("cli.ledger.errors.command_input_invalid_fallback"),
            ),
        )
    transaction = result.transaction
    review_status = result.review_status
    if transaction is None or review_status is None:
        from cadrumo_client.contracts.contracts import RefusalCode, RefusalError

        raise RefusalError(RefusalCode.INVALID_FRAME)
    from .ledger_results import LedgerClassifySingleResult, TransactionPayload

    transaction_payload = TransactionPayload.model_validate(transaction.model_dump(mode="json"))
    output_result = LedgerClassifySingleResult.model_validate(
        {
            "bucket_id": str(result.profile_id),
            "transaction_id": transaction.transaction_id,
            "bucket_event_ids": list(result.bucket_event_ids),
            "review_status": review_status,
            "transaction": transaction_payload.model_dump(mode="json"),
        },
    )
    emit_envelope(
        ctx,
        command="ledger.classify",
        result=output_result,
        lines=[
            *([tr("cli.ledger.classify.reaffirmed")] if reaffirm else []),
            f"{tr('cli.ledger.labels.id')}\t{transaction.transaction_id}",
            f"{tr('cli.ledger.labels.date')}\t{transaction.date}",
            f"{tr('cli.ledger.labels.amount')}\t{transaction.amount}",
            f"{tr('cli.ledger.labels.description')}\t{transaction.description}",
            f"{tr('cli.ledger.labels.review_status')}\t{review_status}",
        ],
    )


def _append_unmatched_sector_notice(
    result: LedgerAddOperationResult, notices: list[Notice], extra_lines: list[str]
) -> None:
    """Append the unmatched-sector advisory after the add and inert-input notices."""
    if result.advisory_sector_unmatched:
        sector_id = result.advisory_sector_id
        if sector_id is None:
            raise InternalInvariantError("ledger add unmatched-sector advisory omitted its sector")
        unmatched_message = tr("cli.ledger.add.sector_unmatched", sector_id=sector_id)
        notices.append(
            Notice(
                severity=NoticeSeverity.WARNING,
                code="ledger.add.sector_unmatched",
                message=unmatched_message,
                context={"sector_id": sector_id},
            )
        )
        extra_lines.append(unmatched_message)
