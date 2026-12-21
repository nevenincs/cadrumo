"""Developer CLI for shared locale-catalogue audits and scaffolding."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from cadrumo.core.external_constants import UTF_8_ENCODING, OutputLanguage
from dev.paths import REPO_ROOT

from .errors import LocaleError
from .flattened_companions import regenerate_flattened_companions, stale_flattened_companions
from .locale_audit import LocaleAuditResult, LocaleFileAudit, LocalePlaceholderMismatch
from .locale_tree import flatten_raw_locale_leaves
from .manager import LocaleManager
from .paths import LOCALE_SOURCE_EXTRA_DIRS, LOCALES_DIR, PENDING_CASILLA_INSTALL_DIR, SRC_DIR
from .registry_scanner import scan_modelo_schema_keys
from .signal import locale_signal
from .signal_report import NON_GATING_OUTCOMES
from .status import CatalogueStatusRecord, catalogue_status
from .subtree_move import (
    LocaleMoveConflict,
    LocaleMoveDisposition,
    LocaleSubtreeMoveResult,
    normalise_key_prefix,
)

_REVISION_PREFIX_TEMPLATE = "modelo.schema.{modelo}.revision.{revision}"

#: Leaf writes echoed in full before a move report falls back to a count.
_MOVE_SAMPLE_SIZE = 5

app = typer.Typer(name="locales", help="Audit and scaffold locale catalogues", no_args_is_help=True)


def _default_manager() -> LocaleManager:
    return LocaleManager(SRC_DIR, LOCALES_DIR, extra_src_dirs=LOCALE_SOURCE_EXTRA_DIRS)


@app.command("audit")
def audit(ctx: typer.Context) -> None:
    """Print production scalar, key, placeholder, and codebase audit findings."""
    manager = ctx.obj if isinstance(ctx.obj, LocaleManager) else _default_manager()
    result = manager.audit()
    _echo_audit(result)
    if not result.ok:
        raise typer.Exit(code=1)


def _echo_audit(result: LocaleAuditResult) -> None:
    """Render a structured manager audit without owning validation policy."""
    for file_result in result.files:
        echo_file_audit(file_result)
    for mismatch in result.placeholder_mismatches:
        _echo_placeholder_mismatch(mismatch)


def echo_file_audit(file_result: LocaleFileAudit) -> None:
    """Echo one catalogue's key-set, revision-move, and scalar findings.

    A revision rename shows up as one key missing and another extra, hundreds
    of report lines apart. Reporting those as a MOVE first, and omitting them
    from the two per-key lists, is what separates "translate this" from
    "relocate this" -- three revision splits went unnoticed because the report
    could only say the first.
    """
    if file_result.ok:
        typer.echo(f"{file_result.locale_file}: ok")
        return
    if file_result.codebase_missing or file_result.codebase_extra:
        typer.echo(
            f"{file_result.locale_file}: missing={len(file_result.codebase_missing)} "
            f"extra={len(file_result.codebase_extra)} moves={len(file_result.revision_moves)}",
        )
    _echo_key_revision_findings(file_result)
    for key in file_result.inter_locale_missing:
        typer.echo(f"inter-locale missing file={file_result.locale_file} key={key}")
    for violation in file_result.scalar_violations:
        typer.echo(
            f"non-string leaf file={violation.locale_file} key={violation.key} type={violation.value_type}",
        )


def _echo_placeholder_mismatch(mismatch: LocalePlaceholderMismatch) -> None:
    """Echo one placeholder-parity mismatch row across catalogues."""
    rendered_variants = ", ".join(
        f"{variant.locale_file}={sorted(variant.placeholders)!r}" for variant in mismatch.variants
    )
    typer.echo(f"placeholder mismatch key={mismatch.key} {rendered_variants}")


@app.command("casilla-audit")
def casilla_audit(
    as_json: Annotated[bool, typer.Option("--json", help="Emit the counts as JSON.")] = False,
) -> None:
    """Report delta-keying purity of the Modelo casilla catalogue; exit 1 when impure."""
    from .modelo_casilla_catalogue import ModeloCasillaCatalogue

    findings = ModeloCasillaCatalogue.published(LOCALES_DIR).findings()
    counts = findings.counts()
    if as_json:
        typer.echo(json.dumps(counts, indent=2, sort_keys=True))
    else:
        for family, value in counts.items():
            typer.echo(f"{family}: {value}")
    if not findings.pure:
        raise typer.Exit(code=1)


@app.command("casilla-orthography")
def casilla_orthography(
    as_json: Annotated[bool, typer.Option("--json", help="Emit every finding as JSON.")] = False,
) -> None:
    """Report locale words that lost their diacritics or were left in Spanish; exit 1 when any remain.

    Diacritics are judged across every shipped surface, because the interface
    domains lost them the same way the casilla catalogue did. Untranslated
    Spanish is judged on the casilla surface, where each value has one Spanish
    source to compare with.
    """
    from .casilla_orthography import spanish_leftovers, unaccented_words
    from .modelo_casilla_catalogue import ModeloCasillaCatalogue

    catalogue = ModeloCasillaCatalogue.published(LOCALES_DIR)
    unaccented = list(unaccented_words({**_interface_values(), **catalogue.values}))
    sources = {locale: catalogue.served_sources(locale) for locale in catalogue.locales}
    leftovers = list(spanish_leftovers(catalogue.values, sources))
    if as_json:
        payload = {
            "unaccented": [
                {"locale": item.locale, "key": item.key, "word": item.word, "candidates": list(item.candidates)}
                for item in unaccented
            ],
            "spanish_leftovers": [
                {"locale": item.locale, "key": item.key, "words": list(item.words)} for item in leftovers
            ],
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        for item in unaccented:
            typer.echo(f"unaccented {item.locale} {item.key} {item.word} -> {'/'.join(item.candidates)}")
        for leftover in leftovers:
            typer.echo(f"spanish-leftover {leftover.locale} {leftover.key} {' '.join(leftover.words)}")
    if unaccented or leftovers:
        raise typer.Exit(code=1)


def _interface_values() -> dict[str, dict[str, str | None]]:
    """Return every shipped non-Modelo locale value, keyed per locale."""
    from .casilla_source_inventory import load_casilla_values

    manager = _default_manager()
    values: dict[str, dict[str, str | None]] = {}
    for locale in sorted(load_casilla_values(LOCALES_DIR)):
        leaves = flatten_raw_locale_leaves(manager._load_raw_locale(LOCALES_DIR / locale))
        values[locale] = {
            key: value
            for key, value in leaves.items()
            if not key.startswith("modelo.schema.") and isinstance(value, str)
        }
    return values


@app.command("casilla-collapse")
def casilla_collapse(
    apply: Annotated[bool, typer.Option("--apply", help="Write the plan through the catalogue authority.")] = False,
    resume: Annotated[bool, typer.Option("--resume", help="Finish an interrupted, already verified install.")] = False,
) -> None:
    """Collapse the casilla catalogue to its delta-keyed form, proving resolution is unchanged.

    Null leaves, orphan keys and help derived from the label are deleted; every
    other edit leaves each resolved label and help text identical in every locale.
    """
    from .casilla_catalogue_install import resume_install
    from .casilla_catalogue_models import CollapseVerificationError
    from .modelo_casilla_catalogue import ModeloCasillaCatalogue

    if resume:
        try:
            resume_install()
        except CollapseVerificationError as exc:
            typer.echo(f"refused: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo("installed")
        return
    if PENDING_CASILLA_INSTALL_DIR.exists():
        typer.echo(f"refused: an install is pending at {PENDING_CASILLA_INSTALL_DIR}; run with --resume", err=True)
        raise typer.Exit(code=1)
    catalogue = ModeloCasillaCatalogue.published(LOCALES_DIR)
    undeclared = catalogue.findings().undeclared_revision_keys
    if any(undeclared.values()):
        _refuse_undeclared_casilla_revisions(undeclared)
    result = catalogue.collapse_plan()
    changed = _count_changed_casilla_resolutions(catalogue, result)
    for reason, count in sorted(result.plan.reasons.items()):
        typer.echo(f"{reason}: {count}")
    if changed:
        typer.echo(f"refused: the plan changes {changed} resolved texts", err=True)
        raise typer.Exit(code=1)
    if not apply:
        return
    try:
        written = catalogue.apply(result, LOCALES_DIR)
    except CollapseVerificationError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"written: {written}")


@app.command("casilla-author")
def casilla_author(
    manifest: Annotated[
        Path,
        typer.Argument(help="JSON object mapping locale codes to casilla-key values; null removes a key."),
    ],
) -> None:
    """Install authored casilla values after proving they are the only source of change."""
    from .casilla_catalogue_models import CollapseVerificationError
    from .modelo_casilla_catalogue import ModeloCasillaCatalogue

    payload = json.loads(manifest.read_text(encoding=UTF_8_ENCODING))
    if not isinstance(payload, dict) or not all(
        isinstance(values, dict)
        and all(isinstance(key, str) and (text is None or isinstance(text, str)) for key, text in values.items())
        for values in payload.values()
    ):
        typer.echo("refused: the manifest must map locales to string keys with string or null values", err=True)
        raise typer.Exit(code=1)
    try:
        changed = ModeloCasillaCatalogue.published(LOCALES_DIR).author(payload, LOCALES_DIR)
    except CollapseVerificationError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"changed: {changed}")


@app.command("status")
def status(
    ctx: typer.Context,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit the complete cross-surface status as one JSON object."),
    ] = False,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Exit 1 when any blocking locale finding or open inventory remains; advisory findings do not gate.",
        ),
    ] = False,
) -> None:
    """Print the cross-surface locale status.

    Catalogue rows partition required keys into authored, key-echo,
    unbindable, blank, and absent states. JSON mode additionally inventories
    documentation, registry, terminology, dynamic-key, message, scanner-health,
    and repetition surfaces for the canonical development signal; the generated
    documentation pages it spellchecks are rendered into a private tree first,
    since a build never leaves them in the checkout.
    """
    manager = ctx.obj if isinstance(ctx.obj, LocaleManager) else _default_manager()
    if json_output:
        from dev.docs.generated_pages import generated_documentation_pages

        with generated_documentation_pages(REPO_ROOT) as generated_docs_root:
            payload = locale_signal(manager, generated_docs_root=generated_docs_root)
        typer.echo(json.dumps(payload, sort_keys=True, separators=(",", ":")))
        if check and payload["outcome"] not in NON_GATING_OUTCOMES:
            raise typer.Exit(code=1)
        return
    for record in catalogue_status(manager):
        _echo_catalogue_status(record)


def _echo_catalogue_status(record: CatalogueStatusRecord) -> None:
    """Echo one catalogue's honest state partition as a greppable row."""
    typer.echo(
        f"catalogue file={record.locale_file} required={record.required} authored={record.authored} "
        f"key_echo={record.key_echo} blank={record.blank} unbindable={record.unbindable} "
        f"absent={record.absent} extra={record.extra} "
        f"namespace_exempted={record.namespace_exempted}",
    )


