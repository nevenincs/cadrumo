"""Every engine-mirrored model pair keeps its canonical field inventory, without any owner data.

The engine checks a pair's inventory only when a value of that type is projected,
so a drifted mirror otherwise surfaces as a refused read in a native test or for
an operator holding such a value. This walks the annotations the engine walks.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass, is_dataclass
from importlib.util import resolve_name
from pathlib import Path
from types import UnionType
from typing import Union, get_args, get_origin

import pytest
from pydantic import BaseModel

from cadrumo.application import workbench_generation_contracts as generation_contracts
from cadrumo.application.modelo.declaration_summary import DeclarationSummary
from cadrumo.application.modelo.work_form_export_offer import ModeloFormExportOffer
from cadrumo.application.modelo.work_form_service import ModeloWorkFormLoadV1
from cadrumo.application.modelo.workbench_projection import (
    PublicModeloFormExportOffer,
    PublicModeloWorkFormLoadV1,
    PublicSpanishTaxIdFormat,
)
from cadrumo.application.operations.dataclass_fields import dataclass_type_hints
from cadrumo.application.operations.public_mirror import PublicScalarValueV1, bare_annotation
from cadrumo.application.workbench_generation_home_operation import HOME_CANONICAL_RESULT
from cadrumo.application.workbench_generation_public_contracts import (
    PublicDeclarationSummary,
    PublicHomeGenerationStateV1,
    PublicSearchGenerationStateV1,
    PublicWorkbenchGenerationV1,
)
from cadrumo.core.identity.documents import SpanishTaxIdFormat

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_APPLICATION_ROOT = Path(generation_contracts.__file__).resolve().parent

_ENROLLED: tuple[tuple[object, object], ...] = (
    (generation_contracts.WorkbenchGenerationV1, PublicWorkbenchGenerationV1),
    (ModeloWorkFormLoadV1, PublicModeloWorkFormLoadV1),
    (ModeloFormExportOffer, PublicModeloFormExportOffer),
    (SpanishTaxIdFormat, PublicSpanishTaxIdFormat),
    (HOME_CANONICAL_RESULT, PublicHomeGenerationStateV1),
)
_REVIEWED_OMISSIONS: Mapping[type, frozenset[str]] = {PublicSearchGenerationStateV1: frozenset({"projection"})}


def _is_model(annotation: object) -> bool:
    return isinstance(annotation, type) and (issubclass(annotation, BaseModel) or is_dataclass(annotation))


def _fields(model: type) -> Mapping[str, object]:
    if issubclass(model, BaseModel):
        model.model_rebuild()
        return {
            **{name: field.annotation for name, field in model.model_fields.items()},
            **{name: field.return_type for name, field in model.model_computed_fields.items()},
        }
    return dataclass_type_hints(model)


def _arms(annotation: object) -> tuple[object, ...]:
    bare = bare_annotation(annotation)
    if get_origin(bare) in (Union, UnionType):
        return tuple(arm for choice in get_args(bare) if choice is not type(None) for arm in _arms(choice))
    return (bare,)


def _canonical_arm(public: type, canonical_arms: tuple[object, ...]) -> object | None:
    models = tuple(arm for arm in canonical_arms if _is_model(arm))
    for arm in models:
        if isinstance(arm, type) and arm.__name__ == public.__name__.removeprefix("Public"):
            return arm
    # A non-union canonical field projects into its one public model whatever its name.
    return models[0] if len(models) == 1 else None


@dataclass
class _Walk:
    omissions: Mapping[type, frozenset[str]]
    pairs: set[tuple[type, type]]
    findings: list[str]

    def _visit_pair(self, canonical: type, public: type, path: str) -> None:
        if (canonical, public) in self.pairs:
            return
        self.pairs.add((canonical, public))
        canonical_fields, public_fields = _fields(canonical), _fields(public)
        omitted = set(canonical_fields) - set(public_fields)
        invented = set(public_fields) - set(canonical_fields)
        expected = self.omissions.get(public, frozenset())
        if omitted != expected or invented:
            self.findings.append(
                f"{path}: {canonical.__name__} -> {public.__name__} "
                f"missing={sorted(omitted - expected)} stale_omission={sorted(expected - omitted)} "
                f"invented={sorted(invented)}"
            )
        for name, annotation in public_fields.items():
            if name in canonical_fields:
                self.visit(canonical_fields[name], annotation, f"{path}.{name}")

    def _visit_tuple(self, canonical_arms: tuple[object, ...], public: object, path: str) -> None:
        shapes = tuple(get_args(arm) for arm in canonical_arms if get_origin(arm) is tuple)
        # A public tuple over a canonical mapping holds entry models with no canonical counterpart.
        if not shapes:
            return
        canonical_items, public_items = shapes[0], get_args(public)
        if len(public_items) == 2 and public_items[1] is Ellipsis:
            self.visit(canonical_items[0] if canonical_items else object, public_items[0], f"{path}[]")
        elif len(public_items) != len(canonical_items):
            self.findings.append(f"{path}: fixed tuple changed arity")
        else:
            for index, item in enumerate(public_items):
                self.visit(canonical_items[index], item, f"{path}[{index}]")

    def visit(self, canonical: object, public: object, path: str) -> None:
        canonical_arms = _arms(canonical)
        for arm in _arms(public):
            if arm is PublicScalarValueV1 or arm in canonical_arms:
                continue
            if get_origin(arm) is tuple:
                self._visit_tuple(canonical_arms, arm, path)
            elif _is_model(arm) and isinstance(arm, type):
                match = _canonical_arm(arm, canonical_arms)
                if isinstance(match, type):
                    self._visit_pair(match, arm, path)
                else:
                    self.findings.append(f"{path}: no canonical arm for {arm.__name__}")


def _walk(canonical: object, public: object, omissions: Mapping[type, frozenset[str]]) -> _Walk:
    walk = _Walk(omissions=omissions, pairs=set(), findings=[])
    walk.visit(canonical, public, public.__name__ if isinstance(public, type) else "root")
    return walk


@pytest.mark.parametrize(("canonical", "public"), _ENROLLED)
def test_every_reachable_mirror_keeps_its_canonical_inventory(canonical: object, public: object) -> None:
    assert _walk(canonical, public, _REVIEWED_OMISSIONS).findings == []


def test_the_walk_reaches_the_nested_pairs_it_guards() -> None:
    generation = _walk(*_ENROLLED[0], _REVIEWED_OMISSIONS)
    assert (DeclarationSummary, PublicDeclarationSummary) in generation.pairs
    assert len(generation.pairs) > 40


def _qualified(value: object) -> tuple[str, str]:
    module, name = getattr(value, "__module__", None), getattr(value, "__qualname__", None)
    assert isinstance(module, str) and isinstance(name, str)
    return module, name


def _import_source(node: ast.ImportFrom, package: str) -> str:
    return resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module or ""


def _mirror_roots(source: str, module: str, package: str, label: str) -> tuple[set[tuple[str, str]], list[str]]:
    """Resolve each project_public_mirror call's two type names to (defining module, name) through the AST alone."""
    tree = ast.parse(source)
    bindings: dict[str, tuple[str, str]] = {}
    aliases: set[str] = set()
    subscripts: dict[str, ast.expr] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.asname is not None and alias.asname != alias.name:
                    aliases.add(alias.asname)
                elif alias.name != "*":
                    bindings[alias.name] = (_import_source(node, package), alias.name)
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bindings[node.name] = (module, node.name)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            subscripts[node.targets[0].id] = node.value

    problems: list[str] = []

    def resolve(name: str, *, nested: bool) -> tuple[str, str] | None:
        if name in bindings:
            return bindings[name]
        if name in subscripts and not nested:
            value = subscripts[name]
            arguments = value.slice if isinstance(value, ast.Subscript) else None
            names = arguments.elts if isinstance(arguments, ast.Tuple) else [arguments]
            if (
                isinstance(value, ast.Subscript)
                and isinstance(value.value, ast.Name)
                and all(isinstance(item, ast.Name) for item in names)
            ):
                base = resolve(value.value.id, nested=True)
                members = [resolve(item.id, nested=True) for item in names if isinstance(item, ast.Name)]
                if base is not None and None not in members:
                    return base[0], f"{base[1]}[{', '.join(member[1] for member in members if member)}]"
                return None
        problems.append(f"{label}: {name} is bound by an alias, attribute, star import or unsupported assignment")
        return None

    called: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "project_public_mirror":
            pair = node.args[1:3]
            if len(pair) != 2 or not all(isinstance(arg, ast.Name) for arg in pair):
                problems.append(f"{label}: project_public_mirror roots are not two plain names")
                continue
            resolved = [resolve(arg.id, nested=False) for arg in pair if isinstance(arg, ast.Name)]
            if None not in resolved:
                called.update(root for root in resolved if root is not None)
    return called, problems


