"""End-of-day report for the owner and the publication half of the safety brake.

Built after the daily publication window (17:17-23:17 UTC). Pure functions: the script
``scripts/report_feed_daily.py`` reads R2 state and calls these; the workflow sends the result
to the "Daily Feed report" issue of the private reports repository (GitHub emails the owner).

The report is in Turkish because it is written for the owner, not for viewers.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

PRODUCTION_SILENT_HOURS = 48
LIBRARY_SILENT_HOURS = 48
SPEC_WRITER_SILENT_HOURS = 48
BACKUP_SILENT_DAYS = 8  # weekly backup plus a day of slack
LOW_STOCK_DAYS = 3
BRAKE_AFTER_DAYS_WITHOUT_PUBLICATION = 2
REASON_LABELS_TR = {
    "rights": "hak/lisans",
    "text": "metin kuralı",
    "image": "görsel (kırpma, kapak, konu terimi, yanlış görsel)",
    "repetition": "tekrar (90 gün / kuyruk)",
    "publisher_block": "yayıncının engellediği eser (eski yayın, Met, Smithsonian)",
    "search": "caption girişinde konu terimi yok",
    "editorial_quality_failed": "editoryal kalite kapısı",
    "caption_fact_errors": "olgu kontrolü",
    "template_copy": "model metni yok",
    "approval_blocker": "inceleme gerekiyor (hakem/kapak iddiası)",
    "story_similarity_blocked": "hikâye benzerliği",
    "production_error": "üretim hatası",
    "preflight_failed": "teknik ön kontrol",
}


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def publication_title(row: Mapping[str, Any]) -> str:
    """Theme when the publication has one, else the caption's first sentence, else its id."""
    for key in ("carousel_theme", "theme", "title"):
        if str(row.get(key) or "").strip():
            return str(row[key]).strip()
    caption = str(row.get("caption") or "").strip()
    if caption:
        first = caption.split("\n", 1)[0].split(". ", 1)[0].strip()
        return first if len(first) <= 90 else first[:87].rsplit(" ", 1)[0] + "..."
    return str(row.get("id") or "?")


def publications_since(history: Sequence[Mapping[str, Any]], since: datetime) -> list[Mapping[str, Any]]:
    rows = [r for r in history if (_parse(r.get("posted_at")) or since - timedelta(seconds=1)) >= since]
    return sorted(rows, key=lambda r: _parse(r.get("posted_at")))


def _runs_since(production: Mapping[str, Any] | None, since: datetime) -> list[Mapping[str, Any]]:
    return [r for r in (production or {}).get("runs", []) if (_parse(r.get("started_at")) or since) >= since]


# Autopilot queue sync (src/feed_queue_sync.py): result key -> report wording.
QUEUE_SYNC_LABELS_TR = {
    "released": "R2'ye ulaşmamış {n} yerel kayıt temizlendi",
    "withdrawn_from_r2": "reddedilmiş {n} paket yayın kuyruğundan çekildi",
    "approved_not_in_r2": "onaylı {n} paket yayın kuyruğunda yok",
    "dropped_in_r2": "onaylı {n} paket yayımlanmadan elendi",
    "settled_published": "sonucu açık kalmış {n} paketin yayımlandığı doğrulandı",
    "settled_not_published": "sonucu açık kalmış {n} paketin yayımlanmadığı doğrulandı",
}


# Why a day without an attempt had none (the last run's action); anything else needed no package.
IDLE_PRODUCTION_TR = {
    "waiting_for_queue": "kuyruk durumu yüzünden durdu",
    "waiting_for_specs": "sırada hazır spec yok, spec yazarı bekleniyor",
    "braked": "güvenlik freni devrede, üretilmedi",
    "crashed": "son çalışma yarıda çöktü",
    "busy": "başka bir ağır iş sürdüğü için çalışamadı",
    "no_run": "son 24 saatte çalışma kaydı yok",
}


def _run_note(run: Mapping[str, Any]) -> str:
    return "; ".join(str(n) for n in run.get("notes") or ["neden yazılmadı"])[:200]


