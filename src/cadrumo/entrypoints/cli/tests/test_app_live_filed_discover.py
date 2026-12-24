"""Conformance and behaviour for the ``app live filed discover`` verb.

The envelope-level conformance cases are written out explicitly here rather than
left to the shared parametrised gates in ``test_json_schema_conformance.py``.
Those gates parametrise over the immutable command-spec schema projection at COLLECTION
time, and that module imports only the ``config`` payload modules -- so the whole
``app.live.*`` schema family, including the two shipped ``filed`` verbs, never
reaches ``test_registered_schema_envelope_round_trips`` or
``test_registered_schema_has_no_bespoke_notice_field``. Relying on those cases
here would be a green that never ran. The two properties are therefore asserted
directly against this verb's schema.

The behaviour cases cover what the verb tells the operator. The result payload
and the notices are built by pure functions over a
:class:`FiledDiscoverPublicResultV1`, so they are exercised without a live
session -- which is the point of the design, not a shortcut around it.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from ....application.live.filed_history_discovery import (
    ExpectedFiledDeclarationGrid,
    RegisterReadingAvailability,
    filed_history_discovery_report,
)
from ....application.live.filed_read_operation import FiledDiscoverPublicResultV1, filed_discover_public_result
from ....application.live.tests.walked_register_questions import listed_nothing_availability
from ....core.json_contract import NoticeSeverity, SchemaEnvelope
from ..app_live_command_specs import LIVE_COMMAND_SPECS
from ..app_live_commands import filed_discover_notices, filed_discover_result_and_lines
from ..app_live_filed_results import FiledDiscoverResult

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_SCHEMA_KEY = "app.live.filed.discover"


def _offered_100_2024() -> RegisterReadingAvailability:
    """A register reading offering one pair the profile below never expects, with nothing listed for it."""
    return listed_nothing_availability(("100", 2024))


def _expects_303_2025() -> ExpectedFiledDeclarationGrid:
    return ExpectedFiledDeclarationGrid(
        modelos=("303",),
        ejercicios=(2025,),
        activity_start_declared=True,
    )


def _public(
    expected: ExpectedFiledDeclarationGrid, availability: RegisterReadingAvailability | None
) -> FiledDiscoverPublicResultV1:
    return filed_discover_public_result(filed_history_discovery_report(expected=expected, availability=availability))


def _profile_report() -> FiledDiscoverPublicResultV1:
    return _public(_expects_303_2025(), None)


def _both_signals_report() -> FiledDiscoverPublicResultV1:
    return _public(_expects_303_2025(), _offered_100_2024())


def _register_only_report() -> FiledDiscoverPublicResultV1:
    return _public(ExpectedFiledDeclarationGrid(), _offered_100_2024())


# --------------------------------------------------------------- conformance


def test_the_verb_registers_its_schema() -> None:
    spec = next(spec for spec in LIVE_COMMAND_SPECS if spec.result_schema.identity == _SCHEMA_KEY)
    assert spec.result_schema.target is not None
    assert spec.result_schema.target.qualname == FiledDiscoverResult.__name__


def test_the_schema_specialises_the_shared_envelope() -> None:
    envelope_cls = cast(Any, SchemaEnvelope)[FiledDiscoverResult]
    assert envelope_cls.__pydantic_generic_metadata__["args"] == (FiledDiscoverResult,)


def test_the_schema_carries_no_bespoke_notice_field() -> None:
    forbidden = {
        "next",
        "suggestion",
        "suggestions",
        "hint",
        "hints",
        "advisory",
        "advisories",
        "source_advisories",
    }
    offending = sorted(
        name
        for name in FiledDiscoverResult.model_fields
        if name in forbidden or name.endswith(("_advisory", "_advisories"))
    )
    assert offending == []


def test_the_result_survives_a_strict_json_roundtrip() -> None:
    result, _lines = filed_discover_result_and_lines(_profile_report())
    assert FiledDiscoverResult.model_validate_json(result.model_dump_json()) == result


# ------------------------------------------------------------------ payload


def test_a_pair_the_register_only_offers_is_counted_and_not_listed() -> None:
    result, lines = filed_discover_result_and_lines(_both_signals_report())

    assert result.filed == []
    assert [(pair.modelo, pair.ejercicio) for pair in result.expected] == [("303", 2025)]
    assert (result.profile_expected_count, result.offered_only_count) == (1, 1)
    assert result.carries_a_taxpayer_specific_denominator is True
    assert not any(line.startswith(("filed=", "expected=100")) for line in lines)


@pytest.mark.parametrize(
    ("availability", "filed"),
    [
        pytest.param(None, None, id="register-not-read"),
        pytest.param(listed_nothing_availability(("100", 2024)), None, id="not-searched"),
        pytest.param(listed_nothing_availability(("303", 2025)), False, id="searched-and-not-listed"),
    ],
)
def test_an_expected_return_is_absent_only_where_the_register_was_searched(
    availability: RegisterReadingAvailability | None, filed: bool | None
) -> None:
    result, lines = filed_discover_result_and_lines(_public(_expects_303_2025(), availability))

    assert [pair.filed for pair in result.expected] == [filed]
    assert f"expected=303\t2025\tfiled={'unknown' if filed is None else filed}" in lines


# ------------------------------------------------------------------ notices


def test_the_register_scope_caveat_always_fires() -> None:
    # The caveat is unconditional because the misreading it guards against does
    # not depend on how many register-only pairs came back: it is about what the
    # option list establishes at all.
    for report in (_profile_report(), _register_only_report()):
        codes = [notice.code for notice in filed_discover_notices(report)]
        assert "live.filed.discover.register_options_scope_unconfirmed" in codes


def test_a_report_with_a_profile_denominator_raises_no_warning() -> None:
    notices = filed_discover_notices(_profile_report())
    assert [notice.severity for notice in notices] == [NoticeSeverity.INFO]


def test_a_report_without_a_profile_denominator_warns() -> None:
    notices = filed_discover_notices(_register_only_report())
    warnings = [notice for notice in notices if notice.severity is NoticeSeverity.WARNING]
    assert len(warnings) == 1
    assert warnings[0].code == "live.filed.discover.no_taxpayer_specific_denominator"


def test_every_notice_message_resolves_to_real_copy() -> None:
    # A notice whose message is still its locale key would put the key itself in
    # front of the operator, which is the failure the locale honesty gate exists
    # for; assert it here too because this verb's notices are its whole caveat.
    for report in (_profile_report(), _register_only_report()):
        for notice in filed_discover_notices(report):
            assert notice.message
            assert "cli.app.live.filed." not in notice.message


def test_every_notice_carries_machine_queryable_context() -> None:
    for notice in filed_discover_notices(_register_only_report()):
        assert notice.context is not None and notice.context
        assert all(isinstance(value, str) for value in notice.context.values())
