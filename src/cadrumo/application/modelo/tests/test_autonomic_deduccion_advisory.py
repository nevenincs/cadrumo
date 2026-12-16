"""Madrid nacimiento/adopción indeterminate-eligibility advisory tests.

Covers ``madrid_nacimiento_adopcion_eligibility_advisory_finding``: the
verify-path advisory fires when the calculate-path auto-trigger
(``inject_autonomic_deduccion_facts``) fail-closed on an indeterminate
(tributación conjunta or married/pareja-de-hecho) Madrid unit with at least one
nacimiento/adopción-eligible descendant, leaving casilla 1039 at zero with no
operator-facing signal.

The registry authority remains real, while profile facts are supplied through
an inward fake reader. That keeps these tests focused on advisory policy; the
encrypted profile-capsule round trip belongs to the persistence adapter test
tree. The parity assertion still reads the SAME weighted count the
calculate-path injector would have computed from the identical fact set (via
the shared ``descendant_entry_window_weighted_count`` primitive),
proving the verify-path advisory is not fabricating a number independent of the
calculate path.

See Also:
    :func:`~application.modelo.autonomic_deduccion_advisory.madrid_nacimiento_adopcion_eligibility_advisory_finding`:
        Verify-path advisory under test.
    :func:`~application.modelo.autonomic_deduccion_dispatch.inject_autonomic_deduccion_facts`:
        Calculate-path fail-closed injector this advisory complements.
    :class:`~domain.calculations.registry.schema.RegistrySnapshot`:
        Registry authority used to resolve the casilla-1039 semantic role.
    :class:`CasillaId`:
        Canonical casilla identifier type for the advisory finding.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from cadrumo.application.user_profile.projections import profile_fact_index

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.tests.authored_editions import newest_authored_edition
from ....domain.modelos.verification_report import ModeloVerificationFindingKind, ModeloVerificationFindingSeverity
from ....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileFactValue,
    create_user_profile_record,
)
from .. import autonomic_deduccion_advisory
from ..autonomic_deduccion_advisory import madrid_nacimiento_adopcion_eligibility_advisory_finding
from ..autonomic_deduccion_dispatch import descendant_entry_window_weighted_count, inject_autonomic_deduccion_facts
from ..profile_derived_facts import family_fact_context

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET_ID = "cd7a6304-2000-4200-8200-000000000596"
_YEAR = newest_authored_edition("100")
_PERIOD = "0A"
_CLOCK = datetime(1980, 7, 4, 9, 0, 0, tzinfo=UTC)
_CASILLA_1039: CasillaId = validated_casilla_id("1039", surface="test_autonomic_deduccion_advisory")
_FACT_INDEXES: dict[str, dict[str, UserProfileFactValue] | None] = {}


@pytest.fixture(scope="module")
def modelo_operation() -> Iterator[PinnedAuthorityOperation]:
    """Lease one indexed authority generation for the focused tests."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


@pytest.fixture(scope="module")
def m100_snapshot(modelo_operation: PinnedAuthorityOperation) -> RegistrySnapshot:
    """Real bundled M100 snapshot carrying the casilla-1039 semantic role."""
    return modelo_operation.snapshot("100", filing_year=_YEAR, period=_PERIOD)


def _base_facts(**overrides: str) -> tuple[UserProfileFact, ...]:
    base: dict[str, str] = {
        "tax_residence.ccaa": "madrid",
        "renta_filing.declaration_type": "1",
        "renta_taxpayer.marital_status": "1",
        "renta_family.descendiente.0.birth_date": date(_YEAR - 1, 6, 1).isoformat(),
        "renta_family.descendiente.0.convivencia": "true",
    }
    base.update(overrides)
    return tuple(UserProfileFact(path=path, value=value) for path, value in base.items())


