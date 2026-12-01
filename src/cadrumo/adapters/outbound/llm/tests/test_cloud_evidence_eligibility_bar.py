"""The per-profile off-host eligibility bar: default off, locked off by the off-host bar, unoffered while off.

Three claims, and the third is the one that needs care.

**Default off.** ``cloud_evidence_upload`` is the only
:class:`~core.ServiceCapability` whose ``default_enabled`` is ``False``: an
unanswered question there would decide by silence that a taxpayer's document may
leave the machine.

**Locked off by the off-host bar.** The bar is applied BEFORE the profile fact is read, so an
explicit opt-in is unreachable rather than overridden -- the difference between
a bar and a strong default.

**No consent gate offered on any surface while off.** That is a completeness
claim, so the surface set is DERIVED from the production mechanism rather than
listed here: a surface can only offer a working acknowledgement by obtaining a
token, and :func:`~llm.mint_evidence_consent_token` is the sole constructor, so
"every consent-offering surface" is exactly "every call site of that function".
The sweep walks the production AST for those call sites and requires each to
source ``profile_eligible`` from
:func:`~application.user_profile.cloud_evidence_upload_eligible_for_active_profile`.

**One production surface mints today, and one offers**, and the sweep finds
both: the off-host evidence extract operation's composition in
``entrypoints/invoice_evidence_operation_composition.py``, and the evidence
review's offer in ``entrypoints/evidence_followup_operation_composition.py``.
They pass because they source ``profile_eligible`` from the canonical resolver
rather than asserting their own eligibility, so what follows is a statement
about live surfaces and not about an empty set.

The sweep would still be non-vacuous at zero call sites, because it also pins
the MECHANISM that makes the zero-site case safe: ``profile_eligible`` is
keyword-only with no default, so a minting surface cannot omit it (that is a
``TypeError``, not an open door), and the gate returns ``False`` whenever it is
``False``.
"""

from __future__ import annotations

import ast
import inspect
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cadrumo.adapters.outbound.llm.consent import (
    EvidenceConsentToken,
    cloud_evidence_read_permitted,
    mint_evidence_consent_token,
    off_host_evidence_read_askable,
)
from cadrumo.adapters.outbound.llm.errors import LLMConsentError
from cadrumo.application.user_profile.capabilities import CapabilitySource, resolve_capability
from cadrumo.core.capabilities import ServiceCapability
from cadrumo.core.config import Settings, load_settings
from cadrumo.core.directory_scan import scan_directory
from cadrumo.domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)

from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.calculations.registry.tests.published_authority import (
    leased_profile_create_context,
)

_FILING_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_NOW = datetime(_FILING_YEAR, 6, 15, 10, 0, tzinfo=UTC)
_MINTER = "mint_evidence_consent_token"
#: Reads the same bar to decide whether a surface may offer the consent gate at all.
_OFFER = "off_host_evidence_read_askable"
_GATE_MODULE = "adapters/outbound/llm/consent.py"
_RESOLVER = "cloud_evidence_upload_eligible_for_active_profile"
_PRODUCTION_ROOT = Path(__file__).resolve().parents[4]


def _record(*facts: UserProfileFact) -> UserProfileRecord:
    return create_user_profile_record(
        setup_state=ProfileSetupState.COMPLETE,
        profile_id="19191919-1919-4191-8191-191919191919",
        facts=facts,
        created_at=_NOW,
        updated_at=_NOW,
        context=leased_profile_create_context(),
    )


def _permitting_settings(*, barred: bool = False) -> Settings:
    return Settings(cadrumo_evidence_off_host_barred=barred, cadrumo_evidence_cloud_upload_permitted=True)


# ------------------------------------------------------------------ #
# Default off, and locked off by the bar                              #
# ------------------------------------------------------------------ #


def test_cloud_evidence_upload_is_the_one_capability_defaulting_off() -> None:
    off = {capability for capability in ServiceCapability if not capability.default_enabled}
    assert off == {ServiceCapability.CLOUD_EVIDENCE_UPLOAD}