@app.command("flatten")
def flatten(
    check: Annotated[
        bool,
        typer.Option("--check", help="Exit 1 when a shard's flattened companion is missing or stale; write nothing."),
    ] = False,
) -> None:
    """Regenerate the flattened JSON companion the runtime reads instead of each broadly read shard."""
    if check:
        stale = stale_flattened_companions()
        for shard in stale:
            typer.echo(f"stale flattened companion: {shard.relative_to(LOCALES_DIR).as_posix()}")
        if stale:
            raise typer.Exit(code=1)
        return
    changed = regenerate_flattened_companions()
    typer.echo(f"flattened companions regenerated: {len(changed)} changed")


@app.command("scaffold")
def scaffold(
    ctx: typer.Context,
    check: Annotated[
        bool,
        typer.Option("--check", help="Report drift without writing locale files"),
    ] = False,
) -> None:
    """Update locale files so they match concrete codebase translation keys."""
    if check:
        audit(ctx)
        return
    manager = ctx.obj if isinstance(ctx.obj, LocaleManager) else _default_manager()
    manager.scaffold()
    typer.echo("locale scaffold updated")


@app.command("set")
def set_value(
    ctx: typer.Context,
    locale: Annotated[
        str,
        typer.Argument(help="Locale code to update (e.g. en, es, ca)."),
    ],
    key: Annotated[
        str,
        typer.Argument(help="Dotted locale key to set."),
    ],
    value: Annotated[
        str,
        typer.Argument(help="Replacement locale value."),
    ],
) -> None:
    """Set one locale string leaf."""
    manager = ctx.obj if isinstance(ctx.obj, LocaleManager) else _default_manager()
    try:
        path = manager.set_locale_value(locale, key, value)
    except LocaleError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"updated {path.name}:{key}")


