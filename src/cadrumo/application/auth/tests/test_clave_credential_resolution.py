"""Application-policy tests for profile-borne Cl@ve credential resolution.

The active profile is the authority for the credentials a Cl@ve mode
needs, and the environment settings remain the fallback so an operator who
configured Cl@ve through a dotenv keeps working. Resolution alone is not
enough: the outbound providers read their credentials from
:class:`Settings`, so each test that asserts a profile value wins also
asserts that value reaches the settings the provider will read. Otherwise
the guard would pass and the provider would still refuse for a value the
profile plainly holds.

The suite supplies application-owned profile facts through an inward fake.
Profile-store registration and unlocked-session integration belong in the
persistence adapter tests; these cases focus on the application precedence
and refusal contract.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic import SecretStr

from cadrumo.application.tests.operator_scope_fakes import build_inward_operator_scope_ports_for_active_route
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.tests.published_authority import published_profile_schema
from cadrumo.domain.user_profile.errors import ProfileSchemaValidationError
from cadrumo.domain.user_profile.values import ProfileSetupState

from ....core.auth_provider import AuthProviderKind, ClaveMovilRoute
from ....core.config import Settings, override_settings
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...user_profile.preflight import build_profile_preflight_requirement
from .. import sessions
from ..sessions import (
    ClaveAuthFacts,
    ClaveCredentialsIncompleteError,
    clave_auth_facts_from_profile_values,
    prepare_clave_auth,
)
from .leased_profile_authority import leased_profile_decode_context

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_OPERATOR_SCOPE_PORTS = build_inward_operator_scope_ports_for_active_route()
_TAX_ID = "12345678Z"
_OTHER_TAX_ID = "00001005Q"
_NIE = "X0001500M"
_SOPORTE = "E12345678"
_FECHA_VALIDEZ = "2030-01-01"

_ACTIVE_PROFILE_FACTS = ClaveAuthFacts()


def _register_profile(**overrides: str) -> None:
    global _ACTIVE_PROFILE_FACTS

    facts = {"identity.tax_id": _TAX_ID}
    facts.update(overrides)
    _ACTIVE_PROFILE_FACTS = clave_auth_facts_from_profile_values(
        facts,
        profile_setup_state=ProfileSetupState.COMPLETE,
    )


@pytest.fixture(scope="module")
def _profile_fact_operation() -> Iterator[PinnedAuthorityOperation]:
    """Expose the published tax-ID declaration through one pinned test reader."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


@pytest.fixture(autouse=True)
def _bind_profile_facts(
    monkeypatch: pytest.MonkeyPatch,
    _profile_fact_operation: PinnedAuthorityOperation,
) -> Iterator[PinnedAuthorityOperation]:
    """Inject one explicit application-owned profile-facts capability per test."""

    global _ACTIVE_PROFILE_FACTS
    _ACTIVE_PROFILE_FACTS = ClaveAuthFacts()
    monkeypatch.setattr(
        sessions,
        "active_profile_auth_facts",
        lambda **_: _ACTIVE_PROFILE_FACTS,
    )
    with validating_governed_facts(_profile_fact_operation):
        yield _profile_fact_operation


@pytest.mark.parametrize(
    ("provider", "setting"),
    [
        (AuthProviderKind.CLAVE_MOVIL, "cadrumo_clave_movil_dni_nie"),
        (AuthProviderKind.CLAVE_PERMANENTE, "cadrumo_clave_permanente_dni_nie"),
    ],
)
def test_profile_tax_id_is_the_clave_identity_when_none_is_stored_apart(
    provider: AuthProviderKind, setting: str, _bind_profile_facts: PinnedAuthorityOperation
) -> None:
    """A profile that recorded its NIF/NIE is never asked for it again.

    The person signing in is the taxpayer the profile describes, so the
    recorded tax identifier is the Cl@ve identity. The settings carry a
    different identity, so a pass cannot be explained by the fallback: the
    profile's tax identifier must reach the settings the provider reads.
    """

    _register_profile(**{"auth.clave_movil_route": ClaveMovilRoute.QR.value})
    with override_settings(**{setting: SecretStr(_OTHER_TAX_ID)}) as settings:
        bound, expected_identity = prepare_clave_auth(
            settings,
            provider,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _TAX_ID
    bound_identity = getattr(bound, setting)
    assert isinstance(bound_identity, SecretStr)
    assert bound_identity.get_secret_value() == _TAX_ID


def test_a_profile_that_never_chose_a_route_signs_in_with_the_app_request(
    monkeypatch: pytest.MonkeyPatch, _bind_profile_facts: PinnedAuthorityOperation
) -> None:
    """An unchosen route is the app request, never a QR code and never a refusal.

    The settings are built with the route variable absent from the process
    environment, so the model default is what decides; the DNI contraste is
    on the profile so the default route can complete.
    """
    monkeypatch.delenv("CADRUMO_CLAVE_PREFER_NON_QR", raising=False)
    _register_profile(**{"auth.fecha_validez": _FECHA_VALIDEZ})
    settings = Settings(cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID), cadrumo_clave_movil_dni_fecha=None)
    assert "cadrumo_clave_prefer_non_qr" not in settings.model_fields_set

    bound, expected_identity = prepare_clave_auth(
        settings,
        AuthProviderKind.CLAVE_MOVIL,
        operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        profile_decode_context=leased_profile_decode_context(),
        authority=_bind_profile_facts,
    )

    assert expected_identity == _TAX_ID
    assert bound.cadrumo_clave_prefer_non_qr is True
    assert bound.cadrumo_clave_movil_dni_fecha == _FECHA_VALIDEZ


