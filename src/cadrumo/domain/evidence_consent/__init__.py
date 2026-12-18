"""Inert namespace for the stored off-host evidence-consent record.

Nothing writes these rows any more. The record shape and its natural key stay
so that profiles which recorded them keep reading them and the profile custody
carry can re-key them.

Consumers import the record and natural-key helper from their defining module;
the package initializer exports no symbols.
"""

from __future__ import annotations

__all__: tuple[str, ...] = ()
