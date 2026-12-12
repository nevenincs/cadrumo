"""The registered identities of the workbench generation and Home operations.

Kept apart from the operations' modules: the runtime compares every released
operation against them, and that comparison must not load the generation's
ledger, Modelo and registry graph.
"""

from __future__ import annotations

from typing import Final

WORKBENCH_GENERATION_OPERATION_DEFINITION_ID: Final = "workbench.generation"
WORKBENCH_HOME_OPERATION_DEFINITION_ID: Final = "workbench.home"

__all__ = ["WORKBENCH_GENERATION_OPERATION_DEFINITION_ID", "WORKBENCH_HOME_OPERATION_DEFINITION_ID"]