def test_every_production_projection_root_is_enrolled() -> None:
    enrolled = {_qualified(root) for pair in _ENROLLED for root in pair}
    called: set[tuple[str, str]] = set()
    problems: list[str] = []
    package_root = _APPLICATION_ROOT.parent
    for path in package_root.rglob("*.py"):
        if "tests" in path.parts or path.name == "public_mirror.py":
            continue
        source = path.read_text(encoding="utf-8")
        if "project_public_mirror(" not in source:
            continue
        parts = (package_root.name, *path.relative_to(package_root).with_suffix("").parts)
        package = ".".join(parts if path.name == "__init__.py" else parts[:-1])
        module = ".".join(parts[:-1] if path.name == "__init__.py" else parts)
        found, refused = _mirror_roots(source, module, package, str(path.relative_to(package_root)))
        called |= found
        problems += refused
    assert problems == []
    assert called == enrolled
    home = (
        "cadrumo.application.workbench_generation_contracts",
        "WorkbenchGenerationProjectionResultV1[HomeProjectionV1]",
    )
    assert home in called


_MIRROR_FIXTURE = """
from .contracts import Canonical, Generic{imports}

class Local:
    pass

Parametrized = Generic[Canonical]
Nested = Generic[Generic[Canonical]]
{body}
"""


