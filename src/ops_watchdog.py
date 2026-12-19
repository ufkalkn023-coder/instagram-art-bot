"""Feed watchdog: early, read-only alarms for silent publication stops.

The daily report and the brake look back once a day and only act after two days without a
publication. The watchdog runs every few hours and names the usual causes of a silent stop
as soon as they show:

* no publication for ``NO_PUBLICATION_HOURS`` (26 h: a full daily window plus slack),
* a workflow the Feed depends on is disabled (GitHub disables scheduled workflows after 60
  days without repository activity, and a manual disable is easy to forget),
* the schedule is not publishing: approved SHA does not match main (after the re-arm grace
  period), state blocked, schedule paused or never initialized,
* the Instagram token is invalid, is not a Page token, lost a permission, or its expiry or
  data-access expiry is near.

Every check here is a pure function over already-read inputs; ``scripts/feed_watchdog.py``
does the reading. Nothing here posts, pauses or changes state.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

NO_PUBLICATION_HOURS = 26
# auto_rearm_feed_schedule.yml moves the approval after CI passes on main (about 6-10 min);
# a SHA mismatch younger than this is the re-arm still on its way, not a stop.
SHA_REARM_GRACE = timedelta(hours=2)
ATTEMPT_OPEN_GRACE = timedelta(hours=1)  # the publishing job stops after 45 minutes
TOKEN_WARN_DAYS = 14

# Workflows whose silent disable stops publishing, re-arming, reporting or measuring.
REQUIRED_WORKFLOWS: dict[str, str] = {
    "instagram_bot.yml": "Feed yayını",
    "auto_rearm_feed_schedule.yml": "Merge sonrası yeniden kurma",
    "feed_daily_report.yml": "Günlük rapor ve fren",
    "instagram_insights.yml": "Insights toplama",
}

# Permissions the publication and insights token needs (scripts/refresh_instagram_token.py).
REQUIRED_SCOPES = frozenset({
    "instagram_basic",
    "instagram_content_publish",
    "instagram_manage_insights",
    "pages_show_list",
    "pages_read_engagement",
})

SCHEDULE_ALARMS = {
    "SHA_MISMATCH": "Zamanlayıcının onaylı SHA'sı main ile uyuşmuyor; merge sonrası yeniden kurma çalışmamış. "
                    "Yayın bu durumda hiç denenmez (docs/AUTOPILOT.md, enable-continuous).",
    "BLOCKED": "Yayın durumu BLOCKED: R2'deki yayın kaydı tutarsız, zamanlayıcı yayın denemiyor.",
    "UNINITIALIZED": "Zamanlayıcı hiç kurulmamış; yayın denenmiyor.",
    "PAUSED": "Zamanlayıcı duraklatılmış; yayın denenmiyor.",
}


@dataclass(frozen=True)
class Alarm:
    code: str
    message: str


def _parse(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def last_publication_at(history: Sequence[Mapping[str, Any]]) -> datetime | None:
    stamps = [stamp for row in history if (stamp := _parse(row.get("posted_at"))) is not None]
    return max(stamps, default=None)


def publication_alarms(*, now: datetime, history: Sequence[Mapping[str, Any]]) -> list[Alarm]:
    last = last_publication_at(history)
    if last is None:
        return [Alarm("NO_PUBLICATION", "Yayın geçmişinde hiç gönderi yok ya da geçmiş okunamadı.")]
    hours = (now - last).total_seconds() / 3600
    if hours >= NO_PUBLICATION_HOURS:
        return [Alarm("NO_PUBLICATION", f"Son yayın {hours:.0f} saat önce ({last:%Y-%m-%d %H:%M} UTC); "
                                        f"{NO_PUBLICATION_HOURS} saat eşiği aşıldı.")]
    return []


def workflow_alarms(states: Mapping[str, str | None]) -> list[Alarm]:
    """``states`` maps a workflow file to its Actions state; None means it could not be read."""
    alarms = []
    for name, label in REQUIRED_WORKFLOWS.items():
        state = states.get(name)
        if state is None:
            alarms.append(Alarm(f"WORKFLOW_UNKNOWN:{name}", f"{label} workflow'unun durumu okunamadı ({name})."))
        elif state != "active":
            alarms.append(Alarm(f"WORKFLOW_OFF:{name}",
                                f"{label} workflow'u kapalı ({name}: {state}). GitHub, Actions, workflow, "
                                f"\"Enable workflow\" ile açın."))
    return alarms


def schedule_alarms(*, now: datetime, schedule: Mapping[str, Any], head_committed_at: datetime | None,
                    brake_engaged: bool = False) -> list[Alarm]:
    status = str(schedule.get("status") or "UNKNOWN")
    if status == "SHA_MISMATCH" and head_committed_at is not None and now - head_committed_at < SHA_REARM_GRACE:
        return []  # the re-arm after this merge is probably still running
    if status == "PAUSED" and brake_engaged:
        return [Alarm("SCHEDULE_PAUSED", "Zamanlayıcı güvenlik freni yüzünden duraklatıldı; sebebi günlük raporda.")]
    if status == "ATTEMPT_ACTIVE":
        since = _parse(schedule.get("attempt_since"))
        if since is None or now - since < ATTEMPT_OPEN_GRACE:
            return []  # a publishing run is at work
        return [Alarm("SCHEDULE_ATTEMPT_STUCK",
                      f"Yayın denemesi {since:%Y-%m-%d %H:%M} UTC'den beri açık: sonucu kaydedilemedi ya da "
                      "inceleme bekliyor, bu yüzden yeni yayın denenmiyor. Gönderi çıkmış olabilir: önce Instagram'a bakın, sonra "
                      "`python scripts/manage_feed_schedule.py status` (docs/AUTOPILOT.md).")]
    message = SCHEDULE_ALARMS.get(status)
    if message is None and status == "UNKNOWN":
        message = "Zamanlayıcı durumu okunamadı."
    return [Alarm(f"SCHEDULE_{status}", message)] if message else []


def token_alarms(debug: Mapping[str, Any] | None, *, now: datetime) -> list[Alarm]:
    """Judge a Graph ``debug_token`` ``data`` object (None: the check itself failed)."""
    if debug is None:
        return [Alarm("TOKEN_UNREADABLE", "Instagram token'ı kontrol edilemedi (debug_token yanıt vermedi).")]
    if debug.get("is_valid") is not True:
        return [Alarm("TOKEN_INVALID", "Instagram token'ı geçersiz; yayın ve Insights duracak. "
                                       "`python scripts/refresh_instagram_token.py` ile yenileyin.")]
    alarms = []
    if debug.get("type") != "PAGE":
        alarms.append(Alarm("TOKEN_NOT_PAGE", f"Token türü PAGE değil ({debug.get('type')}); süresi dolabilir."))
    scopes = {s for s in debug.get("scopes") or [] if isinstance(s, str)}
    missing = sorted(REQUIRED_SCOPES - scopes)
    if missing:
        alarms.append(Alarm("TOKEN_SCOPES", "Token'da eksik izin: " + ", ".join(missing) + "."))
    for field, label in (("expires_at", "süresi"), ("data_access_expires_at", "veri erişim süresi")):
        value = debug.get(field)
        if isinstance(value, int) and value > 0:
            at = datetime.fromtimestamp(value, timezone.utc)
            if at - now <= timedelta(days=TOKEN_WARN_DAYS):
                alarms.append(Alarm(f"TOKEN_{field.upper()}",
                                    f"Token {label} {at:%Y-%m-%d} tarihinde doluyor; "
                                    "`python scripts/refresh_instagram_token.py` ile yenileyin."))
    return alarms


def redact(text: str, secrets: Sequence[str] = ()) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return re.sub(r"EAA[A-Za-z0-9]{16,}", "<redacted>", text)


def read_debug_token(token: str, *, graph_base: str, get: Callable[..., Any] | None = None) -> dict | None:
    """Return the ``data`` object of ``debug_token`` for ``token`` inspecting itself, or None.

    Never raises and never returns or logs the token: any transport or Graph error is None.
    """
    if not token:
        return None
    if get is None:
        import requests
        get = requests.get
    try:
        response = get(f"{graph_base}/debug_token", params={"input_token": token, "access_token": token},
                       timeout=20)
        payload = response.json()
    except Exception:
        return None
    if not isinstance(payload, dict) or "error" in payload:
        return None
    data = payload.get("data")
    return data if isinstance(data, dict) else None


def fingerprint(alarms: Sequence[Alarm]) -> str:
    """Stable short id of an alarm set: the same set is posted once a day, a new one at once."""
    codes = "\n".join(sorted(alarm.code for alarm in alarms))
    return hashlib.sha256(codes.encode()).hexdigest()[:12]


def render_markdown(alarms: Sequence[Alarm], *, now: datetime) -> str:
    lines = [f"## Artfolio bekçi alarmı · {now:%Y-%m-%d %H:%M} UTC", ""]
    lines += [f"- {alarm.message}" for alarm in alarms]
    lines += ["", f"<!-- watchdog:{fingerprint(alarms)} -->"]
    return "\n".join(lines) + "\n"
