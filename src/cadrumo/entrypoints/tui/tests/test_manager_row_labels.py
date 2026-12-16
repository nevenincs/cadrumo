"""A row belonging to one instance of a repeated fact must say which.

A taxpayer with three socios gets three rows whose labels are the same
translated schema label three times over. The path that tells them apart
is shown only once a row is opened, so without the instance on the row the
page lists nine indistinguishable cells and asks the operator to guess.

Asserted through the one authority both render paths read, because the
full rebuild and the in-place cell update must write identical strings —
the incremental path compares exactly these tuples to decide which cells
moved, so a second spelling would leave edited rows drifting from their
unedited siblings.
"""

from __future__ import annotations

import pytest

from ....application.user_profile.overview import ProfileFieldChoice, ProfileFieldView
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.published_authority import (
    leased_profile_create_context,
)
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ..profile.overview import ProfileManagerScreen

pytestmark = [
    pytest.mark.unit,
    pytest.mark.hex_entrypoint,
    pytest.mark.usefixtures("authority_operation"),
]


def _row(**overrides: object) -> ProfileFieldView:
    return ProfileFieldView.model_validate(
        {
            "path": "attribution_entity_socios.0.nif",
            "label": "NIF",
            "value": "B12345678",
            "masked": False,
            "required": False,
            **overrides,
        },
    )


def test_an_instance_row_is_named_by_its_instance() -> None:
    _state, label, value = ProfileManagerScreen.rendered_row(_row(row_index="0"))

    assert label.startswith("0")
    assert label.endswith("NIF")
    assert value == "B12345678"


def test_two_instances_of_one_field_render_distinguishable_labels() -> None:
    """The point of the whole exercise, asserted as inequality."""

    first = ProfileManagerScreen.rendered_row(_row(row_index="0"))[1]
    second = ProfileManagerScreen.rendered_row(_row(row_index="1"))[1]

    assert first != second


def test_an_ordinary_row_is_labelled_exactly_as_before() -> None:
    """No instance, no decoration: every unrepeated field must read unchanged."""

    _state, label, _value = ProfileManagerScreen.rendered_row(
        _row(path="identity.tax_id", label="NIF"),
    )

    assert label == "NIF"


def test_a_required_instance_row_keeps_its_required_mark() -> None:
    """Both decorations are additive; neither may displace the other."""

    _state, label, _value = ProfileManagerScreen.rendered_row(
        _row(row_index="2", required=True),
    )

    assert label.startswith("2")
    assert label.endswith("*")


def test_a_closed_choice_row_renders_its_operator_label_not_its_token() -> None:
    storage_value = "app_request"
    operator_label = "Request in app"
    _state, _label, rendered = ProfileManagerScreen.rendered_row(
        _row(
            path="auth.clave_movil_route",
            label="Cl@ve Móvil route",
            value=storage_value,
            choices=(ProfileFieldChoice(value=storage_value, label=operator_label),),
        ),
    )

    assert rendered == operator_label
    assert storage_value not in rendered


def test_the_shipped_clave_route_row_never_renders_app_request(authority_operation: PinnedAuthorityOperation) -> None:
    from ....application.user_profile.overview import build_profile_overview
    from ....core.i18n.render import tr

    storage_value = "app_request"
    record = create_user_profile_record(
        setup_state=ProfileSetupState.COMPLETE,
        profile_id="00000000-0000-4000-8000-0000000000c1",
        facts=(UserProfileFact(path="auth.clave_movil_route", value=storage_value),),
        context=leased_profile_create_context(),
    )
    overview = build_profile_overview(
        record, schema=leased_profile_create_context().schema, authority=authority_operation
    )
    route = next(
        field for section in overview.sections for field in section.fields if field.path == "auth.clave_movil_route"
    )

    rendered = ProfileManagerScreen.rendered_row(route)[2]
    assert rendered == tr("flows.manager.action.auth_clave_movil_route_app_request")
    assert storage_value not in rendered
