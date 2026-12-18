"""Weekly stored-evidence report; no collection, notification or publication."""
import html
from collections import Counter
from datetime import datetime, timedelta, timezone

from src.feed_analytics import build_feed_analytics_report
from src.feed_operations import build_feed_operations
from src.feed_experiment_report import build_experiment_report
from src.audience_summary import (audience_summary, audience_table, cadence_comparison, cadence_line,
                                  cover_arms_by_publication, cover_comparison, cover_line)
from src.insights_storage import parse_aware_timestamp, utc_timestamp


def build_weekly_report(schedule, queue, history, snapshots, *, now: datetime, learning_log=None,
                        learning_runs=None, queue_packages=None) -> dict:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('Weekly report time must include a timezone')
    timestamp = now.astimezone(timezone.utc)
    start = timestamp - timedelta(days=7)
    # Validate identities across all history before selecting the weekly interval.
    complete = build_feed_analytics_report(history, snapshots, now=timestamp)
    selected = {row['publication_id'] for row in complete['windows']
                if start <= parse_aware_timestamp(row['posted_at']) < timestamp}
    publications = [row for row in history['publications']
                    if isinstance(row, dict) and row.get('id') in selected]
    selected_snapshots = [row for row in snapshots if isinstance(row, dict)
                          and row.get('publication_id') in selected]
    analytics = build_feed_analytics_report({'publications': publications}, selected_snapshots, now=timestamp)
    valid_parents = {row['publication_id']: row['publication_format'] for row in analytics['windows']}
    counts = Counter(valid_parents.values())
    # Experiment arms need observations across weeks at the normal Feed cadence.
    experiments = build_experiment_report(history, snapshots, now=timestamp)
    experiments['period'] = {
        'basis': 'All validated stored publications before report generation',
        'end': utc_timestamp(timestamp),
    }
    return {'schema_version': 1, 'generated_at': utc_timestamp(timestamp),
            'period': {'start': utc_timestamp(start), 'end': utc_timestamp(timestamp),
                       'basis': 'Published in [start, end); stored measurements available at generation time'},
            'publication_counts': {name: counts[name] for name in ('single', 'carousel')},
            'analytics': analytics, 'source_diagnostics': complete['diagnostics'],
            'experiments': experiments,
            'operations': build_feed_operations(schedule, queue, history, snapshots, now=timestamp),
            'learning': summarize_learning_week(learning_log or (), start=start, end=timestamp,
                                                runs=learning_runs),
            'audience': audience_summary(history['publications'], snapshots, now=timestamp, days=7),
            'cadence': cadence_comparison(history['publications'], snapshots, now=timestamp),
            'cover': cover_comparison(history['publications'], snapshots,
                                      cover_arms_by_publication(history['publications'], queue_packages or ()),
                                      now=timestamp),
            'winner': None, 'auto_promote': False}


def summarize_learning_week(rows, *, start: datetime, end: datetime, runs=None) -> dict:
    """How learning selection changed ordering in [start, end).

    ``runs`` are run records that carry a ``learning`` summary (autopilot production.json and
    spec writer runs in R2, as the GitHub weekly job sees them); when given they are the
    source. Otherwise ``rows`` are decision lines from the local learning_selection.jsonl.
    """
    kinds: Counter = Counter()
    sources: Counter = Counter()
    moves: list[dict] = []
    if runs is not None:
        for source, run in runs:
            learning = run.get('learning') if isinstance(run, dict) else None
            at = parse_aware_timestamp(run.get('started_at')) if isinstance(run, dict) else None
            if not isinstance(learning, dict) or at is None or not start <= at < end:
                continue
            kinds.update({str(k): int(v) for k, v in (learning.get('kinds') or {}).items()})
            sources[source] += int(learning.get('decisions') or 0)
            moves += [{'source': source, 'item_id': m.get('item_id'), 'base_position': m.get('from'),
                       'new_position': m.get('to'), 'kind': m.get('kind'), 'effect': m.get('effect'),
                       'confidence': m.get('confidence'), 'features': m.get('features') or []}
                      for m in learning.get('largest_moves') or () if isinstance(m, dict)]
        moved_count = sum(int((run.get('learning') or {}).get('moved') or 0) for _, run in runs
                          if isinstance(run, dict) and isinstance(run.get('learning'), dict)
                          and (at := parse_aware_timestamp(run.get('started_at'))) is not None and start <= at < end)
    else:
        week = [row for row in rows if isinstance(row, dict)
                and (at := parse_aware_timestamp(row.get('at'))) is not None and start <= at < end]
        kinds.update(str(row.get('kind')) for row in week)
        sources.update(str(row.get('source')) for row in week)
        moves = [{key: row.get(key) for key in ('source', 'item_id', 'base_position', 'new_position', 'kind',
                                                'effect', 'confidence', 'features')}
                 for row in week if row.get('moved')]
        moved_count = len(moves)
    slots = kinds['explore'] + kinds['exploit']
    largest = sorted(moves, key=lambda row: -abs(int(row.get('base_position') or 0) - int(row.get('new_position') or 0)))
    return {
        'decisions': sum(kinds.values()), 'sources': dict(sorted(sources.items())), 'kinds': dict(sorted(kinds.items())),
        'moved': moved_count, 'exploration_share': round(kinds['explore'] / slots, 3) if slots else None,
        'largest_moves': largest[:5],
    }


