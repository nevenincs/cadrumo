"""Redaction-rule registry and the :func:`redact` helper family.

The :class:`core.classification.policies.RedactionRule` shape lives in
:mod:`core.classification` so the :class:`SensitivityClass` policy
table can reference rule names without a circular import. This module ships:

* a small in-memory registry of default
  :class:`core.classification.policies.RedactionRule` instances keyed by
  name (NIF, URL, OAuth bearer token, opaque bearer token);
* :func:`redact`, the flat-string helper that applies a tuple of
  rules in declared order;
* :func:`redact_structured`, the recursive variant that walks dict /
  list / tuple containers and redacts every string leaf in place;
* :func:`redact_for_log`, the convenience wrapper for log lines and
  exception messages;
* :func:`redact_for_cli_output` and
  :func:`redact_structured_for_cli_output`, the public CLI success-output
  profile for rendered text and JSON-shaped payloads;
* :func:`default_rules_for` and :func:`default_rules_for_class`, the
  resolvers that turn rule names stored on a
  :class:`core.classification.policies.ClassificationPolicy` into the
  underlying :class:`core.classification.policies.RedactionRule`
  instances.

The redaction strategies, defined in
:class:`core.classification.policies.RedactionStrategy`, are:

``SHA256_PREFIX``
    Replace the matched span with ``sha256:<first-8-hex>`` of its
    SHA-256 digest. Used for the personal identity shapes (NIF / NIE),
    which are matched on shape alone.

``SHA256_PREFIX_IF_IDENTITY``
    As ``SHA256_PREFIX``, but only when the matched span is a real Spanish
    tax identity. Used for the CIF shape, whose letter-led form collides with
    ordinary document references; the control character, checked by the
    host-bound admission gate, is what tells the two apart.

``SHA256_PREFIX_IF_IBAN``
    As ``SHA256_PREFIX``, but only when the matched span passes the ISO
    13616 mod-97 check. Used for bank accounts, by an operator decision
    that deliberately reaches past this module's stated tax-identity
    must-handle list. A BOE citation is the standing negative control: it
    must keep passing through untouched, and a pattern that starts eating
    one is too wide.

``HOST_ONLY``
    For URL-shaped values, retain only ``<scheme>://<host>``;
    everything else (path, query, fragment) is dropped.

``FINGERPRINT``
    Bearer- / token-shaped values rewrite to
    ``token:sha256:<first-8-hex>``.

``ELLIPSIS``
    Replace the matched span with three ASCII full stops.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Hashable, Mapping
from functools import cache, lru_cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, cast, overload
from urllib.parse import urlparse

from ..hashing import sha256_hex
from ..iban import IBAN_SHAPE_RE, iban_mod_97, normalise_iban
from ..type_guards import is_object_dict, is_object_list, is_object_tuple
from . import patterns
from .tax_identity_admission import tax_identity_admission

if TYPE_CHECKING:
    from ..classification.policies import ClassificationPolicy, RedactionRule, SensitivityClass

# The classification policies are pydantic records. Every process imports this
# module through its logging filters before it has parsed a command, so the
# policy table and the rule registry built from it load on the first redaction
# that consults them, not with the import.

ALWAYS_REDACT_KEY_TERMS: frozenset[str] = frozenset(
    {
        "authorization",
        "bearer",
        "certificate",
        "cookie",
        "credential",
        "nie",
        "nif",
        "passphrase",
        "password",
        "pkcs12",
        "secret",
        "statement_reference",
        "tax_id",
        "token",
    },
)
"""Key-name fragments every key-name redaction predicate in this tree must treat
as sensitive, regardless of the domain the predicate otherwise scopes to.

This module owns the SHAPE-based redaction rules (:func:`redact_for_log`,
:func:`default_rules_for_class`); it also owns this minimal NAME-based base
because a key-name predicate is a second, complementary layer over shape-based
redaction wherever one exists (see :mod:`cadrumo.core.logging`,
:mod:`cadrumo.application.live.remote_state_outcomes` and
:mod:`cadrumo.application.user_profile`), and a base that lives in only one of
those consuming sites is a base only until someone edits the other one.

``password`` sits here rather than in any one consumer because it is a generic
credential name with no domain scope. It was previously declared by the profile
overview alone, so the two other predicates — which redact a NIF, a bearer token
and a PKCS#12 blob — did not treat a key named ``password`` as sensitive at all.
That asymmetry is the exact failure the paragraph below describes, and it
survived because nothing enumerated the third consumer.

``statement_reference`` is the reference a bank statement printed for a
movement. It is private banking data that lives only in the encrypted
transaction payload, so no log line, error context or failure record names it.

