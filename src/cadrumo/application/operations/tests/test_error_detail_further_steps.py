"""A refusal's further steps travel beside its first one, and never without it."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ....core.external_constants import OutputLanguage
from ..error_detail import OperationErrorDetailKind, OperationErrorDetailV1
from ..next_step import OperationOpenProfileFieldStepV1

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _step(path: str) -> OperationOpenProfileFieldStepV1:
    return OperationOpenProfileFieldStepV1(path=path, words=f"Rellena {path}")


def _detail(**steps: object) -> OperationErrorDetailV1:
    return OperationErrorDetailV1.model_validate(
        {
            "kind": OperationErrorDetailKind.REGISTERED_ERROR,
            "error_code": "REFUSED_MODELO_PROFILE_READINESS",
            "message_key": None,
            "context": (),
            "refusal_words": "Completa antes estos datos de perfil.",
            "refusal_words_language": OutputLanguage.ES,
            **steps,
        }
    )


def test_further_steps_round_trip_beside_the_first() -> None:
    detail = _detail(next_step=_step("identity.tax_id"), further_steps=(_step("iva.regime"),))

    restored = OperationErrorDetailV1.model_validate_json(detail.model_dump_json())

    assert restored.further_steps == (_step("iva.regime"),)


def test_further_steps_without_a_first_step_are_refused() -> None:
    with pytest.raises(ValidationError):
        _detail(further_steps=(_step("iva.regime"),))