@app.command("set-batch")
def set_batch(
    ctx: typer.Context,
    manifest: Annotated[
        Path,
        typer.Argument(
            help="JSON object mapping locale codes to dotted-key scalar maps.",
        ),
    ],
) -> None:
    """Apply a generated locale migration manifest through the catalogue authority."""
    try:
        payload = json.loads(manifest.read_text(encoding=UTF_8_ENCODING))
    except (OSError, json.JSONDecodeError) as exc:
        raise typer.BadParameter(f"Cannot read locale batch manifest: {exc}", param_hint="manifest") from exc
    if not isinstance(payload, dict):
        raise typer.BadParameter("Locale batch manifest must contain an object", param_hint="manifest")
    manager = ctx.obj if isinstance(ctx.obj, LocaleManager) else _default_manager()
    updated: list[str] = []
    try:
        for locale, raw_values in sorted(payload.items()):
            _set_locale_batch_entry(manager, locale, raw_values, updated)
    except LocaleError as exc:
        raise typer.BadParameter(str(exc), param_hint="manifest") from exc
    typer.echo(f"updated {len(updated)} locale catalogues: {', '.join(updated)}")


@app.command("move")
def move_subtree(
    source: Annotated[
        str,
        typer.Argument(help="Dotted key prefix to relocate (e.g. modelo.schema.347.revision.2008-2024)."),
    ],
    destinations: Annotated[
        list[str],
        typer.Argument(help="One destination prefix for a rename, several for a split."),
    ],
    copy: Annotated[
        bool,
        typer.Option("--copy", help="Leave the source subtree in place instead of releasing it."),
    ] = False,
    drop_undistributed: Annotated[
        bool,
        typer.Option("--drop-undistributed", help="Release source leaves no destination accepted."),
    ] = False,
    on_conflict: Annotated[
        LocaleMoveConflict,
        typer.Option("--on-conflict", help="What to do where a destination already holds a different value."),
    ] = LocaleMoveConflict.REFUSE,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Plan and report the move without writing any catalogue."),
    ] = False,
) -> None:
    """Relocate a dotted key subtree across every catalogue, preserving values."""
    try:
        result = _default_manager().move_locale_subtree(
            source,
            destinations,
            keep_source=copy,
            drop_undistributed=drop_undistributed,
            on_conflict=on_conflict,
            dry_run=dry_run,
        )
    except LocaleError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _echo_move(result)


