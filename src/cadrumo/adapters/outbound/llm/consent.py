"""The off-host evidence-read consent gate, and the token that satisfies it.

Reading a taxpayer's invoice at a hosted model removes that document from the
host, which `sensitive-financial-data-secure-storage-only` permits only behind
an explicit, per-invocation, default-off, installation-barrable acknowledgement. This
module holds the decision function and the carrier that proves the decision was
taken; :meth:`~llm.LLMClient.complete` applies it at the
single dispatch point so no caller can construct a request that reaches around
it.

**Why a token rather than a boolean argument.** A boolean threaded through the
call chain is indistinguishable, at the point it is read, from a default that
nobody set. The token can only come from :func:`mint_evidence_consent_token`,
which refuses unless the gate permits, so its mere presence at the dispatch
point is evidence that the gate ran -- and the dispatch re-applies the off-host
bar anyway, because a defence that depends on the minting site remembering is
not a defence.

**It is never persisted.** The token is per-invocation and holds the operator's
acknowledgement, not a durable grant; a stored one would be exactly the sticky
enablement this posture forbids. ``model_dump`` and ``model_dump_json`` are
overridden to raise, mirroring
:class:`~application.ledger.evidence_input.EvidenceInput`'s refusal, so a stray persistence
call fails loudly rather than minting a consent record that outlives the
invocation.

**A classification job reads under a recorded grant.** The person grants a
job's off-host reads once for that job, for the agent session, or until
revoked, and the consent ledger records the grant. The grant is the person's
acknowledgement; it is not a token. Each read the grant still covers mints a
fresh token bound to the movement it reads, through
:func:`mint_granted_consent_token`, so the dispatch point and its ledger
append are the same as for any other off-host read.

**An agent dispatch decides from its lane.** The agent service resolves the
lane a role runs on, and the lane carries its catalogue entry's typed
``reads_off_host`` declaration. That flag alone says whether the gate applies:
a lane that stays on this computer needs no token, and a token is bound to the
resolved lane only when the lane reads off-host, so the service can refuse a
run that would now reach another lane. See :func:`agent_consent_binding`.

See Also:
    :class:`~core.config.Settings`
        Carries the deployment half of the posture (the off-host bar and the
        opt-in flag) that this gate reads.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Never, Self, override

from pydantic import BaseModel, Field, model_serializer, model_validator

from cadrumo_client.contracts.model_runs import ModelRunConsentBinding, ModelRunLane

from ....core.config import Settings
from ....core.config_support import LLMProvider
from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.operator_action_enums import ActionEvidenceProvenance
from .errors import LLMConsentError
from .preconditions import LLMPreconditionCondition, llm_no_recovery_verdict

__all__ = [
    "EvidenceConsentToken",
    "OffHostEvidenceReadOutcome",
    "agent_consent_binding",
    "classify_off_host_evidence_read",
    "cloud_evidence_read_permitted",
    "mint_evidence_consent_token",
    "mint_granted_consent_token",
    "off_host_evidence_read_askable",
]

_MINT_REFUSAL_LOCALE_KEY = "llm.evidence.consent.mint_refused"


def agent_consent_binding(lane: ModelRunLane, token: EvidenceConsentToken | None) -> ModelRunConsentBinding | None:
    """Bind ``token`` to the resolved agent ``lane``, or return ``None`` when the lane needs no consent.

    The lane's ``reads_off_host`` flag is the only input: no provider id,
    transport or endpoint stands in for it. A lane that stays on this computer
    carries no consent, so a token minted before the lane was known is neither
    sent nor recorded against it. A lane that reads off-host carries the token
    bound to its provider, transport and model, which the service compares with
    the lane it resolves at run time; a run without one is refused there.

    Args:
        lane: The lane the agent service resolved for the request's role.
        token: The per-invocation consent the dispatch gate honoured, if any.

    Returns:
        The binding to carry with the run, or ``None``.
    """
    if not lane.reads_off_host or token is None:
        return None
    return ModelRunConsentBinding(
        evidence_content_address=token.evidence_content_address,
        provider_id=lane.provider_id,
        transport=lane.transport,
        model=lane.model,
    )


class OffHostEvidenceReadOutcome(StrEnum):
    """What an operator's provider-and-acknowledgement pair asks for.

    Every answer a surface can get, including the two that proceed, so a caller
    handles the refusals rather than falling through them.
    """

    #: Neither half supplied: no off-host read is asked for, and no token.
    ON_HOST_DEFAULT = "on_host_default"
    #: Both halves supplied against an off-host provider: mint a token.
    OFF_HOST_CONSENTED = "off_host_consented"
    #: An acknowledgement was taken but no provider named.
    ACKNOWLEDGEMENT_WITHOUT_PROVIDER = "acknowledgement_without_provider"
    #: An off-host provider was named with no acknowledgement of the read.
    PROVIDER_WITHOUT_ACKNOWLEDGEMENT = "provider_without_acknowledgement"


def classify_off_host_evidence_read(
    *,
    provider: LLMProvider | None,
    acknowledged: bool,
) -> OffHostEvidenceReadOutcome:
    """Decide whether an operator has asked for a well-formed off-host read.

    The two halves are required TOGETHER. A provider without the
    acknowledgement would send a taxpayer's document off-host on an input that
    does not say so; an acknowledgement without a provider takes a consent and
    then changes nothing, which is worse than not asking because it trains an
    operator to believe the prompt is meaningless.

    This lives beside :func:`mint_evidence_consent_token` rather than in the
    surface that asks, because the minting path never sees the provider, and
    a second frontend re-deciding the pairing would be re-deciding it from
    scratch.

    Args:
        provider: The provider the operator named, or ``None``.
        acknowledged: Whether the operator acknowledged this specific read.

    Returns:
        The outcome. Only :attr:`OffHostEvidenceReadOutcome.OFF_HOST_CONSENTED`
        should proceed to mint a token; only
        :attr:`OffHostEvidenceReadOutcome.ON_HOST_DEFAULT` should proceed
        without one.
    """
    if provider is None:
        if acknowledged:
            return OffHostEvidenceReadOutcome.ACKNOWLEDGEMENT_WITHOUT_PROVIDER
        return OffHostEvidenceReadOutcome.ON_HOST_DEFAULT
    if not acknowledged:
        return OffHostEvidenceReadOutcome.PROVIDER_WITHOUT_ACKNOWLEDGEMENT
    return OffHostEvidenceReadOutcome.OFF_HOST_CONSENTED


def off_host_evidence_read_askable(settings: Settings, *, profile_eligible: bool) -> bool:
    """Whether a surface may ask the operator to acknowledge an off-host read at all.

    The standing half of :func:`cloud_evidence_read_permitted`: every condition
    except the per-invocation acknowledgement. A surface offers the consent gate
    only while this holds, because a gate it offered while this is ``False``
    would take an acknowledgement that mints nothing. Asking is never the same
    as permitting: the read still needs the operator's acknowledgement of that
    one call, and :func:`mint_evidence_consent_token` decides it again then.

    ``profile_eligible`` is a REQUIRED keyword with no default for the same
    reason as on :func:`cloud_evidence_read_permitted`.

    Args:
        settings: Resolved deployment settings carrying the consent posture.
        profile_eligible: Whether the active profile's standing eligibility bar
            is on.

    Returns:
        ``True`` only when the off-host bar is off, the deployment has opted in and
        the profile is eligible.
    """
    if settings.cadrumo_evidence_off_host_barred:
        return False
    if not settings.cadrumo_evidence_cloud_upload_permitted:
        return False
    return profile_eligible


def cloud_evidence_read_permitted(settings: Settings, *, profile_eligible: bool, acknowledged: bool) -> bool:
    """Whether an off-host read of taxpayer evidence is permitted for THIS invocation.

    A lane that reads on this computer needs no permission; this gate governs
    only a read the selected lane sends off it (the lane's ``reads_off_host``).
    Permitted only when every one of the following holds:

    1. The installation's off-host bar is OFF (``settings.cadrumo_evidence_off_host_barred``
       is ``False``). An absolute, categorical bar: a barred installation never
       transmits a client's document regardless of the other three conditions.
    2. The deployment has opted in
       (``settings.cadrumo_evidence_cloud_upload_permitted`` is ``True``).
    3. The ACTIVE PROFILE carries the standing eligibility bar
       (``profile_eligible``), resolved by
       :func:`~application.user_profile.capabilities.cloud_evidence_upload_eligible_for_active_profile`.
       Deployment opt-in and profile eligibility are separate questions: one
       machine can serve several taxpayers, and one of them permitting an
       off-host read must not decide it for the others.
    4. The operator acknowledged this specific invocation (``acknowledged`` is
       ``True``). The acknowledgement is never assumed: either the operator
       gives it for this call, or a grant the person recorded still covers
       this call when it is made.

    ``profile_eligible`` is a REQUIRED keyword with no default, deliberately: a
    defaulted bar is one a caller can forget, and forgetting this one would
    reinstate exactly the machine-wide posture condition 3 exists to split.
    Omitting it is a :exc:`TypeError` at the call site rather than an open door.

    Args:
        settings: Resolved deployment settings carrying the consent posture.
        profile_eligible: Whether the active profile's standing eligibility bar
            is on.
        acknowledged: Whether the operator acknowledged the off-host read for
            this specific invocation.

    Returns:
        ``True`` only when all four conditions above hold.
    """
    return off_host_evidence_read_askable(settings, profile_eligible=profile_eligible) and acknowledged


class EvidenceConsentToken(BaseModel):
    """Proof that the off-host consent gate ran and permitted THIS invocation.

    Args:
        surface: The operator-facing surface that took the acknowledgement (a
            CLI verb path). Recorded so a later audit can say WHERE the operator
            was asked, which a bare boolean cannot answer.
        evidence_content_address: SHA-256 content address of the evidence about
            to be transmitted, binding the acknowledgement to one document
            rather than to the session. The address, never the bytes.
    """

    model_config = STRICT_FROZEN_CONFIG

    surface: str = Field(min_length=1, description="Operator surface that took the acknowledgement.")
    evidence_content_address: str = Field(
        min_length=1,
        description="SHA-256 content address of the evidence this acknowledgement covers.",
    )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def reject_a_placeholder_address(self) -> Self:
        """Refuse a blank-in-substance content address.

        ``min_length`` alone accepts a single space, and an acknowledgement
        bound to nothing is bound to everything.

        Raises:
            ValueError: When either field is whitespace-only.
        """
        if not self.surface.strip() or not self.evidence_content_address.strip():
            raise LLMConsentError(
                context={"consent_token_binding_valid": False},
                precondition_verdict=llm_no_recovery_verdict(
                    LLMPreconditionCondition.EVIDENCE_TOKEN_BOUND,
                    facts={"consent_token_binding_valid": False},
                    provenance=ActionEvidenceProvenance.APPLICATION_STATE,
                ),
            )
        return self

    @model_serializer
    def refuse_serialization(self) -> dict[str, object]:
        """Refuse every serialization path pydantic can route.

        Registered as the model's serializer, so a NESTED dump -- a containing
        model dumping its fields, which is how the token would most plausibly
        escape -- fails too, not only the two methods overridden below. Pydantic
        wraps a serializer exception, so those two overrides exist to hand a
        direct caller the typed error rather than a wrapped one.

        Raises:
            LLMConsentError: Always.
        """
        raise _token_serialization_refusal()

    @override
    def model_dump(self, *args: object, **kwargs: object) -> Never:
        """Refuse a direct dump.

        Raises:
            LLMConsentError: Always.
        """
        raise _token_serialization_refusal()

    @override
    def model_dump_json(self, *args: object, **kwargs: object) -> Never:
        """Refuse a direct JSON dump.

        Raises:
            LLMConsentError: Always.
        """
        raise _token_serialization_refusal()


def mint_evidence_consent_token(
    *,
    settings: Settings,
    profile_eligible: bool,
    acknowledged: bool,
    surface: str,
    evidence_content_address: str,
) -> EvidenceConsentToken:
    """Mint a token for one off-host evidence read, or refuse.

    The ONLY constructor a caller should use: it runs
    :func:`cloud_evidence_read_permitted` first, so a token cannot exist for an
    invocation the gate refused.

    Because this is the sole minting path, routing the per-profile eligibility
    bar through it is what makes "while the bar is off, no surface offers the
    consent gate" true by construction rather than by convention. A surface that
    forgot to hide its prompt would still obtain no token, so the operator can
    be misled at most into an acknowledgement that changes nothing.

    Args:
        settings: Resolved deployment settings carrying the consent posture.
        profile_eligible: The active profile's standing eligibility bar, from
            :func:`~application.user_profile.capabilities.cloud_evidence_upload_eligible_for_active_profile`.
        acknowledged: Whether the operator acknowledged this specific read.
        surface: Operator surface that took the acknowledgement.
        evidence_content_address: SHA-256 content address of the evidence.

    Returns:
        A token satisfying the dispatch-point gate for this invocation.

    Raises:
        LLMConsentError: When the deployment posture, the profile's eligibility
            bar, or the missing acknowledgement refuses the read. The refusal is
            localized and names what the operator would do to proceed.
    """
    if not cloud_evidence_read_permitted(settings, profile_eligible=profile_eligible, acknowledged=acknowledged):
        raise LLMConsentError(
            translated_message=_MINT_REFUSAL_LOCALE_KEY,
            context={
                "off_host_barred": settings.cadrumo_evidence_off_host_barred,
                "deployment_permitted": settings.cadrumo_evidence_cloud_upload_permitted,
                "profile_eligible": profile_eligible,
                "acknowledged": acknowledged,
            },
            precondition_verdict=llm_no_recovery_verdict(
                LLMPreconditionCondition.EVIDENCE_OFF_HOST_DISPATCH_PERMITTED,
                facts={
                    "off_host_barred": settings.cadrumo_evidence_off_host_barred,
                    "deployment_permitted": settings.cadrumo_evidence_cloud_upload_permitted,
                    "profile_eligible": profile_eligible,
                    "acknowledged": acknowledged,
                },
                provenance=ActionEvidenceProvenance.APPLICATION_STATE,
            ),
        )
    return EvidenceConsentToken(surface=surface, evidence_content_address=evidence_content_address)


def mint_granted_consent_token(
    *,
    settings: Settings,
    profile_eligible: bool,
    grant_covers_read: bool,
    surface: str,
    evidence_content_address: str,
) -> EvidenceConsentToken:
    """Mint a token for one off-host read that a person's recorded grant covers, or refuse.

    The grant stands in for the per-call acknowledgement only while it still
    covers this read: the caller checks it against the consent ledger just
    before the read, and every standing bar is decided again here. The token
    is bound to the content address of what this one read sends.

    Args:
        settings: Resolved deployment settings carrying the consent posture.
        profile_eligible: The active profile's standing eligibility bar.
        grant_covers_read: Whether the recorded grant covers this read now:
            not revoked, in scope, and for the lane and task kind the read uses.
        surface: The operator surface the grant was given on.
        evidence_content_address: SHA-256 content address of what this read sends.

    Returns:
        A token satisfying the dispatch-point gate for this one read.

    Raises:
        LLMConsentError: When the grant no longer covers the read, or a
            standing bar refuses it.
    """
    return mint_evidence_consent_token(
        settings=settings,
        profile_eligible=profile_eligible,
        acknowledged=grant_covers_read,
        surface=surface,
        evidence_content_address=evidence_content_address,
    )


def _token_serialization_refusal() -> LLMConsentError:
    """Return the terminal refusal for any attempt to persist a consent token."""
    facts = {"consent_token_serializable": False}
    return LLMConsentError(
        context=facts,
        precondition_verdict=llm_no_recovery_verdict(
            LLMPreconditionCondition.EVIDENCE_TOKEN_EPHEMERAL,
            facts=facts,
            provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        ),
    )
