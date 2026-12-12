"""Real-behaviour tests for the per-sequence hermetic sandbox runner.

Runtime journeys drive the REAL Cadrumo CLI in-process against a fresh
real-crypto sandbox (genuine ``bucket-dek-v1`` bucket, encrypted SQLite,
frozen clock, injected deterministic profile id). The worked chain is the Modelo 130 lifecycle: ``work
create`` → ``work calculate`` (with real registry bindings) → ``work verify``,
preceded by a profile edit declaring the normal direct-estimation modality. Its
verify gate genuinely refuses without clean cross-period evidence, so the
terminal ``@result`` frame exercises a real declared non-zero exit.

Determinism contract: two executions of the chain in fresh sandboxes must
produce ZERO pre-mask differing JSON paths and byte-identical raw outputs —
with the clock frozen and the profile id injected, the work-unit and
calculation-revision ids are content-addressed and every timestamp is pinned,
so the residual non-deterministic surface of this chain is empty (trivially
within the central ``GOLDEN_MASK_FIELDS``). The test pins that observation.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from click.testing import Result
from pydantic import JsonValue, SecretStr

from cadrumo.adapters.persistence.storage.custody.acceleration_receipt import profile_session_path
from cadrumo.adapters.persistence.storage.custody.errors import ProfileCustodyPasswordError
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import profile_authority_contexts
from cadrumo.application.user_profile.capsule_record import ProfileRecordSession, ProfileRecordStore
from cadrumo.application.user_profile.custody_ports import (
    load_profile_custody_password_material,
    unlock_profile_custody_password,
)
from cadrumo.core.bucket_pointer import read_pointer_selection
from cadrumo.core.config import load_settings, override_settings
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.redaction.rules import redact_structured_for_cli_output
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, UserProfileRecord
from cadrumo.tests.env_scope import derived_storage_settings, scoped_env_var
from cadrumo.tests.golden_comparison import GOLDEN_MASK_FIELDS, differing_field_names, differing_paths
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError
from cadrumo_client.transport.installed_client import open_installed_client

from .. import sandbox as sequence_sandbox_module
from ..errors import SequenceExecutionError
from ..parser import parse_sequence
from ..persona_profile import SANDBOX_PERSONA_ID, pinned_persona, profile_option_arguments, sandbox_profile_facts
from ..runner import (
    SequenceTranscript,
    execute_page_sequences,
    execute_sequence,
)
from ..sandbox import SANDBOX_PROFILE_ID, SANDBOX_REPLACEMENT_PROFILE_ID, sequence_sandbox
from ..schema import CommandProgram, FrameKind, ParsedSequence

pytestmark = [pytest.mark.integration, pytest.mark.hex_core, pytest.mark.docs]

_FAKE_SESSION_ENV_NAME = "AEAT_FAKE_SESSION_TOKEN"


def _persona_tax_id() -> str:
    """Return the tax ID the canonical sandbox persona states, read from its own catalogue facts."""
    stated = [fact.value for fact in sandbox_profile_facts() if fact.path == "identity.tax_id"]
    assert len(stated) == 1
    assert isinstance(stated[0], str)
    return stated[0]


def _chain_body() -> str:
    """Return the Modelo 130 chain for the year before the persona's activity began.

    The sandbox profile is the canonical persona, whose activity began on the first
    day of the horizon year. The chain files the previous year, so its profile edit
    states an activity start two years back; the filing year and the prior-year
    income binding then describe a taxpayer who was already active.
    """
    with pinned_persona(SANDBOX_PERSONA_ID) as (persona, envelope):
        start = profile_option_arguments(persona, envelope, ("activity-start-date=horizon-2:01-01",))
        filing_year = envelope.horizon - 1
    return "\n".join(
        [
            "@setup aeat --format json config profile edit docs-sequence-sandbox"
            f" --quiet --irpf-estimation-regime directa_normal {' '.join(start)}",
            '@expect result.status == "updated"',
            "@expect exit_code == 0",
            f"aeat --format json app modelo work create --modelo 130 --year {filing_year} --period 1T",
            "@capture work_unit_id result.work_unit_id",
            "aeat --format json app modelo work calculate {work_unit_id}"
            " --binding irpf.previous_year_economic_activity_net_income=13000"
            " --binding modelo-130-resultados-negativos-anteriores=0",
            "@capture calculation_revision_id result.calculation_revision_id",
            "@result aeat --format json app modelo work verify {calculation_revision_id}",
            "@expect result.granted_verificado_completo == false",
            "@expect exit_code == 1",
        ],
    )


def _envelope_result(envelope: dict[str, JsonValue] | None) -> dict[str, JsonValue]:
    """Return one envelope's ``result`` object, proving the envelope carries one.

    An envelope is typed as free JSON, so ``result`` is an object only once
    something checks. Checking here names the wrong shape instead of indexing
    into whatever the frame happened to carry.
    """
    if envelope is None:
        raise AssertionError("frame carries no JSON envelope")
    result = envelope["result"]
    if not isinstance(result, dict):
        raise AssertionError("envelope result is not an object")
    return result


def _chain_sequence() -> ParsedSequence:
    return parse_sequence(
        sequence_id="runner-m130-chain",
        options={"verify": "Verify the calculation before exporting."},
        body=_chain_body(),
    )


def _result_sequence(body: str, *, sequence_id: str = "runner-refusal-case") -> ParsedSequence:
    """Parse a minimal structurally-valid sequence around ``body``'s frames."""
    return parse_sequence(
        sequence_id=sequence_id,
        options={"verify": "Verify the command completed."},
        body=body,
    )


def _profile_seed_sequence(
    seeds_root: Path,
    sequence_id: str,
    *,
    seed: str = "active-profile",
) -> ParsedSequence:
    """Build one real read-only body around a seed capture used by its argv."""
    return parse_sequence(
        sequence_id=sequence_id,
        options={"verify": "Verify the seeded profile is readable.", "seed": seed},
        body=('@result aeat --format json config profile history {profile_label}\n@expect status == "success"\n'),
        seeds_root=seeds_root,
    )


def test_sandbox_publishes_a_profile_capsule(tmp_path: Path) -> None:
    """The docs sandbox publishes a usable isolated profile capsule."""
    with sequence_sandbox(sequence_id="canonical-capsule-runtime", sandbox_root=tmp_path / "scope") as sandbox:
        assert sandbox.profile_id == SANDBOX_PROFILE_ID
        assert (sandbox.storage_root / "buckets" / SANDBOX_PROFILE_ID).is_dir()
        assert read_pointer_selection(sandbox.storage_root).bucket_id == SANDBOX_PROFILE_ID


