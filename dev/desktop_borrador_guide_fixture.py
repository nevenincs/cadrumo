"""Record what the backend serves the desktop's Renta draft guide, for the browser fixtures.

The AEAT sync status serves the official Renta page's address and the filing
years a draft PDF can be imported for; an import the application refuses serves
its own sentence. This reads each through the functions the status read and the
operation supervisor call: the address from the portal registry, the years from
the import's own resolver in one authority pin, and a refusal's sentence as the
supervisor words a refused import's public detail, in every language. The browser
fixture shows what the backend serves and holds no address, year or text of its
own. Run after publishing a changed authority or changing the refusal catalogue:

    uv run --no-sync python -m dev.desktop_borrador_guide_fixture [--check | --output DIR]
"""

from __future__ import annotations

from dev.fixture_projections.location import family_directory
from dev.fixture_projections.producer_output import emit, producer_arguments
from dev.prettier_json import dump_json

#: The refusal the fixtures show: a draft printed for another taxpayer.
_REFUSAL_KEY = "cli.app.live.borrador.import_tax_id_mismatch"


def _refusal_words() -> dict[str, str]:
    """Word the refusal as the supervisor words a refused import's detail, in every language."""
    from cadrumo.application.live.errors import LiveApplicationInputError
    from cadrumo.application.operations.error_detail import build_operation_error_detail
    from cadrumo.core.config import override_settings
    from cadrumo.core.external_constants import OutputLanguage

    words: dict[str, str] = {}
    for language in OutputLanguage:
        with override_settings(cadrumo_output_language=language.value):
            detail = build_operation_error_detail(LiveApplicationInputError(translated_message=_REFUSAL_KEY))
        if detail is None or detail.refusal_words is None or detail.refusal_words_language is not language:
            raise SystemExit(f"{_REFUSAL_KEY} was not worded in {language.value}")
        words[language.value] = detail.refusal_words
    return words


def render_fixture() -> str:
    """Read the page, the import years and a refusal's words through the backend's own functions."""
    from cadrumo.application.aeat_sync.workspace_reader import borrador_page_url
    from cadrumo.application.live.borrador_100_import import borrador_import_years
    from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

    with bundled_indexed_authority().operation() as operation:
        years = borrador_import_years(operation)
    return dump_json(
        {
            "borrador_page_url": borrador_page_url(),
            "borrador_import_years": list(years),
            "refusal_words": _refusal_words(),
        }
    )


def main() -> None:
    """Write, verify or redirect the browser fixture."""
    arguments = producer_arguments(__doc__)
    emit(
        {family_directory("desktop-borrador-guide") / "borradorGuide.json": render_fixture()},
        arguments,
        remedy="uv run --no-sync python -m dev.desktop_borrador_guide_fixture",
    )


if __name__ == "__main__":
    main()