def test_an_unchosen_route_without_a_contraste_names_the_missing_contraste(
    monkeypatch: pytest.MonkeyPatch, _bind_profile_facts: PinnedAuthorityOperation
) -> None:
    """The default route needs the contraste, so its absence is the refusal.

    The operator who never chose a route is not told to choose one; they
    are told which document fact the default route still needs.
    """
    monkeypatch.delenv("CADRUMO_CLAVE_PREFER_NON_QR", raising=False)
    _register_profile()
    settings = Settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
        cadrumo_clave_movil_nie_soporte=None,
        cadrumo_clave_movil_dni_fecha=None,
    )
    with pytest.raises(ClaveCredentialsIncompleteError) as raised:
        prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    schema = published_profile_schema()
    assert raised.value.translated_message == "application.auth.sessions.errors.clave_contraste_missing"
    assert raised.value.context == {
        "provider": "clave_movil",
        "nie_field": build_profile_preflight_requirement("auth.numero_soporte", schema=schema).label,
        "dni_field": build_profile_preflight_requirement("auth.fecha_validez", schema=schema).label,
    }


@pytest.mark.parametrize(("stored", "expected"), [(_SOPORTE, _SOPORTE), ("C1234567", "C01234567")])
def test_profile_numero_soporte_reaches_the_non_qr_contraste_setting(
    stored: str, expected: str, _bind_profile_facts: PinnedAuthorityOperation
) -> None:
    """The numero de soporte is the contraste the non-QR form types in.

    It is read from :class:`Settings` by the page flow, so a profile-borne
    soporte is inert until it lands on that field.
    """

    _register_profile(
        **{
            "identity.tax_id": _NIE,
            "auth.numero_soporte": stored,
            "auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value,
        },
    )
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_NIE),
        cadrumo_clave_prefer_non_qr=True,
    ) as settings:
        bound, _expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert bound.cadrumo_clave_movil_nie_soporte is not None
    assert bound.cadrumo_clave_movil_nie_soporte.get_secret_value() == expected


def test_rebinding_the_settings_preserves_every_other_secret(_bind_profile_facts: PinnedAuthorityOperation) -> None:
    """Binding one credential must not mask or drop the rest.

    The rebind revalidates a dumped mapping, and a dump that masked
    secrets would silently replace every unrelated one with asterisks -
    a Cl@ve Permanente password, a certificate passphrase - and the
    failure would surface only as an opaque AEAT login rejection.
    """

    _register_profile(**{"auth.clave_movil_route": ClaveMovilRoute.QR.value})
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_OTHER_TAX_ID),
        cadrumo_clave_permanente_password=SecretStr("permanente-password"),
    ) as settings:
        bound, _expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert bound is not settings
    assert bound.cadrumo_clave_permanente_password is not None
    assert bound.cadrumo_clave_permanente_password.get_secret_value() == "permanente-password"


