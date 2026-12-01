"""Application storage namespace for calc-sheet export planning.

The initializer is inert; import contracts from their defining modules.

The calc-sheet subpackage builds renderer-neutral workbook plans for the live
Google Sheets transport. Runtime encrypted persistence remains owned by the storage
adapter and domain repository layers; operator-directed workbook bytes are an
explicit export surface, not canonical application state.

See Also:
    :mod:`application.storage.calc_sheets`
        Registry-backed workbook plan engine and live Sheets export surface.
    :class:`application.storage.calc_sheets.records.SheetExportPlan`
        Renderer-neutral workbook contract consumed by Google Sheets.
    :func:`application.storage.calc_sheets.engine.build_export_plan`
        Pure plan builder that consumes a
        :class:`domain.calculations.registry.schema.RegistrySnapshot`.
    :func:`adapters.outbound.google.calc_sheets_apply.publish_review_plan`
        Remote Google Sheets materializer for a saved review plan.
    :class:`adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
        Encrypted canonical persistence boundary that this namespace does not
        replace.
"""
