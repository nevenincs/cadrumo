"""Profile-status projection and the active-profile to ``TaxpayerProfile`` bridge.

``build_wizard_status`` projects the active workflow state into a
strict :class:`WizardStatusReport` consumed by the config repair surface
and the ``aeat config profile status`` command. ``load_active_taxpayer_profile``
is the typed bridge the deadline engine and the filing runtime call
to obtain an ``TaxpayerProfile`` from the active profile bucket.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import TYPE_CHECKING

from pydantic import BaseModel

from ...core.bucket_pointer import resolve_active_bucket_id
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import ActionEvidenceProvenance, NoRecoveryOutcome
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.user_profile.schema import ProfileSchemaDefinition
from ...domain.user_profile.values import UserProfileRecord
from ..operator_actions.models import DeclaredNextAction
from ..state_projection_auth import build_auth_readiness_without_live_backend
from ..user_profile.completeness import IVA_REGIME_PATH, schema_requirement_applies
from ..user_profile.keys_validation import validate_profile_values
from ..user_profile.profile_keys import profile_keys
from ..user_profile.projections import projection_for_taxpayer, record_to_path_values
from ..workflow.state_models import WorkflowState
from .errors import WizardError, WizardPreconditionCondition, wizard_no_action_verdict

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

_ENROLMENT_KEY = IVA_REGIME_PATH
"""Profile key whose presence flips an IVA-liable operator profile into
``ready-to-file``.

