"""Ensure inner-envelope readers derive current versions from their namespaces."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from .....tests.inventory import production_python_files, repo_relative

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_PREDICATE_NAME = "inner_envelope_version_is_current"
# The shared decoder compares the version its caller hands it, so its callers are the readers checked.
_FORWARDING_DECODER = "decode_governed_envelope_payload"
_FORWARDED_ARGUMENT = "expected_schema_version"


def _module_level_version_constants(tree: ast.AST) -> set[str]:
    derived: set[str] = set()
    for node in ast.iter_child_nodes(tree):
        if not isinstance(node, ast.Assign):
            continue
        value = node.value
        if isinstance(value, ast.Attribute) and value.attr == "schema_version":
            derived.update(target.id for target in node.targets if isinstance(target, ast.Name))
    return derived


def _calls_named(tree: ast.AST, called: str) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name == called:
            calls.append(node)
    return calls


def _expected_version_arguments(tree: ast.AST) -> list[tuple[int, ast.expr]]:
    """Every expected version a reader states, to the predicate or to the decoder that forwards it."""
    forwarded = {
        id(call)
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == _FORWARDING_DECODER
        for call in _calls_named(node, _PREDICATE_NAME)
        if len(call.args) > 1 and isinstance(call.args[1], ast.Name) and call.args[1].id == _FORWARDED_ARGUMENT
    }
    stated = [
        (call.lineno, call.args[1])
        for call in _calls_named(tree, _PREDICATE_NAME)
        if len(call.args) > 1 and id(call) not in forwarded
    ]
    stated.extend(
        (call.lineno, keyword.value)
        for call in _calls_named(tree, _FORWARDING_DECODER)
        for keyword in call.keywords
        if keyword.arg == _FORWARDED_ARGUMENT
    )
    return stated


def undelegated_version_arguments(source: str) -> list[int]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    derived = _module_level_version_constants(tree)
    offenders: list[int] = []
    for lineno, expected in _expected_version_arguments(tree):
        if isinstance(expected, ast.Attribute) and expected.attr == "schema_version":
            continue
        if isinstance(expected, ast.Name) and expected.id in derived:
            continue
        offenders.append(lineno)
    return sorted(offenders)


def _reader_sources() -> list[tuple[Path, str]]:
    readers: list[tuple[Path, str]] = []
    for path in production_python_files():
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if _PREDICATE_NAME in source or _FORWARDING_DECODER in source:
            readers.append((path, source))
    return readers


def test_every_reader_takes_its_expected_version_from_the_registry() -> None:
    offenders = [
        f"{repo_relative(path)}:{lineno}"
        for path, source in _reader_sources()
        for lineno in undelegated_version_arguments(source)
    ]
    assert offenders == [], (
        "inner-envelope readers must derive expected versions from their own "
        f"namespace definitions; offenders: {offenders}"
    )


_LITERAL_EXPECTED_VERSION = """
from ..storage import inner_envelope_version_is_current

def load(envelope):
    return inner_envelope_version_is_current(envelope.schema_version, 1)
"""

_DERIVED_VIA_MODULE_CONSTANT = """
from ..storage import CATALOGUE_NAMESPACE, inner_envelope_version_is_current

_CATALOGUE_VERSION = CATALOGUE_NAMESPACE.schema_version

def load(envelope):
    return inner_envelope_version_is_current(envelope.schema_version, _CATALOGUE_VERSION)
"""

_DERIVED_INLINE = """
from ..storage import CATALOGUE_NAMESPACE, inner_envelope_version_is_current

def load(envelope):
    return inner_envelope_version_is_current(envelope.schema_version, CATALOGUE_NAMESPACE.schema_version)
"""


def test_the_derivation_check_flags_a_restated_literal() -> None:
    assert undelegated_version_arguments(_LITERAL_EXPECTED_VERSION) == [5]


_FORWARDED_BY_THE_DECODER = """
def decode_governed_envelope_payload(envelope, *, expected_schema_version):
    return inner_envelope_version_is_current(envelope.schema_version, expected_schema_version)
"""

_LITERAL_HANDED_TO_THE_DECODER = """
def load(payload):
    return decode_governed_envelope_payload(payload, expected_schema_version=1)
"""


def test_the_derivation_check_holds_the_decoders_callers_to_their_namespace() -> None:
    assert undelegated_version_arguments(_FORWARDED_BY_THE_DECODER) == []
    assert undelegated_version_arguments(_LITERAL_HANDED_TO_THE_DECODER) == [3]


def test_the_derivation_check_accepts_a_namespace_derived_constant() -> None:
    assert undelegated_version_arguments(_DERIVED_VIA_MODULE_CONSTANT) == []


def test_the_derivation_check_accepts_an_inline_namespace_attribute() -> None:
    assert undelegated_version_arguments(_DERIVED_INLINE) == []


def test_the_derivation_check_reaches_live_readers() -> None:
    call_sites = sum(len(_expected_version_arguments(ast.parse(source))) for _, source in _reader_sources())
    assert call_sites > 0, "the inner-envelope derivation scan reached no live reader"
