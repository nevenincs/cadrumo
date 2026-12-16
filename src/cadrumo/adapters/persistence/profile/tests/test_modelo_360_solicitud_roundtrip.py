"""Encrypted roundtrip, guarded mutation and profile scope of the modelo 360 solicitud register.

Persists :class:`Modelo360SolicitudRegister` under
``cadrumo.persistence.profile.modelo_360_solicitud`` at ``SensitivityClass.FINANCIAL``.

Anti-tautology: the fixture fills every optional field, a representante included, and the
representante's embedded account carries a full bank block. A probe rewrites the persisted IBAN to another
checksum-valid one and checks the reload differs; another breaks its check digits and checks
the load refuses rather than accepting an account no bank would pay into. All data is
synthetic.
"""

from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from sqlalchemy import select

from .....application.filing.producer_snapshot_m360 import (
    M360AmbitoEstablecimiento,
    M360CausaPresentacion,
    M360HaciendaForal,
    M360NivelCalidadDatos,
    M360TitularEnCalidadDe,
    Modelo360CuentaTitularFacts,
    Modelo360DomicilioEspana,
    Modelo360EstablecimientoFacts,
    Modelo360OwnAccountChoice,
    Modelo360ProfileFacts,
    Modelo360RepresentanteAccountChoice,
    Modelo360RepresentanteFacts,
    Modelo360SolicitanteFacts,
    Modelo360SolicitudEntry,
    Modelo360SolicitudFacts,
    Modelo360SolicitudRegister,
)
from .....core.period import Period
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.deadlines.models import RefundAccount
from ...storage.secure_object_namespaces import PROFILE_MODELO_360_SOLICITUD_NAMESPACE
from ...storage.sql.engine import get_engine
from ...storage.sql.tables import secure_objects_table
from ...storage.tests.secure_sql import (
    isolated_runtime_profile,
    isolated_two_bucket_runtime,
    mutate_encrypted_secure_object_json,
)
from ..modelo_360_solicitud import Modelo360SolicitudRepository

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_PERIOD_2025 = Period.from_year_and_code(2025, "0A")
_PERIOD_2024 = Period.from_year_and_code(2024, "0A")
#: Synthetic, checksum-valid IBANs: the ISO 13616 published example and a German sibling.
_IBAN = "ES9121000418450200051332"
_OTHER_VALID_IBAN = "DE89370400440532013000"


def _facts(*, pais_destino: str = "FR") -> Modelo360ProfileFacts:
    return Modelo360ProfileFacts(
        solicitud=Modelo360SolicitudFacts(
            nivel_calidad_datos=M360NivelCalidadDatos.MAXIMA,
            pais_destino=pais_destino,
            causa_presentacion=M360CausaPresentacion.MODIFICACION,
            numero_registro_declaracion_anterior="3600000000001ABC",
            comunicacion_prorrata_definitiva=False,
            presentacion_en_pruebas=True,
        ),
        solicitante=Modelo360SolicitanteFacts(
            email="solicitante@example.es",
            phone="948000000",
            establecimiento=Modelo360EstablecimientoFacts(
                ambito=M360AmbitoEstablecimiento.HACIENDA_FORAL,
                hacienda_foral=M360HaciendaForal.NAVARRA,
            ),
            domicilio=Modelo360DomicilioEspana(nombre_via="MAYOR", codigo_postal="31001", provincia="31"),
        ),
        representante=Modelo360RepresentanteFacts(
            tax_id="00000000T",
            full_name="ASESORES PRUEBA SL",
            email="representante@example.es",
        ),
        cuenta=Modelo360CuentaTitularFacts(
            titular_nombre="ASESORES PRUEBA SL",
            titular_en_calidad_de=M360TitularEnCalidadDe.REPRESENTANTE,
            divisa="EUR",
        ),
    )


def _account() -> RefundAccount:
    return RefundAccount(
        iban=_IBAN,
        swift_bic="CAIXESBBXXX",
        bank_name="BANCO PRUEBA",
        bank_address="CALLE FALSA 1",
        bank_city="PAMPLONA",
        bank_country_code="ES",
    )


def _entry(period: Period = _PERIOD_2025, *, refund_account: RefundAccount | None = None) -> Modelo360SolicitudEntry:
    return Modelo360SolicitudEntry(
        period=period,
        facts=_facts(),
        account=Modelo360RepresentanteAccountChoice(account=refund_account or _account()),
    )


def _register_row():
    return select(secure_objects_table).where(
        secure_objects_table.c.namespace == PROFILE_MODELO_360_SOLICITUD_NAMESPACE.namespace,
        secure_objects_table.c.object_key == PROFILE_MODELO_360_SOLICITUD_NAMESPACE.require_default_object_key(),
    )


def test_an_absent_register_loads_empty_and_names_no_period(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="1a2b3c4d-5e6f-4a70-8b81-360000000001"):
        register = Modelo360SolicitudRepository().load(authority=operation)

    assert register == Modelo360SolicitudRegister()
    assert register.entry_for(_PERIOD_2025) is None


def test_the_register_survives_encrypted_storage_field_for_field(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="1a2b3c4d-5e6f-4a70-8b81-360000000002"):
        repository = Modelo360SolicitudRepository()
        repository.declare(_entry(_PERIOD_2025), authority=operation)
        written = repository.declare(_entry(_PERIOD_2024), authority=operation)

        loaded = Modelo360SolicitudRepository().load(authority=operation)

    assert loaded == written
    assert loaded.entries == (_entry(_PERIOD_2024), _entry(_PERIOD_2025))
    entry = loaded.entry_for(_PERIOD_2025)
    assert entry is not None
    assert entry.account == Modelo360RepresentanteAccountChoice(account=_account())
    assert entry.facts.representante is not None
    assert entry.facts.representante.full_name == "ASESORES PRUEBA SL"


