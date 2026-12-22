"""The typed refusals of the row fact grammars, and the leaf each one names."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ValidationError

from ...core.errors.hierarchy import CadrumoError, ProfileAnswerTypeError


def refuse_row_fact(message: str, *, leaf: str) -> ProfileAnswerTypeError:
    """Return the typed refusal of one row fact, naming its leaf."""
    return ProfileAnswerTypeError(message, context={"key": leaf})


def validation_error_leaf(error: ValidationError) -> str:
    """Return the leaf a record model's refusal names, or ``row`` when it names none."""
    for item in error.errors():
        ctx = item.get("ctx")
        raised = ctx.get("error") if ctx is not None else None
        cause = raised.__cause__ if isinstance(raised, BaseException) else None
        context = (cause.context if isinstance(cause, CadrumoError) else None) or {}
        key = context.get("key")
        if isinstance(key, str):
            return key
        if item["loc"]:
            return str(item["loc"][-1])
    return "row"


def validated_row[ModelT: BaseModel](model: type[ModelT], data: Mapping[str, object]) -> ModelT:
    """Validate one record, turning a model refusal into the typed refusal that names its leaf."""
    try:
        return model.model_validate(data, strict=False)
    except ValidationError as error:
        raise refuse_row_fact("the stated facts do not cohere", leaf=validation_error_leaf(error)) from error


__all__ = ["refuse_row_fact", "validated_row", "validation_error_leaf"]
