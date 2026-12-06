"""Strict commercial-safety License Guard for Artfolio Design Harvest Engine V1.

Enforces:
- Priority auto-accept: CC0, verified Public Domain / PDM, MIT (template code), SIL OFL / Apache-2.0 / UFL (fonts).
- Conditional accept: CC BY (2.0/3.0/4.0) ONLY when verified designer/credit and source URL exist.
- Quarantine for manual review: CC BY-SA (stored in `review_sa` until derivative obligations are cleared).
- Strict rejection: NC, ND, All Rights Reserved, copyright notices, unknown/conflicting/unverified licenses,
  metadata-only CC0 where media license is restricted/unknown, and third-party trademark/personality flags.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# Patterns that ALWAYS force immediate rejection regardless of other metadata
_HARD_REJECT_RE = re.compile(
    r"(?:"
    r"\b(?:by-nc|by-nd|cc-by-nc|cc-by-nd|nc-sa|nc-nd|non[- ]?commercial|no[- ]?derivs?|no[- ]?derivatives?)\b"
    r"|all\s+rights\s+reserved"
    r"|in\s+copyright"
    r"|copyright\s+protected"
    r"|permission\s+required"
    r"|fair\s+use"
    r"|educational\s+use\s+only"
    r"|editorial\s+use\s+only"
    r"|©\s*(?:victoria\s+and\s+albert|getty|alamy|shutterstock|adobe|corbis|bridgeman|artists\s+rights|ars)"
    r"|\b(?:copyrighted|restricted|usage\s+conditions\s+apply|rights\s+reserved)\b"
    r")",
    re.IGNORECASE,
)

# Third-party non-copyright restrictions (trademark, personality/publicity rights, insignia)
_THIRD_PARTY_RESTRICTION_RE = re.compile(
    r"\b(?:trademarked|personality|publicity\s+rights|moral\s+rights\s+restriction|insignia|nazi|privacy\s+rights|model\s+release\s+required|property\s+release\s+required)\b",
    re.IGNORECASE,
)

_CC0_RE = re.compile(
    r"(?:\bcc[- ]?0\b|cc0\s*1\.0|publicdomain/zero|creative\s+commons\s+zero|universal\s+public\s+domain\s+dedication)",
    re.IGNORECASE,
)

_PDM_RE = re.compile(
    r"(?:\bpdm\b|publicdomain/mark|public\s+domain\s+mark|\bpd[-_](?:old|us|art|1923|1928|1929|1930|1996|author|self|ineligible|scan|shape|textlogo|gov|usgov)\b|\bpublic\s+domain\b|no\s+known\s+copyright\s+restrictions|free\s+to\s+use\s+and\s+reuse)",
    re.IGNORECASE,
)

_MIT_RE = re.compile(r"(?:\bmit\b|mit\s+license|spdx.*mit)", re.IGNORECASE)

_OFL_FONT_RE = re.compile(
    r"(?:\bofl[- ]?1\.1\b|\bsil\s+open\s+font\s+license\b|\bopen\s+font\s+license\b|\bapache[- ]?2\.0\b|\bubuntu\s+font\s+license\b|\bufl\b)",
    re.IGNORECASE,
)

_CC_BY_SA_RE = re.compile(
    r"(?:\bcc[- ]?by[- ]?sa\b|licenses/by-sa|attribution[- ]sharealike)",
    re.IGNORECASE,
)

_CC_BY_RE = re.compile(
    r"(?:\bcc[- ]?by(?:\s*[234]\.0)?\b|licenses/by/[234]\.0|creative\s+commons\s+attribution\b)",
    re.IGNORECASE,
)

CANONICAL_LICENSE_URLS: dict[str, str] = {
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "PDM-1.0": "https://creativecommons.org/publicdomain/mark/1.0/",
    "PUBLIC-DOMAIN": "https://creativecommons.org/publicdomain/mark/1.0/",
    "MIT": "https://opensource.org/licenses/MIT",
    "OFL-1.1": "https://scripts.sil.org/OFL",
    "Apache-2.0": "https://www.apache.org/licenses/LICENSE-2.0",
    "UFL-1.0": "https://ubuntu.com/legal/font-licence",
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-3.0": "https://creativecommons.org/licenses/by/3.0/",
    "CC-BY-2.0": "https://creativecommons.org/licenses/by/2.0/",
    "CC-BY-SA": "https://creativecommons.org/licenses/by-sa/4.0/",
}


@dataclass(frozen=True)
class LicenseDecision:
    license_status: str  # "accepted" | "review_sa" | "rejected" | "needs_review"
    normalized_license: str
    license_url: str
    commercial_use: bool
    modifications_allowed: bool
    attribution_required: bool
    attribution_text: str
    rejection_reason: str
    verified_at: str
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def is_production_usable(self) -> bool:
        return self.license_status == "accepted" and self.commercial_use and self.modifications_allowed


def evaluate_license(
    *,
    media_license_raw: str,
    license_url: str = "",
    metadata_license_raw: str = "",
    designer: str = "",
    source_url: str = "",
    restrictions_raw: str = "",
    source_page_verified: bool = True,
    asset_kind: str = "image",  # "image" | "font" | "template_code" | "texture" | "svg"
    evidence_extra: dict[str, Any] | None = None,
) -> LicenseDecision:
    """Evaluate commercial/editorial usability of a single design asset.

    Crucially separates `metadata_license_raw` from `media_license_raw`:
    a CC0 metadata record WITHOUT verified open `media_license_raw` is strictly rejected.
    """
    now = utc_now_iso()
    raw_media = str(media_license_raw or "").strip()
    raw_url = str(license_url or "").strip()
    raw_meta = str(metadata_license_raw or "").strip()
    raw_restrict = str(restrictions_raw or "").strip()
    clean_designer = str(designer or "").strip()
    clean_source = str(source_url or "").strip()

    combined = " ".join(x for x in (raw_media, raw_url) if x).strip()
    evidence: dict[str, Any] = {
        "media_license_raw": raw_media,
        "license_url_raw": raw_url,
        "metadata_license_raw": raw_meta,
        "restrictions_raw": raw_restrict,
        "source_page_verified": bool(source_page_verified),
        "asset_kind": asset_kind,
    }
    if evidence_extra:
        evidence.update(evidence_extra)

    def _reject(reason: str, norm: str = "REJECTED") -> LicenseDecision:
        return LicenseDecision(
            license_status="rejected",
            normalized_license=norm,
            license_url=raw_url,
            commercial_use=False,
            modifications_allowed=False,
            attribution_required=False,
            attribution_text="",
            rejection_reason=reason,
            verified_at=now,
            evidence=evidence,
        )

    # 1. Third-party trademark / personality / publicity rights check
    if raw_restrict and _THIRD_PARTY_RESTRICTION_RE.search(raw_restrict):
        return _reject(f"third_party_restriction:{raw_restrict[:80]}", "RESTRICTED")

    # 2. Hard-reject forbidden licenses (NC, ND, ARR, in copyright, museum commercial block)
    if _HARD_REJECT_RE.search(combined) or (raw_restrict and _HARD_REJECT_RE.search(raw_restrict)):
        return _reject("non_commercial_or_restricted_license", "RESTRICTED")

    # 3. Missing media license (even if metadata is CC0!)
    if not combined:
        if raw_meta and (_CC0_RE.search(raw_meta) or _PDM_RE.search(raw_meta)):
            return _reject("metadata_only_license_media_unverified", "UNVERIFIED_MEDIA")
        return _reject("missing_media_license", "UNKNOWN")

    # 4. Require source-page verification when flagged as unverified
    if not source_page_verified:
        return LicenseDecision(
            license_status="needs_review",
            normalized_license="UNVERIFIED",
            license_url=raw_url,
            commercial_use=False,
            modifications_allowed=False,
            attribution_required=False,
            attribution_text="",
            rejection_reason="source_page_license_not_verified",
            verified_at=now,
            evidence=evidence,
        )

    # 5. Detect conflicting signals (e.g., claims CC0 AND CC-BY-SA simultaneously)
    has_cc0 = bool(_CC0_RE.search(combined))
    has_pdm = bool(_PDM_RE.search(combined))
    has_sa = bool(_CC_BY_SA_RE.search(combined))
    has_by = bool(_CC_BY_RE.search(combined)) and not has_sa
    has_mit = bool(_MIT_RE.search(combined))
    has_ofl = bool(_OFL_FONT_RE.search(combined))

    if (has_cc0 or has_pdm) and (has_sa or "noncommercial" in combined.lower()):
        return _reject("conflicting_license_signals", "CONFLICTING")

    # 6. Priority Accept: CC0
    if has_cc0:
        return LicenseDecision(
            license_status="accepted",
            normalized_license="CC0-1.0",
            license_url=raw_url or CANONICAL_LICENSE_URLS["CC0-1.0"],
            commercial_use=True,
            modifications_allowed=True,
            attribution_required=False,
            attribution_text="",
            rejection_reason="",
            verified_at=now,
            evidence=evidence,
        )

    # 7. Priority Accept: Verified Public Domain / PDM
    if has_pdm:
        norm = "PDM-1.0" if "pdm" in combined.lower() or "mark" in combined.lower() else "PUBLIC-DOMAIN"
        return LicenseDecision(
            license_status="accepted",
            normalized_license=norm,
            license_url=raw_url or CANONICAL_LICENSE_URLS[norm],
            commercial_use=True,
            modifications_allowed=True,
            attribution_required=False,
            attribution_text="",
            rejection_reason="",
            verified_at=now,
            evidence=evidence,
        )

    # 8. Priority Accept: Font open licenses (SIL OFL 1.1, Apache-2.0, UFL)
    if asset_kind == "font" and has_ofl:
        if "apache" in combined.lower():
            norm = "Apache-2.0"
        elif "ubuntu" in combined.lower() or re.search(r"\bufl\b", combined, re.IGNORECASE):
            norm = "UFL-1.0"
        else:
            norm = "OFL-1.1"
        return LicenseDecision(
            license_status="accepted",
            normalized_license=norm,
            license_url=raw_url or CANONICAL_LICENSE_URLS[norm],
            commercial_use=True,
            modifications_allowed=True,
            attribution_required=False,
            attribution_text="",
            rejection_reason="",
            verified_at=now,
            evidence=evidence,
        )

    # 9. Priority Accept: MIT (design templates / code / SVG utilities)
    if asset_kind in ("template_code", "svg") and has_mit:
        return LicenseDecision(
            license_status="accepted",
            normalized_license="MIT",
            license_url=raw_url or CANONICAL_LICENSE_URLS["MIT"],
            commercial_use=True,
            modifications_allowed=True,
            attribution_required=True,
            attribution_text=f"MIT License ({clean_designer or 'upstream author'})",
            rejection_reason="",
            verified_at=now,
            evidence=evidence,
        )

    # 10. Quarantine: CC BY-SA (separate review queue for share-alike obligations)
    if has_sa:
        return LicenseDecision(
            license_status="review_sa",
            normalized_license="CC-BY-SA",
            license_url=raw_url or CANONICAL_LICENSE_URLS["CC-BY-SA"],
            commercial_use=True,
            modifications_allowed=True,
            attribution_required=True,
            attribution_text=f"{clean_designer or 'Unknown Creator'} (CC BY-SA) via {clean_source}".strip(),
            rejection_reason="cc_by_sa_requires_derivative_review",
            verified_at=now,
            evidence=evidence,
        )

    # 11. Conditional Accept: CC BY (requires verifiable attribution mechanism!)
    if has_by:
        if not clean_designer or not clean_source:
            return LicenseDecision(
                license_status="needs_review",
                normalized_license="CC-BY",
                license_url=raw_url or CANONICAL_LICENSE_URLS["CC-BY-4.0"],
                commercial_use=False,
                modifications_allowed=False,
                attribution_required=True,
                attribution_text="",
                rejection_reason="cc_by_missing_creator_or_source_for_attribution",
                verified_at=now,
                evidence=evidence,
            )
        ver = "4.0"
        if "3.0" in combined:
            ver = "3.0"
        elif "2.0" in combined:
            ver = "2.0"
        norm = f"CC-BY-{ver}"
        return LicenseDecision(
            license_status="accepted",
            normalized_license=norm,
            license_url=raw_url or CANONICAL_LICENSE_URLS.get(norm, CANONICAL_LICENSE_URLS["CC-BY-4.0"]),
            commercial_use=True,
            modifications_allowed=True,
            attribution_required=True,
            attribution_text=f"{clean_designer} ({norm}) via {clean_source}",
            rejection_reason="",
            verified_at=now,
            evidence=evidence,
        )

    # 12. Anything else is unknown / unverified -> reject from auto production
    return _reject(f"unrecognized_license:{raw_media[:60]}", "UNKNOWN")
