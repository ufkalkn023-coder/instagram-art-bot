#!/usr/bin/env python3
"""Create exclusive Markdown/JSON weekly reports from guarded stored inputs."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.report_feed_dashboard import load_dashboard_inputs, parse_dashboard_args  # noqa: E402
from src.feed_weekly_report import build_weekly_report, render_weekly_markdown, render_weekly_summary  # noqa: E402


def _learning_inputs(args) -> dict:
    """Learning-selection records: R2 run records in --r2 mode (read-only), else the local log.

    A read failure leaves the section empty; it never fails the report.
    """
    from src.learning_selection import load_log

    if not args.r2:
        return {'learning_log': load_log()}
    try:
        import tempfile

        from src.autopilot import PRODUCTION_KEY, SPEC_WRITER_KEY, R2StateStore
        from src.r2_feed_queue import R2PreparedFeedQueue

        store = R2StateStore(R2PreparedFeedQueue(Path(tempfile.mkdtemp(prefix='artfolio-weekly-'))))
        runs = []
        for source, key in (('autopilot', PRODUCTION_KEY), ('spec_writer', SPEC_WRITER_KEY)):
            document = store.read(key)[0] or {}
            runs += [(source, run) for run in document.get('runs') or () if isinstance(run, dict)]
        return {'learning_runs': runs}
    except Exception as error:  # noqa: BLE001 - optional section
        print(f'Learning records unavailable ({type(error).__name__})', file=sys.stderr)
        return {'learning_runs': []}


def _r2_snapshots() -> list:
    """Stored Insights snapshots (read-only). The dashboard loader leaves them out in --r2 mode,
    which left the weekly measurements empty; a read failure keeps them empty and never fails the report."""
    try:
        from src.insights_storage import InsightsStorage

        return InsightsStorage().load_all_snapshots()
    except Exception as error:  # noqa: BLE001 - optional evidence
        print(f'Insights snapshots unavailable ({type(error).__name__})', file=sys.stderr)
        return []


def _r2_queue_packages() -> list:
    """Raw queue entries (read-only) for the cover experiment arms; empty on a read failure."""
    try:
        import tempfile

        from src.r2_feed_queue import R2PreparedFeedQueue

        return R2PreparedFeedQueue(Path(tempfile.mkdtemp(prefix='artfolio-weekly-q-')))._read_manifest()[0].get('packages') or []
    except Exception as error:  # noqa: BLE001 - optional evidence
        print(f'Queue unavailable for the cover arms ({type(error).__name__})', file=sys.stderr)
        return []


def run(argv=None) -> int:
    args, now = parse_dashboard_args(argv)
    try:
        markdown_path, json_path = args.output, args.output.with_suffix('.json')
        if markdown_path == json_path or markdown_path.exists() or json_path.exists():
            raise FileExistsError('Use new Markdown and JSON output paths')
        schedule, queue, history, snapshots, _ = load_dashboard_inputs(args, now=now, include_thumbnails=False)
        if args.r2 and not snapshots:
            snapshots = _r2_snapshots()
        report = build_weekly_report(schedule, queue, history, snapshots, now=now, **_learning_inputs(args),
                                     queue_packages=_r2_queue_packages() if args.r2 else ())
        markdown = render_weekly_markdown(report)
        summary_path = markdown_path.with_name(markdown_path.stem + '-summary.md')
        encoded = json.dumps(report, ensure_ascii=False, indent=2)
        if max(len(markdown.encode()), len(encoded.encode())) > 16_000_000:
            raise ValueError('Weekly report exceeds output bound')
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        with markdown_path.open('x', encoding='utf-8') as destination:
            destination.write(markdown)
        with json_path.open('x', encoding='utf-8') as destination:
            destination.write(encoded + '\n')
        summary_path.write_text(render_weekly_summary(report, os.environ.get('ARTFOLIO_RUN_URL', '')), encoding='utf-8')
        return 0
    except Exception as error:
        print(f'Weekly report failed ({type(error).__name__})', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(run())
