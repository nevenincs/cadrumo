"""Calculation-revision evidence and identity contract tests."""

from __future__ import annotations

import ast
import unicodedata
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from ....core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ....core.casilla_id import validated_casilla_id
from ....core.directory_scan import scan_directory
from ....core.irnr import M210GrossIncomeSourceMode
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.schema_references import RegistrySnapshotRef
from ...calculations.row_source_identity import RowSourceIdentity
from ...filing_evidence import FilingEvidenceReference
from ..calculation_revision import CalculationRevision, CalculationRevisionState, derive_calculation_revision_id
from ..calculation_revision_m303_evidence import (
    M303Exonerado390ActivityRowEvidence,
    M303Exonerado390EndpointEvidence,
    M303Exonerado390FilingEvidence,
    M303InsolvencyFilingFact,
    M303InsolvencyFilingSubtype,
)
from ..calculation_revision_m303_handoff import FilingInstanceEvidence, M303FilingInstanceEvidence
from ..calculation_revision_sources import CalculationSourceRef
from .calculation_revision_test_support import (
    INPUT_CASILLA_001,
    OUTPUT_CASILLA_002,
    PAGOS_RELATION,
    PIN_INPUT_CASILLA_01,
    PIN_INPUT_CASILLA_02,
    PIN_INPUT_CASILLA_03,
    PIN_OUTPUT_CASILLA_04,
    PIN_OUTPUT_CASILLA_07,
    PIN_OUTPUT_CASILLA_19,
    CommonRevisionIdArgs,
    general_m303_filing_evidence,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_REGISTRY_SNAPSHOT_REF = RegistrySnapshotRef(
    modelo="303",
    revision_id="2026-y-siguientes",
    modelo_year=2026,
    period="1T",
)


def test_m303_filing_evidence_requires_an_explicit_nullable_insolvency_fact(
    operation: PinnedAuthorityOperation,
) -> None:
    evidence = general_m303_filing_evidence(Period.from_year_and_code(2026, "1T"), authority=operation)
    payload = evidence.model_dump(mode="python")
    del payload["insolvency"]

    with pytest.raises(ValidationError, match="insolvency"):
        M303FilingInstanceEvidence.model_validate(payload)

    payload["insolvency"] = None
    assert M303FilingInstanceEvidence.model_validate(payload) == evidence


def test_m303_exonerado_390_evidence_preserves_shape_refusal_precedence() -> None:
    """Endpoint identity refuses before rows or applicability completeness."""
    reference = FilingEvidenceReference(reference="test:exonerado-390:precedence")
    duplicate_endpoint = M303Exonerado390EndpointEvidence(
        casilla_id=validated_casilla_id("79"),
        value=Decimal("0"),
        evidence_reference=reference,
    )

    with pytest.raises(ValidationError, match="duplicate endpoint casillas"):
        M303Exonerado390FilingEvidence(
            applicable=True,
            applicability_reference=reference,
            endpoints=(duplicate_endpoint, duplicate_endpoint),
            activity_rows=(
                M303Exonerado390ActivityRowEvidence(
                    slot=2,
                    codigo_actividad="A01",
                    epigrafe_iae="4191",
                    evidence_reference=reference,
                ),
            ),
            operaciones_terceros_declarables=False,
            operaciones_terceros_reference=reference,
        )


def _base_id() -> str:
    return derive_calculation_revision_id(
        work_unit_id="a" * 64,
        input_values_by_casilla_id={INPUT_CASILLA_001: "10.00"},
        binding_overrides={},
        casilla_values={OUTPUT_CASILLA_002: Decimal("15.00")},
        filing_instance_evidence=None,
        source_provenance=(),
    )


def test_row_source_identity_is_hashed_redacted_and_coordinate_checked() -> None:
    created = datetime(2026, 8, 23, tzinfo=UTC)
    key = ("modelo-190-perceptor-row-nif", 1)
    identity = RowSourceIdentity(
        source_kind=BindingSourceKind.WITHHOLDING,
        source_row_identity="detalle:per_perceptor_clave:row-1",
        fingerprint="a" * 64,
        row_set_grouping="per_perceptor_clave",
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id="a" * 64,
        input_values_by_casilla_id={},
        binding_overrides={},
        row_binding_values={key[0]: {"1": "10.00"}},
        row_source_identities={key: identity},
        casilla_values={},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id="a" * 64,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        state=CalculationRevisionState.BORRADOR,
        row_binding_values={key[0]: {"1": "10.00"}},
        row_source_identities={key: identity},
        filing_instance_evidence=None,
        source_provenance=(),
        created_at=created,
        updated_at=created,
    )

    assert "detalle:per_perceptor_clave:row-1" not in revision.model_dump_json()
    secure_payload = revision.model_dump(mode="python", context={"secure_calculation_revision": True})
    assert secure_payload["row_source_identities"] == [
        {
            "binding_id": key[0],
            "row_index": 1,
            "source_kind": "withholding",
            "source_row_identity": "detalle:per_perceptor_clave:row-1",
            "fingerprint": "a" * 64,
            "row_set_grouping": "per_perceptor_clave",
        },
    ]
    rehydrated = CalculationRevision.model_validate(
        secure_payload,
        context={"secure_calculation_revision": True},
    )
    assert rehydrated.row_source_identities[key] == identity
    changed = identity.model_copy(update={"fingerprint": "b" * 64})
    assert (
        derive_calculation_revision_id(
            work_unit_id="a" * 64,
            input_values_by_casilla_id={},
            binding_overrides={},
            row_binding_values={key[0]: {"1": "10.00"}},
            row_source_identities={key: changed},
            casilla_values={},
            filing_instance_evidence=None,
            source_provenance=(),
        )
        != revision_id
    )
    changed_grouping = identity.model_copy(update={"row_set_grouping": "per_perceptor"})
    assert (
        derive_calculation_revision_id(
            work_unit_id="a" * 64,
            input_values_by_casilla_id={},
            binding_overrides={},
            row_binding_values={key[0]: {"1": "10.00"}},
            row_source_identities={key: changed_grouping},
            casilla_values={},
            filing_instance_evidence=None,
            source_provenance=(),
        )
        != revision_id
    )

    with pytest.raises(ValidationError, match="has no row binding value"):
        orphan_id = derive_calculation_revision_id(
            work_unit_id="a" * 64,
            input_values_by_casilla_id={},
            binding_overrides={},
            row_source_identities={key: identity},
            casilla_values={},
            filing_instance_evidence=None,
            source_provenance=(),
        )
        CalculationRevision(
            calculation_revision_id=orphan_id,
            work_unit_id="a" * 64,
            registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
            state=CalculationRevisionState.BORRADOR,
            row_source_identities={key: identity},
            filing_instance_evidence=None,
            source_provenance=(),
            created_at=created,
            updated_at=created,
        )


def test_calculation_revision_requires_explicit_source_provenance_even_when_empty() -> None:
    created = datetime(2026, 8, 22, tzinfo=UTC)
    revision_id = derive_calculation_revision_id(
        work_unit_id="a" * 64,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id="a" * 64,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id={},
        casilla_values={},
        filing_instance_evidence=None,
        source_provenance=(),
        created_at=created,
        updated_at=created,
    )
    assert revision.source_provenance == ()

    payload = revision.model_dump(mode="python")
    del payload["source_provenance"]
    with pytest.raises(ValidationError, match="source_provenance"):
        CalculationRevision.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "state", "state_fields"),
    (
        ("created_at", CalculationRevisionState.BORRADOR, {}),
        ("updated_at", CalculationRevisionState.BORRADOR, {}),
        (
            "verified_at",
            CalculationRevisionState.VERIFICADO_COMPLETO,
            {"verified_at": datetime(2026, 5, 26, 11, 0, tzinfo=UTC), "verified_by": "operator"},
        ),
        (
            "filed_at",
            CalculationRevisionState.PRESENTADO,
            {
                "verified_at": datetime(2026, 5, 26, 11, 0, tzinfo=UTC),
                "verified_by": "operator",
                "filed_at": datetime(2026, 5, 26, 12, 0, tzinfo=UTC),
                "filed_by": "operator",
            },
        ),
        (
            "superseded_at",
            CalculationRevisionState.PRESENTADO_SUPERSEDIDO,
            {
                "verified_at": datetime(2026, 5, 26, 11, 0, tzinfo=UTC),
                "verified_by": "operator",
                "filed_at": datetime(2026, 5, 26, 12, 0, tzinfo=UTC),
                "filed_by": "operator",
                "superseded_at": datetime(2026, 5, 26, 13, 0, tzinfo=UTC),
            },
        ),
        (
            "discarded_at",
            CalculationRevisionState.DESCARTADO,
            {
                "discarded_at": datetime(2026, 5, 26, 11, 0, tzinfo=UTC),
                "discarded_by": "operator",
                "discard_reason": "operator discarded incomplete draft",
            },
        ),
    ),
    ids=("created", "updated", "verified", "filed", "superseded", "discarded"),
)
@pytest.mark.parametrize(
    "malformed_instant",
    (
        datetime(2026, 5, 26, 10, 0),
        datetime(2026, 5, 26, 11, 0, tzinfo=timezone(timedelta(hours=1))),
    ),
    ids=("naive", "non-utc"),
)
def test_calculation_revision_refuses_non_utc_lifecycle_instants(
    field: str,
    state: CalculationRevisionState,
    state_fields: dict[str, object],
    malformed_instant: datetime,
) -> None:
    """Every revision lifecycle instant is a UTC-only persistence invariant."""

    utc_created_at = datetime(2026, 5, 26, 10, 0, tzinfo=UTC)
    payload: dict[str, object] = {
        "calculation_revision_id": _base_id(),
        "work_unit_id": "a" * 64,
        "registry_snapshot_ref": _REGISTRY_SNAPSHOT_REF,
        "state": state,
        "input_values_by_casilla_id": {INPUT_CASILLA_001: "10.00"},
        "binding_overrides": {},
        "casilla_values": {OUTPUT_CASILLA_002: Decimal("15.00")},
        "created_at": utc_created_at,
        "updated_at": utc_created_at,
    }
    payload.update(state_fields)
    payload[field] = malformed_instant

    with pytest.raises(ValidationError, match="datetime must be"):
        CalculationRevision.model_validate(payload)


