"""Advisory and live-source projection for capital-goods IVA regularización."""

from __future__ import annotations

import ast
from datetime import date as _date
from datetime import date as _prov_date
from decimal import Decimal
from pathlib import Path
from typing import Any, cast, override

import pytest

from cadrumo.adapters.persistence.profile.bienes_inversion import BienesInversionIvaRegisterRepository
from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile, isolated_two_bucket_runtime
from cadrumo.application.aggregation.source_mesh import CalculationSourceContext
from cadrumo.application.calculations.bienes_inversion_regularizacion import (
    BienesInversionRegularizacionSourceResolver,
    build_bienes_inversion_regularizacion_advisory,
    build_bienes_inversion_transmision_advisory,
)
from cadrumo.core.aggregation import BindingSourceKind
from cadrumo.core.config import override_settings
from cadrumo.core.directory_scan import scan_directory
from cadrumo.core.period import Period
from cadrumo.domain.bienes_inversion.register import (
    BienesInversionIvaRegister,
    BienInversionDisposal,
    BienInversionIvaRecord,
)
from cadrumo.domain.bienes_inversion.regularizacion_parameters import (
    BienesInversionParameterProvenance,
    BienesInversionRegularizacionParameters,
)
from cadrumo.domain.bienes_inversion.vocabulary import BienInversionDisposalRegime, BienInversionKind
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.bienes_inversion_regularizacion_bindings import (
    BienesInversionRegularizacionOutput,
    BienesInversionRegularizacionProvider,
)
from cadrumo.domain.calculations.registry.binding_targets import casillas_by_binding
from cadrumo.domain.calculations.registry.bindings import (
    CasillaObservation,
    RegistryModeloObservation,
)
from cadrumo.domain.calculations.registry.prorrata_regularizacion_bindings import (
    prorrata_definitive_percentage_source_casilla_id,
)
from cadrumo.domain.calculations.registry.schema import ModeloRevision
from cadrumo.domain.calculations.registry.schema_base import ThresholdComparison

from .modelo_303_filed_disposition import modelo_303_filed_disposition
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


#: An explicit bundle. These tests exercise the surrounding wiring, not the law;
#: whether these are the figures the law states is answered against the registry
#: by the modelo 303 parameter gates.
_PARAMS = BienesInversionRegularizacionParameters(
    ventana_anos_mueble=4,
    ventana_anos_inmueble=9,
    divisor_mueble=Decimal("5"),
    divisor_inmueble=Decimal("10"),
    umbral_puntos=Decimal("10"),
    umbral_comparison=ThresholdComparison.EXCLUSIVE,
    provenance=BienesInversionParameterProvenance(
        modelo_id="303",
        revision_id="2025",
        parameter_ids=(
            "m303-bien-inversion-ventana-anos-mueble",
            "m303-bien-inversion-ventana-anos-inmueble",
            "m303-bien-inversion-divisor-mueble",
            "m303-bien-inversion-divisor-inmueble",
            "m303-bien-inversion-regularizacion-umbral-puntos",
        ),
        resolved_on=_date(2025, 6, 1),
    ),
)


def _params_for(year: int) -> BienesInversionRegularizacionParameters:
    """The bundle, resolved for ``year``.

    The projection refuses a bundle resolved for a different filing year, so a
    fixture cannot pin one year and be applied to another.
    """
    return _PARAMS.model_copy(
        update={"provenance": _PARAMS.provenance.model_copy(update={"resolved_on": _prov_date(year, 12, 31)})}
    )


_BINDING_ID = "modelo-303-bienes-inversion-regularizacion-casilla-43"
_M390_BINDING_ID = "modelo-390-bienes-inversion-regularizacion-casilla-63"
_CURRENT_YEAR_PRORRATA_ID = "iva.prorrata-porcentaje"
_FILING_YEAR = 2024
_BUCKET_ID = "f4475676-5fc4-4beb-b132-e97d3b071fb5"  # was 'bienes-inversion-regularizacion-source-resolver'


