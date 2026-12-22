"""Vulture whitelist: signature parameters that are intentionally unused.

Each entry below is a *required* parameter that vulture cannot see being
read, because the parameter exists to satisfy a contract rather than to be
consumed in the body:

* ``num_retries`` — part of the ``google-api-python-client`` ``execute()``
  keyword contract on the ``ExecutableRequest`` Protocol stub
  (:mod:`cadrumo.adapters.outbound.google.api`). The stub body is ``...``; the
  name matches the wire client's keyword argument and cannot be renamed.
* ``exc_val`` and ``exc_tb`` — the ``__aexit__`` parameters of
  :class:`cadrumo_mcp.mcp.server.MalformedLineAnsweringStream`, which the MCP
  library's ``ReadStream`` protocol requires by name; the stream closes itself
  whatever the exception, so neither is read.

Each entry is kept only while vulture, run without this file, still reports
its name; ``test_vulture_whitelist_is_not_stale`` enforces that, so a mirror
that no longer clears anything must be deleted.

Vulture marks a name "used" when it appears in a whitelist file. Referencing
each name once here clears all findings with that name across the scan,
including unrelated definitions. These entries therefore cannot establish
that other occurrences are used. When any parameter is removed at its source,
delete its line here; resolved-import and argument checks provide independent
evidence for the names this lexical scan cannot distinguish.
"""

from __future__ import annotations


def _execute(num_retries: object) -> object:
    """Mirror ``ExecutableRequest.execute`` keyword contract."""
    return num_retries


async def _aexit(exc_val: object, exc_tb: object) -> object:
    """Mirror ``ReadStream.__aexit__`` named-parameter contract."""
    return exc_val, exc_tb