@app.command("move-revision")
def move_revision(
    modelo: Annotated[
        str,
        typer.Argument(help="Modelo identifier whose revision keys move (e.g. 347)."),
    ],
    source_revision: Annotated[
        str,
        typer.Argument(help="Revision id the catalogues currently carry."),
    ],
    destination_revisions: Annotated[
        list[str],
        typer.Argument(help="Revision id the registry now declares; two for a split."),
    ],
    copy: Annotated[
        bool,
        typer.Option("--copy", help="Leave the source revision's keys in place instead of releasing them."),
    ] = False,
    drop_undistributed: Annotated[
        bool,
        typer.Option(
            "--drop-undistributed",
            help="Release source keys no destination revision declares.",
        ),
    ] = False,
    on_conflict: Annotated[
        LocaleMoveConflict,
        typer.Option("--on-conflict", help="What to do where a destination already holds a different value."),
    ] = LocaleMoveConflict.REFUSE,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Plan and report the move without writing any catalogue."),
    ] = False,
) -> None:
    """Carry a Modelo revision's catalogue keys to the revision ids the registry declares.

    Registry-aware where the generic ``move`` verb is not: each leaf lands only
    where the destination revision actually declares it. That is what makes a
    SPLIT expressible -- one old revision feeding two new ones, each taking the
    casillas it declares rather than both taking a copy of everything.
    """
    registry_keys = scan_modelo_schema_keys()
    source_prefix = _REVISION_PREFIX_TEMPLATE.format(modelo=modelo, revision=source_revision)
    permitted: dict[str, frozenset[str]] = {}
    for revision in destination_revisions:
        prefix = _REVISION_PREFIX_TEMPLATE.format(modelo=modelo, revision=revision)
        declared = frozenset(key for key in registry_keys if key.startswith(f"{prefix}."))
        if not declared:
            raise typer.BadParameter(
                f"The registry declares no keys under {prefix!r}: a revision the registry does not "
                "carry is not a destination. Check the revision id against the registry tree.",
                param_hint="destination_revisions",
            )
        permitted[normalise_key_prefix(prefix)] = declared

    try:
        result = _default_manager().move_locale_subtree(
            source_prefix,
            tuple(permitted),
            keep_source=copy,
            drop_undistributed=drop_undistributed,
            on_conflict=on_conflict,
            dry_run=dry_run,
            permitted_destination_keys=permitted,
        )
    except LocaleError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _echo_move(result)