def _called_name(node: ast.Call) -> str | None:
    """Return a direct callee name, including an ``Any``-cast target."""
    match node.func:
        case ast.Name(id=name):
            return name
        case ast.Call(
            func=ast.Name(id="cast") | ast.Attribute(value=ast.Name(id="typing"), attr="cast"),
            args=[
                ast.Name(id="Any") | ast.Attribute(value=ast.Name(id="typing"), attr="Any"),
                ast.Name(id=name),
            ],
        ):
            return name
        case _:
            return None


def _context(
    modelo: str = "303",
    period: str = "4T",
    *,
    bucket_id: str = _BUCKET_ID,
) -> CalculationSourceContext:
    snapshot = published_authority_operation().snapshot(modelo, filing_year=_FILING_YEAR, period=period)
    with bundled_indexed_authority().operation() as operation:
        return CalculationSourceContext(
            bucket_id=bucket_id,
            modelo=modelo,
            filing_year=_FILING_YEAR,
            period=Period.from_year_and_code(_FILING_YEAR, period),
            revision=snapshot.revision,
            operation=operation,
        )


def _m303_revision() -> ModeloRevision:
    return published_authority_operation().snapshot("303", filing_year=_FILING_YEAR, period="4T").revision


def test_published_periodic_and_annual_revisions_select_definitive_prorrata_from_typed_binding() -> None:
    operation = published_authority_operation()
    m303_revision = operation.snapshot("303", filing_year=_FILING_YEAR, period="4T").revision
    m390_revision = operation.snapshot("390", filing_year=_FILING_YEAR, period="0A").revision

    assert prorrata_definitive_percentage_source_casilla_id(m303_revision.bindings) == _CURRENT_YEAR_PRORRATA_ID
    assert prorrata_definitive_percentage_source_casilla_id(m390_revision.bindings) == _CURRENT_YEAR_PRORRATA_ID

    # The selected published revision contains a similarly named source casilla,
    # but the selector must refuse when its typed provider is absent.
    without_typed_bindings = m303_revision.model_copy(update={"bindings": ()})
    assert any(casilla.id == _CURRENT_YEAR_PRORRATA_ID for casilla in without_typed_bindings.casillas)
    assert prorrata_definitive_percentage_source_casilla_id(without_typed_bindings.bindings) is None


def _canonical_bienes_target(*, modelo: str, period: str, output: BienesInversionRegularizacionOutput) -> str:
    revision = published_authority_operation().snapshot(modelo, filing_year=_FILING_YEAR, period=period).revision
    binding = next(
        binding
        for binding in revision.bindings
        if binding.source is BindingSourceKind.BIENES_INVERSION_REGULARIZACION
        and isinstance(binding.provider, BienesInversionRegularizacionProvider)
        and binding.provider.regularizacion_output is output
    )
    return casillas_by_binding(revision)[binding.id][0]


def _register() -> BienesInversionIvaRegister:
    return BienesInversionIvaRegister(
        records=(
            BienInversionIvaRecord(
                identifier="bi-2022-maquina",
                description="Máquina afecta",
                acquisition_year=2022,
                cuota_soportada=Decimal("5000.00"),
                prorrata_inicial_pct=Decimal("80"),
                kind=BienInversionKind.from_registry("mueble"),
                acquisition_ledger_id="ledger-bi-2022-maquina",
            ),
        )
    )


def _save_current_year_m303_prorrata_observation(
    repository: CalculationObservationRepository,
    *,
    percentage: Decimal,
) -> None:
    snapshot = published_authority_operation().snapshot("303", filing_year=_FILING_YEAR, period="4T")
    # Every stored Modelo 303 carries a filed disposition, so the seed is the
    # official justificante that declared the prorrata.
    values, headers = modelo_303_filed_disposition(
        {_CURRENT_YEAR_PRORRATA_ID: percentage},
        source_locator="justificante:303-4T",
    )
    with bundled_indexed_authority().operation() as operation:
        repository.save(
            repository.prepare_observation_envelope(
                RegistryModeloObservation(
                    modelo="303",
                    filing_year=_FILING_YEAR,
                    period="4T",
                    observations=tuple(
                        CasillaObservation(
                            casilla_id=casilla_id,
                            value=value,
                            legal_refs=("ley-37-1992:art-104",),
                            source_refs=("aeat-dr-303-2025",),
                        )
                        for casilla_id, value in values.items()
                    ),
                ),
                source_kind="aeat_sede_justificante",
                source_headers=headers,
                stamped_revision_id=snapshot.revision.id,
                source_metadata={
                    "aeat_register_status": "ALTA",
                    "aeat_expediente_id": "EXP-303-4T",
                    "authenticated_identity": "12345678Z",
                },
                operation=operation,
            )
        )