def test_clave_mode_without_any_dni_nie_refuses_naming_the_absent_credential(
    _bind_profile_facts: PinnedAuthorityOperation,
) -> None:
    """Neither the profile (no tax identifier) nor the settings carry the identity half.

    The refusal has to name what is absent, so the assertion pins the
    canonical locale key rather than an English fragment.
    """

    _register_profile(**{"identity.tax_id": "", "auth.clave_movil_route": ClaveMovilRoute.QR.value})
    with (
        override_settings(cadrumo_clave_movil_dni_nie=None) as settings,
        pytest.raises(ClaveCredentialsIncompleteError) as raised,
    ):
        prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert raised.value.translated_message == "application.auth.sessions.errors.clave_identity_missing"
    # The refusal names the one fact to record - the profile's tax identifier,
    # which is the Cl@ve identity - by the label the profile editor shows,
    # derived from the schema here rather than spelled out, so this asserts the
    # name is schema-sourced without pinning one wording.
    expected_label = build_profile_preflight_requirement(
        "identity.tax_id",
        schema=published_profile_schema(),
    ).label
    assert expected_label != "identity.tax_id", "label collapsed to the path; the assertion would be vacuous"
    assert raised.value.context == {"provider": "clave_movil", "identity_field": expected_label}


def _assert_non_qr_route_refused_for_missing_contraste(*, authority: GovernedFactSource) -> None:
    _register_profile(
        **{"auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value},
    )
    with (
        override_settings(
            cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
            cadrumo_clave_movil_nie_soporte=None,
            cadrumo_clave_movil_dni_fecha=None,
            cadrumo_clave_prefer_non_qr=True,
        ) as settings,
        pytest.raises(ClaveCredentialsIncompleteError) as raised,
    ):
        prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=authority,
        )

    assert raised.value.translated_message == "application.auth.sessions.errors.clave_contraste_missing"


def test_non_qr_route_without_a_contraste_refuses_before_the_browser_opens(
    _bind_profile_facts: PinnedAuthorityOperation,
) -> None:
    """The non-QR form needs a contraste and cannot proceed without one.

    Refusing here is the point of the change: the operator learns what is
    missing at the entry to the session rather than part-way through an
    AEAT form.
    """

    _assert_non_qr_route_refused_for_missing_contraste(authority=_bind_profile_facts)


@pytest.mark.parametrize(
    ("identity", "contraste_fact", "contraste_value"),
    [
        pytest.param(_NIE, "auth.fecha_validez", _FECHA_VALIDEZ, id="nie-with-only-a-validity-date"),
        pytest.param(_TAX_ID, "auth.numero_soporte", _SOPORTE, id="dni-with-only-a-soporte"),
    ],
)
def test_the_other_documents_contraste_does_not_satisfy_the_app_request_route(
    identity: str, contraste_fact: str, contraste_value: str, _bind_profile_facts: PinnedAuthorityOperation
) -> None:
    """The page flow types the contraste of the identity's own document.

    Cl@ve asks a NIE holder for the numero de soporte and a DNI holder for the
    validity date, so the other document's value would reach AEAT's form with
    the field it asks for still empty. The refusal comes at the session entry.
    """
    _register_profile(
        **{
            "identity.tax_id": identity,
            contraste_fact: contraste_value,
            "auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value,
        },
    )
    with (
        override_settings(
            cadrumo_clave_movil_dni_nie=SecretStr(identity),
            cadrumo_clave_movil_nie_soporte=None,
            cadrumo_clave_movil_dni_fecha=None,
            cadrumo_clave_prefer_non_qr=True,
        ) as settings,
        pytest.raises(ClaveCredentialsIncompleteError) as raised,
    ):
        prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert raised.value.translated_message == "application.auth.sessions.errors.clave_contraste_missing"


def test_qr_route_is_not_refused_for_a_missing_contraste(_bind_profile_facts: PinnedAuthorityOperation) -> None:
    """The QR route never types a contraste, so its absence is not a fault.

    This is the guard against over-refusing: an operator who explicitly
    chose QR has no soporte and no validity date configured and must still
    proceed.
    """

    _register_profile(**{"auth.clave_movil_route": ClaveMovilRoute.QR.value})
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
        cadrumo_clave_movil_nie_soporte=None,
        cadrumo_clave_movil_dni_fecha=None,
        cadrumo_clave_prefer_non_qr=False,
    ) as settings:
        _bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _TAX_ID


def test_profile_qr_route_overrides_an_environment_app_request(_bind_profile_facts: PinnedAuthorityOperation) -> None:
    """The encrypted profile owns the route once the operator chooses it."""
    _register_profile(
        **{
            "auth.clave_movil_route": ClaveMovilRoute.QR.value,
        },
    )
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
        cadrumo_clave_prefer_non_qr=True,
    ) as settings:
        bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _TAX_ID
    assert bound.cadrumo_clave_prefer_non_qr is False


