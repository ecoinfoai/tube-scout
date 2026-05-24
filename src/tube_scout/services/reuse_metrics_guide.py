"""Korean metrics-guide PDF rendering (spec 024 Stream V, T034).

Lazy-imports ``markdown`` (R-9 decision) + ``weasyprint`` (PDF extra,
function-local per CLAUDE.md §5 main-venv invariant) so that the
default project ``.venv`` stays lean. The 교무과 facing PDF is rendered
on-demand by the CLI subcommand ``tube-scout reuse metrics-guide
render`` (T035) — the rest of the runtime never imports this module.

References:
    specs/024-reuse-enrichment-cleanup/contracts/reuse_metrics_guide_cli.md
    specs/024-reuse-enrichment-cleanup/spec.md FR-013, FR-014.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["render_pdf"]


def render_pdf(markdown_path: Path, output_path: Path) -> bool:
    """Render the Korean metrics-guide Markdown to a PDF.

    Lazy-imports ``markdown`` + ``weasyprint`` inside the function body
    so the heavy WeasyPrint native deps (cairo / pango) and the
    ``markdown`` Python package are only loaded when the operator
    actually invokes ``tube-scout reuse metrics-guide render``. This
    keeps the main project ``.venv`` lean (CLAUDE.md §5 invariant).

    Args:
        markdown_path: Path to the source Markdown file (typically
            ``docs/reuse-metrics-guide.md``). Must exist on disk;
            missing source raises :class:`FileNotFoundError` at the
            boundary so the CLI can translate to exit code 11.
        output_path: Destination PDF path. The parent directory is
            created if missing; an unwritable path surfaces as
            :class:`OSError` so the CLI can translate to exit code 12.

    Returns:
        ``True`` on a successful PDF render. ``False`` when either
        ``markdown`` or ``weasyprint`` cannot be imported (the CLI
        translates this to exit code 13 + Korean ``uv sync --extra
        pdf`` hint). The caller decides what fallback to surface —
        the service itself never deletes or moves the source.

    Raises:
        FileNotFoundError: ``markdown_path`` does not exist on disk.
        OSError: ``output_path`` parent could not be created or the
            file could not be written.
    """
    # ── Boundary: source-file existence ──────────────────────────────
    if not markdown_path.exists():
        raise FileNotFoundError(
            f"Markdown source not found: {markdown_path}"
        )

    # ── Lazy import: function-local per CLAUDE.md §5 + spec 024 R-9 ──
    try:
        import markdown  # noqa: PLC0415 — lazy by design
    except ImportError:
        return False
    try:
        import weasyprint  # noqa: PLC0415 — lazy by design
    except ImportError:
        return False
    # Guard against ``monkeypatch.setitem(sys.modules, "weasyprint",
    # None)`` used in unit tests to simulate a missing optional dep.
    if weasyprint is None:
        return False

    # ── Markdown → HTML conversion ───────────────────────────────────
    md_text = markdown_path.read_text(encoding="utf-8")
    html_body = markdown.markdown(
        md_text,
        extensions=["tables", "fenced_code"],
    )
    # WeasyPrint needs a well-formed document; wrap the body in a
    # minimal HTML5 envelope with a UTF-8 declaration so Korean
    # characters render correctly without explicit font fallback.
    html_doc = (
        "<!doctype html><html lang=\"ko\"><head>"
        "<meta charset=\"utf-8\">"
        "<title>재사용 의심 분류기 메트릭 산출 설명서</title>"
        "<style>"
        "body { font-family: sans-serif; max-width: 800px; "
        "       margin: 24px auto; padding: 0 24px; color: #222; }"
        "h1 { color: #1a73e8; }"
        "h2 { color: #444; border-bottom: 2px solid #eee; padding-bottom: 4px; }"
        "table { border-collapse: collapse; width: 100%; font-size: 0.9em; }"
        "th, td { border: 1px solid #ddd; padding: 6px 10px; }"
        "thead th { background: #f5f5f5; }"
        "code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; "
        "            background: #f7f7f7; padding: 2px 4px; border-radius: 3px; }"
        "pre { padding: 10px; overflow-x: auto; }"
        "</style></head><body>"
        f"{html_body}"
        "</body></html>"
    )

    # ── HTML → PDF via WeasyPrint ────────────────────────────────────
    output_path.parent.mkdir(parents=True, exist_ok=True)
    weasyprint.HTML(string=html_doc).write_pdf(str(output_path))
    return True