def test_advisory_surfaces_proposed_casilla_43_for_in_window_goods() -> None:
    """An in-window good produces a non-blocking advisory naming the proposed value.

    cuota 5.000, 80→60 (20-point drop), efectuada 4.000 − procedente 3.000 = 1.000,
    ÷5 = 200,00 → proposed casilla 43.
    """
    projection, diagnostic = build_bienes_inversion_regularizacion_advisory(
        _m303_revision(),
        _register(),
        regularizacion_year=2024,
        prorrata_definitiva_by_identifier={"bi-2022-maquina": Decimal("60")},
        parameters=_params_for(2024),
        authority=published_authority_operation(),
    )
    assert projection.proposed_casilla_43 == Decimal("200.00")
    assert diagnostic is not None
    assert diagnostic.source_kind == BindingSourceKind.BIENES_INVERSION_REGULARIZACION.value
    assert diagnostic.binding_source is BindingSourceKind.BIENES_INVERSION_REGULARIZACION
    canonical_target = _canonical_bienes_target(
        modelo="303",
        period="4T",
        output=BienesInversionRegularizacionOutput.MODELO_303_CASILLA_43,
    )
    assert canonical_target in diagnostic.message
    assert "200.00" in diagnostic.message
    assert diagnostic.casilla_id == canonical_target
    # Casilla-derived grounding, threaded from the registry rather than
    # restated: casilla 43 carries LIVA arts. 107-110 among its own refs.
    assert "ley-37-1992:art-107" in diagnostic.legal_refs
    assert "ley-37-1992:art-110" in diagnostic.legal_refs


def test_advisory_fires_even_when_percentage_pending() -> None:
    """No-silent-under-declaration: in-window goods alert even without the percentage.

    The current-year definitive percentage is the deferred input; when it is absent
    the advisory still fires (the operator is told casilla 43 may be due), and the
    good is reported as pending rather than silently dropped.
    """
    projection, diagnostic = build_bienes_inversion_regularizacion_advisory(
        _m303_revision(),
        _register(),
        regularizacion_year=2024,
        prorrata_definitiva_by_identifier={},
        parameters=_params_for(2024),
        authority=published_authority_operation(),
    )
    assert projection.pending_percentage_count == 1
    assert projection.proposed_casilla_43 == Decimal("0.00")
    assert diagnostic is not None
    assert "pendiente" in diagnostic.message


def test_no_advisory_when_no_in_window_goods() -> None:
    """A register with no in-window goods produces no diagnostic (no noise)."""
    projection, diagnostic = build_bienes_inversion_regularizacion_advisory(
        _m303_revision(),
        _register(),
        regularizacion_year=2030,  # outside the 2023-2026 mueble window
        prorrata_definitiva_by_identifier={},
        parameters=_params_for(2030),
        authority=published_authority_operation(),
    )
    assert projection.rows == ()
    assert diagnostic is None