Each consuming predicate composes its own set as ``ALWAYS_REDACT_KEY_TERMS |
{domain-specific-additions}`` — never redeclares an overlapping term
independently. A term wrongly added here costs an extra scrubbed log line; a
term silently missing from one composing site can leak a NIF the other site
already knew to redact.
"""

CLI_PROFILE_ID_PLACEHOLDER = "<profile-id>"
CLI_BUCKET_ID_PLACEHOLDER = "<bucket-id>"
CLI_OBJECT_KEY_PLACEHOLDER = "<object-key>"


def _sha256_prefix(value: str) -> str:
    digest = sha256_hex(value.encode("utf-8"))
    return f"{patterns.HASH_PLACEHOLDER_PREFIX}{digest[: patterns.HASH_PLACEHOLDER_HEX_LENGTH]}"


def _fingerprint(value: str) -> str:
    return f"{patterns.FINGERPRINT_LABEL}{_sha256_prefix(value)}"


def carries_redaction_placeholder(value: object) -> bool:
    """Return whether *value* contains a hashing strategy's placeholder anywhere.

    Walks the same JSON shapes :func:`redact_structured` walks -- strings,
    dict keys and values, list and tuple elements -- and answers whether any
    string holds the ``sha256:<hex>`` form the ``SHA256_PREFIX`` family and
    ``FINGERPRINT`` write (the latter is ``token:`` in front of the former).

    It exists for payloads that must never have been redacted because they
    stand in for a live value: a replayed placeholder is not the value it
    replaced, and a consumer that treats it as one reads a hash as a tax
    identifier. Re-applying the rules cannot answer this question, because a
    placeholder is not itself shaped like anything a rule matches.
    """
    if isinstance(value, str):
        return patterns.HASH_PLACEHOLDER_RE.search(value) is not None
    if is_object_dict(value):
        return any(
            carries_redaction_placeholder(key) or carries_redaction_placeholder(item) for key, item in value.items()
        )
    if is_object_list(value) or is_object_tuple(value):
        return any(carries_redaction_placeholder(item) for item in value)
    return False


def _host_only(value: str) -> str:
    from ..authentication_links import aeat_authentication_url

    # This exact bundled entry point contains no identity or session material.
    # Any added parameter, fragment, or different path still gets redacted.
    if value == aeat_authentication_url():
        return value
    parsed = urlparse(value)
    if not (parsed.hostname is not None and parsed.hostname):
        return "https://[redacted]"
    scheme = parsed.scheme or "https"
    return f"{scheme}://{parsed.hostname}"


@cache
def _default_rules() -> Mapping[str, RedactionRule]:
    """Return the frozen registry of named redaction rules."""
    from ..classification.policies import RedactionRule, RedactionStrategy

    return MappingProxyType(
        {
            "nif-hash": RedactionRule(
                name="nif-hash",
                pattern=patterns.NIF_PATTERN,
                strategy=RedactionStrategy.SHA256_PREFIX,
            ),
            "nif-separated-hash": RedactionRule(
                name="nif-separated-hash",
                pattern=patterns.SEPARATED_NIF_PATTERN,
                strategy=RedactionStrategy.SHA256_PREFIX_IF_IDENTITY,
            ),
            "cif-hash": RedactionRule(
                name="cif-hash",
                pattern=patterns.CIF_PATTERN,
                strategy=RedactionStrategy.SHA256_PREFIX_IF_IDENTITY,
            ),
            "nif-iva-hash": RedactionRule(
                name="nif-iva-hash",
                pattern=patterns.NIF_IVA_PATTERN,
                strategy=RedactionStrategy.SHA256_PREFIX_IF_NIF_IVA,
            ),
            "iban-hash": RedactionRule(
                name="iban-hash",
                pattern=patterns.IBAN_PATTERN,
                strategy=RedactionStrategy.SHA256_PREFIX_IF_IBAN,
            ),
            "url-host-only": RedactionRule(
                name="url-host-only",
                pattern=patterns.URL_PATTERN,
                strategy=RedactionStrategy.HOST_ONLY,
            ),
            "token-fingerprint": RedactionRule(
                name="token-fingerprint",
                pattern=patterns.BEARER_PATTERN,
                strategy=RedactionStrategy.FINGERPRINT,
            ),
            "bearer-token-fingerprint": RedactionRule(
                name="bearer-token-fingerprint",
                pattern=patterns.OPAQUE_BEARER_PATTERN,
                strategy=RedactionStrategy.FINGERPRINT,
            ),
        },
    )


def default_rules_for(policy: ClassificationPolicy) -> tuple[RedactionRule, ...]:
    """Resolve the rule references on a policy to concrete rule instances.

    A name the registry cannot resolve is REFUSED, not skipped. Skipping
    was the previous behaviour and it made this fail open: a typo in a
    policy's rule tuple dropped that arm of the policy, and the only
    evidence was sensitive data arriving unredacted somewhere nobody was
    looking. A confidentiality boundary has to fail the other way, so an
    unresolvable name now stops the caller instead of quietly narrowing
    what gets redacted.

    The skip was documented as deliberate — room for per-domain policies
    to name custom rules registered by other modules. That extension
    point has no user and no mechanism: every policy is built in the
    default table in :mod:`core.classification`, this function's only
    caller is :func:`default_rules_for_class`, and the registry is a
    frozen mapping with nothing to register through. It was therefore
    paying a fail-open confidentiality risk for a flexibility nothing
    used. Should per-domain rules ever be wanted, they need a real
    registration path, and this refusal is what would make its absence
    obvious rather than silent.

    Args:
        policy: A :class:`core.classification.policies.ClassificationPolicy`
            whose ``redaction_rules`` field carries rule names.

    Returns:
        A tuple of :class:`core.classification.policies.RedactionRule`
        instances in the order they were declared on the policy.

    Raises:
        RedactionError: If the policy names a rule the registry does not
            declare.
    """
    from ..errors.hierarchy import RedactionError

    rules = _default_rules()
    unresolvable = [name for name in policy.redaction_rules if name not in rules]
    if unresolvable:
        known = ", ".join(sorted(rules))
        raise RedactionError(
            f"policy for {policy.sensitivity.value!r} names redaction rule(s) that do not exist: "
            f"{', '.join(repr(name) for name in unresolvable)}; declared rules are: {known}"
        )
    return tuple(rules[name] for name in policy.redaction_rules)


@cache
def default_rules_for_class(sensitivity: SensitivityClass) -> tuple[RedactionRule, ...]:
    """Resolve the default rule set for a sensitivity class.

    Convenience wrapper that goes through
    ``cadrumo.core.classification._default_policy_for`` and then
    :func:`default_rules_for` so callers do not need to know about
    the policy table.

    Args:
        sensitivity: The
            :class:`core.classification.policies.SensitivityClass` whose
            default rules should apply.

    Returns:
        Ordered tuple of rules for that class. Cached per class: the policy
        table and the rule registry are both frozen mappings of frozen
        records, and every redacted string resolved this afresh.
    """
    from ..classification.policies import default_policy_for

    return default_rules_for(default_policy_for(sensitivity))


@cache
def _compiled_rule_pattern(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.MULTILINE)


#: An ISO-8601 instant, matched whole. The fractional-second form is what
#: ``model_dump(mode="json")`` writes, and it collides with the identity
#: shapes: the seconds and microseconds of ``...T09:32:12.345678Z`` are seven
#: digits with separators and a trailing letter, which is a NIF, and
#: ``12345678Z`` even carries a valid check character -- so validating the
#: match cannot tell the two apart. Only the surrounding span can.
_ISO_INSTANT_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|z|[+-]\d{2}:?\d{2})?",
)


def _timestamp_spans(value: str) -> tuple[tuple[int, int], ...]:
    """Return the spans of ``value`` that are complete ISO-8601 instants."""
    return tuple(match.span() for match in _ISO_INSTANT_RE.finditer(value))


def _uuid_spans(value: str) -> tuple[tuple[int, int], ...]:
    """Return the spans of ``value`` that are complete canonical UUIDs.

    A UUID is an opaque identifier, never a tax identity or an account number,
    but its hex groups satisfy the wide identity scans: ``bf82-490d-a09d``
    reads as a prefixed IVA number, and ``1470176e`` as a NIF. Hashing that
    group left a profile id in an error context that names no profile. Only
    the identity and IBAN arms exempt these spans; a URL or token that merely
    contains a UUID is still redacted whole by its own rule.
    """
    return tuple(match.span() for match in patterns.CLI_UUID_PATTERN.finditer(value))


def _outside_timestamps(
    replace: Callable[[re.Match[str]], str],
    spans: tuple[tuple[int, int], ...],
) -> Callable[[re.Match[str]], str]:
    """Wrap ``replace`` so a match overlapping a timestamp is left alone.

    A timestamp is not a tax identity, an IBAN or a token, so no rule has
    anything to redact inside one. Exempting the span is safe in a way that
    narrowing the identity patterns would not be: the patterns legitimately
    allow ``.`` and ``-`` separators, and an exclusion tight enough to spare a
    microsecond field would also spare a genuine dotted identity.

    Redacting one was not cosmetic. The rewritten stamp no longer parses, so a
    model that re-validates it on the way to storage refuses the whole record.
    """

    def _replace_outside(match: re.Match[str]) -> str:
        start, end = match.span()
        if any(span_start < end and start < span_end for span_start, span_end in spans):
            return match.group(0)
        return replace(match)

    return _replace_outside


def _is_word_character(character: str) -> bool:
    return character.isalnum() or character == "_"


def _nif_iva_span_absorbs_a_word(span: str) -> bool:
    """Report whether a prefixed-number candidate has swallowed a neighbouring word.

    The scan admits a separator between every character, so it joins the words
    around a number into one span, and the joined span still has enough digits
    to pass the structural gate: ``ESB12345674 y`` reads as ``ESB12345674Y``.
    Nothing leaked -- the number is inside the hash -- but the operator's words
    went with it. Refusing is safe because :func:`_gated_sub` then tries the
    shorter reading and the reading one character further in.

    A separator-delimited group of letters only is a word, with one exception:
    the key-character position, directly after a bare two-letter prefix
    (``FR XX 999999999``). And a leading two-letter word is the neighbour, not
    the prefix, whenever what follows it is a prefixed number in its own right
    (``de SE556677889901``); the number is then found by the re-read.
    """
    groups: list[str] = [group for group in re.split(r"[ .\-]", span) if group]
    if len(groups) < 2:
        return False
    bare_prefix = len(groups[0]) == 2 and groups[0].isalpha()
    if _has_absorbed_nif_iva_word(groups, bare_prefix):
        return True
    return _leading_word_is_nif_iva_prefix(groups, bare_prefix)


def _has_absorbed_nif_iva_word(groups: list[str], bare_prefix: bool) -> bool:
    for index, group in enumerate(groups[1:], start=1):
        if _nif_iva_word_group_is_absorbed(index, group, bare_prefix):
            return True
    return False


def _nif_iva_word_group_is_absorbed(index: int, group: str, bare_prefix: bool) -> bool:
    if not group.isalpha():
        return False
    in_key_position = index == 1 and bare_prefix and len(group) <= patterns.NIF_IVA_BODY_MAX_LEADING_LETTERS
    return not in_key_position


def _leading_word_is_nif_iva_prefix(groups: list[str], bare_prefix: bool) -> bool:
    if not bare_prefix:
        return False
    from ..identity.nif_iva import is_nif_iva_structurally_shaped, normalise_nif_iva

    remainder = normalise_nif_iva("".join(groups[1:]))
    return remainder[:2].isalpha() and is_nif_iva_structurally_shaped(remainder)


def _gated_sub(
    pattern: re.Pattern[str],
    value: str,
    protected: tuple[tuple[int, int], ...],
    admit: Callable[[str], str | None],
) -> str:
    """Substitute every span ``admit`` accepts, RE-READING one it refuses.

    Three arms here are deliberately built as a wide scan admitted by a strict
    gate, so that the checksum or the per-State structure decides and the shape
    is only weak evidence. :func:`re.sub` breaks that arrangement: it spends the
    span it matched whether or not the strategy rewrote it. The scan is greedy
    and its separator classes admit characters that also separate WORDS, so a
    match can carry a neighbouring word into the span. The joined span then
    normalises to something no authority recognises, the gate refuses it
    **correctly**, and the identity inside it is already consumed -- no later
    pass reaches it. The gate was never wrong; it was never asked about the
    right string.

    A refusal therefore does not end the span's life here. Candidates are tried
    longest-first from the same start, each required to end where a real token
    ends, and only once every one is refused does the scan advance a single
    character instead of past the whole match -- which lets a start further in
    (``de SE556677889901`` -> ``SE556677889901``) be reached in turn. The gate
    still decides everything; what changed is that it is consulted on every
    plausible reading of the span rather than only the greediest one.

    A span overlapping an ISO-8601 instant keeps the behaviour
    :func:`_outside_timestamps` documents: it is passed over whole, because
    nothing inside a timestamp is an identity and a rewritten stamp no longer
    parses.
    """
    out: list[str] = []
    pos = 0
    length = len(value)
    while pos < length:
        match = pattern.search(value, pos)
        if match is None:
            break
        start, end = match.span()
        if any(span_start < end and start < span_end for span_start, span_end in protected):
            out.append(value[pos:end])
            pos = max(end, start + 1)
            continue
        replacement, stop = _gated_replacement(
            pattern,
            value,
            start=start,
            end=end,
            admit=admit,
        )
        if replacement is None:
            out.append(value[pos : start + 1])
            pos = start + 1
            continue
        out.append(value[pos:start])
        out.append(replacement)
        pos = stop
    out.append(value[pos:])
    return "".join(out)


def _gated_replacement(
    pattern: re.Pattern[str],
    value: str,
    *,
    start: int,
    end: int,
    admit: Callable[[str], str | None],
) -> tuple[str | None, int]:
    """Return the longest token-bounded candidate the authority gate admits."""
    stop = end
    while stop > start:
        # ``endpos`` makes ``\b`` see an end-of-string it does not have, so a
        # candidate may not stop inside a longer opaque token.
        if stop < len(value) and _is_word_character(value[stop]):
            stop -= 1
            continue
        candidate = pattern.match(value, start, stop)
        if candidate is not None and candidate.end() == stop:
            replacement = admit(value[start:stop])
            if replacement is not None:
                return replacement, stop
        stop -= 1
    return None, stop


def _admits_spanish_identity(normalised: str, structurally_shaped: Callable[[object], bool]) -> bool:
    """Ask the host's authority gate, falling back to lexical shape when it cannot answer."""
    if (admission := tax_identity_admission()) is not None:
        admitted = admission.admits_spanish_identity(normalised)
        if admitted is not None:
            return admitted
    return structurally_shaped(normalised)