def test_sandbox_password_custody_authenticates_and_decrypts_each_template_clone(tmp_path: Path) -> None:
    """The fixed fixture identity has genuine password custody in every cloned root."""
    records: list[UserProfileRecord] = []
    roots: list[Path] = []
    envelope_digests: list[str] = []
    for name in ("first", "second"):
        with sequence_sandbox(sequence_id=f"password-custody-{name}", sandbox_root=tmp_path / name) as sandbox:
            roots.append(sandbox.storage_root)
            material = load_profile_custody_password_material(UUID(SANDBOX_PROFILE_ID), root=sandbox.storage_root)
            password = load_settings().cadrumo_dev_test_database_password.get_secret_value()
            with pytest.raises(ProfileCustodyPasswordError):
                unlock_profile_custody_password(material, password=f"{password}-incorrect")
            unlocked = unlock_profile_custody_password(material, password=password)
            assert unlocked.profile_id == UUID(SANDBOX_PROFILE_ID)
            assert unlocked.envelope_digest == material.envelope.self_digest
            _, decode_context = profile_authority_contexts()
            session = ProfileRecordSession.from_envelope(
                envelope=material.envelope, dek=unlocked.dek, profile_decode_context=decode_context
            )
            try:
                record = ProfileRecordStore(session=session, root=sandbox.storage_root).load().record
                assert record.profile_id == SANDBOX_PROFILE_ID
                assert record.setup_state is ProfileSetupState.COMPLETE
                facts = {fact.path: fact.value for fact in record.facts}
                assert facts["identity.tax_id"] == _persona_tax_id()
                assert facts["tax_residence.jurisdiction_scope"] == "common_regime"
                assert facts["iva.regime"] == "GENERAL"
                records.append(record)
                envelope_digests.append(material.envelope.self_digest)
            finally:
                session.close()
            assert session.closed
    assert roots[0] != roots[1]
    assert records[0] == records[1]
    assert envelope_digests[0] == envelope_digests[1]


def test_sandbox_runtime_admits_fresh_password_and_releases_real_profile_view(tmp_path: Path) -> None:
    """The installed opener reaches an encrypted worker, which mints the login on the wall clock."""
    # An incorrect proof creates a canonical login-throttle record. Keep that
    # negative case in its own root: the positive scope has the same frozen
    # instant, and must not bypass or artificially expire that record.
    with sequence_sandbox(sequence_id="native-password-refusal", sandbox_root=tmp_path / "refusal"):
        client = asyncio.run(
            open_installed_client(profile_id=UUID(SANDBOX_PROFILE_ID), frontend=OperationFrontendProjection.CLI)
        )
        incorrect = bytearray(
            (load_settings().cadrumo_dev_test_database_password.get_secret_value() + "-incorrect").encode()
        )
        try:
            with pytest.raises(FrontendRefusedError) as refused:
                client.login_password(incorrect)
            assert refused.value.reason == AutomationCustodyCode.CREDENTIAL_REJECTED.value
            assert incorrect == bytearray(len(incorrect))
        finally:
            client.close()

    with sequence_sandbox(sequence_id="native-profile-view", sandbox_root=tmp_path / "native"):
        client = asyncio.run(
            open_installed_client(profile_id=UUID(SANDBOX_PROFILE_ID), frontend=OperationFrontendProjection.CLI)
        )
        proof = bytearray(load_settings().cadrumo_dev_test_database_password.get_secret_value().encode())
        try:
            before = datetime.now(UTC)
            admitted = client.login_password(proof)
            after = datetime.now(UTC)
            assert admitted.status.profile_id == UUID(SANDBOX_PROFILE_ID)
            assert admitted.status.credential_authenticated
            assert admitted.human_login is not None
            # Leases and logins are minted and judged on the wall clock, so a frozen document clock
            # cannot mint one that is already expired; the login falls between the two reads.
            assert before <= admitted.human_login.authenticated_at <= after
            assert not admitted.human_login.session_persisted
            assert not admitted.human_login.resumed
            assert proof == bytearray(len(proof))
            # These canonical pages are executed and decrypted in the child,
            # rather than reading the runner's bootstrap bucket session.
            from cadrumo.application.user_profile.view_operation import ProfileViewFactItem, ProfileViewPageKind

            view = client.read_profile_view((ProfileViewPageKind.FACTS,))
            facts = {
                item.path: item.value
                for item in view.items(ProfileViewPageKind.FACTS)
                if isinstance(item, ProfileViewFactItem)
            }
            assert facts["identity.tax_id"] == _persona_tax_id()
            assert facts["tax_residence.jurisdiction_scope"] == "common_regime"
        finally:
            client.close()


def test_sequence_profile_view_uses_fresh_runtime_proof_and_exact_profile(tmp_path: Path) -> None:
    """An authored CLI frame gets its canonical profile projection from the worker."""
    sequence = _result_sequence(
        "@result aeat --format json config profile view\n"
        f'@expect result.profile_id == "{SANDBOX_PROFILE_ID}"\n'
        '@expect result.setup_state == "complete"\n'
        "@expect exit_code == 0\n",
        sequence_id="runtime-cli-profile-view",
    )
    transcript = execute_sequence(sequence, sandbox_root=tmp_path / "runtime-cli")
    result = _envelope_result(transcript.frames[0].envelope)
    facts = result["facts"]
    assert isinstance(facts, list)
    # Public CLI output applies canonical personal-identifier redaction. Derive
    # the expected fact from the known fixture, never from captured output.
    tax_id = _persona_tax_id()
    expected_fact = redact_structured_for_cli_output({"path": "identity.tax_id", "value": tax_id})
    assert expected_fact["value"] != tax_id
    assert expected_fact in facts


def test_sandbox_template_tracks_current_scoped_password_and_rejects_previous_password(tmp_path: Path) -> None:
    """A prior cached template cannot silently impose its password on a later scope."""
    first = f"docs-fixture-first-{tmp_path.name}"
    second = f"docs-fixture-second-{tmp_path.name}"
    records: list[UserProfileRecord] = []
    envelope_digests: list[str] = []
    for index, (password, previous) in enumerate(((first, second), (second, first), (first, second))):
        with (
            override_settings(cadrumo_dev_test_database_password=SecretStr(password)),
            sequence_sandbox(sequence_id=f"scoped-password-{index}", sandbox_root=tmp_path / str(index)) as sandbox,
        ):
            material = load_profile_custody_password_material(UUID(SANDBOX_PROFILE_ID), root=sandbox.storage_root)
            with pytest.raises(ProfileCustodyPasswordError):
                unlock_profile_custody_password(material, password=previous)
            unlocked = unlock_profile_custody_password(material, password=password)
            assert unlocked.profile_id == UUID(SANDBOX_PROFILE_ID)
            _, decode_context = profile_authority_contexts()
            session = ProfileRecordSession.from_envelope(
                envelope=material.envelope, dek=unlocked.dek, profile_decode_context=decode_context
            )
            try:
                record = ProfileRecordStore(session=session, root=sandbox.storage_root).load().record
                assert record.profile_id == SANDBOX_PROFILE_ID
                assert record.setup_state is ProfileSetupState.COMPLETE
                assert UserProfileFact(path="identity.tax_id", value=_persona_tax_id()) in record.facts
                records.append(record)
                envelope_digests.append(material.envelope.self_digest)
            finally:
                session.close()
            assert session.closed
    assert records[0] == records[1] == records[2]
    assert envelope_digests[0] != envelope_digests[1]
    assert envelope_digests[0] == envelope_digests[2]