def _echo_move(result: LocaleSubtreeMoveResult) -> None:
    """Echo one subtree move as a greppable summary plus a bounded sample."""
    plan = result.plan
    counts = {disposition: 0 for disposition in LocaleMoveDisposition}
    for entry in plan.entries:
        counts[entry.disposition] += 1
    typer.echo(
        f"move source={plan.source_prefix} destinations={','.join(plan.destination_prefixes)} "
        f"copy={plan.keep_source} written={counts[LocaleMoveDisposition.WRITE]} "
        f"overwritten={counts[LocaleMoveDisposition.OVERWRITTEN]} "
        f"identical={counts[LocaleMoveDisposition.IDENTICAL]} "
        f"skipped={counts[LocaleMoveDisposition.SKIPPED]} "
        f"released={len(plan.removals)} undistributed={len(plan.undistributed)}",
    )
    for entry in plan.writes[:_MOVE_SAMPLE_SIZE]:
        typer.echo(f"  {entry.locale}: {entry.source_key} -> {entry.destination_key}")
    if len(plan.writes) > _MOVE_SAMPLE_SIZE:
        typer.echo(f"  ... {len(plan.writes) - _MOVE_SAMPLE_SIZE} further leaf write(s)")
    if result.dry_run:
        typer.echo("dry run: no catalogue was written")
        return
    typer.echo(f"rewrote {len(result.written_paths)} catalogue shard(s)")


@app.command("canonicalize-product-identity")
def canonicalize_product_identity(
    ctx: typer.Context,
    locale: Annotated[
        OutputLanguage | None,
        typer.Option("--locale", help="Update only this supported locale catalogue."),
    ] = None,
) -> None:
    """Normalize stale command prefixes in selected catalogues."""
    manager = ctx.obj if isinstance(ctx.obj, LocaleManager) else _default_manager()
    try:
        updated_paths = manager.canonicalize_product_identity_references(locale=locale)
    except LocaleError as exc:
        raise typer.BadParameter(str(exc), param_hint="--locale") from exc
    typer.echo(f"canonicalized product identity references in {len(updated_paths)} locale catalogue(s)")


@app.command("remove")
def remove_value(
    locale: Annotated[
        str,
        typer.Argument(help="Locale code to update."),
    ],
    key: Annotated[
        str,
        typer.Argument(help="Dotted locale key to remove."),
    ],
) -> None:
    """Remove one locale string leaf."""
    try:
        path = _default_manager().remove_locale_value(locale, key)
    except LocaleError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"removed {path.name}:{key}")


@app.command("remove-batch")
def remove_batch(
    ctx: typer.Context,
    manifest: Annotated[
        Path,
        typer.Argument(help="JSON object mapping locale codes to arrays of dotted keys."),
    ],
    ignore_missing: Annotated[
        bool,
        typer.Option("--ignore-missing", help="Report keys that are already absent instead of refusing."),
    ] = False,
) -> None:
    """Remove many locale string leaves through one catalogue authority pass.

    The single-key ``remove`` verb costs one interpreter start per key, so a
    catalogue cleanup of any size was paying minutes of process startup to
    delete map entries. This applies the whole manifest in one pass.

    An absent key REFUSES by default rather than being skipped. The batch
    remover underneath silently ignores a key it cannot find in a sharded
    catalogue, which turns a typo, a stale list or an already-applied manifest
    into a successful-looking no-op -- the failure mode that makes a caller
    believe work happened. ``--ignore-missing`` is the explicit opt-in for
    re-running a manifest, and it still names what it skipped.
    """
    try:
        payload = json.loads(manifest.read_text(encoding=UTF_8_ENCODING))
    except (OSError, json.JSONDecodeError) as exc:
        raise typer.BadParameter(f"Cannot read locale batch manifest: {exc}", param_hint="manifest") from exc
    if not isinstance(payload, dict):
        raise typer.BadParameter("Locale batch manifest must contain an object", param_hint="manifest")

    manager = ctx.obj if isinstance(ctx.obj, LocaleManager) else _default_manager()
    plan: dict[str, tuple[list[str], list[str]]] = {}
    try:
        for locale, raw_keys in sorted(payload.items()):
            _plan_locale_batch_entry(manager, locale, raw_keys, plan)
    except LocaleError as exc:
        raise typer.BadParameter(str(exc), param_hint="manifest") from exc

    absent = _refuse_missing_locale_keys(plan, ignore_missing)

    removed = 0
    try:
        removed = _apply_locale_removal_plan(manager, plan)
    except LocaleError as exc:
        raise typer.BadParameter(str(exc), param_hint="manifest") from exc

    typer.echo(f"removed {removed} locale leaf/leaves from {len([1 for _, (f, _) in plan.items() if f])} catalogue(s)")
    for locale, keys in sorted(absent.items()):
        typer.echo(f"  skipped {len(keys)} already-absent key(s) in {locale}")


