"""Registry-prepared setup questions for tax sections."""

from __future__ import annotations

from ...core.i18n.translatable import Translatable as tr
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.irpf_income_categories import irpf_income_category_actividad_economica_token
from ...domain.deadlines.profiles import (
    FILING_CADENCE_LARGE_COMPANY_PATH,
    HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH,
    filing_cadence_profile_required_paths,
)
from ...domain.user_profile.setup_answers import ART109_COVERAGE_PROFILE_PATH
from .imputation_election import (
    ACCOUNTING_PROFILE_PATH,
    ACCOUNTING_QUESTION_ID,
    ART109_QUESTION_ID,
    ART109_YEAR_QUESTION_ID,
    CRITERION_PROFILE_PATH,
    CRITERION_QUESTION_ID,
    YEAR_QUESTION_ID,
)
from .models import WizardChoice, WizardCondition, WizardQuestion, WizardSection, WizardVisibility, WizardWidget
from .setup_questions import confirmation_question


def build_iva_section(
    _iva_block_claimed: WizardVisibility,
    _iva_regime_visible: WizardVisibility,
    _m303_regime_composition_owed: WizardVisibility,
    wizard_iva_choices: tuple[WizardChoice, ...],
    wizard_m303_regime_composition_choices: tuple[WizardChoice, ...],
) -> WizardSection:
    """Build the iva section under the caller's prepared choices."""
    return WizardSection(
        id="iva",
        title=tr("wizard.setup.iva.title"),
        questions=(
            WizardQuestion(
                id="iva-regime",
                profile_key="iva.regime",
                widget=WizardWidget.SELECT,
                prompt=tr("wizard.setup.profile.iva-regime.prompt"),
                choices=wizard_iva_choices,
                required=False,
                visible_when=_iva_regime_visible,
                answer_type=str,
            ),
            WizardQuestion(
                id="iva-m303-regime-composition",
                profile_key="iva.m303_regime_composition",
                widget=WizardWidget.SELECT,
                prompt=tr("wizard.setup.iva.m303-regime-composition.prompt"),
                choices=wizard_m303_regime_composition_choices,
                required=True,
                visible_when=_m303_regime_composition_owed,
                answer_type=str,
            ),
            confirmation_question(
                "iva-roi-enrolled",
                "iva.roi_enrolled",
                suffix="iva",
                default=None,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-oss-enrolled",
                "iva.oss_enrolled",
                suffix="iva",
                default=None,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-distance-sales-art-73-threshold-exceeded",
                "iva.distance_sales_art_73_threshold_exceeded",
                suffix="iva",
                default=None,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-distance-sales-art-73-destination-option",
                "iva.distance_sales_art_73_destination_option",
                suffix="iva",
                default=None,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-group-member-enrolled",
                "iva.group_member_enrolled",
                suffix="iva",
                default=None,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-group-dominant-entity-enrolled",
                "iva.group_dominant_entity_enrolled",
                suffix="iva",
                default=None,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-sii-enrolled",
                "iva.sii_enrolled",
                suffix="iva",
                default=None,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-redeme-enrolled",
                "iva.redeme_enrolled",
                suffix="iva",
                default=None,
                required=True,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-intracommunity-operations-exceed-50000-eur",
                "iva.intracommunity_operations_exceed_50000_eur",
                suffix="iva",
                default=None,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-cash-accounting-regime-enrolled",
                "iva.cash_accounting_regime_enrolled",
                suffix="iva",
                default=None,
                required=True,
                visible_when=_iva_block_claimed,
            ),
            confirmation_question(
                "iva-voluntary-sii-enrolled",
                "iva.voluntary_sii_enrolled",
                suffix="iva",
                default=None,
                required=True,
                visible_when=_iva_block_claimed,
            ),
        ),
    )


def build_enrollment_section() -> WizardSection:
    """Build the enrollment section under the caller's prepared choices."""
    return WizardSection(
        id="enrollment",
        title=tr("wizard.setup.enrollment.title"),
        questions=(
            confirmation_question(
                "enrollment-public-administration-budget-gt-6000000",
                "censo.public_administration_budget_gt_6000000",
                suffix="enrollment",
            ),
        ),
    )