def test_an_untouched_profile_is_not_eligible() -> None:
    resolved = resolve_capability(
        ServiceCapability.CLOUD_EVIDENCE_UPLOAD,
        profile_record=None,
        settings=load_settings(),
    )

    assert resolved.enabled is False
    assert resolved.source is CapabilitySource.DEFAULT


def test_the_off_host_bar_bars_the_capability_over_an_explicit_profile_opt_in() -> None:
    """The bar wins over consent, not the other way round."""
    record = _record(UserProfileFact(path="capabilities.cloud_evidence_upload", value=True))

    resolved = resolve_capability(
        ServiceCapability.CLOUD_EVIDENCE_UPLOAD,
        profile_record=record,
        settings=_permitting_settings(barred=True),
    )

    assert resolved.enabled is False
    assert resolved.source is CapabilitySource.SAFETY_FLOOR

    # The positive control: the same opt-in DOES take effect without the bar, so
    # the refusal above is the bar's and not a fact that failed to parse.
    without_bar = resolve_capability(
        ServiceCapability.CLOUD_EVIDENCE_UPLOAD,
        profile_record=record,
        settings=_permitting_settings(),
    )
    assert without_bar.enabled is True
    assert without_bar.source is CapabilitySource.PROFILE


# ------------------------------------------------------------------ #
# While off, the gate cannot succeed                                  #
# ------------------------------------------------------------------ #


def test_an_ineligible_profile_is_refused_even_when_everything_else_permits() -> None:
    settings = _permitting_settings()

    assert cloud_evidence_read_permitted(settings, profile_eligible=False, acknowledged=True) is False
    # Positive control: the only difference is the bar.
    assert cloud_evidence_read_permitted(settings, profile_eligible=True, acknowledged=True) is True


def test_no_token_can_be_minted_for_an_ineligible_profile() -> None:
    settings = _permitting_settings()
    kwargs = {"surface": "app.ledger.invoice.read", "evidence_content_address": "b" * 64}

    with pytest.raises(LLMConsentError):
        mint_evidence_consent_token(settings=settings, profile_eligible=False, acknowledged=True, **kwargs)

    # Positive control: minting genuinely works when the bar is on, so the
    # refusal above discriminates the bar rather than a broken minting path.
    token = mint_evidence_consent_token(settings=settings, profile_eligible=True, acknowledged=True, **kwargs)
    assert isinstance(token, EvidenceConsentToken)


@pytest.mark.parametrize("barred", [False, True])
@pytest.mark.parametrize("permitted", [False, True])
@pytest.mark.parametrize("eligible", [False, True])
@pytest.mark.parametrize("acknowledged", [False, True])
def test_a_read_is_permitted_exactly_where_the_gate_is_offered_and_acknowledged(
    *, barred: bool, permitted: bool, eligible: bool, acknowledged: bool
) -> None:
    """The offer is the gate without the acknowledgement, so no offered gate is one that cannot mint."""
    settings = Settings(cadrumo_evidence_off_host_barred=barred, cadrumo_evidence_cloud_upload_permitted=permitted)

    offered = off_host_evidence_read_askable(settings, profile_eligible=eligible)

    assert offered is (not barred and permitted and eligible)
    assert cloud_evidence_read_permitted(settings, profile_eligible=eligible, acknowledged=acknowledged) is (
        offered and acknowledged
    )