def apply_one(rule: RedactionRule, value: str) -> str:
    """Apply one redaction rule to a string while protecting timestamps and identifiers."""
    from ..classification.policies import RedactionStrategy

    pattern = _compiled_rule_pattern(rule.pattern)
    protected = _timestamp_spans(value)
    identity_protected = (*protected, *_uuid_spans(value))
    if rule.strategy is RedactionStrategy.ELLIPSIS:
        return _pattern_sub(pattern, value, lambda match: "...", protected)
    if rule.strategy is RedactionStrategy.SHA256_PREFIX:
        return _pattern_sub(pattern, value, lambda match: _sha256_prefix(match.group(0)), identity_protected)
    if rule.strategy is RedactionStrategy.SHA256_PREFIX_IF_IDENTITY:
        return _apply_identity_rule(pattern, value, identity_protected)
    if rule.strategy is RedactionStrategy.SHA256_PREFIX_IF_NIF_IVA:
        return _apply_nif_iva_rule(pattern, value, identity_protected)
    if rule.strategy is RedactionStrategy.SHA256_PREFIX_IF_IBAN:
        return _apply_iban_rule(pattern, value, identity_protected)
    if rule.strategy is RedactionStrategy.HOST_ONLY:
        return _pattern_sub(pattern, value, lambda match: _host_only(match.group(0)), protected)
    if rule.strategy is RedactionStrategy.FINGERPRINT:
        return _pattern_sub(pattern, value, lambda match: _fingerprint(match.group(0)), protected)
    return value  # pragma: no cover - exhaustive enum