def _rate_cell(rate: dict | None) -> str:
    if not rate:
        return 'kullanılamıyor / 0'
    value = 'kullanılamıyor' if rate['mean_rate'] is None else f"{rate['mean_rate']:.1%}"
    return f"{value} / {rate['observations']}"


def _learning_lines(learning: dict | None) -> list[str]:
    lines = ['', '## Öğrenme seçimi nasıl etkiledi', '']
    if not learning or not learning.get('decisions'):
        return lines + ['Bu hafta öğrenme seçimi kaydı yok: `ARTFOLIO_LEARNING_SELECTION` kapalı ya da henüz çalışmadı. '
                        'Konu ve paket sırası bugünkü rotasyon kurallarıyla belirlendi.']
    kinds = learning['kinds']
    share = learning.get('exploration_share')
    lines += [f"Karar: {learning['decisions']} · Kaynak: " + ', '.join(f'{k} {v}' for k, v in learning['sources'].items()),
              f"Yerinde kalan (kanıt yok): {kinds.get('baseline', 0)} · Öğrenmeyle seçilen: {kinds.get('exploit', 0)} · "
              f"Keşif: {kinds.get('explore', 0)}" + (f' (gerçekleşen keşif payı {share:.0%})' if share is not None else ''),
              f"Sırası değişen: {learning['moved']}",
              'Öğrenme yalnız sırayı değiştirir; kapı kararı, kürasyon ve kapak kuralları aynı kalır.']
    if learning['largest_moves']:
        lines += ['', '| Kaynak | Konu | Eski sıra → yeni sıra | Tür | Etki (puan) | Güven | Ana sinyal |',
                  '| --- | --- | --- | --- | --- | --- | --- |']
        for move in learning['largest_moves']:
            feature = (move.get('features') or [{}])[0].get('key', '-')
            item = str(move.get('item_id')).replace('|', '\\|')
            lines.append(f"| {move.get('source')} | {item} | {move.get('base_position')} → {move.get('new_position')} | "
                         f"{move.get('kind')} | {move.get('effect')} | {move.get('confidence')} | {feature} |")
    return lines


def render_weekly_summary(report: dict, run_url: str = '') -> str:
    """Short weekly comment for the "Daily Feed report" issue: who saw what, then the full report link."""
    lines = [f"## Artfolio haftalık özet · {report['period']['end'][:10]}", '',
             *audience_table(report.get('audience'))[2:]]
    for extra in (cadence_line(report.get('cadence')), cover_line(report.get('cover'))):
        if extra:
            lines += ['', extra[2:]]
    if run_url:
        lines += ['', f'Tam rapor: {run_url}']
    return '\n'.join(lines) + '\n'