def test_profile_app_request_route_requires_contraste_and_reaches_provider_settings(
    _bind_profile_facts: PinnedAuthorityOperation,
) -> None:
    """The non-QR choice is both validated and bound onto the live provider."""
    _register_profile(
        **{
            "identity.tax_id": _NIE,
            "auth.numero_soporte": _SOPORTE,
            "auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value,
        },
    )
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_NIE),
        cadrumo_clave_prefer_non_qr=False,
    ) as settings:
        bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _NIE
    assert bound.cadrumo_clave_prefer_non_qr is True


def test_dni_validity_date_from_settings_satisfies_the_contraste(_bind_profile_facts: PinnedAuthorityOperation) -> None:
    """A DNI holder's contraste is the validity date, not a soporte number.

    The refusal must accept the date as the contraste rather than
    demanding a soporte the document does not have, and the environment
    stays a working source for it.
    """

    _register_profile(
        **{"auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value},
    )
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
        cadrumo_clave_movil_nie_soporte=None,
        cadrumo_clave_movil_dni_fecha=_FECHA_VALIDEZ,
        cadrumo_clave_prefer_non_qr=True,
    ) as settings:
        _bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _TAX_ID


def test_profile_fecha_validez_carries_a_dni_holder_through_the_non_qr_route(
    _bind_profile_facts: PinnedAuthorityOperation,
) -> None:
    """A DNI holder's contraste now has a home on the profile.

    Until it was declared, only a NIE holder could keep their half on the
    profile and a DNI holder had to fall back to the environment. The
    environment is left empty here, so a pass cannot be explained by the
    fallback: the profile alone has to satisfy the refusal and reach the
    setting the non-QR form types into.
    """

    _register_profile(
        **{
            "auth.fecha_validez": _FECHA_VALIDEZ,
            "auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value,
        },
    )
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
        cadrumo_clave_movil_nie_soporte=None,
        cadrumo_clave_movil_dni_fecha=None,
        cadrumo_clave_prefer_non_qr=True,
    ) as settings:
        bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _TAX_ID
    assert bound.cadrumo_clave_movil_dni_fecha == _FECHA_VALIDEZ


def test_clave_permanente_resolves_its_identity_from_the_profile(_bind_profile_facts: PinnedAuthorityOperation) -> None:
    """Cl@ve Permanente reads its own DNI/NIE setting, not the movil one.

    Its password stays environment-only - the profile schema declares no
    field for it - so only the identity half is bound here.
    """

    _register_profile(**{"auth.clave_movil_route": ClaveMovilRoute.QR.value})
    with override_settings(cadrumo_clave_permanente_dni_nie=None) as settings:
        bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_PERMANENTE,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert bound.cadrumo_clave_permanente_dni_nie is not None
    assert bound.cadrumo_clave_permanente_dni_nie.get_secret_value() == _TAX_ID
    # The movil field is left exactly as the caller had it, whatever the
    # ambient environment configured, so the two providers cannot bleed
    # one taxpayer's identity into the other's login form.
    assert bound.cadrumo_clave_movil_dni_nie == settings.cadrumo_clave_movil_dni_nie
    # Permanente is held to the profile identity like every other mode.
    # It was exempt once, which meant its configured credential was never
    # compared to the profile and the session check downstream had no
    # expectation to compare either.
    assert expected_identity == _TAX_ID


def test_certificate_provider_needs_neither_clave_field(_bind_profile_facts: PinnedAuthorityOperation) -> None:
    """The certificate provider authenticates with an installed certificate.

    It must not be refused for absent Cl@ve credentials, and it must not
    have its settings rewritten.
    """

    _register_profile()
    with override_settings(cadrumo_clave_movil_dni_nie=None) as settings:
        bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CERTIFICATE,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert bound is settings
    # It still carries an expectation. The certificate has no
    # operator-configured credential to check up front, but it does bind
    # a normalised NIF parsed from its subject at session bind, so the
    # profile identity is handed down for that comparison rather than
    # left as None, which would have made the session check no-op.
    assert expected_identity == _TAX_ID


def test_every_provider_carries_an_expectation_for_the_session_check(
    _bind_profile_facts: PinnedAuthorityOperation,
) -> None:
    """The guard promises fail-closed; it must deliver it for each mode.

    It returned early for anything but Cl@ve Movil, so two of three
    providers got no comparison at all - and because the expectation is
    what the downstream session check compares against, returning None
    made that check pass silently rather than skip loudly. A provider
    added later would inherit the same silence, which is why this is
    asserted across the whole enum rather than for the two that were
    missing.
    """

    _register_profile(**{"auth.clave_movil_route": ClaveMovilRoute.QR.value})
    missing: list[str] = []
    for kind in AuthProviderKind:
        with override_settings(
            cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
            cadrumo_clave_permanente_dni_nie=SecretStr(_TAX_ID),
        ) as settings:
            _bound, expected_identity = prepare_clave_auth(
                settings,
                kind,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                profile_decode_context=leased_profile_decode_context(),
                authority=_bind_profile_facts,
            )
        if expected_identity != _TAX_ID:
            missing.append(f"{kind.value} -> {expected_identity!r}")

    assert not missing, (
        f"provider(s) returned no profile identity for the session check to compare: {missing}. "
        "A provider with no expectation makes the downstream check pass silently."
    )