if TYPE_CHECKING:
    from .casilla_catalogue_models import CollapseResult
    from .modelo_casilla_catalogue import ModeloCasillaCatalogue


__all__ = ["app"]


def _set_locale_batch_entry(manager: LocaleManager, locale: object, raw_values: object, updated: list[str]) -> None:
    """Set locale batch entry."""
    if not isinstance(locale, str) or not isinstance(raw_values, dict):
        raise LocaleError("Locale batch entries must map one locale code to an object")
    values: dict[str, str | None] = {}
    for key, value in raw_values.items():
        if not isinstance(key, str) or not (isinstance(value, str) or value is None):
            raise LocaleError("Locale batch leaves must be string keys with string or null values")
        values[key] = value
    updated.append(manager.set_locale_values(locale, values).name)


def _plan_locale_batch_entry(
    manager: LocaleManager, locale: object, raw_keys: object, plan: dict[str, tuple[list[str], list[str]]]
) -> None:
    """Plan locale batch entry."""
    if not isinstance(locale, str) or not isinstance(raw_keys, list):
        raise LocaleError("Locale batch entries must map one locale code to an array of dotted keys")
    keys = []
    for key in raw_keys:
        if not isinstance(key, str) or not key.strip():
            raise LocaleError("Locale batch keys must be non-empty strings")
        keys.append(key)
    present = manager.locale_catalogue_keys(locale)
    plan[locale] = ([k for k in keys if k in present], [k for k in keys if k not in present])


def _apply_locale_removal_plan(manager: LocaleManager, plan: dict[str, tuple[list[str], list[str]]]) -> int:
    """Apply locale removal plan."""
    removed = 0
    for locale, (found, _missing) in sorted(plan.items()):
        if not found:
            continue
        manager.remove_locale_values(locale, found)
        removed += len(found)
    return removed


def _refuse_missing_locale_keys(
    plan: dict[str, tuple[list[str], list[str]]], ignore_missing: bool
) -> dict[str, list[str]]:
    """Refuse missing locale keys."""
    absent = {locale: missing for locale, (_, missing) in plan.items() if missing}
    if absent and not ignore_missing:
        detail = "; ".join(f"{locale}: {', '.join(sorted(keys))}" for locale, keys in sorted(absent.items()))
        raise typer.BadParameter(f"Locale keys not found: {detail}", param_hint="manifest")
    return absent


def _echo_key_revision_findings(file_result: LocaleFileAudit) -> None:
    """Echo key revision findings."""
    for candidate in file_result.revision_moves:
        typer.echo(f"  {candidate.render()}")
    for key in file_result.codebase_missing:
        if key not in file_result.move_accounted_missing:
            typer.echo(f"  missing {key}")
    for key in file_result.codebase_extra:
        if key not in file_result.move_accounted_extra:
            typer.echo(f"  extra {key}")


def _refuse_undeclared_casilla_revisions(undeclared: dict[str, tuple[str, ...]]) -> None:
    """Refuse undeclared casilla revisions."""
    sample = {locale: keys[:3] for locale, keys in undeclared.items() if keys}
    typer.echo(
        "refused: casilla keys sit under revision ids the registry does not declare; move them with "
        f"`python -m dev.locales move-revision`: {sample}",
        err=True,
    )
    raise typer.Exit(code=1)


def _count_changed_casilla_resolutions(catalogue: ModeloCasillaCatalogue, result: CollapseResult) -> int:
    """Count changed casilla resolutions."""
    changed = sum(
        1 for coordinate, text in catalogue.resolution(result.working).items() if result.baseline[coordinate] != text
    )
    return changed
