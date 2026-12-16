"""Promoting a profile out of setup judges it against the contract COMPLETE claims.

A profile is born SETUP_INCOMPLETE and is allowed to be missing the fields
filing depends on, because demanding them in order to build an unfinished
profile is a contradiction. The validator defers exactly those issues and its
own prose says they come due in full at the promotion. They did not: the
promotion flipped the state after a compare-and-swap and nothing else, so a
record missing required residence and IVA-regime answers became COMPLETE
without complaint.

That is worse than an unjudged fact write, which is what makes it a stricter
door rather than the same one copied. An invalid record that merely exists is
contained; an invalid record wearing COMPLETE is TRUSTED -- setup state is what
downstream surfaces read to decide a profile is ready, so the promotion is the
moment the claim becomes load-bearing. COMPLETE is not a label for a record
that stopped being edited, it is the claim that nothing required is missing, so
this door judges with the completeness rules switched ON while the fact-writing
doors leave them deferred.

The refusal tests fail for two different reasons on purpose -- one an
unconditional required field, one a conditional block opened by an answer -- so
neither can pass on the other's branch, and a door that only re-applied half
the completeness rules would still red.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.custody.capsule import load_committed_profile_password_material
from cadrumo.adapters.persistence.storage.custody.kdf_supervision import unlock_profile_custody
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    profile_authority_contexts,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.overview.calendar import build_overview_calendar
from cadrumo.application.overview.calendar_models import OverviewCalendarRange
from cadrumo.application.user_profile.capsule_record import ProfileRecordSession
from cadrumo.application.user_profile.fact_write import ProfileFactWriteDoor, apply_profile_fact_changes
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import projection_for_taxpayer
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.application.user_profile.tests.profile_values import complete_profile_facts
from cadrumo.application.user_profile.validation import (
    CONDITIONAL_REQUIRED_FIELD_MISSING_CODE,
    REQUIRED_FIELD_MISSING_CODE,
)
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.user_profile.errors import ProfileSchemaValidationError
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact

from ......application.user_profile.tests.record_session_scope import bound_profile_record_session
from ......domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ......domain.calculations.registry.tests.published_authority import published_profile_schema

pytestmark = [pytest.mark.integration, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_CREDENTIAL_INPUT = "complete-setup-schema-judgement-passphrase"


@contextmanager
def _setup_subject(tmp_path: Path, *, facts: tuple[UserProfileFact, ...]) -> Generator[tuple[Path, str]]:
    """Register a real INCOMPLETE capsule carrying ``facts`` and bind its session."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    with isolated_profile_storage_root(tmp_path=tmp_path) as storage_root:
        outcome = register_profile_with_credentials(
            label="Promotion subject",
            passphrase=_CREDENTIAL_INPUT,
            facts=facts,
            profile_create_context=_profile_create_context_for_test,
            profile_decode_context=_profile_decode_context_for_test,
            authority=pinned_operation_for_tests(),
        )
        material = load_committed_profile_password_material(UUID(outcome.profile_id), root=storage_root)
        unlocked = unlock_profile_custody(material.envelope, _CREDENTIAL_INPUT, sentinel=material.sentinel)
        session = ProfileRecordSession.from_envelope(
            envelope=material.envelope, dek=unlocked.dek, profile_decode_context=_profile_decode_context_for_test
        )
        try:
            with bound_profile_record_session(session):
                yield storage_root, outcome.profile_id
        finally:
            session.close()


def _promote(profile_id: str, storage_root: Path, *, authority: GovernedFactSource):
    """Attempt the promotion using the record's own current CAS coordinates."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    repository = ProfileRecordRepository.for_current_session(
        profile_id, root=storage_root, profile_decode_context=_profile_decode_context_for_test
    )
    current = repository.load(profile_id)
    return repository.complete_setup(
        profile_id,
        expected_revision=current.record_revision,
        expected_content_digest=current.content_digest,
        authority=authority,
    )


def test_complete_setup_refuses_a_record_missing_an_unconditional_required_field(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The literal defect: a record short of required answers became COMPLETE."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    with _setup_subject(
        tmp_path,
        facts=(UserProfileFact(path="identity.tax_id", value="12345678Z"),),
    ) as (storage_root, profile_id):
        with pytest.raises(ProfileSchemaValidationError) as refusal:
            _promote(profile_id, storage_root, authority=operation)

        context = refusal.value.context or {}
        issue_codes = context["issue_codes"]
        issue_paths = context["issue_paths"]
        assert isinstance(issue_codes, tuple)
        assert isinstance(issue_paths, tuple)
        assert REQUIRED_FIELD_MISSING_CODE in issue_codes
        assert "tax_residence.jurisdiction_scope" in issue_paths

        record = ProfileRecordRepository.for_current_session(
            profile_id, root=storage_root, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        assert record.setup_state is ProfileSetupState.INCOMPLETE, (
            "a refused promotion must leave the record honestly incomplete"
        )


def test_complete_setup_refuses_a_record_whose_conditional_block_is_unanswered(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Answering one field can open a block, and promotion re-applies those too.

    This subject satisfies every UNCONDITIONAL requirement, so it fails on a
    different rule than the test above and cannot pass on that test's branch. A
    door that re-applied only the unconditional half would go green there and
    red here.
    """
    schema = published_profile_schema()
    unconditional_only = tuple(
        fact
        for fact in complete_profile_facts(schema)
        if fact.path in {"identity.tax_id", "tax_residence.jurisdiction_scope", "iva.regime"}
    )
    with _setup_subject(tmp_path, facts=unconditional_only) as (storage_root, profile_id):
        with pytest.raises(ProfileSchemaValidationError) as refusal:
            _promote(profile_id, storage_root, authority=operation)

        context = refusal.value.context or {}
        issue_codes = context["issue_codes"]
        assert isinstance(issue_codes, tuple)
        assert CONDITIONAL_REQUIRED_FIELD_MISSING_CODE in issue_codes

        _, profile_decode_context = profile_authority_contexts()
        record = ProfileRecordRepository.for_current_session(
            profile_id,
            root=storage_root,
            profile_decode_context=profile_decode_context,
        ).load(profile_id)
        assert record.setup_state is ProfileSetupState.INCOMPLETE