@pytest.fixture
def profile_selection_storage(tmp_path: Path) -> Generator[None]:
    """Derive isolated category roots while retaining the selected authority."""
    authority_root = load_settings().cadrumo_authority_root
    with (
        derived_storage_settings(tmp_path / "selection-storage"),
        override_settings(cadrumo_authority_root=authority_root),
    ):
        yield


@pytest.mark.usefixtures("profile_selection_storage")
def test_delete_preserves_the_authenticated_replacement_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real login changes selection before destruction of the original capsule."""
    from .. import runner as sequence_runner

    invoke = sequence_runner.invoke_frame
    observations: list[bool] = []

    def observe_first_logout(args: tuple[str, ...], *, program: CommandProgram, stdin: str | None = None) -> Result:
        if program is CommandProgram.AEAT and args[-2:] == ("config", "logout"):
            root = Path(load_settings().cadrumo_storage_root)
            assert read_pointer_selection(root).bucket_id == SANDBOX_PROFILE_ID
            assert profile_session_path(storage_root=root, profile_id=UUID(SANDBOX_PROFILE_ID)).is_file()
            observations.append(True)
        return invoke(args, program=program, stdin=stdin)

    monkeypatch.setattr(sequence_runner, "invoke_frame", observe_first_logout)
    sequence = _result_sequence(
        "aeat --format json config logout\n"
        '@expect status == "success"\n'
        "aeat --format json config login docs-sequence-replacement\n"
        '@expect result.active_profile == "docs-sequence-replacement"\n'
        "@expect exit_code == 0\n"
        "@result aeat --format json config profile delete docs-sequence-sandbox --yes\n"
        "@expect result.deleted == true\n"
        "@expect exit_code == 0\n",
        sequence_id="profile-setup-delete",
    )

    transcript = execute_sequence(sequence, sandbox_root=tmp_path / "delete")

    assert observations == [True]
    assert _envelope_result(transcript.frames[0].envelope)["logged_out_profile"] == "docs-sequence-sandbox", (
        transcript.frames[0].envelope
    )
    assert _envelope_result(transcript.frames[0].envelope)["already_logged_out"] is False
    assert _envelope_result(transcript.result_frame.envelope)["deleted"] is True
    assert read_pointer_selection(Path(transcript.storage_root)).bucket_id == SANDBOX_REPLACEMENT_PROFILE_ID
    assert not (Path(transcript.storage_root) / "buckets" / SANDBOX_PROFILE_ID).exists()
    assert (Path(transcript.storage_root) / "buckets" / SANDBOX_REPLACEMENT_PROFILE_ID).is_dir()


@pytest.mark.parametrize("lifetime_change", ["root_changed", "template_removed"])
def test_sandbox_template_respects_temporary_root_lifetime(
    tmp_path: Path, lifetime_change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Canonical provisioning owns both initial and replacement cached state."""

    authority_root = load_settings().cadrumo_authority_root
    first_root = tmp_path / "first-lifetime"
    second_root = tmp_path / "second-lifetime" if lifetime_change == "root_changed" else first_root
    temporary_root = [first_root]

    def prepare_temp_root() -> Path:
        temporary_root[0].mkdir(parents=True, exist_ok=True)
        return temporary_root[0]

    monkeypatch.setattr(sequence_sandbox_module, "scratch_base", prepare_temp_root)
    with override_settings(cadrumo_authority_root=authority_root):
        first = sequence_sandbox_module.sandbox_template()
        assert first.is_relative_to(first_root.resolve())
        assert sequence_sandbox_module.sandbox_template() == first
    if lifetime_change == "template_removed":
        assert first.resolve(strict=True).is_relative_to(tmp_path.resolve(strict=True))
        shutil.rmtree(first)
    temporary_root[0] = second_root
    with override_settings(cadrumo_authority_root=authority_root):
        second = sequence_sandbox_module.sandbox_template()
        assert second != first
        assert second.is_relative_to(second_root.resolve())
        assert (second / "cadrumo-storage" / "buckets" / SANDBOX_PROFILE_ID).is_dir()
        assert sequence_sandbox_module.sandbox_template() == second