def _obligations_withholding_questions(
    iva_block_claimed: WizardVisibility,
    wizard_irpf_estimation_regime_choices: tuple[WizardChoice, ...],
    *,
    authority: GovernedFactSource,
) -> tuple[WizardQuestion, ...]:
    """Build the withholding and estimation-regime questions of the obligations section."""
    payer_questions = (
        # The withholding payer facts gate Modelos 111, 115, 117, 123, 126,
        # 128, 130, 180, 187, 188, 190, 193, 194, 216, 296 and 349, so they
        # carry no default: an unanswered question stays absent and reads as
        # undeclared rather than as a "no".
        confirmation_question("has-employees", "withholding.has_employees", suffix="obligations", default=None),
        confirmation_question(
            "pays-professionals-with-retencion",
            "withholding.pays_professionals_with_retencion",
            suffix="obligations",
            default=None,
        ),
        confirmation_question(
            ART109_QUESTION_ID,
            ART109_COVERAGE_PROFILE_PATH,
            suffix="obligations",
            default=None,
        ),
        WizardQuestion(
            id=ART109_YEAR_QUESTION_ID,
            widget=WizardWidget.TEXT,
            prompt=tr("wizard.setup.obligations.art109-activity-income-withholding-year.prompt"),
            help=tr("wizard.setup.obligations.art109-activity-income-withholding-year.help"),
            required=False,
            visible_when=WizardVisibility(
                any_of=tuple(
                    WizardCondition(question_id=ART109_QUESTION_ID, equals=token) for token in ("true", "false")
                )
            ),
            answer_type=str,
        ),
        confirmation_question(
            "pays-rent-with-retencion",
            "withholding.pays_rent_with_retencion",
            suffix="obligations",
            default=None,
        ),
        confirmation_question(
            "pays-capital-income-with-retencion",
            "withholding.pays_capital_income_with_retencion",
            suffix="obligations",
            default=None,
        ),
        confirmation_question(
            "pays-non-resident-income-with-retencion",
            "withholding.pays_non_resident_income_with_retencion",
            suffix="obligations",
            default=None,
        ),
    )
    return (
        *payer_questions,
        # After every fact that can owe it, so its gate reads answers given.
        _large_company_question(iva_block_claimed, payer_questions),
        _hydrocarbon_deposit_question(),
        WizardQuestion(
            id="modelo-111-no-retenciones-periods",
            profile_key="withholding.modelo_111_no_retenciones_periods",
            widget=WizardWidget.TEXT,
            prompt=tr("wizard.setup.obligations.modelo-111-no-retenciones-periods.prompt"),
            help=tr("wizard.setup.obligations.modelo-111-no-retenciones-periods.help"),
            required=False,
            answer_type=str,
        ),
        WizardQuestion(
            id="modelo-115-no-relevant-payment-periods",
            profile_key="withholding.modelo_115_no_relevant_payment_periods",
            widget=WizardWidget.TEXT,
            prompt=tr("wizard.setup.obligations.modelo-115-no-relevant-payment-periods.prompt"),
            help=tr("wizard.setup.obligations.modelo-115-no-relevant-payment-periods.help"),
            required=False,
            answer_type=str,
        ),
        WizardQuestion(
            id="irpf-estimation-regime",
            profile_key="irpf.estimation_regime",
            widget=WizardWidget.SELECT,
            prompt=tr("wizard.setup.obligations.irpf-estimation-regime.prompt"),
            help=tr("wizard.setup.obligations.irpf-estimation-regime.help"),
            choices=wizard_irpf_estimation_regime_choices,
            # Owed by a natural person with economic activity (LIRPF art.
            # 16.2), the only taxpayer the income categories are asked of.
            required=True,
            visible_when=WizardVisibility(
                any_of=(
                    WizardCondition(
                        question_id="irpf-income-categories",
                        contains=irpf_income_category_actividad_economica_token(authority=authority).value,
                    ),
                ),
            ),
            answer_type=str,
        ),
    )


def _large_company_question(
    iva_block_claimed: WizardVisibility,
    payer_questions: tuple[WizardQuestion, ...],
) -> WizardQuestion:
    """Ask the large-company condition exactly where completeness owes it.

    The condition decides the filing cadence of Modelos 111, 115, 123, 216
    and 303, so the completeness definition owes it once the IVA block is
    claimed or a payer fact is stated yes. Each payer question is probed
    against that definition rather than listed here. It carries no default:
    an unanswered question stays absent and reads as undeclared, not "no".
    """
    owing_payers = tuple(
        WizardCondition(question_id=question.id, equals="true")
        for question in payer_questions
        if question.widget is WizardWidget.CONFIRM
        and question.profile_key is not None
        and FILING_CADENCE_LARGE_COMPANY_PATH in filing_cadence_profile_required_paths({question.profile_key: True})
    )
    return confirmation_question(
        "enrollment-large-company",
        FILING_CADENCE_LARGE_COMPANY_PATH,
        suffix="enrollment",
        default=None,
        required=True,
        visible_when=WizardVisibility(any_of=(*iva_block_claimed.any_of, *owing_payers)),
    )


def _hydrocarbon_deposit_question() -> WizardQuestion:
    """Ask the hydrocarbon deposit deduction entitlement only of a monthly Modelo 303 filer.

    The Modelo 303 design asks it in the monthly periods from 02 on and prints
    0 in every quarterly period, so only a filer stating REDEME enrolment or
    the large-company condition owes it. It follows both questions so its
    gate reads answers already given.
    """
    return confirmation_question(
        "iva-hydrocarbon-deposit-advance-payment-deduction-entitled",
        HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH,
        suffix="iva",
        default=None,
        required=True,
        visible_when=WizardVisibility(
            any_of=(
                WizardCondition(question_id="iva-redeme-enrolled", equals="true"),
                WizardCondition(question_id="enrollment-large-company", equals="true"),
            ),
        ),
    )


