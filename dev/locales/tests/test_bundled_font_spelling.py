"""Bundled font names retain exact spelling without hiding nearby mistakes."""

from collections import defaultdict

import pytest

from dev.paths import REPO_ROOT

from ..locale_tree import flatten_leaf_values
from ..manager import LocaleManager
from ..signal_spelling import spellcheck_catalogues
from ..signal_spelling_enrollment import check_dictionary_spelling_words, is_project_spelling

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


class EmptyDictionary:
    def lookup(self, word: str) -> bool:
        return False


def test_reviewed_font_names_are_the_actual_bundled_families() -> None:
    fonts = REPO_ROOT / "native/desktop/frontend/src/styles/fonts.css"
    declarations = fonts.read_text(encoding="utf-8")
    for family, stem in (("JetBrains Mono", "jetbrains-mono"), ("Newsreader", "newsreader")):
        assert f'font-family: "{family}";' in declarations
        for coverage in ("latin", "latin-ext"):
            asset = f"{stem}-400-{coverage}.woff2"
            assert asset in declarations
            assert (REPO_ROOT / "docs/_static" / asset).is_file()


@pytest.mark.parametrize("locale", ["ca", "en", "es", "hu"])
def test_font_enrollment_keeps_case_typo_and_unknown_word_boundaries(locale: str) -> None:
    assert is_project_spelling(locale, "JetBrains")
    assert is_project_spelling(locale, "Newsreader") == (locale != "en")
    misspellings = {"JetBrainss", "Jetbrains", "jetbrains", "Newsreaderr", "newsreader", "misspeling"}
    assert all(not is_project_spelling(locale, word) for word in misspellings)
    accepted = {"JetBrains"} | ({"Newsreader"} if locale != "en" else set())
    cell = (locale, "desktop.settings.font_mono")
    unknown_words: set[tuple[str, str]] = set()
    unknown_by_cell: dict[tuple[str, str], set[str]] = defaultdict(set)
    check_dictionary_spelling_words(
        locale,
        {word: {cell} for word in accepted | misspellings},
        {locale: EmptyDictionary()},
        {cell: " ".join(sorted(accepted | misspellings))},
        unknown_words,
        unknown_by_cell,
    )
    assert unknown_by_cell == {cell: misspellings}


def test_canonical_settings_copy_passes_the_actual_pinned_spelling_checker() -> None:
    locales = REPO_ROOT / "src/cadrumo/locales"
    manager = LocaleManager(REPO_ROOT / "src", locales)
    leaves: dict[str, dict[str, object]] = {
        locale: {
            key: value
            for key, value in flatten_leaf_values(manager.load_locale(locales / locale / "common.yml")).items()
            if key.startswith("desktop.settings.")
        }
        for locale in ("ca", "en", "es", "hu")
    }
    assert leaves["en"]["desktop.settings.terminals"] == "Terminal colours"
    for values in leaves.values():
        assert values["desktop.settings.font_mono"] == "JetBrains Mono"
        assert values["desktop.settings.font_serif"] == "Newsreader"
    spelling, inventory, findings = spellcheck_catalogues(set(leaves["en"]), leaves, REPO_ROOT)
    assert spelling == {}
    assert findings == []
    assert inventory["spelling_tool_failures"] == 0
    assert inventory["spelling_unknown_cells"] == 0
    assert inventory["spellchecked_cells"] == sum(len(values) for values in leaves.values())
