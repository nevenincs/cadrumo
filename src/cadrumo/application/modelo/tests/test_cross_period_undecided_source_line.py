"""A blocker that waits on a profile detail opens that detail.

When the profile leaves undecided whether an earlier modelo applies, the
cross-period blocker names the profile detail that decides it; its line on the
form names it by the profile's own label and offers the door to that field.
"""

from __future__ import annotations

import pytest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
    VerificationCompletenessStatus,
)
from ....domain.user_profile.labels import profile_field_label_key
from ..work_form_findings import ModeloFormIssue
from ..work_form_issue_lines import form_issue_lines
from .work_form_fixture import built_form

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_UNDECIDED_KEY = "application.modelo.findings.cross_period_dependency_source_applicability_undecided"
_PATHS = ("irpf.art109_activity_income_withholding_ge_70pct", "irpf.estimation_regime")


@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_the_line_names_the_detail_and_opens_it(
    operation: PinnedAuthorityOperation, path: str, language: OutputLanguage
) -> None:
    year = filing_year_envelope().horizon
    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key=_UNDECIDED_KEY,
        message_facts={
            "source_modelo": "130",
            "source_filing_year": year,
            "source_period": "1T",
            "profile_fields": path,
        },
        legal_refs=("rd-439-2007:art-110",),
    )
    form = built_form(operation, "100", year, "0A").model_copy(
        update={
            "verification": VerificationCompletenessStatus.BLOCKED,
            "issues": (ModeloFormIssue(finding=finding),),
        }
    )

    (line,) = form_issue_lines(form, language)

    section, _, field = path.partition(".")
    label = tr(profile_field_label_key(section, field), locale=language.value)
    assert label in line.message
    assert path not in line.message
    assert line.profile_step is not None
    assert line.profile_step.path == path
    assert label in line.profile_step.words


def test_a_line_without_a_detail_offers_no_profile_door(operation: PinnedAuthorityOperation) -> None:
    year = filing_year_envelope().horizon
    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key="application.modelo.findings.cross_period_dependency_unclean",
        message_facts={"source_modelo": "130", "source_filing_year": year, "source_period": "1T"},
        legal_refs=("rd-439-2007:art-110",),
    )
    form = built_form(operation, "100", year, "0A").model_copy(
        update={
            "verification": VerificationCompletenessStatus.BLOCKED,
            "issues": (ModeloFormIssue(finding=finding),),
        }
    )

    (line,) = form_issue_lines(form, OutputLanguage.EN)

    assert line.profile_step is None