def test_source_resolver_projects_repository_register_to_binding_and_bound_casilla(tmp_path: Path) -> None:
    """The live resolver fills the declared M303 binding and casilla 43 from the real register."""
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
    ):
        repository = BienesInversionIvaRegisterRepository(objects=profile.repository)
        repository.add(_register().records[0])

        resolution = BienesInversionRegularizacionSourceResolver(
            current_year_values={_CURRENT_YEAR_PRORRATA_ID: Decimal("60")},
            register_repository=repository,
            observation_repository=CalculationObservationRepository(objects=profile.repository),
            operation=_authority_operation_for_test,
        ).resolve(_context())

    assert resolution.binding_values[_BINDING_ID] == Decimal("200.00")
    assert resolution.bound_inputs_by_casilla_id[
        _canonical_bienes_target(
            modelo="303",
            period="4T",
            output=BienesInversionRegularizacionOutput.MODELO_303_CASILLA_43,
        )
    ] == Decimal("200.00")
    assert _BINDING_ID not in resolution.unresolved_binding_ids
    assert resolution.diagnostics == ()
    assert BindingSourceKind.BIENES_INVERSION_REGULARIZACION in resolution.owned_sources
    assert resolution.provenance
    assert resolution.provenance[0].resolved_binding_source is BindingSourceKind.BIENES_INVERSION_REGULARIZACION


def test_source_resolver_projects_m390_binding_from_stamped_m303_prorrata_observation(tmp_path: Path) -> None:
    """The M390 box 63 binding is now UNRESOLVED, and that is the open question.

    This test previously proved the binding projected 200.00 from the register
    plus the stamped M303 4T prorrata. It no longer can, and the reason is worth
    stating rather than deleting: every modelo 390 revision declares the
    art-107/109 parameter family NOT APPLICABLE -- on the reasoned ground that
    the resumen anual restates the periodic outcome and applies no figure of its
    own -- so no bundle can be resolved for a 390 revision.

    The resolver therefore refuses instead of computing a filing-bound figure
    from values the active revision never declared. Whether that is the right
    end state depends on a legal question this suite cannot settle: does casilla
    63 RESTATE the periodic casilla 43, or independently recompute it? Until
    that is answered, a visible refusal is the honest outcome and a silently
    ungrounded 200.00 is not.
    """
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
    ):
        register_repository = BienesInversionIvaRegisterRepository(objects=profile.repository)
        register_repository.add(_register().records[0])
        observation_repository = CalculationObservationRepository(objects=profile.repository)
        _save_current_year_m303_prorrata_observation(observation_repository, percentage=Decimal("60"))

        resolution = BienesInversionRegularizacionSourceResolver(
            missing_current_year_casilla_ids=(_CURRENT_YEAR_PRORRATA_ID,),
            register_repository=register_repository,
            observation_repository=observation_repository,
            operation=_authority_operation_for_test,
        ).resolve(_context(modelo="390", period="0A"))

    assert resolution.binding_values == {}
    assert (
        _canonical_bienes_target(
            modelo="390",
            period="0A",
            output=BienesInversionRegularizacionOutput.MODELO_390_CASILLA_63,
        )
        not in resolution.bound_inputs_by_casilla_id
    )
    assert _M390_BINDING_ID in resolution.unresolved_binding_ids
    assert resolution.diagnostics != ()
    assert "declares no capital-goods regularisation figure" in resolution.diagnostics[0].message


def test_source_resolver_uses_the_explicit_secondary_m390_observation_store(tmp_path: Path) -> None:
    """M390 reads only the injected bucket, and still refuses for want of parameters.

    The bucket-isolation property this test exists for is unchanged and still
    asserted: the primary bucket's 80% is never read. What changed is the
    outcome for modelo 390 itself -- see the sibling M390 test for why the
    binding is now unresolved.
    """
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        isolated_two_bucket_runtime(tmp_path=tmp_path) as runtime,
    ):
        primary_observations = CalculationObservationRepository(objects=runtime.primary.repository)
        _save_current_year_m303_prorrata_observation(primary_observations, percentage=Decimal("80"))
        with runtime.switch_to_secondary():
            secondary_register = BienesInversionIvaRegisterRepository(objects=runtime.secondary.repository)
            secondary_register.add(_register().records[0])
            secondary_observations = CalculationObservationRepository(objects=runtime.secondary.repository)
            _save_current_year_m303_prorrata_observation(secondary_observations, percentage=Decimal("60"))

            resolution = BienesInversionRegularizacionSourceResolver(
                register_repository=secondary_register,
                observation_repository=secondary_observations,
                operation=_authority_operation_for_test,
            ).resolve(
                _context(
                    modelo="390",
                    period="0A",
                    bucket_id=runtime.secondary.bucket_id,
                )
            )

        primary_observation = primary_observations.load_observation(
            "303",
            Period.from_year_and_code(_FILING_YEAR, "4T"),
        )

    assert primary_observation is not None
    assert primary_observation.observation.casilla_values[_CURRENT_YEAR_PRORRATA_ID] == Decimal("80")
    assert resolution.binding_values == {}
    assert resolution.unresolved_binding_ids == (_M390_BINDING_ID,)
    assert resolution.diagnostics != ()