@pytest.mark.parametrize(
    ("provider", "setting"),
    [
        (AuthProviderKind.CLAVE_MOVIL, "cadrumo_clave_movil_dni_nie"),
        (AuthProviderKind.CLAVE_PERMANENTE, "cadrumo_clave_permanente_dni_nie"),
    ],
)
def test_the_profile_tax_id_wins_over_a_differing_setting(
    provider: AuthProviderKind, setting: str, _bind_profile_facts: PinnedAuthorityOperation
) -> None:
    """The profile's ``identity.tax_id`` is the Cl@ve identity; a setting naming another person is not read."""

    _register_profile(**{"auth.clave_movil_route": ClaveMovilRoute.QR.value})
    with override_settings(**{setting: SecretStr(_OTHER_TAX_ID)}) as settings:
        bound, expected_identity = prepare_clave_auth(
            settings,
            provider,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _TAX_ID
    bound_identity = getattr(bound, setting)
    assert isinstance(bound_identity, SecretStr)
    assert bound_identity.get_secret_value() == _TAX_ID


@pytest.mark.parametrize("support_number", ["235566", "IXESPE00235566", "e00235566", "C123456789"])
def test_an_environment_support_number_outside_the_printed_format_is_refused_as_a_profile_one_is(
    support_number: str, _bind_profile_facts: PinnedAuthorityOperation
) -> None:
    """The settings fallback passes the same format check a profile write does, with the same reason.

    The profile holds the NIE but no support number, so the environment value
    is the one the non-QR form would type; it is refused before a browser
    opens, naming the field and the format, and never repeating the value.
    """
    from ....core.i18n.render import tr

    _register_profile(
        **{"identity.tax_id": _NIE, "auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value},
    )
    with (
        override_settings(
            cadrumo_clave_movil_dni_nie=SecretStr(_NIE),
            cadrumo_clave_movil_nie_soporte=SecretStr(support_number),
        ) as settings,
        pytest.raises(ProfileSchemaValidationError) as raised,
    ):
        prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert raised.value.translated_message == "application.user_profile.errors.profile_value_format"
    context = raised.value.context
    assert context is not None
    assert context["format"] == tr("profile.schema.field.auth.numero_soporte.format")
    assert support_number not in str(raised.value)
    assert support_number not in repr(context)


@pytest.mark.parametrize(
    ("entered", "expected"), [(_SOPORTE, _SOPORTE), ("E235566", "E00235566"), ("C1234567", "C01234567")]
)
def test_an_environment_support_number_reaches_the_form_padded(
    entered: str, expected: str, _bind_profile_facts: PinnedAuthorityOperation
) -> None:
    """The provider reads the normalized fallback after the format check."""
    _register_profile(
        **{"identity.tax_id": _NIE, "auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value},
    )
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_NIE),
        cadrumo_clave_movil_nie_soporte=SecretStr(entered),
    ) as settings:
        bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _NIE
    assert bound.cadrumo_clave_movil_nie_soporte is not None
    assert bound.cadrumo_clave_movil_nie_soporte.get_secret_value() == expected


def test_a_dni_holder_is_not_refused_for_a_support_number_the_form_never_types(
    _bind_profile_facts: PinnedAuthorityOperation,
) -> None:
    """The check covers the value the form types; a DNI holder's form asks for the validity date only."""
    _register_profile(**{"auth.clave_movil_route": ClaveMovilRoute.APP_REQUEST.value})
    with override_settings(
        cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
        cadrumo_clave_movil_nie_soporte=SecretStr("235566"),
        cadrumo_clave_movil_dni_fecha=_FECHA_VALIDEZ,
    ) as settings:
        _bound, expected_identity = prepare_clave_auth(
            settings,
            AuthProviderKind.CLAVE_MOVIL,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            profile_decode_context=leased_profile_decode_context(),
            authority=_bind_profile_facts,
        )

    assert expected_identity == _TAX_ID