def test_revision_id_is_stable_across_equal_inputs() -> None:
    """Same inputs must always yield the same id (content-addressing contract)."""
    first = _base_id()
    second = _base_id()
    assert first == second
    assert len(first) == 64
    assert first == first.lower()


def test_revision_id_changes_with_immutable_m303_filing_instance_evidence(operation: PinnedAuthorityOperation) -> None:
    """Different filing-instance facts must create different revisions, never mutate one."""

    def revision_id_for(evidence: FilingInstanceEvidence) -> str:
        return derive_calculation_revision_id(
            work_unit_id="a" * 64,
            input_values_by_casilla_id={INPUT_CASILLA_001: "10.00"},
            binding_overrides={},
            casilla_values={OUTPUT_CASILLA_002: Decimal("15.00")},
            filing_instance_evidence=evidence,
            source_provenance=(),
        )

    period = Period.from_year_and_code(2026, "1T")
    joint_m303 = general_m303_filing_evidence(period, authority=operation)
    joint = FilingInstanceEvidence(m303=joint_m303)
    insolvent = FilingInstanceEvidence(
        m303=joint_m303.model_copy(
            update={
                "insolvency": M303InsolvencyFilingFact(
                    judicial_order_date=date(2026, 2, 3),
                    subtype=M303InsolvencyFilingSubtype.POST_ORDER,
                ),
            },
        ),
    )

    assert revision_id_for(joint) != revision_id_for(insolvent)
    with pytest.raises(ValidationError, match="frozen"):
        joint.m303.joint_return_elected = False

    reference = FilingEvidenceReference(reference="test:revision-id:exonerado-activity")

    def annual_evidence(codigo_actividad: str, *, authority: PinnedAuthorityOperation) -> FilingInstanceEvidence:
        annual_m303 = general_m303_filing_evidence(Period.from_year_and_code(2026, "4T"), authority=authority)
        return FilingInstanceEvidence(
            m303=annual_m303.model_copy(
                update={
                    "exonerado_390": M303Exonerado390FilingEvidence(
                        applicable=True,
                        applicability_reference=reference,
                        endpoints=(
                            M303Exonerado390EndpointEvidence(
                                casilla_id=validated_casilla_id("79"),
                                value=Decimal("0"),
                                evidence_reference=reference,
                            ),
                        ),
                        activity_rows=(
                            M303Exonerado390ActivityRowEvidence(
                                slot=1,
                                codigo_actividad=codigo_actividad,
                                epigrafe_iae="4101",
                                evidence_reference=reference,
                            ),
                            M303Exonerado390ActivityRowEvidence(
                                slot=2, codigo_actividad="A02", epigrafe_iae="4102", evidence_reference=reference
                            ),
                            M303Exonerado390ActivityRowEvidence(
                                slot=3, codigo_actividad="A03", epigrafe_iae="4103", evidence_reference=reference
                            ),
                            M303Exonerado390ActivityRowEvidence(
                                slot=4, codigo_actividad="A04", epigrafe_iae="4104", evidence_reference=reference
                            ),
                            M303Exonerado390ActivityRowEvidence(
                                slot=5, codigo_actividad="A05", epigrafe_iae="4105", evidence_reference=reference
                            ),
                            M303Exonerado390ActivityRowEvidence(
                                slot=6, codigo_actividad="A06", epigrafe_iae="4106", evidence_reference=reference
                            ),
                        ),
                        operaciones_terceros_declarables=False,
                        operaciones_terceros_reference=reference,
                    ),
                },
            ),
        )

    assert revision_id_for(annual_evidence("A01", authority=operation)) != revision_id_for(
        annual_evidence("B01", authority=operation)
    )