def render_weekly_markdown(report: dict) -> str:
    analytics, operations = report['analytics'], report['operations']
    summary = analytics['summary']
    lines = ['# Haftalık Feed raporu', '',
             f"Dönem (UTC): {report['period']['start']} ≤ yayın < {report['period']['end']}",
             f"Rapor zamanı: {report['generated_at']}", '',
             f"Yayın: **{summary['feed_publications']}** · Tekli: {report['publication_counts']['single']} · Carousel: {report['publication_counts']['carousel']}",
             'Her parent gönderi bir yayındır; sayfalar veya ölçüm saatleri yayın sayısını artırmaz.', '',
             *audience_table(report.get('audience')), '',
             *([cadence_line(report.get('cadence'))[2:], ''] if report.get('cadence') else []),
             '## Ölçüm kapsamı', '',
             f"Tamamlanan: {summary['complete_windows']} · Kısmi: {summary['partial_windows']} · Kaçırılan: {summary['missed_windows']} · Vadesi gelen: {summary['due_windows']} · Bekleyen: {summary['pending_windows']}",
             'Kaçırılan pencere eksik ölçümdür, kaçırılmış yayın değildir. Yeni gönderilerin ileriki ölçüm saatleri henüz beklemede olabilir.', '',
             '## Aynı hedef yaştaki ölçümler', '',
             '| Format | Hedef yaş | Kullanılabilir / uygun | Ortalama erişim | Gönderme oranı / gözlem | Kaydetme oranı / gözlem | Profil ziyareti oranı / gözlem | Takip oranı / gözlem |',
             '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for cohort in analytics['cohorts']:
        if not cohort['eligible_publications']:
            continue
        reach = 'kullanılamıyor' if cohort['reach']['mean'] is None else f"{cohort['reach']['mean']:.1f}"
        # Sends (shares per reach) are the strongest reach signal for non-followers, so
        # the report shows them next to saves; the learning model already weights both.
        share, save, visits, follows = (_rate_cell(cohort['rates'].get(name)) for name in
                                        ('share_rate', 'save_rate', 'profile_visit_rate', 'follow_rate'))
        lines.append(f"| {cohort['publication_format']} | {cohort['target_age_hours']} saat | {cohort['usable_publications']} / {cohort['eligible_publications']} | {reach} | {share} | {save} | {visits} | {follows} |")
    lines += ['', 'Eksik metrik sıfır değildir. Karşılaştırmalar betimseldir; minimum 5 gözlem gerekir. Otomatik kazanan seçilmez.', '',
              '## Sistem ve içerik stoğu', '',
              f"Zamanlayıcı: {operations['schedule'].get('status', 'UNKNOWN')}",
              f"Hazır: {operations['queue']['ready']} · Süresi dolmuş: {operations['queue']['expired']} · Sahiplenilmiş: {operations['queue']['claimed']} · Karantina: {operations['queue']['quarantined']}",
              f"Ölçüm güncelliği: {operations['analytics']['freshness']}",
              'Kuyruk sayıları manifest durumudur; gerçek tüketimde haklar, görseller ve geçmiş yeniden doğrulanır.', '',
              'Rapor yalnız kayıtlı verileri okur; yayın veya yeni ölçüm başlatmaz.']
    experiments = report.get('experiments', {})
    comparisons = [*experiments.get('comparisons', []), *experiments.get('cover_comparisons', [])]
    lines += ['', '## Deney gözlemleri · birikimli', '',
              'Deneyler yalnız bu haftayı değil, rapor zamanına kadar doğrulanmış tüm kayıtlı yayınları kapsar.', '',
              'Kapak ve açıklama ayrı deneylerdir. Aynı tema, hedef yaş ve sabit karşı faktör korunur; her kolda minimum 5 gözlem gerekir. Otomatik kazanan seçilmez.']
    if not comparisons:
        lines += ['', 'Henüz kayıtlı karşılaştırılabilir deney ataması yok.']
    else:
        lines += ['', '| Değişken | Tema | Hedef yaş | Kol | Kaydetme oranı / gözlem |',
                  '| --- | --- | --- | --- | --- |']
        for comparison in comparisons:
            theme = html.escape(comparison['theme_id']).replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')
            for arm, rates in comparison['arms'].items():
                rate = rates['save_rate']
                value = 'kullanılamıyor' if rate['mean_rate'] is None else f"{rate['mean_rate']:.1%}"
                lines.append(f"| {comparison['variable']} | {theme} | {comparison['target_age_hours']} saat | {arm} | {value} / {rate['observations']} |")
    lines += _learning_lines(report.get('learning'))
    return '\n'.join(lines) + '\n'