def _fixture_roots(body: str, imports: str = "") -> tuple[set[tuple[str, str]], list[str]]:
    return _mirror_roots(_MIRROR_FIXTURE.format(body=body, imports=imports), "pkg.sub.mod", "pkg.sub", "mod.py")


def test_the_mirror_resolver_names_local_imported_and_parametrized_roots() -> None:
    called, problems = _fixture_roots(
        "project_public_mirror(x, Canonical, Local)\nproject_public_mirror(x, Parametrized, Local)"
    )
    assert problems == []
    assert called == {
        ("pkg.sub.contracts", "Canonical"),
        ("pkg.sub.mod", "Local"),
        ("pkg.sub.contracts", "Generic[Canonical]"),
    }


@pytest.mark.parametrize(
    ("body", "imports"),
    [
        ("project_public_mirror(x, Aliased, Local)", "\nfrom .contracts import Canonical as Aliased"),
        ("project_public_mirror(x, contracts.Canonical, Local)", ""),
        ("project_public_mirror(x, Starred, Local)", "\nfrom .other import *"),
        ("project_public_mirror(x, Nested, Local)", ""),
    ],
)
def test_the_mirror_resolver_refuses_every_other_binding(body: str, imports: str) -> None:
    called, problems = _fixture_roots(body, imports)
    assert len(problems) == 1
    assert problems[0].startswith("mod.py:")
    assert called == set()


class _Child(BaseModel):
    kept: int
    added: int


class _PublicChild(BaseModel):
    kept: int


class _Parent(BaseModel):
    child: _Child | None
    children: tuple[_Child, ...]


class _PublicParent(BaseModel):
    child: _PublicChild | None
    children: tuple[_PublicChild, ...]


class _PublicInventing(BaseModel):
    kept: int
    added: int
    invented: int


class _PublicUnmatched(BaseModel):
    kept: int


class _Other(BaseModel):
    kept: int


class _UnionHolder(BaseModel):
    value: _Child | _Other


class _PublicUnionHolder(BaseModel):
    value: _PublicUnmatched


def test_the_walk_finds_a_nested_field_a_mirror_lost() -> None:
    assert _walk(_Parent, _PublicParent, {}).findings == [
        "_PublicParent.child: _Child -> _PublicChild missing=['added'] stale_omission=[] invented=[]"
    ]


def test_the_walk_admits_only_a_reviewed_omission_and_refuses_a_stale_one() -> None:
    assert _walk(_Child, _PublicChild, {_PublicChild: frozenset({"added"})}).findings == []
    assert _walk(_Other, _PublicChild, {_PublicChild: frozenset({"gone"})}).findings == [
        "_PublicChild: _Other -> _PublicChild missing=[] stale_omission=['gone'] invented=[]"
    ]


def test_the_walk_finds_an_invented_field_and_an_unmatched_union_arm() -> None:
    assert "invented=['invented']" in _walk(_Child, _PublicInventing, {}).findings[0]
    assert _walk(_UnionHolder, _PublicUnionHolder, {}).findings == [
        "_PublicUnionHolder.value: no canonical arm for _PublicUnmatched"
    ]