def test_exonerado_evidence_rejects_legacy_marker_surface() -> None:
    reference = FilingEvidenceReference(reference="test:no-s56-fields")
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        M303Exonerado390FilingEvidence.model_validate(
            {
                "applicable": False,
                "applicability_reference": reference,
                "endpoints": (),
                "activity_rows": (),
                "operaciones_terceros_declarables": None,
                "operaciones_terceros_reference": None,
                "marker_reference": "legacy-marker",
            },
        )


@pytest.mark.parametrize(
    "missing_field",
    ("endpoints", "activity_rows", "operaciones_terceros_declarables", "operaciones_terceros_reference"),
)
def test_exonerado_evidence_requires_every_explicit_s56_field(missing_field: str) -> None:
    payload = {
        "applicable": False,
        "applicability_reference": FilingEvidenceReference(reference="test:explicit-s56-fields"),
        "endpoints": (),
        "activity_rows": (),
        "operaciones_terceros_declarables": None,
        "operaciones_terceros_reference": None,
    }
    del payload[missing_field]
    with pytest.raises(ValidationError, match=missing_field):
        M303Exonerado390FilingEvidence.model_validate(
            payload,
        )


def _may_spell(text: str, identifier: str) -> bool:
    """Whether a module's text can name ``identifier`` at all.

    A call names its callee by an identifier the source must spell, after the
    NFKC normalisation Python applies to non-ASCII identifiers. A module that
    never spells it cannot contain the call, and parsing every module of the
    tree to learn that was nearly all of each sweep's cost.
    """
    return identifier in (text if text.isascii() else unicodedata.normalize("NFKC", text))


