"""The MCP service's tests read its English source words unless a test names another language.

A session whose profile stores no language is served the settings default, so
English settings let the tests assert the English source; the tests of the
served language override the settings or the profile to reach another.
"""

from cadrumo.tests.english_locale_fixture import english_locale_fixture

__all__ = ["english_locale_fixture"]