Natural-person profiles without economic-activity income do not need this
fact to be ready: they are not silently enrolled into a Modelo 303 path.
"""


class WizardStatusReport(BaseModel):
    """Readiness summary for the active configuration profile.

    Surfaces both the structural readiness (identity-required keys
    present) and the enrolment readiness (IVA regime declared) so the
    config repair's profile + auth checks can render a precise
    ``next_action`` for a fully-addressable operator continuation. A status
    row carries no executable action when its next step needs new operator
    input or custody has made the old interactive create path unavailable.
    """

    model_config = STRICT_FROZEN_CONFIG

    active_profile: str | None
    profile_ready: bool
    identity_ready: bool = False
    enrolment_ready: bool = False
    missing_required: tuple[str, ...] = ()
    missing_enrolment: tuple[str, ...] = ()
    profile_present_keys: int
    profile_total_keys: int
    auth_provider: str
    login_ready: bool
    next_action: DeclaredNextAction | None = None


class WizardStatusError(WizardError):
    """Raised when the wizard status projection cannot resolve the active profile."""


def build_wizard_status(
    state: WorkflowState,
    *,
    operation: PinnedAuthorityOperation,
) -> WizardStatusReport:
    """Return the :class:`WizardStatusReport` readiness for the current workflow state.

    ``profile_ready`` is true only when the registry-required keys
    (identity) are present and, when the taxpayer shape requires IVA
    enrolment, the IVA regime is also present. A natural-person
    non-activity profile must not be blocked on a regime declaration it
    does not need.
    """
    record = state.active_profile_record(operation=operation)
    identity_ready = False
    missing_required: tuple[str, ...] = ()
    profile_present_keys = 0
    profile_total_keys = len(profile_keys(operation))
    enrolment_ready = False
    missing_enrolment: tuple[str, ...] = ()
    if record is not None:
        values = record_to_path_values(record)
        validation = validate_profile_values(values, operation=operation)
        identity_ready = validation.valid
        missing_required = validation.missing_required
        profile_present_keys = validation.present_keys
        profile_total_keys = validation.total_keys
        enrolment_required = schema_requirement_applies(_ENROLMENT_KEY, values, authority=operation)
        enrolment_value = (values.get(_ENROLMENT_KEY) or "").strip()
        enrolment_ready = not enrolment_required or bool(enrolment_value)
        if enrolment_required and not enrolment_ready:
            missing_enrolment = (_ENROLMENT_KEY,)

    profile_ready = identity_ready and enrolment_ready

    # Project the auth fields from the canonical readiness authority rather
    # than reading state.auth directly. Copying the persisted selector
    # verbatim republishes an unrecognised provider as though it were a real
    # one, and treating any non-null authenticated_at as readiness reports a
    # session for a provider that cannot be used -- a certificate selection
    # whose certificate is gone reads as "session ready". The canonical
    # projection fails closed on both counts and does not expose the raw
    # invalid selector.
    auth_readiness = build_auth_readiness_without_live_backend(
        state,
        provider_kind=None,
        provider_kind_is_authoritative=False,
        requested_provider=None,
        credential_bucket_id=None,
        certificate_credentials=None,
    )
    auth_provider = auth_readiness.provider
    login_ready = auth_readiness.authenticated
    return WizardStatusReport(
        active_profile=resolve_active_bucket_id(),
        profile_ready=profile_ready,
        identity_ready=identity_ready,
        enrolment_ready=enrolment_ready,
        missing_required=missing_required,
        missing_enrolment=missing_enrolment,
        profile_present_keys=profile_present_keys,
        profile_total_keys=profile_total_keys,
        auth_provider=auth_provider,
        login_ready=login_ready,
        next_action=next_wizard_action(
            has_profile=record is not None,
            missing_required=missing_required,
            missing_enrolment=missing_enrolment,
            auth_provider=auth_provider,
            login_ready=login_ready,
        ),
    )


def next_wizard_action(
    *,
    has_profile: bool,
    missing_required: tuple[str, ...],
    missing_enrolment: tuple[str, ...],
    auth_provider: str,
    login_ready: bool,
) -> DeclaredNextAction | None:
    """Declare only a fully-addressable canonical continuation.

    The status projection does not know a new profile label, an edit target
    label, or an authentication file. Current custody also makes interactive
    profile creation unavailable. These branches therefore expose no
    executable action rather than retaining a placeholder CLI string.
    """
    if not has_profile:
        return None
    if missing_required:
        return None
    if missing_enrolment:
        return None
    if not auth_provider:
        return None
    if not login_ready:
        from ..overview.next_actions import declare_next_action

        return declare_next_action("operator.auth.login", provider=auth_provider)
    return None


def load_active_taxpayer_profile(
    state: WorkflowState,
    *,
    operation: PinnedAuthorityOperation,
    schema: ProfileSchemaDefinition | None = None,
    as_of: date | None = None,
) -> TaxpayerProfile:
    """Build an :class:`TaxpayerProfile` from the active profile values.

    The bridge runs the active profile record through the canonical
    user-profile taxpayer projection, which in turn builds the
    ``TaxpayerProfile`` consumed by the deadline engine and filing runtime.
    Values come from the profile bucket selected by the workflow state.

    Args:
        state: The current :class:`WorkflowState` from which the active
            profile record is resolved.
        operation: The enclosing operation that supplies pinned profile decoding authority.
        schema: The profile schema supplied by the enclosing authority
            operation. It is required when ``state`` contains a profile
            record; no bundled-schema fallback is permitted.
        as_of: Project only the facts in force on this date, when given.

    Returns:
        A :class:`TaxpayerProfile` populated from the active profile's
        canonical answer values.

    Raises:
        WizardStatusError: When no profile is active or the active
            profile does not carry a ``tax.id``.
    """
    record = state.active_profile_record(operation=operation)
    if record is None:
        raise WizardStatusError(
            translated_message="application.wizard.status.errors.no_active_profile",
            context={"workflow_state": "no_active_profile"},
            precondition_verdict=wizard_no_action_verdict(
                condition=WizardPreconditionCondition.ACTIVE_PROFILE_AVAILABLE,
                facts={"active_profile_record_available": False},
                provenance=ActionEvidenceProvenance.APPLICATION_STATE,
                outcome=NoRecoveryOutcome.OPERATOR_DECISION,
            ),
        )
    if schema is None:
        raise WizardStatusError(
            "active taxpayer projection requires the schema pinned to the authority operation",
        )
    return taxpayer_profile_from_record(record, schema=schema, authority=operation, as_of=as_of)


def taxpayer_profile_from_record(
    record: UserProfileRecord,
    *,
    schema: ProfileSchemaDefinition,
    authority: GovernedFactSource,
    as_of: date | None = None,
) -> TaxpayerProfile:
    """Apply canonical taxpayer readiness to an explicitly captured profile record.

    ``as_of`` projects the facts in force on that date, for a reader that
    judges one filing period.

    Parameter types: ``record`` (:class:`~cadrumo.domain.user_profile.values.UserProfileRecord`).
    """
    values: dict[str, str] = dict(record_to_path_values(record))
    if not bool(values.get(TAX_ID_PATH)):
        require_active_profile_tax_id(
            values,
            active_profile=record.profile_id,
            requirement=grounded_tax_id_requirement(schema=schema),
        )
    return projection_for_taxpayer(record, schema=schema, as_of=as_of, authority=authority)


TAX_ID_PATH = "identity.tax_id"


def require_active_profile_tax_id(
    values: Mapping[str, str],
    *,
    active_profile: str | None,
    requirement: str,
) -> None:
    """Refuse an active-profile projection that declares no tax identifier.

    Profile resolution and requirement rendering remain with their canonical
    owners; this deterministic precondition owns the terminal refusal they
    feed and can be exercised from resolved facts alone.
    """
    if bool(values.get(TAX_ID_PATH)):
        return
    raise WizardStatusError(
        translated_message="application.wizard.status.errors.missing_tax_id",
        context={
            "active_profile": active_profile,
            "requirements": requirement,
        },
        precondition_verdict=wizard_no_action_verdict(
            condition=WizardPreconditionCondition.ACTIVE_PROFILE_TAX_ID_DECLARED,
            facts={"active_profile_tax_id_declared": False},
            provenance=ActionEvidenceProvenance.APPLICATION_STATE,
            outcome=NoRecoveryOutcome.OPERATOR_DECISION,
        ),
    )


def grounded_tax_id_requirement(*, schema: ProfileSchemaDefinition) -> str:
    """Render the tax-identifier field as its operator label with legal grounding.

    Reading the label from the schema, as every other missing profile fact
    refusal does, keeps the name in step with the profile editor.
    """
    from ..user_profile.preflight import build_profile_preflight_requirement, format_profile_preflight_requirement

    return format_profile_preflight_requirement(
        build_profile_preflight_requirement(
            TAX_ID_PATH,
            schema=schema,
        ),
    )


__all__ = [
    "WizardStatusError",
    "WizardStatusReport",
    "build_wizard_status",
    "load_active_taxpayer_profile",
]