def test_every_calculation_revision_constructor_declares_filing_evidence_explicitly() -> None:
    source_root = Path(__file__).parents[4]
    omissions: list[str] = []
    swept = scan_directory(source_root, pattern="*.py", recursive=True, require_root=True)
    assert swept, (
        f"the sweep of {source_root} matched no module; a walk that reads nothing reports no "
        "constructor omitting its filing evidence because it reports no constructor at all"
    )
    for path in swept:
        if path.relative_to(source_root).as_posix() == "cadrumo/core/tests/test_period.py":
            continue
        text = path.read_text(encoding="utf-8")
        if not _may_spell(text, "CalculationRevision"):
            continue
        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else None
            if name != "CalculationRevision":
                continue
            if not any(keyword.arg == "filing_instance_evidence" for keyword in node.keywords):
                omissions.append(f"{path.relative_to(source_root).as_posix()}:{node.lineno}")
    assert omissions == []


def test_production_revision_id_derivations_name_the_single_annual_summary_input_axis() -> None:
    """Only a creation boundary may derive a revision id from its fields.

    Existing revisions must use ``derive_calculation_revision_id_from_revision``
    instead.  Keeping that read-side projection singular prevents a new input
    (such as the immutable 303/4T -> 390/0A handoff) from being omitted by an
    independently maintained field list.
    """
    source_root = Path(__file__).parents[4]
    direct_derivations: dict[str, list[ast.Call]] = {}
    swept = scan_directory(source_root, pattern="*.py", recursive=True, require_root=True)
    assert swept, (
        f"the sweep of {source_root} matched no module; a walk that reads nothing reports no "
        "constructor omitting its filing evidence because it reports no constructor at all"
    )
    for path in swept:
        relative = path.relative_to(source_root).as_posix()
        if "/tests/" in relative:
            continue
        text = path.read_text(encoding="utf-8")
        if not _may_spell(text, "derive_calculation_revision_id"):
            continue
        tree = ast.parse(text, filename=str(path))
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "derive_calculation_revision_id"
        ]
        if calls:
            direct_derivations[relative] = calls

    assert set(direct_derivations) == {
        "cadrumo/application/modelo/amendment_actions.py",
        "cadrumo/application/modelo/external_import_actions.py",
        "cadrumo/application/modelo/revision_persistence.py",
    }
    omissions = [
        f"{path}:{call.lineno}"
        for path, calls in direct_derivations.items()
        for call in calls
        if not any(keyword.arg == "m303_regimen_simplificado_annual_summary_handoff" for keyword in call.keywords)
    ]
    assert omissions == []


