"""Restore a request's records at the operation boundary, so a broken fact is a worded refusal, not a decode failure."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import ValidationError

from ...domain.renta.actividad_asset.errors import (
    ActividadAssetError,
    ActividadAssetValidationError,
    combined_refusal,
)


def registered_refusal(error: ValidationError) -> ActividadAssetError:
    """Name the registered refusal a record validation failed with, every fault of it at once.

    A cross-field rule raises a registered refusal with its reason key and facts, and the validation
    boundary carries it as the cause of the failure it reports. Any other fault is worded by
    ``request_record_invalid``, whose only fact is the field it concerns. Several faults are one
    refusal naming each, so a caller corrects every fact in one pass.
    """
    faults: list[ActividadAssetError] = []
    for item in error.errors():
        raised = (item.get("ctx") or {}).get("error")
        cause = getattr(raised, "__cause__", None)
        if isinstance(cause, ActividadAssetError):
            faults.append(cause)
            continue
        faults.append(
            ActividadAssetValidationError(
                context={"field": ".".join(str(part) for part in item["loc"])},
                translated_message="ledger.actividad_asset.errors.request_record_invalid",
            )
        )
    refusal = combined_refusal(faults)
    if refusal is None:
        return ActividadAssetValidationError(
            context={"field": ""}, translated_message="ledger.actividad_asset.errors.request_record_invalid"
        )
    return refusal


def restoring[ResultT](build: Callable[[], ResultT]) -> ResultT:
    """Run a record restoration and raise a record's failure as the registered refusal it carries."""
    try:
        return build()
    except ValidationError as error:
        raise registered_refusal(error) from error


__all__ = ["registered_refusal", "restoring"]