@pytest.mark.parametrize("attempt_other_login", [False, True])
@pytest.mark.usefixtures("profile_selection_storage")
def test_logout_and_failed_login_preserve_deletion_preflight_and_require_active_os_login(
    tmp_path: Path, attempt_other_login: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sessionless deletion still requires confirmation and an active OS login.

    The deletion transaction clears selection itself, so a replacement profile
    login is not a deletion prerequisite.
    """
    from cadrumo.application.user_profile.access_contracts import LoginEligibility, OsLoginContext
    from cadrumo_client.contracts.access_vocabulary import Availability

    from .. import runner as sequence_runner
    from ..runtime_fixture import SequenceLoginObservation

    invoke = sequence_runner.invoke_frame
    observe = SequenceLoginObservation.observe
    logged_out = False

    def observe_login(self: SequenceLoginObservation, *, credential_facilities: Availability) -> OsLoginContext:
        observation = observe(self, credential_facilities=credential_facilities)
        ended = {"active": False, "unattended": LoginEligibility.INELIGIBLE}
        return observation.model_copy(update=ended) if logged_out else observation

    def log_out_after_preflight(args: tuple[str, ...], *, program: CommandProgram, stdin: str | None = None) -> Result:
        nonlocal logged_out
        result = invoke(args, program=program, stdin=stdin)
        if args[-4:] == ("config", "profile", "delete", "docs-sequence-sandbox"):
            assert result.exit_code == 0, result.output
            logged_out = True
        return result

    monkeypatch.setattr(SequenceLoginObservation, "observe", observe_login)
    monkeypatch.setattr(sequence_runner, "invoke_frame", log_out_after_preflight)
    login = "aeat --format json config login missing-profile\n@expect exit_code == 2\n" if attempt_other_login else ""
    sequence = _result_sequence(
        "aeat --format json config logout\n"
        '@expect status == "success"\n' + login + "aeat --format json config profile delete docs-sequence-sandbox\n"
        "@expect result.deleted == false\n"
        "@expect exit_code == 0\n"
        "@result aeat --format json config profile delete docs-sequence-sandbox --yes\n"
        '@expect error.code == "REFUSED_CLI_BOUNDARY"\n'
        '@expect error.context.reason == "needs_user"\n'
        "@expect exit_code == 2\n",
        sequence_id="profile-setup-delete",
    )

    transcript = execute_sequence(sequence, sandbox_root=tmp_path / "refused-delete")

    assert transcript.result_frame.envelope is not None
    error = transcript.result_frame.envelope["error"]
    assert isinstance(error, dict)
    assert logged_out
    assert error["code"] == "REFUSED_CLI_BOUNDARY"
    assert error["context"] == {"reason": "needs_user"}
    assert read_pointer_selection(Path(transcript.storage_root)).bucket_id == SANDBOX_PROFILE_ID
    assert (Path(transcript.storage_root) / "buckets" / SANDBOX_PROFILE_ID).is_dir()
    assert (Path(transcript.storage_root) / "buckets" / SANDBOX_REPLACEMENT_PROFILE_ID).is_dir()


@pytest.mark.usefixtures("profile_selection_storage")
def test_cumulative_profile_list_precedes_replacement_provisioning(tmp_path: Path) -> None:
    """The existing list expectation holds before the terminal delete recipe."""
    from ..checks import discover_sequences
    from ..compare import evaluate_expectations

    enrolled, problems = discover_sequences(page="how-to/profile-setup")
    assert not problems
    by_id = {item.sequence_id: item for item in enrolled}
    items = (by_id["profile-setup-multiple"], by_id["profile-setup-delete"])

    transcripts = execute_page_sequences(
        tuple(item.sequence for item in items),
        label="how-to/profile-setup",
        sandbox_root=tmp_path / "cumulative-delete",
    )

    for item, transcript in zip(items, transcripts, strict=True):
        assert not evaluate_expectations(item.sequence, transcript, page=item.page)
    profiles = _envelope_result(transcripts[0].result_frame.envelope)["profiles"]
    assert isinstance(profiles, list) and len(profiles) == 1
    assert _envelope_result(transcripts[1].result_frame.envelope)["deleted"] is True
    storage_root = Path(transcripts[1].storage_root)
    # This recipe deletes the selected profile directly; the runtime clears
    # its pointer instead of silently selecting the unrelated replacement.
    assert read_pointer_selection(storage_root).bucket_id is None
    assert not (storage_root / "buckets" / SANDBOX_PROFILE_ID).exists()
    assert (storage_root / "buckets" / SANDBOX_REPLACEMENT_PROFILE_ID).is_dir()


class TestPageSeedLifecycle:
    """Named setup executes once per page while isolated runs stay self-contained."""

    @staticmethod
    def _write_seed(seeds_root: Path) -> None:
        seeds_root.mkdir(parents=True)
        (seeds_root / "active-profile.seq").write_text(
            "@setup aeat --format json config profile list\n@capture profile_label result.active_profile\n",
            encoding="utf-8",
        )

    def test_page_reuses_equivalent_seed_execution_and_capture(self, tmp_path: Path) -> None:
        seeds_root = tmp_path / "seeds"
        self._write_seed(seeds_root)
        first = _profile_seed_sequence(seeds_root, "page-seed-first")
        second = _profile_seed_sequence(seeds_root, "page-seed-second")

        with pytest.warns(UserWarning, match="would replay seed 'active-profile'.*immutable captures"):
            transcripts = execute_page_sequences(
                (first, second),
                label="how-to/page-seed",
                sandbox_root=tmp_path / "page",
            )

        assert len(transcripts) == 2
        assert transcripts[0].frames[0] == transcripts[1].frames[0]
        assert transcripts[0].captures["profile_label"] == "docs-sequence-sandbox"
        assert transcripts[1].captures["profile_label"] == "docs-sequence-sandbox"
        assert "docs-sequence-sandbox" in transcripts[1].result_frame.argv

    def test_isolated_execution_still_runs_its_own_seed(self, tmp_path: Path) -> None:
        seeds_root = tmp_path / "seeds"
        self._write_seed(seeds_root)
        sequence = _profile_seed_sequence(seeds_root, "isolated-seed")

        first = execute_sequence(sequence, sandbox_root=tmp_path / "isolated-a")
        second = execute_sequence(sequence, sandbox_root=tmp_path / "isolated-b")

        assert first.frames[0].kind is FrameKind.SETUP
        assert second.frames[0].kind is FrameKind.SETUP
        assert first.captures == second.captures == {"profile_label": "docs-sequence-sandbox"}

    def test_differently_named_execution_equivalent_seed_reuses_state(self, tmp_path: Path) -> None:
        seeds_root = tmp_path / "seeds"
        self._write_seed(seeds_root)
        (seeds_root / "active-profile-alias.seq").write_text(
            "@step Inspect the already active profile.\n"
            "@setup aeat --format json config profile list\n"
            "@capture profile_label result.active_profile\n",
            encoding="utf-8",
        )
        first = _profile_seed_sequence(seeds_root, "seed-canonical")
        alias = _profile_seed_sequence(seeds_root, "seed-equivalent-alias", seed="active-profile-alias")

        with pytest.warns(UserWarning, match="execution-equivalent.*instead of replaying side effects"):
            transcripts = execute_page_sequences(
                (first, alias),
                label="how-to/seed-alias",
                sandbox_root=tmp_path / "page",
            )

        assert transcripts[0].frames[0] == transcripts[1].frames[0]
        assert transcripts[1].captures["profile_label"] == "docs-sequence-sandbox"

    def test_same_seed_identity_with_divergent_definition_warns_and_refuses(self, tmp_path: Path) -> None:
        seeds_root = tmp_path / "seeds"
        self._write_seed(seeds_root)
        first = _profile_seed_sequence(seeds_root, "divergent-seed-first")
        second = _profile_seed_sequence(seeds_root, "divergent-seed-second")
        changed_seed = second.frames[0].model_copy(
            update={
                "command_line": "aeat --format json config profile show",
                "argv": ("aeat", "--format", "json", "config", "profile", "show"),
            },
        )
        divergent = second.model_copy(update={"frames": (changed_seed, *second.frames[1:])})

        with (
            pytest.warns(UserWarning, match="divergent definition"),
            pytest.raises(SequenceExecutionError, match=r"new seed identity.*structurally equivalent"),
        ):
            execute_page_sequences(
                (first, divergent),
                label="how-to/divergent-seed",
                sandbox_root=tmp_path / "divergent",
            )

    def test_seed_identity_without_inlined_state_warns_and_refuses(self, tmp_path: Path) -> None:
        body_only = _result_sequence(
            '@result aeat --format json config profile list\n@expect status == "success"\n',
            sequence_id="missing-seed-state",
        ).model_copy(update={"seed": "missing-state"})

        with (
            pytest.warns(UserWarning, match="no inlined seed frames are available"),
            pytest.raises(SequenceExecutionError, match="reparse the sequence from its contract"),
        ):
            execute_page_sequences(
                (body_only,),
                label="how-to/missing-seed-state",
                sandbox_root=tmp_path / "missing",
            )

    def test_page_seed_context_never_leaks_to_another_page(self, tmp_path: Path) -> None:
        seeds_root = tmp_path / "seeds"
        self._write_seed(seeds_root)
        sequence = _profile_seed_sequence(seeds_root, "page-local-seed")

        first_page = execute_page_sequences(
            (sequence,),
            label="how-to/page-a",
            sandbox_root=tmp_path / "page-a",
        )
        second_page = execute_page_sequences(
            (sequence,),
            label="how-to/page-b",
            sandbox_root=tmp_path / "page-b",
        )

        assert first_page[0].frames[0].kind is FrameKind.SETUP
        assert second_page[0].frames[0].kind is FrameKind.SETUP
        assert first_page[0].storage_root != second_page[0].storage_root


@pytest.fixture(scope="module")
def chain_transcript(tmp_path_factory: pytest.TempPathFactory) -> SequenceTranscript:
    """One real chain execution shared by the inspection tests below."""
    root = tmp_path_factory.mktemp("chain-run-a")
    return execute_sequence(_chain_sequence(), sandbox_root=root)


class TestHermeticChainExecution:
    def test_chain_executes_all_frames_in_order(self, chain_transcript: SequenceTranscript) -> None:
        kinds = [frame.kind for frame in chain_transcript.frames]
        assert kinds == [FrameKind.SETUP, FrameKind.COMMAND, FrameKind.COMMAND, FrameKind.RESULT]
        assert chain_transcript.profile_id == SANDBOX_PROFILE_ID
        with pinned_persona(SANDBOX_PERSONA_ID) as (_, envelope):
            horizon = envelope.horizon
        assert chain_transcript.frames[0].argv == (
            "aeat",
            "--format",
            "json",
            "config",
            "profile",
            "edit",
            "docs-sequence-sandbox",
            "--quiet",
            "--irpf-estimation-regime",
            "directa_normal",
            "--activity-start-date",
            f"{horizon - 2}-01-01",
        )
        assert chain_transcript.frames[0].exit_code == 0
        assert _envelope_result(chain_transcript.frames[0].envelope) == {
            "profile_name": "docs-sequence-sandbox",
            "status": "updated",
        }
        assert chain_transcript.frames[1].exit_code == 0
        assert chain_transcript.frames[2].exit_code == 0

    def test_every_json_frame_records_its_envelope(self, chain_transcript: SequenceTranscript) -> None:
        for frame in chain_transcript.frames:
            assert frame.envelope is not None, frame.output
            # The recorded document is the real shared envelope spine.
            assert {"command", "status", "schema_version", "result", "notices"} <= set(frame.envelope)

    def test_captures_thread_real_ids_into_later_frames(self, chain_transcript: SequenceTranscript) -> None:
        setup, create, calculate, verify = chain_transcript.frames
        assert setup.kind is FrameKind.SETUP

        work_unit_id = chain_transcript.captures["work_unit_id"]
        revision_id = chain_transcript.captures["calculation_revision_id"]

        # The captured values are the REAL ids the create/calculate envelopes carry.
        assert create.envelope is not None and calculate.envelope is not None
        create_result = create.envelope["result"]
        calculate_result = calculate.envelope["result"]
        assert isinstance(create_result, dict) and isinstance(calculate_result, dict)
        assert create_result["work_unit_id"] == work_unit_id
        assert calculate_result["calculation_revision_id"] == revision_id

        # ... and the later frames executed with those ids interpolated in argv.
        assert work_unit_id in calculate.argv
        assert revision_id in verify.argv
        # The authored line keeps its placeholder; only the executed argv resolves.
        assert "{work_unit_id}" in calculate.command_line
        assert "{calculation_revision_id}" in verify.command_line

    def test_declared_nonzero_exit_is_captured_not_fatal(self, chain_transcript: SequenceTranscript) -> None:
        verify = chain_transcript.result_frame
        assert verify.exit_code == 1  # declared via '@expect exit_code == 1'
        assert verify.envelope is not None
        result = verify.envelope["result"]
        assert isinstance(result, dict)
        assert result["granted_verificado_completo"] is False


#: The chain sequence executes four frames per run; both transcripts are
#: zipped and every determinism claim lives inside that zip.
_MINIMUM_CHAIN_FRAMES = 4


class TestSandboxIsolationAndDeterminism:
    def test_second_run_is_isolated_and_byte_deterministic(
        self,
        chain_transcript: SequenceTranscript,
        tmp_path: Path,
    ) -> None:
        """A rerun in a fresh sandbox neither sees the first run's state nor drifts.

        Isolation and determinism are one assertion here: if any state leaked
        between the sandboxes, the second ``work create`` would resolve to the
        first run's existing unit as an idempotent no-op with an extra notice —
        a pre-mask envelope difference this comparison would surface.
        """
        rerun = execute_sequence(_chain_sequence(), sandbox_root=tmp_path / "chain-run-b")

        assert rerun.storage_root != chain_transcript.storage_root

        residual_paths: set[str] = set()
        residual_names: set[str] = set()
        # zip(..., strict=True) refuses a LENGTH MISMATCH, never two empty
        # sides: a run that produced no frame zips to zero iterations, the three
        # per-frame assertions never execute, and both residual sets stay empty.
        # Pinning ``residual_paths == frozenset()`` is the strong claim the
        # comment below describes, but frozenset() is exactly what an empty
        # transcript yields, and ``set() <= GOLDEN_MASK_FIELDS`` is always true.
        # The chain executes four frames per run, including its profile setup.
        assert len(chain_transcript.frames) >= _MINIMUM_CHAIN_FRAMES, (
            f"the first chain run produced {len(chain_transcript.frames)} frame(s); "
            "every determinism claim below is over the zipped pair and holds at zero"
        )
        assert len(rerun.frames) >= _MINIMUM_CHAIN_FRAMES, (
            f"the second chain run produced {len(rerun.frames)} frame(s); a rerun that "
            "executed nothing is not evidence of isolation or determinism"
        )
        for first, second in zip(chain_transcript.frames, rerun.frames, strict=True):
            assert first.envelope is not None and second.envelope is not None
            residual_paths |= differing_paths(first.envelope, second.envelope)
            residual_names |= differing_field_names(first.envelope, second.envelope)
            assert first.exit_code == second.exit_code
            # The raw outputs are byte-identical for this chain.
            assert first.output == second.output

        assert residual_paths == frozenset(), sorted(residual_paths)
        # Trivially within the central mask; pinned so a new residual field is
        # a loud, named regression rather than silent golden churn.
        assert residual_names <= GOLDEN_MASK_FIELDS

        assert rerun.captures == chain_transcript.captures


class TestSandboxEvictsBoundBucketSession:
    """A fixture's local bootstrap-session binding must not outlive its sandbox.

    The fixture
    :func:`~cadrumo.adapters.persistence.profile.tests.profile_registration.register_cli_profile`
    registers through ``register_profile_with_credentials`` and calls
    ``login_profile`` directly. Its unscoped local bucket session can survive
    that helper call, so sandbox teardown must evict it before the next fixture
    uses a different storage root. These assertions cover bootstrap fixture
    isolation; current CLI admission and runtime lease cleanup have separate
    native owning tests.
    """

    def test_fixture_bootstrap_binding_is_evicted_at_teardown(self, tmp_path: Path) -> None:
        """A real fixture session is bound inside and evicted outside the sandbox."""
        from cadrumo.adapters.persistence.profile.tests.profile_registration import register_cli_profile
        from cadrumo.adapters.persistence.storage.master_key.active_session import current_active_bucket_session

        assert current_active_bucket_session() is None, "a prior test leaked a bucket session"

        with sequence_sandbox(sequence_id="runner-session-leak", sandbox_root=tmp_path / "login"):
            register_cli_profile(label="me")

            # Anti-vacuity: the fixture really bound a session, and for a bucket
            # that is NOT this sandbox's injected profile — exactly the binding
            # that would poison the next sandbox. Without this assertion the
            # post-teardown check below would pass on a run where nothing bound.
            bound = current_active_bucket_session()
            assert bound is not None
            assert bound.bucket_id != SANDBOX_PROFILE_ID

        assert current_active_bucket_session() is None

    def test_follower_sequence_serves_after_bootstrap_fixture_sandbox(self, tmp_path: Path) -> None:
        """A follower sequence still executes after the bootstrap fixture exits.

        The first sandbox binds a real local session for a different profile.
        The follower checks that this fixture state cannot prevent its command
        from completing in a fresh sandbox.
        """
        from cadrumo.adapters.persistence.profile.tests.profile_registration import register_cli_profile
        from cadrumo.adapters.persistence.storage.master_key.active_session import current_active_bucket_session

        with sequence_sandbox(sequence_id="runner-session-leak-a", sandbox_root=tmp_path / "leak-a"):
            register_cli_profile(label="me")
            leaked = current_active_bucket_session()
            assert leaked is not None
            assert leaked.bucket_id != SANDBOX_PROFILE_ID

        follower = execute_sequence(
            _result_sequence(
                "@result cadrumo-runtime --format json config auth diagnostics list\n@expect exit_code == 0\n",
                sequence_id="runner-session-leak-b",
            ),
            sandbox_root=tmp_path / "leak-b",
        )

        result_frame = follower.result_frame
        assert result_frame.exit_code == 0
        assert result_frame.envelope is not None
        # The sandbox pins the credential vault absent, so the follower's own
        # per-command sign-in is not persisted and says so; nothing else is noted.
        assert result_frame.envelope["status"] == "warning"
        notices = result_frame.envelope["notices"]
        assert isinstance(notices, list)
        assert [notice["code"] for notice in notices if isinstance(notice, dict)] == [
            "config.login.session_not_persisted"
        ]


class TestLiveAeatRefusal:
    @pytest.mark.parametrize(
        "live_line",
        [
            "@setup aeat app live filed pull",
            "aeat app live iva-wallet pull-history",
            "aeat --format json app modelo reconcile pull some-work-unit",
        ],
    )
    def test_live_frames_are_refused_before_any_execution(self, live_line: str, tmp_path: Path) -> None:
        sequence = _result_sequence(
            f"{live_line}\n@result aeat config profile list\n@expect exit_code == 0\n",
            sequence_id="runner-live-refusal",
        )
        sandbox_root = tmp_path / "never-created"

        with pytest.raises(SequenceExecutionError, match="live-AEAT"):
            execute_sequence(sequence, sandbox_root=sandbox_root)

        # The refusal precedes the sandbox: nothing was provisioned or executed.
        assert not sandbox_root.exists()

    def test_option_value_spelled_like_a_pull_verb_is_not_flagged(self) -> None:
        """The scan skips option VALUES: '--file pull-history.csv' is a local
        file input, not a live verb."""
        from ..runner import live_aeat_tokens

        benign = _result_sequence(
            "@setup aeat app ledger import --file pull-history.csv\n"
            "@result aeat --format json config profile list\n"
            '@expect status == "success"\n',
            sequence_id="runner-option-value-scan",
        )
        assert live_aeat_tokens(benign.frames[0]) == ()


class TestStderrErrorDocument:
    def test_declared_refusal_records_the_stderr_error_envelope(self, tmp_path: Path) -> None:
        """A frame that fails via the stderr error-document path is a
        first-class transcript artifact: the error envelope (which shares the
        success spine) parses from stderr, ``envelope_source`` names the
        stream, and ``@expect`` json-paths evaluate against it."""
        missing_id = "deadbeef" * 8
        sequence = _result_sequence(
            f"aeat --format json app modelo work calculate {missing_id}\n"
            "@expect exit_code == 2\n"
            '@expect error.code == "REFUSED_CLI_BOUNDARY"\n'
            "@result aeat --format json config profile list\n"
            '@expect status == "success"\n',
            sequence_id="runner-stderr-envelope",
        )
        transcript = execute_sequence(sequence, sandbox_root=tmp_path / "stderr-envelope")

        refusal = transcript.frames[0]
        assert refusal.exit_code == 2
        assert refusal.stderr, "the refusal must carry the stderr error document"
        assert refusal.envelope is not None
        assert refusal.envelope_source == "stderr"
        error = refusal.envelope["error"]
        assert isinstance(error, dict)
        assert error["code"] == "REFUSED_CLI_BOUNDARY", error

        success = transcript.result_frame
        assert success.envelope_source == "stdout"
        assert success.stderr == ""


class TestCaptureFailureDiagnostics:
    def test_capture_against_text_output_names_the_json_requirement(self, tmp_path: Path) -> None:
        sequence = _result_sequence(
            "aeat config profile list\n"
            "@capture profile_id result.profiles[0].profile_id\n"
            "@result aeat config profile list\n"
            "@expect exit_code == 0\n",
            sequence_id="runner-text-capture",
        )
        with pytest.raises(SequenceExecutionError, match="--format json"):
            execute_sequence(sequence, sandbox_root=tmp_path / "text-capture")

    def test_capture_path_missing_from_envelope_is_instructive(self, tmp_path: Path) -> None:
        sequence = _result_sequence(
            "aeat --format json config profile list\n"
            "@capture nope result.no_such_field\n"
            "@result aeat config profile list\n"
            "@expect exit_code == 0\n",
            sequence_id="runner-missing-path",
        )
        with pytest.raises(SequenceExecutionError, match=r"result\.no_such_field"):
            execute_sequence(sequence, sandbox_root=tmp_path / "missing-path")

    def test_undeclared_nonzero_exit_fails_fast_with_argv_and_output(self, tmp_path: Path) -> None:
        sequence = _result_sequence(
            "aeat --format json app modelo work create --modelo 130 --year 2025 --period 9T\n"
            "@result aeat config profile list\n"
            "@expect exit_code == 0\n",
            sequence_id="runner-undeclared-exit",
        )
        with pytest.raises(SequenceExecutionError, match="expected 0") as excinfo:
            execute_sequence(sequence, sandbox_root=tmp_path / "undeclared-exit")

        message = str(excinfo.value)
        assert "app modelo work create" in message  # the resolved argv
        assert "@expect exit_code ==" in message  # the instructive remedy


class TestNumericJsonPathResolution:
    """The digit-segment resolution rule of the json-path evaluator.

    An all-digit DOTTED segment is a string object key first (casilla numbers
    are JSON object keys) and a list index only when the node is a list; the
    bracketed form stays list-only. Both directions are pinned so neither can
    silently shadow the other.
    """

    def test_digit_segment_resolves_a_string_object_key(self) -> None:
        from ..runner import resolve_json_path

        document = {"result": {"casilla_values": {"03": "500.00", "01": "1000.00"}}}
        assert resolve_json_path(document, "result.casilla_values.03") == (True, "500.00")
        assert resolve_json_path(document, "result.casilla_values.01") == (True, "1000.00")
        assert resolve_json_path(document, "result.casilla_values.99") == (False, None)

    def test_digit_segment_resolves_a_list_index_when_the_node_is_a_list(self) -> None:
        from ..runner import resolve_json_path

        document = {"result": {"items": [{"id": "first"}, {"id": "second"}]}}
        assert resolve_json_path(document, "result.items.1.id") == (True, "second")
        assert resolve_json_path(document, "result.items.2.id") == (False, None)
        # The bracketed form remains the explicit list address for the same node.
        assert resolve_json_path(document, "result.items[0].id") == (True, "first")

    def test_bracket_form_never_indexes_an_object(self) -> None:
        from ..runner import resolve_json_path

        document = {"result": {"casilla_values": {"0": "zero-key"}}}
        assert resolve_json_path(document, "result.casilla_values[0]") == (False, None)
        assert resolve_json_path(document, "result.casilla_values.0") == (True, "zero-key")

    def test_bracket_quoted_segment_resolves_a_dotted_hyphenated_object_key(self) -> None:
        from ..runner import resolve_json_path

        # M349's declarante casillas are flat string keys carrying a literal dot
        # and hyphens; the dotted grammar would split on the dot, so the
        # bracket-quoted form is the only way to address them.
        document = {
            "result": {
                "casilla_values": {
                    "decl.importe-operaciones": "12345.00",
                    "decl.numero-operadores": "3",
                },
            },
        }
        assert resolve_json_path(document, 'result.casilla_values["decl.importe-operaciones"]') == (True, "12345.00")
        assert resolve_json_path(document, 'result.casilla_values["decl.numero-operadores"]') == (True, "3")
        # An absent quoted key misses cleanly.
        assert resolve_json_path(document, 'result.casilla_values["decl.nope"]') == (False, None)

    def test_bracket_quoted_segment_is_a_dict_key_never_a_list_index(self) -> None:
        from ..runner import resolve_json_path

        # On a list node the quoted form addresses no element and misses cleanly
        # (it is a literal object key only, never a list index).
        document = {"result": {"items": [{"id": "first"}, {"id": "second"}]}}
        assert resolve_json_path(document, 'result.items["0"]') == (False, None)
        # On a dict whose key is the digit string, the quoted form finds it.
        digit_key_doc = {"result": {"casilla_values": {"0": "zero-key"}}}
        assert resolve_json_path(digit_key_doc, 'result.casilla_values["0"]') == (True, "zero-key")

    def test_bracket_quoted_segment_on_a_non_dict_node_misses_cleanly(self) -> None:
        from ..runner import resolve_json_path

        # A quoted key applied to a scalar (non-Mapping, non-list) node returns
        # (False, None) rather than raising.
        document = {"result": {"status": "verified_complete"}}
        assert resolve_json_path(document, 'result.status["x"]') == (False, None)


class TestAmbientEnvNeutralisation:
    def test_ambient_operator_env_never_reaches_frame_execution(
        self,
        tmp_path: Path,
    ) -> None:
        """Operator machine state (ambient CADRUMO_*/AEAT_* env — Cl@ve
        credentials, live opt-ins) is scrubbed for the whole sandbox scope, so
        no frame execution can observe it; the storage-root isolation pin
        survives, and everything is restored verbatim on exit."""
        import os

        from ..sandbox import sequence_sandbox

        with (
            scoped_env_var("CADRUMO_CLAVE_MOVIL_DNI_NIE", "fake-operator-dni-00001506B"),
            scoped_env_var(_FAKE_SESSION_ENV_NAME, "fake-session-marker-do-not-leak"),
        ):
            observed: dict[str, str | None] = {}
            with sequence_sandbox(sequence_id="env-scrub-probe", sandbox_root=tmp_path / "scope"):
                observed["clave"] = os.environ.get("CADRUMO_CLAVE_MOVIL_DNI_NIE")
                observed["aeat"] = os.environ.get(_FAKE_SESSION_ENV_NAME)
                observed["pin"] = os.environ.get("CADRUMO_STORAGE_ROOT")

            # Inside the scope: operator vars gone, the isolation pin intact.
            assert observed["clave"] is None
            assert observed["aeat"] is None
            assert observed["pin"] is not None
            # Outside the sandbox scope but still under the export: restored verbatim.
            assert os.environ["CADRUMO_CLAVE_MOVIL_DNI_NIE"] == "fake-operator-dni-00001506B"
            assert os.environ[_FAKE_SESSION_ENV_NAME] == "fake-session-marker-do-not-leak"

    def test_external_tool_probes_are_pinned_to_stable_absence(self, tmp_path: Path) -> None:
        """A real browser launch cannot observe workstation installs."""
        import os

        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        from ..sandbox import sequence_sandbox

        original_path = os.environ.get("PATH")
        with sequence_sandbox(sequence_id="external-tool-probe", sandbox_root=tmp_path / "scope"):
            with sync_playwright() as playwright, pytest.raises(PlaywrightError, match="Executable doesn't exist"):
                playwright.chromium.launch(headless=True)
            # Both pins live BENEATH the sandbox workdir so the golden path
            # normaliser rewrites their per-run root to ``<sandbox-workdir>``.
            assert os.environ["PATH"] == str(tmp_path / "scope" / "workdir" / ".external-tools")
            assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(
                tmp_path / "scope" / "workdir" / ".playwright-browsers",
            )

        assert os.environ.get("PATH") == original_path

    def test_credential_vault_is_pinned_absent_on_every_host(self, tmp_path: Path) -> None:
        """A ``config login`` frame's output is a sandbox property, not a host one.

        ``config login`` custodies its session key through :mod:`keyring`, so on a
        vault-bearing workstation it reports ``session_persisted: true`` while a
        headless CI runner emits the ``session_not_persisted`` warning and a
        ``warning`` spine status. Pinning absence keeps that output independent of
        the capturing machine, so this probe guards the pin from both sides.

        BOTH resolution channels are asserted because both are load-bearing and
        they fail differently: the environment variable is what subprocess
        execution paths read, while :func:`keyring.set_keyring` is what the
        in-process path needs — :mod:`keyring` caches its detected backend in a
        module global, so on any host where something resolved a backend before
        the sandbox opened (a pytest session, a docs build) the environment
        variable alone is inert. Asserting only the variable would therefore pass
        on a fresh process while the real gate still flapped.
        """
        import os

        import keyring
        import keyring.core

        from ..sandbox import sequence_sandbox

        host_backend = keyring.core._keyring_backend
        with sequence_sandbox(sequence_id="credential-vault-probe", sandbox_root=tmp_path / "scope"):
            assert os.environ["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"
            # Probe the REAL custody call the login path uses, not the backend's
            # name: a write must reach nothing and read back absent, which is
            # what keeps the sandbox out of the operator's own credential store.
            keyring.set_password("cadrumo:probe", "sandbox-bucket", "must-not-be-retained")
            assert keyring.get_password("cadrumo:probe", "sandbox-bucket") is None

        # Restored verbatim: the pin must not leak into the rest of the session,
        # or every real keychain-custody test downstream would silently pass
        # against a no-op backend.
        assert keyring.core._keyring_backend is host_backend

    def test_frames_execute_green_and_leak_free_under_ambient_operator_env(
        self,
        tmp_path: Path,
    ) -> None:
        """A real sequence executes normally with fake operator env exported,
        and no frame's captured output carries the operator value — the
        end-to-end proof that docs builds never observe machine state."""
        operator_marker = "fake-operator-dni-00001506B"
        with scoped_env_var("CADRUMO_CLAVE_MOVIL_DNI_NIE", operator_marker):
            sequence = _result_sequence(
                "aeat --format json config profile list\n"
                "@result aeat --format json config profile list\n"
                '@expect status == "success"\n',
                sequence_id="runner-env-scrub",
            )
            transcript = execute_sequence(sequence, sandbox_root=tmp_path / "run")

        for frame in transcript.frames:
            assert frame.exit_code == 0
            assert operator_marker not in frame.output
            assert operator_marker not in frame.stderr

    def test_bridged_dotenv_value_never_reaches_frame_execution(
        self,
        tmp_path: Path,
    ) -> None:
        """The project dotenv (``env/.env``) is not a production operator-state channel:
        ``Settings.settings_customise_sources`` never returns a dotenv source, regardless of
        ``model_config["env_file"]``. The only route for an ``env/.env``-declared value to
        reach a process is the repo-root ``conftest.py`` bridge
        (:func:`cadrumo.tests.env_loader.bridge_env_file_into_environ`), which parses a real
        dotenv file and applies each pair to ``os.environ`` via ``setdefault`` before any test
        runs. This drives that REAL bridge function against a synthetic dotenv file
        (anti-vacuity: the bridge is proven to genuinely land the pair in ``os.environ``, not
        assumed), then proves the bridged value — now indistinguishable from a genuinely
        ambient ``CADRUMO_*`` variable — is scrubbed by the same ``_neutralized_ambient_env``
        seam :class:`TestAmbientEnvNeutralisation`'s
        other probes exercise directly, end to end through a real sequence run."""
        import os

        from cadrumo.tests.env_loader import bridge_env_file_into_environ

        from ..sandbox import sequence_sandbox

        operator_marker = "fake-operator-dni-77777777H"
        env_var_name = "CADRUMO_CLAVE_MOVIL_DNI_NIE"
        scripted_dotenv = tmp_path / "scripted.env"
        scripted_dotenv.write_text(f"{env_var_name}={operator_marker}\n", encoding="utf-8")

        # A real host may already carry this var (bridged from the host's own
        # env/.env), so the prior value — present or absent — is saved and
        # restored rather than assumed clean, exactly as scoped_env_var does.
        had_prior = env_var_name in os.environ
        prior_value = os.environ.get(env_var_name)
        os.environ.pop(env_var_name, None)
        try:
            # Anti-vacuity: the bridge is a real parser + os.environ writer, not
            # a stand-in — prove it genuinely lands the pair before trusting
            # anything downstream of it. ``setdefault`` semantics mean this
            # only takes effect because the slot was just cleared above.
            bridged = bridge_env_file_into_environ(scripted_dotenv)
            assert bridged == {env_var_name: operator_marker}
            assert os.environ[env_var_name] == operator_marker

            with sequence_sandbox(sequence_id="dotenv-bridge-probe", sandbox_root=tmp_path / "scope"):
                assert os.environ.get(env_var_name) is None

            # Restored outside the sandbox scope: the bridged value persists in
            # the ambient environment exactly like a real operator export would.
            assert os.environ[env_var_name] == operator_marker

            # End to end: a real sequence executes green and no frame observes it.
            sequence = _result_sequence(
                "aeat --format json config profile list\n"
                "@result aeat --format json config profile list\n"
                '@expect status == "success"\n',
                sequence_id="runner-dotenv-bridge-scrub",
            )
            transcript = execute_sequence(sequence, sandbox_root=tmp_path / "run")
            for frame in transcript.frames:
                assert frame.exit_code == 0
                assert operator_marker not in frame.output
                assert operator_marker not in frame.stderr
        finally:
            if had_prior:
                assert prior_value is not None
                os.environ[env_var_name] = prior_value
            else:
                os.environ.pop(env_var_name, None)


def test_sequence_scratch_respects_declared_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requested = tmp_path / "declared-sequence-scratch"
    monkeypatch.setenv("CADRUMO_SCRATCH_BASE", str(requested))
    with sequence_sandbox_module.owned_scratch_directory("seq-boundary-") as allocated:
        assert allocated.parent == requested
        assert allocated.is_dir()
    assert not allocated.exists()