def test_complete_setup_promotes_a_record_that_satisfies_the_contract(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The door must still promote a genuinely finished profile.

    Without this the refusals above are satisfied by a door that refuses
    everything, which would strand every operator at the end of setup.
    """
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    with _setup_subject(tmp_path, facts=complete_profile_facts(published_profile_schema())) as (
        storage_root,
        profile_id,
    ):
        repository = ProfileRecordRepository.for_current_session(
            profile_id, root=storage_root, profile_decode_context=_profile_decode_context_for_test
        )
        before = repository.load(profile_id)
        assert before.setup_state is ProfileSetupState.INCOMPLETE

        promoted = _promote(profile_id, storage_root, authority=operation)

        assert promoted.setup_state is ProfileSetupState.COMPLETE
        assert promoted.record_revision == before.record_revision + 1
        reloaded = ProfileRecordRepository.for_current_session(
            profile_id, root=storage_root, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        assert reloaded.setup_state is ProfileSetupState.COMPLETE


def test_complete_setup_is_a_no_op_on_an_already_complete_record(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Re-promoting publishes nothing and does not re-judge.

    The already-COMPLETE early return sits ahead of the judgement deliberately:
    it changes no state, so holding it to a contract a stored record may
    predate would refuse a caller that writes nothing. This pins that ordering
    -- a second call returns the same revision rather than advancing or
    raising.
    """
    with _setup_subject(tmp_path, facts=complete_profile_facts(published_profile_schema())) as (
        storage_root,
        profile_id,
    ):
        promoted = _promote(profile_id, storage_root, authority=operation)
        again = _promote(profile_id, storage_root, authority=operation)

        assert again.setup_state is ProfileSetupState.COMPLETE
        assert again.record_revision == promoted.record_revision, "a re-promotion must not advance the revision"


_TAXPAYER_MODEL_PATHS = ("taxpayer_type.entity_type", "taxpayer_type.irpf_income_categories")


def _calendar_of(profile_id: str, storage_root: Path, operation: PinnedAuthorityOperation):
    """Read the stored record back and build the calendar from it, as the overview read does."""
    _, profile_decode_context = profile_authority_contexts()
    record = ProfileRecordRepository.for_current_session(
        profile_id, root=storage_root, profile_decode_context=profile_decode_context
    ).load(profile_id)
    taxpayer = projection_for_taxpayer(
        record, schema=profile_decode_context.schema, withhold_unanswered_iva_block=True, authority=operation
    )
    year = filing_year_envelope().horizon
    calendar_range = OverviewCalendarRange(from_date=date(year, 1, 1), to_date=date(year, 12, 31))
    return build_overview_calendar(taxpayer, calendar_range, operation=operation, today=date(year, 4, 1))


def test_complete_setup_and_the_calendar_name_the_same_unstated_taxpayer_model_at_once(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A profile declared ready while the calendar could not place one obligation is the defect.

    The subject answers everything else the contract asks, so the only gap is
    the taxpayer model. Promotion must refuse naming the entity type AND the
    income categories in the one refusal, the calendar must name exactly the
    same profile paths at once, and once both are stated the two agree the
    other way: the profile promotes and the calendar's model is declared.
    """
    schema = published_profile_schema()
    without_model = tuple(fact for fact in complete_profile_facts(schema) if fact.path not in _TAXPAYER_MODEL_PATHS)
    with _setup_subject(tmp_path, facts=without_model) as (storage_root, profile_id):
        with pytest.raises(ProfileSchemaValidationError) as refusal:
            _promote(profile_id, storage_root, authority=operation)
        issue_paths = (refusal.value.context or {})["issue_paths"]
        assert isinstance(issue_paths, tuple)
        assert set(_TAXPAYER_MODEL_PATHS) <= set(issue_paths)

        calendar = _calendar_of(profile_id, storage_root, operation)
        assert calendar.taxpayer_model_declared is False
        assert tuple(fact.value for fact in calendar.undeclared_profile_facts) == _TAXPAYER_MODEL_PATHS

        _, profile_decode_context = profile_authority_contexts()
        apply_profile_fact_changes(
            profile_id=profile_id,
            changes=(
                UserProfileFact(path="taxpayer_type.entity_type", value="natural_person"),
                UserProfileFact(path="taxpayer_type.irpf_income_categories", value="actividad_economica"),
            ),
            door=ProfileFactWriteDoor.MANAGER_FIELD,
            profile_decode_context=profile_decode_context,
            authority=operation,
        )

        promoted = _promote(profile_id, storage_root, authority=operation)
        assert promoted.setup_state is ProfileSetupState.COMPLETE
        answered = _calendar_of(profile_id, storage_root, operation)
        assert answered.taxpayer_model_declared is True
        assert answered.undeclared_profile_facts == ()
