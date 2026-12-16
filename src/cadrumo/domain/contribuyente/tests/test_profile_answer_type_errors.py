from __future__ import annotations

from collections.abc import Callable

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ....core.errors.hierarchy import ProfileAnswerTypeError
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ..ccaa import CCAA
from ..descendant_facts import parse_descendiente_flag

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def parse_descendiente_discapacidad_with_wrong_type(authority: GovernedFactSource) -> None:
    parse_descendiente_flag("NACIMIENTO=2010-01-01,DISCAPACIDAD=50", authority=authority)


def parse_ccaa_label_with_unknown_value(*, authority: GovernedFactSource) -> None:
    CCAA.from_label("xyzzy", authority=authority)


@pytest.mark.parametrize(
    "call",
    (
        parse_descendiente_discapacidad_with_wrong_type,
        lambda _authority: parse_ccaa_label_with_unknown_value(authority=pinned_operation_for_tests()),
    ),
)
def test_profile_answer_type_error_raise_sites(
    call: Callable[[GovernedFactSource], object], governed_fact_scope: PinnedAuthorityOperation
) -> None:
    with pytest.raises(ProfileAnswerTypeError) as raised:
        call(governed_fact_scope)

    assert raised.type is ProfileAnswerTypeError