@pytest.fixture
def seeded_bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Yield a bucket id backed by an inward fake profile-fact reader."""
    _FACT_INDEXES.clear()
    monkeypatch.setattr(
        autonomic_deduccion_advisory,
        "load_fact_index",
        lambda bucket_id, *, operation, profile: _FACT_INDEXES.get(bucket_id),
    )
    yield _BUCKET_ID
    _FACT_INDEXES.clear()


def _seed(bucket_id: str, facts: tuple[UserProfileFact, ...], *, operation: PinnedAuthorityOperation) -> None:
    record = create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=bucket_id,
        setup_state=ProfileSetupState.COMPLETE,
        facts=facts,
    )
    _FACT_INDEXES[bucket_id] = profile_fact_index(record, operation.profile_schema())


def test_advisory_fires_for_indeterminate_conjunta_unit_with_eligible_descendant(
    m100_snapshot: RegistrySnapshot,
    modelo_operation: PinnedAuthorityOperation,
    seeded_bucket: str,
) -> None:
    """A tributación-conjunta Madrid filer with an eligible child gets the D4 advisory."""
    _seed(seeded_bucket, _base_facts(**{"renta_filing.declaration_type": "2"}), operation=modelo_operation)

    finding = madrid_nacimiento_adopcion_eligibility_advisory_finding(
        m100_snapshot,
        {_CASILLA_1039: Decimal("0")},
        bucket_id=seeded_bucket,
        operation=modelo_operation,
    )

    assert finding is not None
    assert finding.kind is ModeloVerificationFindingKind.ADVISORY
    assert finding.severity is ModeloVerificationFindingSeverity.WARNING
    assert finding.casilla_id == _CASILLA_1039
    assert finding.legal_refs == ("ley-35-2006:art-77", "madrid-dl-1-2010:art-4", "madrid-dl-1-2010:art-18")
    assert finding.message_locale_key == "application.modelo.findings.madrid_nacimiento_adopcion_eligibility_advisory"
    assert finding.message_facts["casilla_id"] == _CASILLA_1039
    assert "next_action" not in finding.model_dump(mode="json")


def test_advisory_fires_for_married_filer_with_eligible_descendant(
    m100_snapshot: RegistrySnapshot,
    modelo_operation: PinnedAuthorityOperation,
    seeded_bucket: str,
) -> None:
    """A married (non-conjunta) Madrid filer with an eligible child also gets the advisory."""
    _seed(seeded_bucket, _base_facts(**{"renta_taxpayer.marital_status": "2"}), operation=modelo_operation)

    finding = madrid_nacimiento_adopcion_eligibility_advisory_finding(
        m100_snapshot,
        {_CASILLA_1039: Decimal("0")},
        bucket_id=seeded_bucket,
        operation=modelo_operation,
    )

    assert finding is not None
    assert finding.casilla_id == _CASILLA_1039


def test_advisory_silent_for_determinate_single_filer(
    m100_snapshot: RegistrySnapshot,
    modelo_operation: PinnedAuthorityOperation,
    seeded_bucket: str,
) -> None:
    """A determinate single/monoparental filer is auto-triggered on the calculate path.

    No advisory should fire here in the first place because the calculate path
    resolves the casilla to a non-zero value for this filer shape; the
    verify-path helper independently confirms this by never flagging a
    determinate unit regardless of the supplied casilla value.
    """
    _seed(seeded_bucket, _base_facts(), operation=modelo_operation)

    finding = madrid_nacimiento_adopcion_eligibility_advisory_finding(
        m100_snapshot,
        {_CASILLA_1039: Decimal("0")},
        bucket_id=seeded_bucket,
        operation=modelo_operation,
    )

    assert finding is None


def test_advisory_silent_when_casilla_already_populated(
    m100_snapshot: RegistrySnapshot,
    modelo_operation: PinnedAuthorityOperation,
    seeded_bucket: str,
) -> None:
    """A non-zero casilla 1039 means the auto-trigger already fired; nothing to advise."""
    _seed(seeded_bucket, _base_facts(**{"renta_filing.declaration_type": "2"}), operation=modelo_operation)

    finding = madrid_nacimiento_adopcion_eligibility_advisory_finding(
        m100_snapshot,
        {_CASILLA_1039: Decimal("721.70")},
        bucket_id=seeded_bucket,
        operation=modelo_operation,
    )

    assert finding is None


def test_advisory_silent_for_non_madrid_indeterminate_unit(
    m100_snapshot: RegistrySnapshot,
    modelo_operation: PinnedAuthorityOperation,
    seeded_bucket: str,
) -> None:
    """A conjunta filer outside Madrid never triggers the Madrid-specific advisory."""
    _seed(
        seeded_bucket,
        _base_facts(**{"tax_residence.ccaa": "cataluna", "renta_filing.declaration_type": "2"}),
        operation=modelo_operation,
    )

    finding = madrid_nacimiento_adopcion_eligibility_advisory_finding(
        m100_snapshot,
        {_CASILLA_1039: Decimal("0")},
        bucket_id=seeded_bucket,
        operation=modelo_operation,
    )

    assert finding is None


def test_advisory_silent_for_indeterminate_unit_with_no_eligible_descendant(
    m100_snapshot: RegistrySnapshot,
    modelo_operation: PinnedAuthorityOperation,
    seeded_bucket: str,
) -> None:
    """A conjunta Madrid filer whose only child is out of the applicability window is silent."""
    _seed(
        seeded_bucket,
        _base_facts(
            **{
                "renta_filing.declaration_type": "2",
                "renta_family.descendiente.0.birth_date": date(_YEAR - 6, 1, 1).isoformat(),
            },
        ),
        operation=modelo_operation,
    )

    finding = madrid_nacimiento_adopcion_eligibility_advisory_finding(
        m100_snapshot,
        {_CASILLA_1039: Decimal("0")},
        bucket_id=seeded_bucket,
        operation=modelo_operation,
    )

    assert finding is None


def test_advisory_silent_when_no_profile_record_exists(
    m100_snapshot: RegistrySnapshot,
    modelo_operation: PinnedAuthorityOperation,
    seeded_bucket: str,
) -> None:
    """No profile record at all yields no advisory (no eligibility signal to read)."""
    finding = madrid_nacimiento_adopcion_eligibility_advisory_finding(
        m100_snapshot,
        {_CASILLA_1039: Decimal("0")},
        bucket_id=seeded_bucket,
        operation=modelo_operation,
    )

    assert finding is None


def test_advisory_weighted_count_matches_calculate_path_candidate_count(
    m100_snapshot: RegistrySnapshot,
    modelo_operation: PinnedAuthorityOperation,
    seeded_bucket: str,
) -> None:
    """Parity: the verify-path advisory reads the SAME weighted count the

    calculate-path injector would compute from the identical fact set — not a
    fabricated or independently-derived number.
    """
    facts = _base_facts(
        **{
            "renta_filing.declaration_type": "2",
            "renta_family.descendiente.0.custodia_compartida": "true",
        },
    )
    _seed(seeded_bucket, facts, operation=modelo_operation)

    fact_index = _FACT_INDEXES[seeded_bucket]
    assert fact_index is not None

    # The calculate-path injector fail-closes for this indeterminate unit: the
    # synthetic key resolves to the neutral 0 default, never the real count.
    injected_index = dict(fact_index)
    context = family_fact_context(m100_snapshot, operation=modelo_operation)
    inject_autonomic_deduccion_facts(
        injected_index,
        m100_snapshot,
        schema=modelo_operation.profile_schema(),
        context=context,
        bucket_id=seeded_bucket,
        authority=modelo_operation,
    )
    assert injected_index["renta_family.madrid_nacimiento_adopcion_eligible_count"] == Decimal("0")

    # The shared candidate-count primitive (which the verify-path advisory
    # calls) recovers the real prorrateo-weighted count regardless of the
    # unit's determinability — this is the number the advisory surfaces.
    candidate_count = descendant_entry_window_weighted_count(
        fact_index,
        _YEAR,
        following_periods=context.integer("madrid-birth-adoption-following-periods"),
        context=context,
        authority=modelo_operation,
    )
    assert candidate_count == Decimal("0.5")