def _pattern_sub(
    pattern: re.Pattern[str],
    value: str,
    replace: Callable[[re.Match[str]], str],
    protected: tuple[tuple[int, int], ...],
) -> str:
    return pattern.sub(_outside_timestamps(replace, protected), value)


def _apply_identity_rule(
    pattern: re.Pattern[str],
    value: str,
    protected: tuple[tuple[int, int], ...],
) -> str:
    # Imported here, not at module scope: ``core.identity`` reaches
    # ``core.errors``, which reaches this module — the same cycle the lazy
    # ``..errors`` imports below step around.
    from ..identity.documents import is_identity_structurally_shaped
    from ..identity.nif_iva import normalise_nif_iva

    return _gated_sub(
        pattern,
        value,
        protected,
        lambda span: _identity_replacement(span, normalise_nif_iva, is_identity_structurally_shaped),
    )


def _identity_replacement(
    span: str,
    normalise: Callable[[str], str],
    structurally_shaped: Callable[[object], bool],
) -> str | None:
    # The scan admits dots internally. Use the same normaliser as the
    # same-bearer predicate before consulting the authority-backed gate.
    if not _admits_spanish_identity(normalise(span), structurally_shaped):
        return None
    return _sha256_prefix(span)


def _apply_nif_iva_rule(
    pattern: re.Pattern[str],
    value: str,
    protected: tuple[tuple[int, int], ...],
) -> str:
    # Imported at call time for the identity-arm import-cycle reason above.
    from ..identity.documents import is_identity_structurally_shaped
    from ..identity.nif_iva import is_nif_iva_structurally_shaped, normalise_nif_iva

    return _gated_sub(
        pattern,
        value,
        protected,
        lambda span: _nif_iva_replacement(
            span,
            is_identity_structurally_shaped,
            is_nif_iva_structurally_shaped,
            normalise_nif_iva,
        ),
    )


def _nif_iva_replacement(
    span: str,
    spanish_identity_shape: Callable[[object], bool],
    nif_iva_shape: Callable[[str], bool],
    normalise: Callable[[str], str],
) -> str | None:
    normalised = normalise(span)
    prefix, body = normalised[:2], normalised[2:]
    if _body_has_absorbed_word(body) or _nif_iva_span_absorbs_a_word(span):
        return None
    if prefix == "ES":
        return _spanish_nif_iva_replacement(span, body, spanish_identity_shape)
    return _other_nif_iva_replacement(span, normalised, nif_iva_shape)