def build_obligations_section(
    _iva_block_claimed: WizardVisibility,
    _impatriado_regime: WizardCondition,
    _natural_person: WizardCondition,
    _premio_loteria_declared: WizardCondition,
    wizard_irpf_estimation_regime_choices: tuple[WizardChoice, ...],
    wizard_irpf_special_regime_choices: tuple[WizardChoice, ...],
    wizard_imputation_criterion_choices: tuple[WizardChoice, ...],
    _imputation_criterion_answered: WizardVisibility,
    _imputation_cash_criterion: WizardCondition,
    *,
    authority: GovernedFactSource,
) -> WizardSection:
    """Build the obligations section under the caller's prepared choices."""
    return WizardSection(
        id="obligations",
        title=tr("wizard.setup.obligations.title"),
        questions=(
            *_obligations_withholding_questions(
                _iva_block_claimed, wizard_irpf_estimation_regime_choices, authority=authority
            ),
            # No default on the three election questions: an unanswered criterion stays
            # absent, so the profile never states an election the taxpayer did not make.
            # The calculation then applies accrual as the legal rule (RIRPF art. 7.1).
            WizardQuestion(
                id=CRITERION_QUESTION_ID,
                profile_key=CRITERION_PROFILE_PATH,
                widget=WizardWidget.SELECT,
                prompt=tr("wizard.setup.obligations.irpf-activity-income-imputation-criterion.prompt"),
                help=tr("wizard.setup.obligations.irpf-activity-income-imputation-criterion.help"),
                choices=wizard_imputation_criterion_choices,
                required=False,
                answer_type=str,
            ),
            WizardQuestion(
                id=YEAR_QUESTION_ID,
                widget=WizardWidget.TEXT,
                prompt=tr("wizard.setup.obligations.irpf-activity-income-imputation-year.prompt"),
                help=tr("wizard.setup.obligations.irpf-activity-income-imputation-year.help"),
                required=False,
                visible_when=_imputation_criterion_answered,
                answer_type=str,
            ),
            confirmation_question(
                ACCOUNTING_QUESTION_ID,
                ACCOUNTING_PROFILE_PATH,
                suffix="obligations",
                default=None,
                visible_when=_imputation_cash_criterion,
            ),
            WizardQuestion(
                id="irpf-special-regime",
                profile_key="irpf.special_regime",
                widget=WizardWidget.SELECT,
                prompt=tr("wizard.setup.obligations.irpf-special-regime.prompt"),
                help=tr("wizard.setup.obligations.irpf-special-regime.help"),
                choices=wizard_irpf_special_regime_choices,
                required=False,
                visible_when=_natural_person,
                answer_type=str,
            ),
            WizardQuestion(
                id="irpf-special-regime-start-date",
                profile_key="irpf.special_regime_start_date",
                widget=WizardWidget.TEXT,
                prompt=tr("wizard.setup.obligations.irpf-special-regime-start-date.prompt"),
                help=tr("wizard.setup.obligations.irpf-special-regime-start-date.help"),
                required=False,
                visible_when=_impatriado_regime,
                answer_type=str,
            ),
            # Payer-fact questions carry no default: an unanswered question
            # stays absent, so it reads as undeclared rather than as a "no".
            confirmation_question(
                "does-intracomunitario",
                "iva.does_intracomunitario",
                suffix="obligations",
                default=None,
            ),
            confirmation_question(
                "third-party-transactions-above-347-threshold",
                "obligations.third_party_transactions_above_347_threshold",
                suffix="obligations",
                default=None,
            ),
            confirmation_question(
                "bienes-extranjero-above-threshold",
                "obligations.bienes_extranjero_above_threshold",
                suffix="obligations",
                default=None,
            ),
            confirmation_question(
                "monedas-virtuales-extranjero-above-threshold",
                "obligations.monedas_virtuales_extranjero_above_threshold",
                suffix="obligations",
                default=None,
            ),
            confirmation_question(
                "patrimonio-declaration-threshold-met",
                "obligations.patrimonio_declaration_threshold_met",
                suffix="obligations",
                default=None,
                visible_when=_natural_person,
            ),
            confirmation_question(
                "premio-loteria-gravamen-especial-sin-retencion",
                "obligations.premio_loteria_gravamen_especial_sin_retencion",
                suffix="obligations",
                default=None,
                visible_when=_natural_person,
            ),
            WizardQuestion(
                id="premio-loteria-gravamen-especial-trimestres",
                profile_key="obligations.premio_loteria_gravamen_especial_trimestres",
                widget=WizardWidget.TEXT,
                prompt=tr("wizard.setup.obligations.premio-loteria-gravamen-especial-trimestres.prompt"),
                help=tr("wizard.setup.obligations.premio-loteria-gravamen-especial-trimestres.help"),
                required=False,
                visible_when=_premio_loteria_declared,
                answer_type=str,
            ),
        ),
    )
