"""Render the generated documentation pages into a private tree for readers outside a build.

A documentation build writes the CLI reference, glossary, casilla and legal
pages into the private copy of ``docs/`` it reads (see
:func:`dev.docs.build.full_build_source`), so the checkout never holds them. A
reader that needs those pages without building the site -- the locale audit
spellchecks them -- renders its own English copy here with the same generators.
"""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

from cadrumo.core.external_constants import OutputLanguage
from dev.temporary_output import prepare_temp_root

#: The ``docs/``-relative roots the generators own, as the audit reads them.
GENERATED_PAGE_ROOTS: Final[tuple[str, ...]] = ("cli", "_generated")


def write_generated_documentation_pages(docs_root: Path, repo_root: Path) -> None:
    """Write every generated page a build writes into ``docs_root``, in English.

    The CLI reference renders in a fresh interpreter pinned to English before
    any command module loads, as the build's own subprocess path does.
    """
    from .casilla_reference import generate_casilla_reference
    from .cli_reference import generate_cli_reference_in_subprocess
    from .glossary_reference import generate_glossary_reference
    from .legal_reference import generate_legal_reference

    (docs_root / "_generated").mkdir(parents=True, exist_ok=True)
    generate_cli_reference_in_subprocess(docs_root)
    generate_glossary_reference(docs_root, repo_root=repo_root, language=OutputLanguage.EN)
    generate_casilla_reference(docs_root, repo_root=repo_root)
    generate_legal_reference(docs_root, repo_root=repo_root, language=OutputLanguage.EN)


@contextlib.contextmanager
def generated_documentation_pages(repo_root: Path) -> Generator[Path]:
    """Yield a private ``docs`` root holding freshly generated pages, discarded afterwards."""
    with TemporaryDirectory(prefix="cadrumo-docs-generated-", dir=prepare_temp_root()) as tmp:
        docs_root = Path(tmp) / "docs"
        docs_root.mkdir()
        write_generated_documentation_pages(docs_root, repo_root)
        yield docs_root