def _queue_sync_summary(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What the day's runs cleaned; what is still open (missing packages, an error) from the last run."""
    syncs = [r["queue_sync"] for r in runs if isinstance(r.get("queue_sync"), Mapping)]
    out: dict[str, Any] = {key: list(dict.fromkeys(i for s in syncs for i in s.get(key) or []))
                           for key in QUEUE_SYNC_LABELS_TR}
    out["approved_not_in_r2"] = list(syncs[-1].get("approved_not_in_r2") or []) if syncs else []
    out["error"] = syncs[-1].get("error") if syncs else None
    return out


def queue_sync_line(sync: Mapping[str, Any] | None) -> str | None:
    """One line when the sync changed or found something; a routine mirror says nothing."""
    sync = sync or {}
    parts = [label.format(n=len(sync[key])) + f" ({', '.join(sync[key][:5])}{' ...' if len(sync[key]) > 5 else ''})"
             for key, label in QUEUE_SYNC_LABELS_TR.items() if sync.get(key)]
    if sync.get("error"):
        parts.append(f"yapılamadı ({sync['error']}), sonraki çalışma yeniden dener")
    return f"- Kuyruk eşitleme: {'; '.join(parts)}." if parts else None


def build_daily_report(*, now: datetime, history: Sequence[Mapping[str, Any]], stock: Mapping[str, Any],
                       production: Mapping[str, Any] | None, brake: Mapping[str, Any] | None,
                       schedule: Mapping[str, Any], errors: Sequence[str] = (),
                       library: Mapping[str, Any] | None = None,
                       spec_writer: Mapping[str, Any] | None = None,
                       backup: Mapping[str, Any] | None = None,
                       audience: Mapping[str, Any] | None = None,
                       cadence: Mapping[str, Any] | None = None,
                       cover: Mapping[str, Any] | None = None,
                       followers: Mapping[str, Any] | None = None,
                       reach: Mapping[str, Sequence[str]] | None = None) -> dict[str, Any]:
    since = now - timedelta(hours=24)
    published = publications_since(history, since)
    runs = _runs_since(production, since)
    approved = [a for r in runs for a in r.get("approved") or []]
    attempts = sum(int(r.get("attempts") or 0) for r in runs)
    failures = sum(int(r.get("gate_failures") or 0) for r in runs)
    reasons: Counter = Counter()
    for run in runs:
        reasons.update(run.get("failure_reasons") or {})
    # Topics skipped because the publish_ready library cannot fill them: not gate failures.
    coverage_skips = list(dict.fromkeys(t for r in runs for t in r.get("coverage_skips") or []))
    diversity_holds = sum(len(r.get("diversity_holds") or []) for r in runs)
    diversity_relaxed = sum(len(r.get("diversity_relaxed") or []) for r in runs)
    # Infrastructure failures (owner decision 2026-12-18) are neither gate failures nor judged.
    infra = sum(len(r.get("infra_failures") or []) for r in runs)
    spec_skips = list(dict.fromkeys(k for r in runs for k in r.get("spec_skips") or []))
    judged = attempts - infra
    queue_sync = _queue_sync_summary(runs)
    problems = [*errors, *(reach or {}).get("problems", ())]
    from src.audience_summary import cadence_mismatch

    mismatch = cadence_mismatch(cadence, schedule.get("cadence"))
    if mismatch:
        problems.append(mismatch)
    if not published:
        problems.append(f"Son 24 saatte yayın yok (zamanlayıcı: {schedule.get('status', 'UNKNOWN')}).")
    last_run = _parse((production or {}).get("last_run_at"))
    if last_run is None or now - last_run > timedelta(hours=PRODUCTION_SILENT_HOURS):
        problems.append("Autopilot 48 saattir çalışmadı; üretim Mac'i kapalı ya da launchd işi durmuş olabilir.")
    days = stock.get("stock_days")
    if isinstance(days, int) and days < LOW_STOCK_DAYS:
        problems.append(f"Kuyrukta yalnızca {days} günlük stok var.")
    unsettled = list(stock.get("unsettled") or [])
    if unsettled:
        problems.append(f"Kuyrukta yayın sonucu belirsiz {len(unsettled)} paket var ({', '.join(unsettled[:5])}); "
                        "eserleri kilitli kalır, üretim ve diğer paketler sürer.")
    last_action = str(runs[-1].get("action") or "") if runs else "no_run"
    if last_action == "waiting_for_queue":
        problems.append("Autopilot kuyruk durumunu okuyamadığı için üretim yapmadı: " + _run_note(runs[-1]))
    crashed = [r for r in runs if r.get("action") == "crashed"]
    if crashed:
        problems.append(f"Autopilot son 24 saatte {len(crashed)} kez yarıda çöktü, son neden: {_run_note(crashed[-1])} "
                        "(~/Library/Logs/Artfolio/autopilot.err.log).")
    if runs and all(r.get("action") == "busy" for r in runs):
        problems.append("Autopilot son 24 saatte hiç çalışamadı: başka bir ağır iş kilidi tutuyordu.")
    library_last = _parse((library or {}).get("finished_at"))
    if library_last is None:  # never reported: first run still ahead, or its R2 write failed
        problems.append("Kütüphane gece görevinden hiç özet yok; ilk çalışması henüz olmadı ya da özet R2'ye "
                        "yazılamadı (yerel kayıt: ~/Library/Logs/Artfolio/library-nightly.log).")
    elif now - library_last > timedelta(hours=LIBRARY_SILENT_HOURS):
        problems.append("Kütüphane gece görevi 48 saattir rapor vermedi; üretim Mac'i kapalı ya da launchd işi durmuş olabilir.")
    writer = spec_writer_summary(spec_writer)
    if writer is not None:
        if writer["state"] == "not_logged_in":
            problems.append("Spec yazarı çalışamadı: bu Mac'te claude oturumu kapalı. Terminalde `claude` açıp /login yapın.")
        elif writer["state"] == "usage_limit":
            problems.append("Spec yazarı Claude kullanım limitine takıldı; yarın gece yeniden dener.")
        elif writer["state"] not in {"ok", "skipped_stock_ok", "dry_run"}:
            problems.append(f"Spec yazarının son çalışması hatayla bitti ({writer['state']}); yarın gece yeniden dener "
                            "(~/Library/Logs/Artfolio/spec-writer.err.log).")
        last_writer = _parse(writer.get("at"))
        if last_writer is None or now - last_writer > timedelta(hours=SPEC_WRITER_SILENT_HOURS):
            problems.append("Spec yazarı 48 saattir çalışmadı; üretim Mac'i kapalı ya da launchd işi durmuş olabilir.")
    problems += backup_problems(backup, now)
    if (brake or {}).get("engaged"):
        problems.append(f"Güvenlik freni devrede: {(brake or {}).get('reason')} ({(brake or {}).get('detail', '')}).")
    return {
        "schema_version": 1,
        "generated_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "published": [{"title": publication_title(r),
                       "permalink": r.get("permalink"), "posted_at": r.get("posted_at")} for r in published],
        "stock_days": days,
        "ready_count": stock.get("ready_count"),
        "production": {"runs": len(runs), "attempts": attempts, "approved": len(approved),
                       "approved_titles": [a.get("title") for a in approved], "gate_failures": failures,
                       "pass_rate": round((judged - failures) / judged, 3) if judged > 0 else None,
                       "failure_reasons": dict(reasons), "coverage_skips": coverage_skips,
                       "diversity_holds": diversity_holds, "diversity_relaxed": diversity_relaxed,
                       "infra_failures": infra, "spec_skips": spec_skips, "queue_sync": queue_sync,
                       "last_action": last_action},
        "brake": dict(brake or {"engaged": False}),
        "audience": dict(audience) if audience else None,
        "cadence": dict(cadence) if cadence else None,
        "cover": dict(cover) if cover else None,
        "followers": dict(followers) if followers else None,
        "reach_lines": list((reach or {}).get("lines", ())),  # src/reach_report.py
        "library": library_summary(library),
        "spec_writer": writer,
        "schedule_status": schedule.get("status"),
        "problems": problems,
    }