def test_source_resolver_refuses_construction_without_an_explicit_observation_repository(tmp_path: Path) -> None:
    """The M390 cross-period evidence store cannot re-enter through an active-store default."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        register_repository = BienesInversionIvaRegisterRepository(objects=profile.repository)
        with pytest.raises(TypeError, match="observation_repository"):
            cast(Any, BienesInversionRegularizacionSourceResolver)(register_repository=register_repository)


def test_bienes_inversion_observation_repository_caller_ast_census_has_only_explicit_dependencies() -> None:
    """Every capital-goods resolver consumer names an observation store; no fallback survives."""
    source_root = Path(__file__).parents[4]
    intentional_refusals = {
        (
            "adapters/persistence/profile/tests/test_bienes_inversion_regularizacion.py",
            "test_source_resolver_refuses_construction_without_an_explicit_observation_repository",
        ),
    }
    omitted: set[tuple[str, str]] = set()

    class _CallerCensus(ast.NodeVisitor):
        def __init__(self, source_path: Path) -> None:
            self._source_path = source_path
            self._current_function = "<module>"

        @override
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            previous = self._current_function
            self._current_function = node.name
            self.generic_visit(node)
            self._current_function = previous

        @override
        def visit_Call(self, node: ast.Call) -> None:
            called_name = _called_name(node)
            if called_name == "BienesInversionRegularizacionSourceResolver" and not any(
                keyword.arg == "observation_repository" for keyword in node.keywords
            ):
                omitted.add((self._source_path.relative_to(source_root).as_posix(), self._current_function))
            self.generic_visit(node)

    for source_path in scan_directory(source_root, pattern="*.py", recursive=True):
        source = source_path.read_text(encoding="utf-8")
        if "BienesInversionRegularizacionSourceResolver" not in source:
            continue
        census = _CallerCensus(source_path)
        census.visit(ast.parse(source))

    assert omitted == intentional_refusals
    fallback_module = source_root / "application" / "calculations" / "bienes_inversion_regularizacion.py"
    assert not [
        node.lineno
        for node in ast.walk(ast.parse(fallback_module.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "CalculationObservationRepository"
    ]


def test_source_resolver_leaves_binding_unresolved_without_current_year_prorrata(tmp_path: Path) -> None:
    """A current-year definitive prorrata gap keeps the M303 binding unresolved."""
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
    ):
        repository = BienesInversionIvaRegisterRepository(objects=profile.repository)
        repository.add(_register().records[0])

        resolution = BienesInversionRegularizacionSourceResolver(
            register_repository=repository,
            observation_repository=CalculationObservationRepository(objects=profile.repository),
            operation=_authority_operation_for_test,
        ).resolve(_context())

    assert _BINDING_ID in resolution.unresolved_binding_ids
    assert _BINDING_ID not in resolution.binding_values
    assert (
        _canonical_bienes_target(
            modelo="303",
            period="4T",
            output=BienesInversionRegularizacionOutput.MODELO_303_CASILLA_43,
        )
        not in resolution.bound_inputs_by_casilla_id
    )
    assert resolution.diagnostics
    assert resolution.diagnostics[0].binding_source is BindingSourceKind.BIENES_INVERSION_REGULARIZACION
    assert resolution.diagnostics[0].reason == "unresolved_binding"


def test_source_resolver_adds_disposal_year_art_110_amount(tmp_path: Path) -> None:
    """A disposal-year record contributes the art. 110 single regularisation amount."""
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
    ):
        repository = BienesInversionIvaRegisterRepository(objects=profile.repository)
        repository.add(_disposed_register().records[0])

        resolution = BienesInversionRegularizacionSourceResolver(
            register_repository=repository,
            observation_repository=CalculationObservationRepository(objects=profile.repository),
            operation=_authority_operation_for_test,
        ).resolve(_context())

    assert resolution.binding_values[_BINDING_ID] == Decimal("-2400.00")
    assert resolution.bound_inputs_by_casilla_id[
        _canonical_bienes_target(
            modelo="303",
            period="4T",
            output=BienesInversionRegularizacionOutput.MODELO_303_CASILLA_43,
        )
    ] == Decimal("-2400.00")
    assert _BINDING_ID not in resolution.unresolved_binding_ids
    assert resolution.diagnostics == ()


def test_source_resolver_resolves_empty_register_to_explicit_zero(tmp_path: Path) -> None:
    """An empty real register produces an explicit zero for the declared M303 binding."""
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
    ):
        repository = BienesInversionIvaRegisterRepository(objects=profile.repository)

        resolution = BienesInversionRegularizacionSourceResolver(
            register_repository=repository,
            observation_repository=CalculationObservationRepository(objects=profile.repository),
            operation=_authority_operation_for_test,
        ).resolve(_context())

    assert resolution.binding_values[_BINDING_ID] == Decimal("0.00")
    assert resolution.bound_inputs_by_casilla_id[
        _canonical_bienes_target(
            modelo="303",
            period="4T",
            output=BienesInversionRegularizacionOutput.MODELO_303_CASILLA_43,
        )
    ] == Decimal("0.00")
    assert resolution.unresolved_binding_ids == ()
    assert resolution.diagnostics == ()


def _disposed_register() -> BienesInversionIvaRegister:
    return BienesInversionIvaRegister(
        records=(
            BienInversionIvaRecord(
                identifier="bi-2022-furgoneta",
                description="Furgoneta de reparto afecta",
                acquisition_year=2022,
                cuota_soportada=Decimal("10000.00"),
                prorrata_inicial_pct=Decimal("60"),
                kind=BienInversionKind.from_registry("mueble"),
                acquisition_ledger_id="ledger-bi-2022-furgoneta",
                disposal=BienInversionDisposal(
                    year=2024, regime=BienInversionDisposalRegime.from_registry("sujeta_no_exenta")
                ),
            ),
        )
    )


def test_transmision_advisory_surfaces_proposed_casilla_43_for_disposed_good() -> None:
    """A disposed good always produces a concrete advisory, never a pending state.

    Mueble acquired 2022 (window 2023-2026), disposed 2024 under regla 1.ª: 3
    remaining years, cuota 10.000, prorrata inicial 60% → efectuada 6.000,00 −
    imputada (100%) 10.000,00 = −4.000,00 × 3 ÷ 5 = −2.400,00.
    """
    projection, diagnostic = build_bienes_inversion_transmision_advisory(
        _m303_revision(),
        _disposed_register(),
        disposal_year=2024,
        parameters=_params_for(2024),
        authority=published_authority_operation(),
    )
    assert projection.proposed_casilla_43 == Decimal("-2400.00")
    assert diagnostic is not None
    assert diagnostic.source_kind == "bienes_inversion_regularizacion_transmision"
    canonical_target = _canonical_bienes_target(
        modelo="303",
        period="4T",
        output=BienesInversionRegularizacionOutput.MODELO_303_CASILLA_43,
    )
    assert canonical_target in diagnostic.message
    assert "-2400.00" in diagnostic.message
    assert diagnostic.casilla_id == canonical_target
    assert "ley-37-1992:art-110" in diagnostic.legal_refs


def test_transmision_advisory_names_a_single_disposed_good_in_the_singular() -> None:
    register = _disposed_register()
    (record,) = register.records
    assert record.disposal is not None
    disposal_year = record.disposal.year

    with override_settings(cadrumo_output_language="en"):
        _projection, diagnostic = build_bienes_inversion_transmision_advisory(
            _m303_revision(),
            register,
            disposal_year=disposal_year,
            parameters=_params_for(disposal_year),
            authority=published_authority_operation(),
        )

    assert diagnostic is not None
    assert diagnostic.message.startswith(
        f"1 capital good transferred in {disposal_year} requires the single transfer regularisation"
    ), diagnostic.message
    assert "(s)" not in diagnostic.message


def test_transmision_advisory_applies_supplied_cap() -> None:
    """The regla-1.ª cap is passed through when the caller supplies the cuota devengada."""
    projection, diagnostic = build_bienes_inversion_transmision_advisory(
        _m303_revision(),
        _disposed_register(),
        disposal_year=2024,
        cuota_devengada_entrega_by_identifier={"bi-2022-furgoneta": Decimal("1500.00")},
        parameters=_params_for(2024),
        authority=published_authority_operation(),
    )
    assert projection.proposed_casilla_43 == Decimal("-1500.00")
    assert diagnostic is not None
    assert "-1500.00" in diagnostic.message


def test_no_transmision_advisory_when_no_disposal_in_year() -> None:
    """A register with no disposal recorded for the year produces no diagnostic."""
    projection, diagnostic = build_bienes_inversion_transmision_advisory(
        _m303_revision(),
        _disposed_register(),
        disposal_year=2023,  # the recorded disposal is 2024
        parameters=_params_for(2023),
        authority=published_authority_operation(),
    )
    assert projection.rows == ()
    assert diagnostic is None


@pytest.mark.parametrize("period_token", ["01", "1T"])
@pytest.mark.parametrize("in_window_good", [False, True])
def test_nonempty_early_m303_register_admits_period_figures_and_preserves_definitive_prorrata_refusal(
    tmp_path: Path,
    period_token: str,
    in_window_good: bool,
) -> None:
    """Fresh encrypted goods do not turn an in-window missing annual percentage into zero."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
    ):
        period = Period.from_year_and_code(2026, period_token)
        snapshot = operation.snapshot("303", filing_year=2026, period=period_token)
        assert snapshot.revision.id == "2026-hasta-01-y-1t"
        context = CalculationSourceContext(
            bucket_id=_BUCKET_ID,
            modelo="303",
            filing_year=2026,
            period=period,
            revision=snapshot.revision,
            operation=operation,
        )
        record = _register().records[0]
        if not in_window_good:
            # The persisted good is real and validated; its regularisation window has ended.
            record = BienInversionIvaRecord.model_validate(
                {**record.model_dump(mode="python"), "acquisition_year": 2020},
            )
        repository = BienesInversionIvaRegisterRepository(objects=profile.repository)
        repository.add(record)
        assert repository.load().records == (record,)

        resolution = BienesInversionRegularizacionSourceResolver(
            current_year_values={},
            missing_current_year_casilla_ids=(_CURRENT_YEAR_PRORRATA_ID,),
            register_repository=repository,
            observation_repository=CalculationObservationRepository(objects=profile.repository),
            operation=operation,
        ).resolve(context)

    target = next(casilla.id for casilla in snapshot.revision.casillas if casilla.binding == _BINDING_ID)
    assert BindingSourceKind.BIENES_INVERSION_REGULARIZACION in resolution.owned_sources
    if in_window_good:
        assert _BINDING_ID in resolution.unresolved_binding_ids
        assert _BINDING_ID not in resolution.binding_values
        assert target not in resolution.bound_inputs_by_casilla_id
        assert resolution.diagnostics
        assert all("requires current-year definitive prorrata" in item.message for item in resolution.diagnostics)
        assert all("does not resolve for filing-period date" not in item.message for item in resolution.diagnostics)
    else:
        assert resolution.binding_values[_BINDING_ID] == Decimal("0")
        assert resolution.bound_inputs_by_casilla_id[target] == Decimal("0")
        assert _BINDING_ID not in resolution.unresolved_binding_ids
        assert resolution.diagnostics == ()