def _body_has_absorbed_word(body: str) -> bool:
    # Member-State IVA bodies open with at most two letters. More is a joined
    # ordinary word; the gated scan will re-read the inner token separately.
    leading_letters = len(body) - len(body.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
    return leading_letters >= patterns.NIF_IVA_BODY_MAX_LEADING_LETTERS + 1


def _spanish_nif_iva_replacement(
    span: str,
    body: str,
    structurally_shaped: Callable[[object], bool],
) -> str | None:
    if not _admits_spanish_identity(body, structurally_shaped):
        return None
    return _sha256_prefix(span)


def _other_nif_iva_replacement(
    span: str,
    normalised: str,
    structurally_shaped: Callable[[str], bool],
) -> str | None:
    admission = tax_identity_admission()
    admitted = None if admission is None else admission.admits_nif_iva(normalised)
    if admitted is None:
        admitted = structurally_shaped(normalised)
    return _sha256_prefix(span) if admitted else None


def _apply_iban_rule(
    pattern: re.Pattern[str],
    value: str,
    protected: tuple[tuple[int, int], ...],
) -> str:
    return _gated_sub(pattern, value, protected, _iban_replacement)


def _iban_replacement(span: str) -> str | None:
    canonical = normalise_iban(span)
    if IBAN_SHAPE_RE.match(canonical) and iban_mod_97(canonical) == 1:
        return _sha256_prefix(span)
    return None


def redact(value: str, *, rules: tuple[RedactionRule, ...]) -> str:
    """Apply ``rules`` to a flat string in declared order.

    Args:
        value: The candidate string. Non-string inputs raise
            :exc:`TypeError`; consumers must stringify upstream.
        rules: Ordered tuple of
            :class:`core.classification.policies.RedactionRule` instances.
            Each rule's pattern is compiled with :data:`re.MULTILINE`
            and its strategy is applied to every match.

    Returns:
        The redacted string.

    Raises:
        RedactionError: When ``value`` is not a :class:`str`.
    """
    if not isinstance(value, str):
        from ..errors.hierarchy import RedactionError

        raise RedactionError(f"redact() expects str; got {type(value).__name__}")
    result = value
    for rule in rules:
        # Every strategy rewrites matches only, so a string the pattern does
        # not match comes back unchanged; skipping it avoids scanning the
        # string for timestamp and UUID spans that nothing would consult.
        if _compiled_rule_pattern(rule.pattern).search(result) is None:
            continue
        result = apply_one(rule, result)
    return result


@overload
def redact_structured(value: dict[str, str], *, rules: tuple[RedactionRule, ...]) -> dict[str, str]: ...


@overload
def redact_structured(value: Mapping[str, object], *, rules: tuple[RedactionRule, ...]) -> Mapping[str, object]: ...


@overload
def redact_structured(value: list[str], *, rules: tuple[RedactionRule, ...]) -> list[str]: ...


@overload
def redact_structured(value: object, *, rules: tuple[RedactionRule, ...]) -> object: ...


def redact_structured(value: object, *, rules: tuple[RedactionRule, ...]) -> object:
    """Recursively apply ``rules`` to every string **value** inside a structure.

    Walks dicts, lists, and tuples; redacts every string reached as a
    dict value or a list/tuple element. Non-string non-container values
    pass through unchanged. The container shape is preserved (dict stays
    dict, list stays list, tuple stays tuple). The resulting object is a
    fresh copy at every container level — the input is never mutated.

    Dict KEYS are redacted with the same rules as values. They were not,
    until a measurement found a NIF or IBAN written as a key surviving
    the observability sink in cleartext while the value beside it was
    hashed. Nothing exercised that: no payload model on this path
    declares a ``dict[str, ...]`` field today, so the gap was latent
    rather than live, and one innocently-added field would have opened
    it with nothing to catch the change.

    Redacting keys is safe here because the diagnostic rules HASH rather
    than substitute a fixed placeholder, so two distinct keys stay
    distinct. Where a rule does collapse several inputs onto one
    placeholder, :func:`_unique_mapping_key` suffixes the duplicate
    instead of overwriting it — a redacted log may not silently lose an
    entry to a key collision.

    Sets are still not walked, and that one needs no guard: every
    production caller passes ``model_dump(mode="json")``, which
    serialises a set to a LIST before it ever arrives here, and lists are
    walked. A set only reaches this function from a hand-built mapping,
    which no caller constructs.

    This is the load-bearing primitive for nested audit payloads:
    submission audit events and run-trace records are nested dicts,
    and a flat :func:`redact` call would not reach the NIF nested
    under e.g. ``event["payload"]["taxpayer"]["nif"]``.

    Args:
        value: Any JSON-shaped value: :class:`str`, :class:`int`,
            :class:`float`, :class:`bool`, ``None``, :class:`dict`,
            :class:`list`, :class:`tuple`, or a typed model that has
            been dumped via ``model_dump()`` upstream.
        rules: Ordered tuple of rules.

    Returns:
        A redacted copy of ``value`` with the same nested shape.
    """
    if isinstance(value, str):
        result_str = value
        for rule in rules:
            result_str = apply_one(rule, result_str)
        return result_str
    if is_object_dict(value):
        redacted: dict[object, object] = {}
        for item_key, item_value in value.items():
            redacted_key = redact_structured(item_key, rules=rules) if isinstance(item_key, str) else item_key
            redacted[_unique_mapping_key(redacted_key, redacted)] = redact_structured(item_value, rules=rules)
        return redacted
    if is_object_list(value):
        return [redact_structured(item, rules=rules) for item in value]
    if is_object_tuple(value):
        return tuple(redact_structured(item, rules=rules) for item in value)
    return value


#: Every run of characters a sensitivity-set key name cannot contain, collapsed
#: to the single ``_`` those names separate their words with.
REDACTION_KEY_SEPARATOR_RE = re.compile(r"[^a-z0-9]+")
_REDACTION_KEY_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_REDACTION_KEY_ACRONYM_BOUNDARY_RE = re.compile(r"([A-Z])([A-Z][a-z])")


def normalise_redaction_key(key: object | None) -> str:
    """Fold a payload key to the snake-case token the sensitivity sets are written in.

    Every sensitivity decision in this package and its consumers is a membership
    test against a frozenset of lower-snake-case key names, so the key has to be
    folded to that shape first. ``None`` and a key made entirely of separators
    both fold to ``""``, which matches no name in any of those sets -- the sets
    hold only non-empty tokens -- so the empty answer is "not classified" rather
    than a value a caller must branch on.

    Camel-case and acronym-to-word boundaries are separated before punctuation
    folding, so ``taxId``, ``NIFValue``, and ``profileNIFValue`` reach the same
    keys as their lower-snake-case forms. Folding is :meth:`str.casefold`, not
    :meth:`str.lower`: casefold is the more aggressive of the two, so more
    spellings collapse onto the ASCII token a sensitivity set names. For a
    redaction classifier that direction is the safe one -- it can only make a
    key match a *sensitive* name it would otherwise have missed, never the
    reverse.
    """
    if key is None:
        return ""
    if isinstance(key, str):
        return _normalise_text_redaction_key(key)
    return _normalise_redaction_key_text(str(key))


#: Structured output asks for the same few field names once per value, so the
#: fold is reused; the keys are schema names, not payload values.
@lru_cache(maxsize=4096)
def _normalise_text_redaction_key(key: str) -> str:
    return _normalise_redaction_key_text(key)


def _normalise_redaction_key_text(key: str) -> str:
    acronym_split = _REDACTION_KEY_ACRONYM_BOUNDARY_RE.sub(r"\1_\2", key)
    camel_split = _REDACTION_KEY_CAMEL_BOUNDARY_RE.sub(r"\1_\2", acronym_split)
    return REDACTION_KEY_SEPARATOR_RE.sub("_", camel_split.casefold()).strip("_")


def is_sensitive_redaction_key(
    key: object | None,
    *,
    additional_exact_terms: frozenset[str] = frozenset(),
) -> bool:
    """Return whether a folded key contains a canonical sensitive-key term.

    Longer terms match within composite names, preserving the historical
    credential/token/secret substring coverage. The short ``nif`` and ``nie``
    terms must occupy a complete folded component so ordinary words such as
    ``manifest`` remain useful diagnostic keys. A caller may add a local set of
    already-folded exact names without broadening those terms' matching rules.
    """
    normalised = normalise_redaction_key(key)
    if not normalised:
        return False
    if normalised in additional_exact_terms:
        return True
    components = frozenset(normalised.split("_"))
    return any(
        term in normalised and (len(term) > 3 or "_" in term or term in components) for term in ALWAYS_REDACT_KEY_TERMS
    )


def _is_cli_profile_reference(value: object) -> bool:
    return isinstance(value, str) and patterns.CLI_UUID_PATTERN.fullmatch(value.strip()) is not None


def _cli_placeholder_for_key(
    key: object | None,
    value: object,
    *,
    reveal_identifiers: bool = False,
) -> str | None:
    if value is None or value == "":
        return None
    normalised = normalise_redaction_key(key)
    # The profile/bucket opt-out only un-redacts the opaque profile/bucket
    # identifier surfaces; object keys (which can embed a NIF / period) and
    # every PII / token / URL pass stay redacted unconditionally.
    if not reveal_identifiers:
        if normalised in patterns.CLI_PROFILE_ID_KEYS:
            return CLI_PROFILE_ID_PLACEHOLDER
        if normalised in patterns.CLI_PROFILE_REFERENCE_KEYS and _is_cli_profile_reference(value):
            return CLI_PROFILE_ID_PLACEHOLDER
        if normalised in patterns.CLI_BUCKET_ID_KEYS:
            return CLI_BUCKET_ID_PLACEHOLDER
    if normalised in patterns.CLI_OBJECT_KEY_KEYS:
        return CLI_OBJECT_KEY_PLACEHOLDER
    return None


def _is_revealed_identifier_key(key: object | None, value: object) -> bool:
    """Whether ``key`` is an opaque profile/bucket id the reveal opt-out exposes raw.

    A revealed profile/bucket identifier is an opaque UUID and MUST pass through
    verbatim — running it through the free-text redactor would let the NIF
    pattern hash a UUID hex segment (``1470176e`` reads as 7 digits + letter)
    and corrupt the value the operator opted in to see.
    """
    if value is None or value == "":
        return False
    normalised = normalise_redaction_key(key)
    if normalised in patterns.CLI_PROFILE_ID_KEYS or normalised in patterns.CLI_BUCKET_ID_KEYS:
        return True
    return normalised in patterns.CLI_PROFILE_REFERENCE_KEYS and _is_cli_profile_reference(value)


def _is_cli_tabular_header_line(text: str) -> bool:
    cells = text.split("\t")
    if len(cells) < patterns.CLI_TABULAR_HEADER_MIN_CELLS:
        return False
    return all(patterns.CLI_HEADER_CELL_PATTERN.fullmatch(cell) is not None for cell in cells)


#: Path segments whose CHILD segment is a custody identity: the capsule
#: directories, the keystore's per-profile sidecars, and each owner directory
#: under the custody-hold root. A UUID appearing directly beneath one of these
#: names the operator's profile and is redacted. A UUID anywhere else in a path
#: is the operator's own directory naming -- a scratch root, a temp directory,
#: an export destination -- and survives, because rewriting it hands the
#: operator a path that does not exist.
_CLI_CUSTODY_UUID_PARENTS = frozenset({"buckets", "keystore"})
_CLI_CUSTODY_UUID_GRANDPARENT = "profile-custody-holds"
_CLI_PATH_SEPARATORS = frozenset({"/", "\\"})


def _cli_uuid_is_custody_identity(text: str, start: int, end: int) -> bool:
    """Judge whether one UUID match identifies a profile rather than a directory."""
    before = text[:start]
    if _uuid_match_is_not_a_path_segment(text, before, end):
        # Bare ids and UUID-shaped token prefixes are protected identifiers.
        return True
    segments: list[str] = [segment for segment in re.split(r"[\\/]", before) if segment]
    return _path_segment_is_custody_identity(segments)


def _uuid_match_is_not_a_path_segment(text: str, before: str, end: int) -> bool:
    if not before or before[-1] not in _CLI_PATH_SEPARATORS:
        return True
    # A longer token that merely starts with a UUID shape is left to the
    # remaining passes rather than truncated into a placeholder.
    return end < len(text) and text[end] not in _CLI_PATH_SEPARATORS and not text[end].isspace()


def _path_segment_is_custody_identity(segments: list[str]) -> bool:
    if not segments:
        return True
    if segments[-1].lower() in _CLI_CUSTODY_UUID_PARENTS:
        return True
    return len(segments) >= 2 and segments[-2].lower() == _CLI_CUSTODY_UUID_GRANDPARENT


def _sub_cli_uuids(text: str, replace: Callable[[re.Match[str]], str]) -> str:
    """Apply ``replace`` only to UUID matches that identify a profile."""
    return patterns.CLI_UUID_PATTERN.sub(
        lambda match: (
            replace(match) if _cli_uuid_is_custody_identity(text, match.start(), match.end()) else match.group(0)
        ),
        text,
    )


#: Structured CLI output repeats the same short strings -- field names, enum
#: tokens, currencies, dates -- thousands of times per payload, and every rule
#: here is a pure function of the text and the reveal flag. Longer strings are
#: redacted afresh so a rendered report never sits in the cache.
CLI_STRING_CACHE_MAX_LENGTH = 512
_SHEET_ID_SHORTEST_CHARACTERS: Final = 10
_SHEET_ID_LONGEST_CHARACTERS: Final = 200
# An identifier outside this span is not one Google minted, so its URL keeps no success exemption.
_CLI_GOOGLE_SHEET_URL = re.compile(
    r"https://docs\.google\.com/spreadsheets/d/"
    rf"([A-Za-z0-9_-]{{{_SHEET_ID_SHORTEST_CHARACTERS},{_SHEET_ID_LONGEST_CHARACTERS}}})/edit"
)


def _canonical_google_sheet_id(value: object) -> str | None:
    """Recognize only credential-free native Sheet artifact links for success output."""
    if not isinstance(value, str):
        return None
    matched = _CLI_GOOGLE_SHEET_URL.fullmatch(value)
    identifier = matched.group(1) if matched is not None else None
    return identifier if isinstance(identifier, str) else None


def _redact_cli_string(
    text: str,
    *,
    reveal_identifiers: bool = False,
    public_uuids: frozenset[str] = frozenset(),
) -> str:
    named = frozenset(identifier for identifier in public_uuids if identifier in text)
    if named:
        return redact_cli_string_uncached(text, reveal_identifiers, public_uuids=named)
    if len(text) > CLI_STRING_CACHE_MAX_LENGTH:
        return redact_cli_string_uncached(text, reveal_identifiers)
    return _redact_cli_string_cached(text, reveal_identifiers, cast(Hashable, tax_identity_admission()))


@lru_cache(maxsize=16384)
def _redact_cli_string_cached(text: str, reveal_identifiers: bool, admission: Hashable) -> str:
    """Return the redaction of ``text``, reusing an earlier answer for the same input.

    The cache holds each input string in PLAINTEXT, next to its redaction, for
    the lifetime of the process: a tax identifier that was redacted on the way
    out stays readable in memory until it is evicted. The bound is 16,384
    entries of at most :data:`CLI_STRING_CACHE_MAX_LENGTH` characters each. A
    one-shot CLI process exits moments later; the TUI and external client hosts are
    long-lived and keep the entries for as long as they run.

    ``admission`` is part of the key only: an answer computed under one
    identity gate must not be reused under another.
    """
    del admission
    return redact_cli_string_uncached(text, reveal_identifiers)


def redact_cli_string_uncached(
    text: str,
    reveal_identifiers: bool,
    *,
    public_uuids: frozenset[str] = frozenset(),
) -> str:
    """Redact a CLI output string without the cache, exempting the spreadsheet URL line.

    ``public_uuids`` are the exact UUIDs the command's typed result holds under a
    public reference field (see :func:`public_cli_uuid_references`); a bare
    occurrence of one of them is kept, every other bare UUID still reads as a
    profile id.
    """
    # This named success-output line is an artifact locator, not an OAuth URL.
    # Keep the exemption out of the generic log/error URL rule entirely.
    sheet_label = "spreadsheet_url\t"
    if text.startswith(sheet_label) and _canonical_google_sheet_id(text[len(sheet_label) :]) is not None:
        return text
    # A column-header row carries no identifier values, only field names; the
    # ``label<TAB>value`` heuristic would otherwise rewrite the *next column
    # name* into a placeholder. Skip the assignment redactor for headers; the
    # remaining UUID / token passes are no-ops on bare field names.
    if _is_cli_tabular_header_line(text):
        redacted = redact_for_log(text)
        if not reveal_identifiers:
            redacted = _sub_cli_uuids(redacted, lambda _match: CLI_PROFILE_ID_PLACEHOLDER)
        return patterns.CLI_OBJECT_KEY_TOKEN_PATTERN.sub(CLI_OBJECT_KEY_PLACEHOLDER, redacted)
    # Under the reveal opt-out a revealed profile/bucket id is an opaque UUID
    # that must survive the downstream free-text passes verbatim — otherwise the
    # NIF pattern hashes a UUID hex segment (``1470176e`` reads as 7 digits + a
    # letter). Park each revealed value behind a NUL-delimited sentinel that
    # matches no redaction pattern, run the passes, then restore it.
    protected: list[str] = []

    def _substitute_assignment(match: re.Match[str]) -> str:
        label = match.group("label")
        value = match.group("value")
        sep = match.group("sep")
        placeholder = _cli_placeholder_for_key(label, value, reveal_identifiers=reveal_identifiers)
        if placeholder is not None:
            return f"{label}{sep}{placeholder}"
        if reveal_identifiers and _is_revealed_identifier_key(label, value):
            sentinel = f"\x00{len(protected)}\x00"
            protected.append(value)
            return f"{label}{sep}{sentinel}"
        return f"{label}{sep}{value}"

    redacted = patterns.CLI_IDENTIFIER_ASSIGNMENT_PATTERN.sub(_substitute_assignment, text)

    def _protect_revealed_uuid(match: re.Match[str]) -> str:
        sentinel = f"\x00{len(protected)}\x00"
        protected.append(match.group(0))
        return sentinel

    # Handle complete UUIDs before the generic log redactor. Some UUID prefixes
    # also satisfy the NIF pattern (for example ``1470176e``); hashing that
    # prefix first would corrupt the placeholder into ``sha256:<profile-id>``.
    # The reveal opt-out protects the same bare-UUID surface so its value survives
    # the downstream PII pass verbatim.
    if reveal_identifiers:
        redacted = _sub_cli_uuids(redacted, _protect_revealed_uuid)
    else:
        redacted = _sub_cli_uuids(
            redacted,
            lambda match: (
                _protect_revealed_uuid(match) if match.group(0) in public_uuids else CLI_PROFILE_ID_PLACEHOLDER
            ),
        )
    redacted = redact_for_log(redacted)
    redacted = patterns.CLI_OBJECT_KEY_TOKEN_PATTERN.sub(CLI_OBJECT_KEY_PLACEHOLDER, redacted)
    for index, original in enumerate(protected):
        redacted = redacted.replace(f"\x00{index}\x00", original)
    return redacted


def _redact_cli_mapping(value: dict[object, object], *, reveal_identifiers: bool) -> dict[object, object]:
    """Redact mapping keys and values while retaining insertion order."""
    redacted: dict[object, object] = {}
    for item_key, item_value in value.items():
        redacted_key = (
            _redact_cli_string(item_key, reveal_identifiers=reveal_identifiers)
            if isinstance(item_key, str)
            else item_key
        )
        unique_key = _unique_mapping_key(redacted_key, redacted)
        sheet_id = _canonical_google_sheet_id(item_value) if item_key == "spreadsheet_url" else None
        if sheet_id is not None and value.get("spreadsheet_id") == sheet_id:
            redacted[unique_key] = item_value
            continue
        redacted[unique_key] = _redact_structured_for_cli_output(
            item_value,
            key=item_key,
            reveal_identifiers=reveal_identifiers,
        )
    return redacted


def _redact_cli_list(value: list[object], *, key: object | None, reveal_identifiers: bool) -> list[object]:
    """Redact list members under their containing field."""
    return [_redact_structured_for_cli_output(item, key=key, reveal_identifiers=reveal_identifiers) for item in value]


def _redact_cli_tuple(value: tuple[object, ...], *, key: object | None, reveal_identifiers: bool) -> tuple[object, ...]:
    """Redact tuple members under their containing field."""
    return tuple(
        _redact_structured_for_cli_output(item, key=key, reveal_identifiers=reveal_identifiers) for item in value
    )


def _redact_structured_for_cli_output(
    value: object,
    *,
    key: object | None = None,
    reveal_identifiers: bool = False,
) -> object:
    if _is_public_cli_reference(key, value):
        return value
    placeholder = _cli_placeholder_for_key(key, value, reveal_identifiers=reveal_identifiers)
    if placeholder is not None:
        return placeholder
    # A revealed profile/bucket id is an opaque UUID; emit it verbatim so the
    # free-text redactor does not hash a UUID hex segment as a NIF.
    if reveal_identifiers and _is_revealed_identifier_key(key, value):
        return value
    if isinstance(value, str):
        return _redact_cli_string(value, reveal_identifiers=reveal_identifiers)
    if is_object_dict(value):
        return _redact_cli_mapping(value, reveal_identifiers=reveal_identifiers)
    if is_object_list(value):
        return _redact_cli_list(value, key=key, reveal_identifiers=reveal_identifiers)
    if is_object_tuple(value):
        return _redact_cli_tuple(value, key=key, reveal_identifiers=reveal_identifiers)
    return value


def _is_public_cli_reference(key: object | None, value: object) -> bool:
    """Keep reviewed source references and canonical control UUIDs intact in CLI payloads."""
    # The official locator is a reviewed bundled source path, and registry
    # source-reference ids are public authority keys. Their exceptions are
    # key-scoped so operator URLs and identity-like strings remain redacted.
    if not isinstance(value, str):
        return False
    if key == "official_locator" or key in {"source_refs", "workbook_source"}:
        return True
    # Control references let the operator carry out the next reviewed action.
    # Their exact field names and canonical UUID shape keep unrelated identity
    # values, invalid references, and free text in the normal redaction path.
    return _is_public_uuid_key(key) and _is_cli_profile_reference(value)


def _is_public_uuid_key(key: object | None) -> bool:
    """Whether a field names a control reference or one of the operator's own records."""
    return key in patterns.CLI_PUBLIC_CONTROL_UUID_KEYS or key in patterns.CLI_PUBLIC_RECORD_UUID_KEYS


def public_cli_uuid_references(payload: object) -> frozenset[str]:
    """Collect the UUIDs a JSON-shaped payload names under a public reference field.

    Text output carries no field names, so a bare UUID there reads as a profile
    id. The command's typed result does carry them: an asset id printed in a row
    is the value the result holds under ``asset_id``. Only those exact values are
    returned, and only in canonical UUID shape, so a profile or bucket id held
    under its own field is never among them.
    """
    found: set[str] = set()
    _collect_public_cli_uuids(payload, None, found)
    return frozenset(found)


def _collect_public_cli_uuids(value: object, key: object | None, found: set[str]) -> None:
    if isinstance(value, str):
        if _is_public_uuid_key(key) and _is_cli_profile_reference(value):
            found.add(value.strip())
        return
    if is_object_dict(value):
        for item_key, item_value in value.items():
            _collect_public_cli_uuids(item_value, item_key, found)
        return
    if is_object_list(value) or is_object_tuple(value):
        for item in value:
            _collect_public_cli_uuids(item, key, found)


def _unique_mapping_key(candidate: object, existing: Mapping[object, object]) -> object:
    if candidate not in existing:
        return candidate
    base = str(candidate)
    suffix = 2
    while f"{base}#{suffix}" in existing:
        suffix += 1
    return f"{base}#{suffix}"


def redact_for_log(text: str) -> str:
    """Redact a string against the AUDIT-class rule set for log/error use.

    Convenience wrapper for call sites that construct exception
    messages or log lines containing operator-controlled PII
    (NIF / NIE / CIF, OAuth tokens, session URLs). Raised exceptions
    interpolate user-controlled identifiers into ``exc.args[0]``;
    the standard logging filter covers the :mod:`logging` path but
    not ``str(exc)`` flowing through Typer's default error renderer,
    JSON envelopes, or observability sinks that capture exception
    text without going through the filter. Redact at the construction
    site so the secret is never in the exception's message field to
    begin with.

    The AUDIT rule set is the right default for exception text: it
    redacts NIF (sha256-prefix), URL host-only, and bearer-token
    fingerprints. The :class:`core.classification.policies.SensitivityClass`
    identity and diagnostic classes are named for at-rest identity data
    and observability sinks respectively; ``AUDIT`` is the canonical
    class for the log/error path.

    Args:
        text: The log-shaped string to redact.

    Returns:
        The redacted string.
    """
    from ..classification.policies import SensitivityClass

    return redact(text, rules=default_rules_for_class(SensitivityClass.AUDIT))


def redact_validation_context(context: Mapping[str, object]) -> dict[str, object]:
    """Remove raw validation values while preserving safe diagnostic structure."""
    redacted = dict(context)
    raw = redacted.pop("raw", None)
    if raw is not None:
        redacted["raw_redacted"] = True
        redacted["raw_length"] = len(str(raw))
    detail = redacted.pop("detail", None)
    if detail is not None:
        redacted["detail_redacted"] = True
    return redacted


def _is_json_document(text: str) -> bool:
    """Whether ``text`` is one whole JSON object, as a structured refusal is written."""
    if not text.lstrip().startswith("{"):
        return False
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


def _redact_json_document(text: str, *, reveal_identifiers: bool, public_uuids: frozenset[str]) -> str:
    """Redact each string of a JSON document on its own, so a masked value never takes its closing quote.

    The free-text identifier rules read a value up to the next space or comma,
    which in a document is past the end of the string that holds it. The log
    rules then read the whole document, where a secret is told by its key.
    """

    def _redact_literal(match: re.Match[str]) -> str:
        value = json.loads(match.group(0))
        redacted = _redact_cli_string(value, reveal_identifiers=reveal_identifiers, public_uuids=public_uuids)
        return match.group(0) if redacted == value else json.dumps(redacted, ensure_ascii=False)

    return redact_for_log(patterns.JSON_STRING_LITERAL_PATTERN.sub(_redact_literal, text))


def redact_for_cli_output(
    text: str,
    *,
    reveal_identifiers: bool = False,
    public_uuids: frozenset[str] = frozenset(),
) -> str:
    """Redact a rendered operator-facing CLI output line.

    The CLI public-output profile composes the AUDIT rule set used by
    logs/errors with additional profile, bucket, and secure-object key
    handling. It deliberately keeps display labels untouched and targets
    machine identifiers, storage lookup values, URL paths, bearer tokens,
    and tax identities that should not be emitted as success output.
    The exact ``spreadsheet_url<TAB>`` success line retains a canonical,
    credential-free Google Sheet artifact link; logs and errors do not.

    Args:
        text: Rendered CLI text.
        reveal_identifiers: When ``True``, opaque profile and bucket
            identifier surfaces are emitted raw (the operator opt-out for
            multi-client disambiguation). Tax identities, tokens, URLs,
            and secure-object keys stay redacted regardless.
        public_uuids: The UUIDs the command's typed result holds under a
            public reference field, from :func:`public_cli_uuid_references`.
            They print as they are, so the operator can pass a record's id
            back to the next command.

    Returns:
        Redacted CLI-safe text.

    Raises:
        RedactionError: When ``text`` is not a :class:`str`.
    """
    if not isinstance(text, str):
        from ..errors.hierarchy import RedactionError

        raise RedactionError(f"redact_for_cli_output() expects str; got {type(text).__name__}")
    if _is_json_document(text):
        return _redact_json_document(text, reveal_identifiers=reveal_identifiers, public_uuids=public_uuids)
    return _redact_cli_string(text, reveal_identifiers=reveal_identifiers, public_uuids=public_uuids)


@overload
def redact_structured_for_cli_output(value: dict[str, str], *, reveal_identifiers: bool = False) -> dict[str, str]: ...


@overload
def redact_structured_for_cli_output(
    value: Mapping[str, object], *, reveal_identifiers: bool = False
) -> Mapping[str, object]: ...


@overload
def redact_structured_for_cli_output(value: list[str], *, reveal_identifiers: bool = False) -> list[str]: ...


@overload
def redact_structured_for_cli_output(value: object, *, reveal_identifiers: bool = False) -> object: ...


def redact_structured_for_cli_output(value: object, *, reveal_identifiers: bool = False) -> object:
    """Recursively redact a JSON-shaped value for public CLI output.

    Unlike :func:`redact_structured`, this helper is key-aware so values
    under canonical profile, bucket, and secure-object key fields become
    stable placeholders before JSON serialization. Container shape is
    preserved and the input object is never mutated.
    A canonical Google Sheet ``spreadsheet_url`` is retained only alongside
    its matching ``spreadsheet_id`` in the same mapping.

    Args:
        value: JSON-shaped payload to prepare for CLI success output.
        reveal_identifiers: When ``True``, opaque profile and bucket
            identifier surfaces are emitted raw (the operator opt-out for
            multi-client disambiguation). Tax identities, tokens, URLs,
            and secure-object keys stay redacted regardless.

    Returns:
        A redacted copy with the same nested shape.
    """
    return _redact_structured_for_cli_output(value, reveal_identifiers=reveal_identifiers)