def test_an_entry_without_an_account_stays_undeclared_rather_than_empty(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="1a2b3c4d-5e6f-4a70-8b81-360000000003"):
        repository = Modelo360SolicitudRepository()
        repository.declare(Modelo360SolicitudEntry(period=_PERIOD_2025, facts=_facts()), authority=operation)

        entry = Modelo360SolicitudRepository().load(authority=operation).entry_for(_PERIOD_2025)

    assert entry is not None
    assert entry.account is None


def test_redeclaring_a_period_replaces_its_entry_and_keeps_the_others(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="1a2b3c4d-5e6f-4a70-8b81-360000000004"):
        repository = Modelo360SolicitudRepository()
        repository.declare(_entry(_PERIOD_2024), authority=operation)
        repository.declare(_entry(_PERIOD_2025), authority=operation)
        corrected = Modelo360SolicitudEntry(
            period=_PERIOD_2025,
            facts=_facts(pais_destino="IT"),
            account=Modelo360RepresentanteAccountChoice(account=_account()),
        )
        repository.declare(corrected, authority=operation)

        loaded = repository.load(authority=operation)

    assert loaded.entries == (_entry(_PERIOD_2024), corrected)


def test_a_register_with_two_entries_for_one_period_is_refused() -> None:
    with pytest.raises(pydantic.ValidationError, match="two entries for one period"):
        Modelo360SolicitudRegister(entries=(_entry(_PERIOD_2025), _entry(_PERIOD_2025)))


def test_a_rewritten_iban_surfaces_on_reload(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    bucket_id = "1a2b3c4d-5e6f-4a70-8b81-360000000005"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id) as profile:
        repository = Modelo360SolicitudRepository()
        written = repository.declare(_entry(), authority=operation)

        def mutate(document):
            assert document["entries"][0]["account"]["account"]["iban"] == _IBAN
            document["entries"][0]["account"]["account"]["iban"] = _OTHER_VALID_IBAN

        mutate_encrypted_secure_object_json(get_engine(profile.settings), row_statement=_register_row(), mutate=mutate)

        reloaded = repository.load(authority=operation)

    assert reloaded != written
    entry = reloaded.entry_for(_PERIOD_2025)
    assert entry is not None
    assert isinstance(entry.account, Modelo360RepresentanteAccountChoice)
    assert entry.account.account.iban == _OTHER_VALID_IBAN


def test_a_persisted_iban_with_broken_check_digits_refuses_the_load(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    bucket_id = "1a2b3c4d-5e6f-4a70-8b81-360000000006"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id) as profile:
        repository = Modelo360SolicitudRepository()
        repository.declare(_entry(), authority=operation)

        def mutate(document):
            document["entries"][0]["account"]["account"]["iban"] = "ES0021000418450200051332"

        mutate_encrypted_secure_object_json(get_engine(profile.settings), row_statement=_register_row(), mutate=mutate)

        with pytest.raises(pydantic.ValidationError):
            repository.load(authority=operation)


def test_an_own_account_reference_survives_as_its_opaque_id_only(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A solicitante's own account is stored by reference: no account material enters the register."""
    solicitante_facts = _facts().model_copy(
        update={
            "cuenta": Modelo360CuentaTitularFacts(
                titular_nombre="OPERATOR TEST",
                titular_en_calidad_de=M360TitularEnCalidadDe.SOLICITANTE,
                divisa="EUR",
            )
        }
    )
    entry = Modelo360SolicitudEntry(
        period=_PERIOD_2025,
        facts=solicitante_facts,
        account=Modelo360OwnAccountChoice(own_account_id="acc-03"),
    )
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="1a2b3c4d-5e6f-4a70-8b81-360000000007"):
        Modelo360SolicitudRepository().declare(entry, authority=operation)
        loaded = Modelo360SolicitudRepository().load(authority=operation).entry_for(_PERIOD_2025)

    assert loaded == entry
    assert loaded is not None
    assert loaded.account == Modelo360OwnAccountChoice(own_account_id="acc-03")


def test_a_representante_account_without_its_bic_is_refused() -> None:
    with pytest.raises(pydantic.ValidationError, match="banco-BIC"):
        Modelo360RepresentanteAccountChoice(account=RefundAccount(iban=_IBAN))


def test_one_profile_never_reads_another_profiles_solicitud(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_two_bucket_runtime(tmp_path=tmp_path) as runtime:
        Modelo360SolicitudRepository(objects=runtime.primary.repository).declare(_entry(), authority=operation)
        with runtime.switch_to_secondary():
            secondary = Modelo360SolicitudRepository(objects=runtime.secondary.repository)
            assert secondary.load(authority=operation) == Modelo360SolicitudRegister()
            secondary.declare(
                _entry(refund_account=RefundAccount(iban=_OTHER_VALID_IBAN, swift_bic="DEUTDEFFXXX")),
                authority=operation,
            )
        primary = Modelo360SolicitudRepository(objects=runtime.primary.repository).load(authority=operation)

    assert primary.entry_for(_PERIOD_2025) == _entry()
