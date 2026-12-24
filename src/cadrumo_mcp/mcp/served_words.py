"""The sentences the MCP service words for its client, each a catalogue key rendered in one explicit language.

A tool's title, description and argument descriptions, and every remedy,
notice and refusal message a reply carries, are keyed under ``mcp.`` and
rendered in the language the connection serves: the admitted profile's output
language once a session is held, the settings default before. Tool names,
argument names, codes and other wire tokens stay untranslated and reach a
sentence only as placeholder values.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from cadrumo.core.i18n.render import tr

NOTICE_KEY_PREFIX: Final = "mcp.notice."
"""The catalogue namespace of every notice: :class:`McpNotice` values name its members."""


class McpNotice(StrEnum):
    """A sentence a reply carries beside its document: a remedy, an instruction, a detail or a refusal message."""

    SIGN_IN_REMEDY = "sign_in_remedy"
    KEYCHAIN_REMEDY = "keychain_remedy"
    PERSON_ACT_REMEDY = "person_act_remedy"
    OWN_PROFILE_CALENDAR_REMEDY = "own_profile_calendar_remedy"
    PRIVILEGE_EXPANSION_REMEDY = "privilege_expansion_remedy"
    AEAT_ACCESS_SETUP_REMEDY = "aeat_access_setup_remedy"
    AEAT_SIGN_IN_REMEDY = "aeat_sign_in_remedy"
    PROFILE_CHANGED_REMEDY = "profile_changed_remedy"
    UNRESOLVED_OPERATION = "unresolved_operation"
    UNRESOLVED_REQUEST = "unresolved_request"
    UNRESOLVED_UNIDENTIFIED = "unresolved_unidentified"
    UNSETTLED_STEPS = "unsettled_steps"
    SETTLING = "settling"
    OUTSIDE_APPROVAL_WAITING = "outside_approval_waiting"
    EFFECT_UNKNOWN = "effect_unknown"
    SESSION_PROFILE_NOTE = "session_profile_note"
    FAULTS_COVER = "faults_cover"
    RESULT_KEPT_BRIEFLY = "result_kept_briefly"
    RESULT_NO_LONGER_HELD = "result_no_longer_held"
    BRIEF_VIEW = "brief_view"
    BRIEF_VIEW_AUTOMATIC = "brief_view_automatic"
    BRIEF_VIEW_MORE_PAGES = "brief_view_more_pages"
    BRIEF_VIEW_LAST_PAGE = "brief_view_last_page"
    BRIEF_VIEW_INVOICES = "brief_view_invoices"
    BRIEF_VIEW_NOT_OFFERED = "brief_view_not_offered"
    FIELD_REQUIRED = "field_required"
    FIELD_UNKNOWN = "field_unknown"
    FIELD_NOT_TEXT = "field_not_text"
    FIELD_NOT_OBJECT = "field_not_object"
    FIELD_NOT_BOOLEAN = "field_not_boolean"
    FIELD_NOT_TEXT_LIST = "field_not_text_list"
    FIELD_NOT_A_CHOICE = "field_not_a_choice"
    FIELD_OUT_OF_RANGE = "field_out_of_range"
    FIELD_BELOW_MINIMUM = "field_below_minimum"
    REFUSAL_RECOVERED_BY = "refusal_recovered_by"
    DEFINITION_ID_NAMES_OPERATION = "definition_id_names_operation"
    SUBJECT_PAYLOAD_MISSING = "subject_payload_missing"
    SUBJECT_REF_REQUIRED = "subject_ref_required"
    SUBJECT_REF_MISMATCH = "subject_ref_mismatch"
    TYPED_INPUT_SUBJECT_REQUIRED = "typed_input_subject_required"
    TYPED_INPUT_IDEMPOTENCY_REFUSED = "typed_input_idempotency_refused"
    IDEMPOTENCY_KEY_SPENT = "idempotency_key_spent"
    IDEMPOTENCY_KEY_SPENT_UNREADABLE = "idempotency_key_spent_unreadable"
    SUBJECT_PROFILE = "subject_profile"
    SUBJECT_FIXED = "subject_fixed"
    SUBJECT_PAYLOAD_FIELD = "subject_payload_field"
    SUBJECT_PAYLOAD_FIELD_OR_PROFILE = "subject_payload_field_or_profile"
    SUBJECT_STORED_WORK_UNIT = "subject_stored_work_unit"
    CASILLAS_DETAIL = "casillas_detail"
    FORMULAS_DETAIL = "formulas_detail"
    SUPPORT_DETAIL = "support_detail"
    EXPRESSION_DETAIL = "expression_detail"
    VERBATIM_TEXT_DETAIL = "verbatim_text_detail"
    MODELO_NOT_IN_SUPPORT = "modelo_not_in_support"
    CURSOR_PAST_END = "cursor_past_end"
    CURSOR_FORMULA_ONLY = "cursor_formula_only"
    CURSOR_CITATION_ONLY = "cursor_citation_only"


def notice(which: McpNotice, language: str, **values: object) -> str:
    """Render one notice in ``language``, its tokens and numbers filled in from ``values``."""
    return tr(f"{NOTICE_KEY_PREFIX}{which.value}", locale=language, **values)


def tool_word_key(tool: str, part: str) -> str:
    """The catalogue key of one tool's ``title`` or ``description``."""
    return f"mcp.tool.{tool}.{part}"


def argument_description_key(tool: str, path: str) -> str:
    """The catalogue key of the description of one argument, named by its dotted path in the tool's schema."""
    return f"mcp.tool.{tool}.argument.{path}.description"


def tool_word(key: str, language: str, **values: object) -> str:
    """Render one tool word in ``language``."""
    return tr(key, locale=language, **values)