def test_portable_revision_json_missing_filing_evidence_is_rejected() -> None:
    payload = {
        "calculation_revision_id": "a" * 64,
        "work_unit_id": "b" * 64,
        "registry_snapshot_ref": _REGISTRY_SNAPSHOT_REF,
        "state": "borrador",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    with pytest.raises(ValidationError, match="filing_instance_evidence"):
        CalculationRevision.model_validate(payload)


def test_revision_id_pinned_against_fully_populated_fixture() -> None:
    """Anti-tautology proof: pin the exact SHA-256 for a fully-populated
    derivation against a known-good hex string.

    Staged for linkage cleanup (the planned collapse of
    ``CalculationRevision.casilla_values`` into a derived ``@property``
    over the typed ``observations`` envelope). The collapse must
    preserve the hash domain — every already-persisted revision id
    must still derive identically after the field-shape change, or
    every catalogue row gets a phantom mismatch and the
    content-addressing contract breaks.

    The fixture sets every defaultable parameter to a non-default
    value so the pin exercises every branch of the hash payload:
    inputs, overrides, outputs, source_transaction_ids,
    borrador_snapshot_id, and bindings_sourced_from_borrador.

    Update procedure: if a future change to the hash domain is
    explicitly intended (e.g. a migration-bumping schema rev), update
    the pinned hex in tandem with the change and document the
    migration. If this test fails without an explicit hash-domain
    change, the regression is in the hash derivation itself.
    """
    pinned = "0f5194a5f8b91ae2c7d611b9877b656640c7ede87b686d9ede56df858a92a1fb"
    derived = derive_calculation_revision_id(
        work_unit_id="b" * 64,
        input_values_by_casilla_id={
            PIN_INPUT_CASILLA_01: "1000.00",
            PIN_INPUT_CASILLA_02: "250.00",
            PIN_INPUT_CASILLA_03: "50.00",
        },
        binding_overrides={
            "previous_year_net_income": "13000.00",
            "profile.iva_regime": "GENERAL",
        },
        casilla_values={
            PIN_OUTPUT_CASILLA_04: Decimal("1300.00"),
            PIN_OUTPUT_CASILLA_07: Decimal("-50.50"),
            PIN_OUTPUT_CASILLA_19: Decimal("200.25"),
        },
        source_transaction_ids=("a" * 64, "c" * 64),
        borrador_snapshot_id="borrador-2026-q1-snapshot",
        bindings_sourced_from_borrador=(
            "iva.aggregation",
            "renta.expense.aggregation",
        ),
        filing_instance_evidence=None,
        source_provenance=(),
    )
    assert derived == pinned, (
        f"Hash domain shifted — derive_calculation_revision_id returned "
        f"{derived!r} for a fully-populated fixture but the pinned value "
        f"is {pinned!r}. Every persisted CalculationRevision id now mismatches "
        f"its derived form; either revert the hash change or run a migration "
        f"and update the pin."
    )


def test_revision_id_pinned_across_every_optional_branch() -> None:
    """Anti-tautology proof for the optional payload branches.

    The base pin in :func:`test_revision_id_pinned_against_fully_populated_fixture`
    omits relation_overrides, the Modelo 210 code/mode, and row_binding_values.
    This pin populates those optional branches too, so the
    canonicalisation-pipeline restructure of
    :func:`derive_calculation_revision_id` (folding the payload into ordered
    ``_*_revision_id_payload`` helpers) is locked byte-for-byte. If the hash
    domain changes without an explicit, migration-backed intent, this fails.
    """
    pinned = "ba66be40d33d242516e7509cba270949dba02e23db17fe967dc0ed0275378885"
    derived = derive_calculation_revision_id(
        work_unit_id="b" * 64,
        input_values_by_casilla_id={
            PIN_INPUT_CASILLA_01: "1000.00",
            PIN_INPUT_CASILLA_02: "250.00",
        },
        binding_overrides={
            "previous_year_net_income": "13000.00",
            "profile.iva_regime": "GENERAL",
        },
        casilla_values={
            PIN_OUTPUT_CASILLA_04: Decimal("1300.00"),
            PIN_OUTPUT_CASILLA_19: Decimal("200.25"),
        },
        row_binding_values={"iva.aggregation": {"2": "5.00", "1": "3.00"}},
        relation_overrides={PAGOS_RELATION: "42.00"},
        source_transaction_ids=("a" * 64, "c" * 64),
        m210_official_tipo_renta_code="01",
        m210_gross_income_source_mode=M210GrossIncomeSourceMode.LEDGER,
        borrador_snapshot_id="borrador-2026-q1-snapshot",
        bindings_sourced_from_borrador=(
            "iva.aggregation",
            "renta.expense.aggregation",
        ),
        filing_instance_evidence=None,
        source_provenance=(),
    )
    assert derived == pinned, (
        f"Hash domain shifted for the optional payload branches — "
        f"derive_calculation_revision_id returned {derived!r} but the pinned "
        f"value is {pinned!r}."
    )


def test_revision_id_changes_when_input_casilla_value_changes() -> None:
    """A different input_values_by_casilla_id must produce a different id."""
    id_a = derive_calculation_revision_id(
        work_unit_id="a" * 64,
        input_values_by_casilla_id={INPUT_CASILLA_001: "10.00"},
        binding_overrides={},
        casilla_values={OUTPUT_CASILLA_002: Decimal("15.00")},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    id_b = derive_calculation_revision_id(
        work_unit_id="a" * 64,
        input_values_by_casilla_id={INPUT_CASILLA_001: "99.00"},
        binding_overrides={},
        casilla_values={OUTPUT_CASILLA_002: Decimal("15.00")},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    assert id_a != id_b


def test_revision_id_changes_when_output_casilla_value_changes() -> None:
    """A different casilla_values mapping must produce a different id."""
    id_a = derive_calculation_revision_id(
        work_unit_id="a" * 64,
        input_values_by_casilla_id={INPUT_CASILLA_001: "10.00"},
        binding_overrides={},
        casilla_values={OUTPUT_CASILLA_002: Decimal("15.00")},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    id_b = derive_calculation_revision_id(
        work_unit_id="a" * 64,
        input_values_by_casilla_id={INPUT_CASILLA_001: "10.00"},
        binding_overrides={},
        casilla_values={OUTPUT_CASILLA_002: Decimal("16.00")},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    assert id_a != id_b


def test_revision_id_changes_when_work_unit_id_changes() -> None:
    """A different parent work_unit_id must produce a different id."""
    id_a = derive_calculation_revision_id(
        work_unit_id="a" * 64,
        input_values_by_casilla_id={INPUT_CASILLA_001: "10.00"},
        binding_overrides={},
        casilla_values={OUTPUT_CASILLA_002: Decimal("15.00")},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    id_b = derive_calculation_revision_id(
        work_unit_id="b" * 64,
        input_values_by_casilla_id={INPUT_CASILLA_001: "10.00"},
        binding_overrides={},
        casilla_values={OUTPUT_CASILLA_002: Decimal("15.00")},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    assert id_a != id_b


def test_revision_id_canonicalizes_complete_source_provenance_and_refuses_identity_collisions() -> None:
    first = CalculationSourceRef(
        resolver_id="invoice_catalogue",
        resolved_binding_source=BindingSourceKind.COLLECTIBLE_INVOICE,
        contributor_source_kind=BindingSourceKind.COLLECTIBLE_INVOICE.value,
        contributor_binding_source=BindingSourceKind.COLLECTIBLE_INVOICE,
        lineage_role=CalculationSourceLineageRole.PRIMARY,
        source_ref="collectible_invoice:inv-0001",
        parent_source_ref=None,
        fingerprint="sha256:" + "a" * 64,
        dependency_treatment="factual_evidence",
    )
    second = CalculationSourceRef(
        resolver_id="foreign_assets_aggregation",
        resolved_binding_source=BindingSourceKind.FOREIGN_ASSET,
        contributor_source_kind=BindingSourceKind.FOREIGN_ASSET.value,
        contributor_binding_source=BindingSourceKind.FOREIGN_ASSET,
        lineage_role=CalculationSourceLineageRole.PRIMARY,
        source_ref="foreign_asset:asset-0001",
        parent_source_ref=None,
        fingerprint="sha256:" + "b" * 64,
    )
    common: CommonRevisionIdArgs = {
        "work_unit_id": "a" * 64,
        "input_values_by_casilla_id": {},
        "binding_overrides": {},
        "casilla_values": {},
    }
    canonical = derive_calculation_revision_id(
        **common, source_provenance=(first, second), filing_instance_evidence=None
    )
    assert canonical == derive_calculation_revision_id(
        **common, source_provenance=(second, first), filing_instance_evidence=None
    )
    assert canonical != derive_calculation_revision_id(
        **common,
        source_provenance=(first.model_copy(update={"resolver_id": "rival-resolver"}), second),
        filing_instance_evidence=None,
    )
    assert canonical != derive_calculation_revision_id(
        **common,
        source_provenance=(first.model_copy(update={"fingerprint": "sha256:" + "c" * 64}), second),
        filing_instance_evidence=None,
    )
    for update in (
        {"resolved_binding_source": BindingSourceKind.PAYABLE_INVOICE},
        {"contributor_source_kind": "invoice_catalogue_record"},
        {"contributor_binding_source": BindingSourceKind.PAYABLE_INVOICE},
        {"lineage_role": CalculationSourceLineageRole.CONTRIBUTOR},
        {"parent_source_ref": second.source_ref},
    ):
        assert canonical != derive_calculation_revision_id(
            **common,
            source_provenance=(first.model_copy(update=update), second),
            filing_instance_evidence=None,
        )


def test_persisted_source_ref_requires_a_coherent_explicit_binding_axis() -> None:
    payload = {
        "resolver_id": "invoice_catalogue",
        "resolved_binding_source": BindingSourceKind.COLLECTIBLE_INVOICE,
        "contributor_source_kind": BindingSourceKind.COLLECTIBLE_INVOICE.value,
        "lineage_role": CalculationSourceLineageRole.PRIMARY,
        "source_ref": "collectible_invoice:inv-0001",
        "parent_source_ref": None,
    }
    with pytest.raises(ValidationError):
        CalculationSourceRef.model_validate(payload)
    with pytest.raises(ValidationError, match="must equal contributor_source_kind"):
        CalculationSourceRef.model_validate(
            {**payload, "contributor_binding_source": BindingSourceKind.PAYABLE_INVOICE},
        )