def backup_problems(backup: Mapping[str, Any] | None, now: datetime) -> list[str]:
    """Weekly off-site backup (scripts/offsite_backup.py); silent until its first run reports."""
    if not backup:
        return []
    if backup.get("state") == "partial":
        return ["Haftalık şifreli yedek eksik: yerel veriler yedeklendi ama R2'deki yayın durumu okunamadı "
                "(~/Library/Logs/Artfolio/offsite-backup.err.log)."]
    if backup.get("state") != "ok":
        return [f"Haftalık şifreli yedek başarısız oldu: {backup.get('error') or 'sebep yok'} "
                "(~/Library/Logs/Artfolio/offsite-backup.err.log)."]
    finished = _parse(backup.get("finished_at"))
    if finished is None or now - finished > timedelta(days=BACKUP_SILENT_DAYS):
        return [f"Haftalık şifreli yedek {BACKUP_SILENT_DAYS} gündür alınmadı; üretim Mac'i kapalı ya da "
                "launchd işi durmuş olabilir."]
    return []


def library_summary(library: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The nightly job's counts for the report: works judged and added last night, totals now.

    ``night`` counts works a Feed post can use, from both the verify and the promote step. A summary written
    before 2026-12-23 has no such key and falls back to its promote step.
    """
    if not library:
        return None
    run = library.get("promote") or {}
    night = library.get("night") or {"checked": run.get("checked"), "added": run.get("promoted")}
    totals = library.get("library") or {}
    collect = library.get("collect") or {}
    return {"finished_at": library.get("finished_at"), "checked": int(night.get("checked") or 0),
            "added": int(night.get("added") or 0), "publish_ready": totals.get("publish_ready"),
            "remaining": totals.get("remaining"),
            "collect_paused_waiting": collect.get("waiting") if collect.get("status") == "skipped_backlog" else None,
            "topics_now_ready": list(library.get("topics_now_ready") or [])}


def _n(value: Any) -> str:
    return f"{value:,}".replace(",", ".") if isinstance(value, int) else "?"


def spec_writer_summary(document: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Last night's Claude spec writer run (scripts/spec_writer.py run); None before the first run."""
    runs = (document or {}).get("runs") or []
    if not runs:
        return None
    run = runs[-1]
    return {"at": run.get("finished_at") or run.get("started_at"), "state": run.get("state"),
            "topics": int(run.get("topics_planned") or 0), "promoted": len(run.get("promoted") or []),
            "review_rejected": len(run.get("review_rejected") or []),
            # code floor and the full gate on the isolated Studio build
            "code_rejected": len(run.get("code_floor_rejected") or []) + len(run.get("gate_rejected") or [])}


def spec_writer_line(writer: Mapping[str, Any] | None) -> str | None:
    if writer is None:
        return None
    if writer["state"] == "skipped_stock_ok":
        return "- Spec yazarı: stok yeterli, bu gece yazılmadı."
    return (f"- Spec yazarı: {writer['topics']} konu denendi, {writer['promoted']} spec onaylandı, "
            f"{writer['review_rejected']} inceleme reddi, {writer['code_rejected']} kod kontrolü reddi.")


def library_line(library: Mapping[str, Any] | None) -> str:
    if not library:
        return "- Kütüphane: gece görevinden özet yok."
    line = (f"- Kütüphane: Feed'in kullanabileceği {_n(library.get('publish_ready'))} eser hazır; son gece "
            f"{_n(library['checked'])} eser kontrol edildi, {_n(library['added'])} eser eklendi; "
            f"kalan {_n(library.get('remaining'))}.")
    if library.get("collect_paused_waiting") is not None:
        line += f" Denetim sırasında {_n(library['collect_paused_waiting'])} eser var, bu yüzden yeni eser toplanmadı."
    ready = library.get("topics_now_ready") or []
    if ready:
        line += f" Yeterli esere ulaşan konu ({len(ready)}): " + ", ".join(ready[:6]) + (" ..." if len(ready) > 6 else "") + "."
    return line


def render_daily_markdown(report: Mapping[str, Any]) -> str:
    lines = [f"## Artfolio günlük rapor · {report['generated_at'][:10]}", ""]
    if report["published"]:
        for row in report["published"]:
            link = row.get("permalink") or "link yok"
            lines.append(f"- Yayımlandı: **{row['title']}** · {link}")
    else:
        lines.append("- Son 24 saatte yayımlanan gönderi yok.")
    days = report.get("stock_days")
    lines.append(f"- Kuyruk: {days if days is not None else '?'} günlük onaylı stok ({report.get('ready_count') or 0} paket).")
    from src.audience_summary import audience_line, cadence_line, cover_line

    from src.follower_count import follower_line

    for line in (follower_line(report.get("followers")), *report["reach_lines"], audience_line(report.get("audience")),
                 cadence_line(report.get("cadence")), cover_line(report.get("cover"))):
        if line:
            lines.append(line)
    production = report["production"]
    if production["attempts"] and production["pass_rate"] is not None:
        reasons = ", ".join(f"{REASON_LABELS_TR.get(k, k)} {v}" for k, v in sorted(production["failure_reasons"].items()))
        lines.append(f"- Üretim: {production['approved']} paket onaylandı, kalite kapısından {production['gate_failures']} "
                     f"paket düştü (geçme oranı %{round(production['pass_rate'] * 100)})" + (f"; sebepler: {reasons}." if reasons else "."))
    elif not production.get("coverage_skips"):
        lines.append("- Üretim: " + IDLE_PRODUCTION_TR.get(production.get("last_action"), "bugün yeni paket gerekmedi") + ".")
    skips = production.get("coverage_skips") or []
    if skips:
        lines.append(f"- Kapsam yok, atlandı ({len(skips)}): " + ", ".join(skips[:8])
                     + (" ..." if len(skips) > 8 else "") + ".")
    if production.get("infra_failures"):
        lines.append(f"- Altyapı: {production['infra_failures']} deneme R2/ağ hatasıyla yarım kaldı; frene sayılmadı, "
                     "sonraki çalışma yeniden dener.")
    sync_line = queue_sync_line(production.get("queue_sync"))
    if sync_line:
        lines.append(sync_line)
    spec_skips = production.get("spec_skips") or []
    if spec_skips:
        lines.append(f"- Atlanan spec ({len(spec_skips)}, dosyası değişene kadar denenmez): " + ", ".join(spec_skips[:8])
                     + (" ..." if len(spec_skips) > 8 else "") + ".")
    holds, relaxed = production.get("diversity_holds") or 0, production.get("diversity_relaxed") or 0
    if holds:
        lines.append(f"- Çeşitlilik: {holds} paket müze/tür payı sınırı yüzünden bekletildi"
                     + (f"; {relaxed} kez uygun paket çıkmadı, sınırı en az aşan onaylandı." if relaxed else "."))
    lines.append(library_line(report.get("library")))
    writer_line = spec_writer_line(report.get("spec_writer"))
    if writer_line:
        lines.append(writer_line)
    problems = report.get("problems") or []
    lines.append(f"- Hata: {problems[0]}" if len(problems) == 1 else
                 "- Hata: " + " · ".join(problems) if problems else "- Bugün sorun yok.")
    if (report.get("brake") or {}).get("engaged"):
        release = "`python scripts/autopilot.py release-brake --apply --reason \"...\"`"
        if report.get("schedule_status") == "PAUSED":
            lines += ["", "Fren devredeyken autopilot üretmez ve zamanlayıcı duraklatılmıştır. Sebebi giderdikten sonra: "
                      f"{release}, ardından "
                      "`python scripts/manage_feed_schedule.py enable-continuous ...` (docs/AUTOPILOT.md)."]
        else:
            lines += ["", "Fren devredeyken autopilot üretmez; zamanlayıcı duraklatılmadı "
                      f"(durumu: {report.get('schedule_status') or 'UNKNOWN'}). Sebebi giderdikten sonra: "
                      f"{release} (docs/AUTOPILOT.md)."]
    return "\n".join(lines) + "\n"


def update_publication_streak(previous: Mapping[str, Any] | None, *, published_today: bool, today: str,
                              attempted: bool | None = True) -> dict[str, Any]:
    """Consecutive report days without a publication (one count per calendar day).

    ``attempted`` says whether the publish step actually ran in the last 24 hours. A day
    without a publication in which GitHub never ran the publish step (dropped scheduled
    runs, 2026-12-11/12) is a scheduler problem, not a publication failure: it does not
    count toward the brake and is kept as ``scheduler_missed_days``. ``None`` (unknown)
    counts, so the brake still works when the evidence cannot be read.
    """
    previous = previous or {}
    if previous.get("last_report_date") == today:
        return dict(previous)
    streak = int(previous.get("days_without_publication", 0))
    missed = int(previous.get("scheduler_missed_days", 0))
    if published_today:
        streak, missed = 0, 0
    elif attempted is False:
        missed += 1
    else:
        streak += 1
    return {"last_report_date": today, "days_without_publication": streak, "scheduler_missed_days": missed}


def publication_brake_needed(streak: Mapping[str, Any]) -> bool:
    return int(streak.get("days_without_publication", 0)) >= BRAKE_AFTER_DAYS_WITHOUT_PUBLICATION