def test_the_eligibility_argument_is_keyword_only_and_undefaultable() -> None:
    """What makes the zero-call-site sweep below safe rather than vacuous."""
    for function in (cloud_evidence_read_permitted, mint_evidence_consent_token, off_host_evidence_read_askable):
        parameter = inspect.signature(function).parameters["profile_eligible"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, function.__name__
        assert parameter.default is inspect.Parameter.empty, (
            f"{function.__name__}: a defaulted eligibility bar is one a minting surface can forget; "
            "omitting it must be a TypeError"
        )


# ------------------------------------------------------------------ #
# The surface sweep, derived from the production mechanism            #
# ------------------------------------------------------------------ #


def _production_modules() -> list[Path]:
    """Every shipped module, excluding test trees.

    EXCLUDED, and stated rather than silently capped: ``tests/`` trees (a test
    may mint with a literal to exercise the gate itself, which is the point of
    the positive controls above) and non-Python assets. Nothing else is skipped
    -- the walk is the whole ``src/cadrumo`` tree.
    """
    modules = [
        path
        for path in scan_directory(_PRODUCTION_ROOT, pattern="*.py", recursive=True, require_root=True)
        if "/tests/" not in f"/{path.relative_to(_PRODUCTION_ROOT).as_posix()}"
    ]
    if not modules:
        # Measured: with `_PRODUCTION_ROOT` pointed at a directory that does not
        # exist, all eight tests in this module passed. `scan_directory` returns
        # empty for a missing root rather than raising, so the eligibility bar
        # swept nothing and every `assert offenders == []` below held vacuously.
        # `require_root=True` covers the missing root; this covers a root that
        # exists and yields nothing.
        message = (
            f"the cloud-evidence sweep reached no production module under {_PRODUCTION_ROOT}; "
            "a scan matching nothing cannot find an ineligible minting call site"
        )
        raise AssertionError(message)
    return modules


def _minting_call_sites() -> list[tuple[str, int, ast.Call]]:
    """Return every production call to the token minter or the offer, located by AST.

    The offer decides whether a surface asks at all, so it reads the bar the
    minter reads and is held to the same source.

    An AST walk rather than a text scan: a source slice cannot tell a call from
    a mention in a docstring or a comment, and this module's own prose names the
    function repeatedly.
    """
    sites: list[tuple[str, int, ast.Call]] = []
    for path in _production_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            target = node.func
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
            if name in {_MINTER, _OFFER}:
                sites.append((path.relative_to(_PRODUCTION_ROOT).as_posix(), node.lineno, node))
    return sites


def test_every_minting_surface_sources_eligibility_from_the_canonical_resolver() -> None:
    """No surface may assert its own eligibility.

    Passing a literal ``True`` -- or any value not read from the resolver --
    would reinstate a per-surface decision above a profile-scoped bar, which is
    the failure this test exists to prevent.

    **This is no longer vacuous: one production surface mints and one offers.**
    The sweep finds the extract operation's and the evidence review's
    compositions under ``entrypoints/``, and they pass because they source
    ``profile_eligible`` from the canonical resolver rather than asserting their
    own. The signature test above still holds the line for the next surface.
    """
    offenders: list[str] = []
    for relative, lineno, call in _minting_call_sites():
        argument = next((kw.value for kw in call.keywords if kw.arg == "profile_eligible"), None)
        if relative == _GATE_MODULE and isinstance(argument, ast.Name) and argument.id == "profile_eligible":
            # The gate composing its own halves forwards the bar its caller passed; it reads none itself.
            continue
        if argument is None:
            offenders.append(f"{relative}:{lineno} passes no profile_eligible")
            continue
        source = (
            argument.func.attr
            if isinstance(argument, ast.Call) and isinstance(argument.func, ast.Attribute)
            else (argument.func.id if isinstance(argument, ast.Call) and isinstance(argument.func, ast.Name) else None)
        )
        if source != _RESOLVER:
            offenders.append(f"{relative}:{lineno} sources profile_eligible from {ast.dump(argument)[:80]}")

    assert offenders == [], (
        f"consent-minting surface(s) do not read the per-profile eligibility bar through {_RESOLVER}: {offenders}"
    )


def test_the_canonical_resolver_reads_the_capability_it_claims_to() -> None:
    """Anchor the resolver to its capability, so a rename cannot make the sweep pass vacuously."""
    from cadrumo.application.user_profile.capabilities import cloud_evidence_upload_eligible_for_active_profile

    source = inspect.getsource(cloud_evidence_upload_eligible_for_active_profile)
    assert "ServiceCapability.CLOUD_EVIDENCE_UPLOAD" in source
