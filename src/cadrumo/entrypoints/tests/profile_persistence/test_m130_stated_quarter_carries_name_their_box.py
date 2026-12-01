"""A figure stated for an earlier quarter of Modelo 130 is reported with the box it fills and its own amount.

A third-quarter Modelo 130 reads two carries from the earlier quarters of the
same ejercicio: the instalments already paid and the negative results still
pending. While the application holds none of those returns, the filer states
each figure. Verification reports every stated figure on its own, and the form
and the export disclosure write each one with its amount and the box it fills,
never as an empty value.

Real behaviour throughout: an isolated encrypted profile, the bundled authority,
the production edit executor, verification, form service and export disclosure,
with every year taken from the published support envelope.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest

from ....adapters.persistence.storage.operator_scope import build_operator_scope_ports
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.export_disclosure import export_disclosure
from ....application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from ....application.modelo.work_form_issue_lines import form_issue_lines
from ....application.modelo.work_form_service import load_modelo_work_form
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.deadlines.models import IVARegime, TaxpayerProfile
from ...adapter_composition import profile_adapter_composition
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work
from .verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_ATTESTED_KEY = "application.modelo.findings.cross_period_dependency_operator_attested"
_ABSENT_KEY = "application.modelo.finding_fact.value_absent"
_PAID = "modelo-130-pagos-fraccionados-anteriores"
_PENDING = "modelo-130-resultados-negativos-anteriores"
_PRIOR_INCOME = "irpf.previous_year_economic_activity_net_income"
_PAID_BOX = "05"
_STATED = {_PAID: Decimal("1234.56"), _PENDING: Decimal("78.9"), _PRIOR_INCOME: Decimal("15000")}


def _horizon() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _state(work: SeededOperatorWork) -> None:
    intents = tuple(
        ModeloBindingEditIntentV1(
            address=ModeloEditBindingAddressV1(binding_id=binding_id),
            kind=ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,
            value=value,
        )
        for binding_id, value in _STATED.items()
    )
    applied = work.apply(binding=intents)
    assert applied.refusal is None, applied.refusal


def _verify(work: SeededOperatorWork) -> None:
    verify_modelo_revision_with_preconditions(
        work.require_head().calculation_revision_id,
        certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
        verification_repositories=build_test_verification_repository_bundle(),
        actor="operator-test",
        workflow_profile=TaxpayerProfile(tax_id="X0001500M", iva_regime=IVARegime("GENERAL")),
        operator_scope_ports=build_operator_scope_ports(),
        operation=work.operation,
    )


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_each_stated_quarter_figure_is_written_with_its_amount_and_box(
    tmp_path: Path, language: OutputLanguage
) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=_horizon(), period_code="3T") as work,
    ):
        _state(work)
        _verify(work)
        unit = work.work_unit
        form = load_modelo_work_form(
            unit.bucket_id,
            unit.modelo,
            unit.filing_year,
            unit.period,
            operation=work.operation,
            work_unit_repository=work.ports.work_unit_repository,
            calculation_repository=work.ports.calculation_repository,
            verification_repository=work.ports.verification_repository,
            admission=work.admit(),
            language=language,
        ).form
        reports = work.ports.verification_repository.load(operation=work.operation)
        disclosure = export_disclosure(
            reports,
            calculation_revision_id=work.require_head().calculation_revision_id,
            language=language,
            operation=work.operation,
        )

    absent = tr(_ABSENT_KEY, locale=language.value)
    stated = [issue.finding for issue in form.issues if issue.finding.message_locale_key == _ATTESTED_KEY]
    # One statement per stated figure and earlier return it stands in for: each quarter carry for both earlier
    # quarters, the previous ejercicio's income for its annual return.
    assert sorted(
        (str(finding.message_facts["source_period"]), str(finding.message_facts["stated_binding"]))
        for finding in stated
    ) == sorted(
        [("0A", _PRIOR_INCOME), *((period, binding) for period in ("1T", "2T") for binding in (_PAID, _PENDING))]
    )
    assert all(
        finding.message_facts["value"] == str(_STATED[str(finding.message_facts["stated_binding"])])
        for finding in stated
    )
    lines = [line.message for line in form_issue_lines(form, language) if _ATTESTED_KEY in line.technical]
    assert len(lines) == len(stated)
    assert disclosure is not None
    disclosed = [item.words for item in disclosure.limitations if item.message_locale_key == _ATTESTED_KEY]
    assert len(disclosed) == len(stated)
    for words in (*lines, *disclosed):
        assert absent not in words
        assert "%{" not in words
        # The amount stated is written with the language's marks.
        assert any(digits in re.sub(r"\D", "", words) for digits in ("123456", "789", "15000"))
    # The instalments already paid fill casilla 05 (Modelo 130 instructions); the disclosure names it by number.
    assert sum(f"[{_PAID_BOX}]" in words for words in disclosed) == 2
