"""Self-contained single-page Studio HTML/CSS/JS application."""

from __future__ import annotations

from src.studio.common import CONFIG_MARKER


def render_studio_html() -> str:
    """Return the self-contained 1-page Studio HTML/CSS/JS application."""
    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Artfolio · Carousel Stüdyosu</title>
<style>
  :root {{
    --dark-bar: #1a1816;
    --dark-rail: #1f1c19;
    --dark-border: #332e29;
    --dark-ink: #f3ece0;
    --dark-muted: #a69c8e;
    --gold: #c49a52;
    --gold-deep: #9c7738;
    --gold-soft: rgba(196, 154, 82, 0.16);
    --bg: #f1eae0;
    --panel: #faf6ef;
    --card: #ffffff;
    --ink: #241f1a;
    --muted: #6e655b;
    --border: #dfd5c6;
    --ok: #256442;
    --ok-bg: #e4f3ea;
    --ok-border: #b6dec5;
    --bad: #9e2f2b;
    --bad-bg: #fae9e8;
    --bad-border: #ebbdbc;
    --warn: #8a5a14;
    --warn-bg: #fdf5e6;
    --warn-border: #e5c687;
    --serif: "Iowan Old Style", "Palatino Linotype", "Book Antiqua", Georgia, serif;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ height: 100%; }}
  body {{
    margin: 0;
    font-family: var(--sans);
    background: var(--dark-bar);
    color: var(--ink);
    line-height: 1.45;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }}

  /* Top dark atelier header */
  .topbar {{
    height: 58px;
    background: linear-gradient(90deg, #171513 0%, #231f1b 55%, #2b241d 100%);
    border-bottom: 1px solid var(--dark-border);
    padding: 0 22px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-shrink: 0;
    color: var(--dark-ink);
  }}
  .brand {{
    display: flex;
    align-items: baseline;
    gap: 12px;
  }}
  .brand h1 {{
    margin: 0;
    font-family: var(--serif);
    font-size: 24px;
    font-weight: 500;
    letter-spacing: 0.03em;
    color: #f6efe2;
  }}
  .brand .sep {{ color: #5b5247; font-weight: 300; }}
  .brand small {{
    font-family: var(--serif);
    font-style: italic;
    font-size: 14px;
    color: var(--dark-muted);
  }}
  .top-nav {{
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  .top-pill {{
    background: rgba(196, 154, 82, 0.16);
    border: 1px solid rgba(196, 154, 82, 0.45);
    color: #f3dfb7;
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 13px;
    font-weight: 500;
    letter-spacing: 0.02em;
  }}
  .top-right {{
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .status-badge {{
    font-size: 12px;
    font-weight: 600;
    padding: 5px 12px;
    border-radius: 999px;
    border: 1px solid var(--dark-border);
    background: rgba(255,255,255,0.06);
    color: var(--dark-ink);
  }}
  .status-badge.ok {{ background: rgba(37, 100, 66, 0.28); border-color: #3c8f62; color: #b9f0d0; }}
  .status-badge.bad {{ background: rgba(158, 47, 43, 0.30); border-color: #c25550; color: #f8c6c4; }}
  .status-badge.warn {{ background: rgba(160, 120, 30, 0.30); border-color: #c9a040; color: #f6e2b0; }}

  #error-banner {{
    display: none;
    background: var(--bad-bg);
    color: var(--bad);
    padding: 9px 20px;
    border-bottom: 1px solid var(--bad-border);
    font-size: 13px;
    flex-shrink: 0;
  }}

  /* Workspace shell */
  .shell {{
    flex: 1;
    min-height: 0;
    display: grid;
    grid-template-columns: 176px 270px minmax(360px, 1fr) 410px;
    background: var(--bg);
  }}
  @media (max-width: 1200px) {{
    body {{ overflow: auto; }}
    .shell {{ grid-template-columns: 1fr; height: auto; }}
    .shell:not(.alt-view) .col-stage {{ order: 1; }}
  }}

  /* Left dark navigation rail */
  .rail {{
    background: var(--dark-rail);
    border-right: 1px solid var(--dark-border);
    padding: 18px 10px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    color: var(--dark-muted);
  }}
  .rail-btn {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    width: 100%;
    text-align: left;
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid transparent;
    background: transparent;
    color: #c9bfb0;
    font-size: 13px;
    cursor: pointer;
    transition: background 0.15s ease, color 0.15s ease;
  }}
  .rail-btn:hover {{ background: rgba(255,255,255,0.05); color: #fff; }}
  .rail-btn.active {{
    background: var(--gold-soft);
    border-color: rgba(196, 154, 82, 0.42);
    color: #f6e3be;
    font-weight: 600;
  }}
  .rail-count {{
    font-size: 11px;
    padding: 1px 7px;
    border-radius: 999px;
    background: rgba(255,255,255,0.10);
    color: #e8decb;
  }}
  .rail-foot {{
    margin-top: auto;
    padding: 12px 10px 4px;
    border-top: 1px solid var(--dark-border);
    font-size: 11px;
    color: #82786c;
    line-height: 1.5;
  }}

  /* Packages column */
  .col-packages {{
    background: var(--panel);
    border-right: 1px solid var(--border);
    padding: 18px 14px;
    display: flex;
    flex-direction: column;
    min-height: 0;
  }}
  .col-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 14px;
  }}
  .col-head h2 {{
    margin: 0;
    font-family: var(--serif);
    font-size: 20px;
    font-weight: 500;
  }}
  .btn-gold {{
    background: linear-gradient(180deg, #b88f4c 0%, #967135 100%);
    color: #fffaf0;
    border: 1px solid #8a662e;
    border-radius: 7px;
    padding: 6px 11px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }}
  .btn-gold:hover {{ filter: brightness(1.06); }}
  .pkg-list {{
    display: flex;
    flex-direction: column;
    gap: 10px;
    overflow-y: auto;
    padding-right: 2px;
  }}
  .pkg-item {{
    display: flex;
    gap: 10px;
    align-items: center;
    width: 100%;
    text-align: left;
    padding: 9px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--card);
    cursor: pointer;
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
  }}
  .pkg-item:hover {{ border-color: var(--gold); }}
  .pkg-item.active {{
    border-color: var(--gold-deep);
    box-shadow: 0 0 0 1px var(--gold-deep), 0 4px 14px rgba(36, 31, 26, 0.08);
    background: #fffdf9;
  }}
  .pkg-thumb {{
    width: 44px;
    height: 55px;
    border-radius: 5px;
    object-fit: cover;
    background: #231f1b;
    flex-shrink: 0;
    border: 1px solid var(--border);
  }}
  .pkg-body {{ flex: 1; min-width: 0; }}
  .pkg-title-txt {{
    font-family: var(--serif);
    font-size: 14px;
    font-weight: 600;
    color: var(--ink);
    line-height: 1.25;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }}
  .pkg-meta {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 11px;
    color: var(--muted);
    margin-top: 6px;
  }}
  .mini-badge {{
    font-size: 10px;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
  }}
  .mini-badge.ok {{ background: var(--ok-bg); color: var(--ok); }}
  .mini-badge.bad {{ background: var(--bad-bg); color: var(--bad); }}
  .mini-badge.warn {{ background: var(--warn-bg); color: var(--warn); }}

  /* Center preview stage */
  .col-stage {{
    background: radial-gradient(circle at 50% 35%, #f7f2e9 0%, #ebe3d5 100%);
    padding: 20px 24px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    min-height: 0;
    overflow-y: auto;
  }}
  .stage-wrap {{
    position: relative;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 14px;
    width: 100%;
    max-width: 480px;
  }}
  .nav-circle {{
    width: 36px;
    height: 36px;
    border-radius: 50%;
    border: 1px solid rgba(36, 31, 26, 0.22);
    background: rgba(29, 26, 23, 0.86);
    color: #f5ede0;
    font-size: 18px;
    line-height: 1;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    flex-shrink: 0;
    transition: transform 0.12s ease, background 0.15s ease;
  }}
  .nav-circle:hover {{ background: #12100e; transform: scale(1.05); }}
  .phone-frame {{
    width: 100%;
    max-width: 390px;
    aspect-ratio: 4 / 5;
    background: #1b1815;
    border-radius: 14px;
    overflow: hidden;
    border: 1px solid rgba(36, 31, 26, 0.18);
    box-shadow: 0 18px 42px rgba(28, 22, 16, 0.22);
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .phone-frame img {{ width: 100%; height: 100%; object-fit: contain; display: block; }}
  .stage-counter {{
    margin-top: 10px;
    font-size: 12px;
    color: var(--muted);
    letter-spacing: 0.04em;
  }}
  .thumbs {{
    display: flex;
    gap: 10px;
    justify-content: center;
    flex-wrap: wrap;
    margin-top: 12px;
  }}
  .thumb-slot {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
    cursor: pointer;
  }}
  .thumb-slot img {{
    width: 54px;
    height: 68px;
    object-fit: cover;
    border-radius: 6px;
    border: 2px solid transparent;
    box-shadow: 0 2px 6px rgba(0,0,0,0.12);
    transition: border-color 0.15s ease, transform 0.12s ease;
  }}
  .thumb-slot img.active {{ border-color: var(--gold-deep); transform: translateY(-2px); }}
  .thumb-num {{ font-size: 11px; color: var(--muted); font-weight: 600; }}
  .thumb-slot.active .thumb-num {{ color: var(--ink); }}

  /* Right inspector */
  .col-inspector {{
    background: var(--panel);
    border-left: 1px solid var(--border);
    padding: 18px 18px 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
    min-height: 0;
    overflow-y: auto;
  }}
  .insp-header {{
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 10px;
  }}
  .insp-header h2 {{
    margin: 0;
    font-family: var(--serif);
    font-size: 19px;
    font-weight: 600;
    line-height: 1.25;
  }}
  .pill {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 4px 11px;
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
  }}
  .pill.ok {{ background: var(--ok-bg); color: var(--ok); border-color: var(--ok-border); }}
  .pill.bad {{ background: var(--bad-bg); color: var(--bad); border-color: var(--bad-border); }}
  .pill.warn {{ background: var(--warn-bg); color: var(--warn); border-color: var(--warn-border); }}
  .similarity-card {{
    background: #fffcf5;
    border-color: var(--warn-border);
  }}
  .similarity-note {{
    font-size: 11.5px;
    color: var(--muted);
    margin: -4px 0 10px;
  }}
  .similarity-list {{
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .similarity-item {{
    background: #ffffff;
    border: 1px solid #edd9ae;
    border-radius: 8px;
    padding: 9px 10px;
  }}
  .similarity-item-head {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 5px;
  }}
  .similarity-item-title {{
    font-family: var(--serif);
    font-size: 14px;
    font-weight: 600;
    color: var(--ink);
  }}
  .similarity-reasons {{
    margin: 4px 0 0;
    padding-left: 16px;
    font-size: 12px;
    color: #4b4238;
  }}
  .similarity-reasons li {{
    margin-bottom: 2px;
  }}
  .similarity-chips {{
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    margin-top: 6px;
  }}
  .similarity-chip {{
    font-size: 10.5px;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 999px;
    background: var(--warn-bg);
    color: var(--warn);
    border: 1px solid var(--warn-border);
  }}
  .preference-suggestions-card {{
    background: #fcfaf6;
    border-color: #dfd4c2;
  }}
  .preference-suggestions-note {{
    font-size: 11.5px;
    color: var(--muted);
    margin: -4px 0 10px;
    line-height: 1.4;
  }}
  .preference-suggestions-list {{
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .preference-suggestion-item {{
    background: #ffffff;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 9px 10px;
  }}
  .preference-suggestion-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 6px;
  }}
  .preference-suggestion-text {{
    font-size: 12.5px;
    font-weight: 600;
    color: var(--ink);
    line-height: 1.45;
  }}
  .preference-suggestion-evidence {{
    margin-top: 7px;
    padding-top: 6px;
    border-top: 1px solid #f0e8dc;
  }}
  .preference-evidence-label {{
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
    margin-bottom: 3px;
  }}
  .preference-evidence-list {{
    margin: 0;
    padding-left: 16px;
    font-size: 11.5px;
    color: #4b4238;
    line-height: 1.4;
  }}
  .preference-evidence-list li {{
    margin-bottom: 2px;
  }}
  .pref-draft-excerpt {{
    color: var(--muted);
  }}

  .card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 14px;
  }}
  .card-title {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin: 0 0 10px;
    font-size: 13px;
    font-weight: 700;
    color: var(--ink);
    letter-spacing: 0.01em;
  }}
  .style-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    align-items: end;
  }}
  .style-grid-bottom {{
    display: grid;
    grid-template-columns: 1fr auto;
    gap: 8px;
    align-items: end;
    margin-top: 8px;
  }}
  .regen-row {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 10px;
  }}
  .btn-subtle {{
    background: #f5efe4;
    border: 1px solid var(--border);
    color: var(--ink);
    font-size: 11.5px;
    font-weight: 600;
    padding: 5px 9px;
    border-radius: 6px;
  }}
  .btn-subtle:hover {{ border-color: var(--gold); background: #efe6d7; }}
  .alt-covers-strip {{
    display: none;
    grid-template-columns: repeat(3, 1fr);
    gap: 8px;
    margin-top: 10px;
  }}
  .alt-covers-strip.visible {{ display: grid; }}
  .review-covers {{
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }}
  .review-covers .alt-cover-card {{
    color: var(--ink);
    min-width: 0;
    width: 100%;
  }}
  .review-covers .selected {{ cursor: default; }}
  .cover-design-grid {{
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 4px 10px;
    font-size: 12px;
    margin-bottom: 8px;
  }}
  .cover-design-grid b {{ font-weight: 600; }}
  .cover-design-note {{ font-size: 12px; color: var(--muted); margin: 0 0 8px; }}
  .cover-design-warn {{ font-size: 12px; color: #8a3b12; margin: 0 0 8px; }}
  .cover-design-row {{ display: flex; gap: 6px; margin-bottom: 6px; }}
  .cover-design-row select {{ flex: 1; min-width: 0; }}
  .cover-design-row button {{ flex: 1; }}
  .cover-options-grid {{
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
    margin-top: 8px;
  }}
  .cover-options-grid .alt-cover-card {{ color: var(--ink); min-width: 0; width: 100%; }}
  .cover-history-actions {{
    margin-top: 8px;
    display: flex;
    justify-content: flex-end;
  }}
  .cover-history-actions button {{
    width: 100%;
  }}
  .alt-cover-card {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
    padding: 5px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: #faf6ef;
    cursor: pointer;
  }}
  .alt-cover-card:hover {{ border-color: var(--gold-deep); background: #fffdf8; }}
  .alt-cover-card img {{
    width: 100%;
    aspect-ratio: 4 / 5;
    object-fit: cover;
    border-radius: 5px;
    display: block;
  }}
  .alt-cover-card span {{
    font-size: 10.5px;
    font-weight: 600;
    color: var(--ink);
    text-align: center;
  }}
  .badge-group {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    justify-content: flex-end;
  }}
  .tab-bar {{
    display: inline-flex;
    gap: 4px;
    background: #efe7da;
    padding: 2px;
    border-radius: 7px;
  }}
  .tab-btn {{
    border: none;
    background: transparent;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
    border-radius: 5px;
  }}
  .tab-btn.active {{
    background: var(--card);
    color: var(--ink);
    box-shadow: 0 1px 2px rgba(0,0,0,0.08);
  }}
  .art-reason {{
    font-size: 11px;
    color: #5b5145;
    margin-top: 2px;
    line-height: 1.3;
  }}
  .art-badges {{
    display: flex;
    align-items: center;
    gap: 6px;
    margin-top: 3px;
    flex-wrap: wrap;
  }}
  .art-tag {{
    font-size: 10px;
    font-weight: 600;
    padding: 1px 6px;
    border-radius: 999px;
    background: #eee6d8;
    color: #5e5346;
  }}
  .art-tag-fallback {{
    background: #f5e4d2;
    color: #7a4217;
  }}
  .selection-audit-item {{
    border: 1px solid #e6dccb;
    border-radius: 8px;
    padding: 8px 10px;
    margin-bottom: 8px;
    background: #faf6ef;
    font-size: 11.5px;
    line-height: 1.4;
  }}
  .selection-audit-item:last-child {{ margin-bottom: 0; }}
  .selection-audit-head {{
    display: flex;
    justify-content: space-between;
    gap: 8px;
    font-weight: 600;
    color: #3d3328;
    margin-bottom: 4px;
  }}
  .selection-audit-row {{
    color: #5b5145;
    margin-top: 2px;
  }}
  .art-link {{
    font-size: 10.5px;
    color: var(--gold-deep);
    text-decoration: none;
    font-weight: 600;
  }}
  .art-link:hover {{ text-decoration: underline; }}

  /* Full-width alternate views (Konu Keşfi & Grid Önizleme) */
  .shell.alt-view {{
    grid-template-columns: 176px 1fr;
  }}
  .alt-panel {{
    display: none;
    background: var(--bg);
    padding: 22px 28px;
    overflow-y: auto;
    min-height: 0;
  }}
  .alt-panel.active {{ display: block; }}
  .alt-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 16px;
    flex-wrap: wrap;
  }}
  .alt-head h2 {{
    margin: 0;
    font-family: var(--serif);
    font-size: 24px;
    font-weight: 500;
  }}
  .topic-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
    gap: 14px;
  }}
  .topic-card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 11px;
    padding: 14px 16px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .topic-top {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }}
  .topic-cat {{
    font-size: 10.5px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--gold-deep);
  }}
  .topic-title-en {{
    font-family: var(--serif);
    font-size: 16px;
    font-weight: 600;
    color: var(--ink);
  }}
  .topic-title-tr {{
    font-size: 13px;
    color: var(--muted);
  }}
  .topic-desc {{
    font-size: 12px;
    color: #5a5248;
    line-height: 1.4;
  }}
  .topic-foot {{
    margin-top: auto;
    padding-top: 8px;
    border-top: 1px solid #efe7da;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}
  .grid-stage {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 14px;
  }}
  .grid-frame {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px;
    box-shadow: 0 12px 32px rgba(28, 22, 16, 0.14);
    max-width: 680px;
    width: 100%;
  }}
  .grid-frame img {{
    width: 100%;
    height: auto;
    display: block;
    border-radius: 8px;
  }}
  .field label {{
    display: block;
    font-size: 11px;
    color: var(--muted);
    margin-bottom: 4px;
    font-weight: 600;
  }}
  select, button {{
    font: inherit;
    font-size: 13px;
    border-radius: 7px;
    border: 1px solid var(--border);
    background: var(--card);
    color: var(--ink);
    padding: 7px 10px;
  }}
  select {{ width: 100%; }}
  button {{ cursor: pointer; }}
  button:disabled {{ opacity: 0.42; cursor: not-allowed; }}
  .swatch-row {{
    display: flex;
    gap: 4px;
    margin-top: 6px;
  }}
  .swatch {{
    width: 14px;
    height: 14px;
    border-radius: 3px;
    border: 1px solid rgba(0,0,0,0.14);
  }}

  .artwork-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 7px 8px;
    border: 1px solid var(--border);
    border-radius: 8px;
    margin-bottom: 6px;
    background: #fcfaf6;
  }}
  .art-left {{
    display: flex;
    align-items: center;
    gap: 9px;
    min-width: 0;
  }}
  .art-mini {{
    width: 34px;
    height: 42px;
    border-radius: 4px;
    object-fit: cover;
    border: 1px solid var(--border);
    background: #221f1c;
    flex-shrink: 0;
  }}
  .art-info {{ min-width: 0; }}
  .art-title {{
    font-size: 13px;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .art-sub {{
    font-size: 11px;
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .art-actions {{
    display: flex;
    gap: 4px;
    flex-shrink: 0;
  }}
  .icon-btn {{
    padding: 4px 8px;
    font-size: 12px;
    border-radius: 6px;
    background: var(--card);
  }}
  .icon-btn.del {{ color: var(--bad); border-color: var(--bad-border); }}

  .caption-box {{
    white-space: pre-wrap;
    background: #faf6ef;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 11px 12px;
    font-size: 12.5px;
    line-height: 1.5;
    max-height: 190px;
    overflow-y: auto;
    color: var(--ink);
  }}
  .violations {{
    margin: 8px 0 0;
    padding-left: 18px;
    color: var(--bad);
    font-size: 12px;
  }}
  .fact-check {{
    margin: 8px 0 0;
    padding: 8px 10px 8px 26px;
    font-size: 12px;
    line-height: 1.45;
    border-radius: 6px;
  }}
  .fact-check:empty {{ display: none; }}
  .fact-check li.fact-error {{ color: var(--bad); }}
  .fact-check li.fact-unverified {{ color: var(--warn); font-weight: 600; }}
  .fact-check.has-unverified {{ background: var(--warn-bg); border: 1px solid var(--warn-border); }}
  .action-bar {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    margin-top: 2px;
  }}
  button.approve {{
    background: var(--ok);
    color: #fff;
    border-color: #1f5538;
    font-weight: 600;
    padding: 9px 12px;
  }}
  button.reject {{
    background: var(--bad);
    color: #fff;
    border-color: #842522;
    font-weight: 600;
    padding: 9px 12px;
  }}
  button.approve:hover, button.reject:hover {{ filter: brightness(1.07); }}

  /* Bottom dark footer bar */
  .footerbar {{
    height: 52px;
    background: var(--dark-bar);
    border-top: 1px solid var(--dark-border);
    padding: 0 20px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-shrink: 0;
    color: var(--dark-muted);
    font-size: 12.5px;
  }}
  .foot-status {{
    display: flex;
    align-items: center;
    gap: 18px;
    flex-wrap: wrap;
  }}
  .foot-pill {{
    color: #dfd6c7;
  }}
  .foot-pill.ok {{ color: #8fe0b1; font-weight: 600; }}
  .foot-gen {{
    display: flex;
    align-items: center;
    gap: 12px;
  }}
  .foot-gen label {{
    display: flex;
    align-items: center;
    gap: 6px;
    color: #d7cebf;
    font-size: 12.5px;
  }}
  .foot-gen select {{
    width: auto;
    background: #27231f;
    color: #f5ede0;
    border-color: var(--dark-border);
    padding: 5px 8px;
  }}
</style>
</head>
<body>
{CONFIG_MARKER}
<header class="topbar">
  <div class="brand">
    <h1>Artfolio</h1>
    <span class="sep">|</span>
    <small>Carousel Stüdyosu</small>
  </div>
  <nav class="top-nav">
    <span class="top-pill">Carousel</span>
  </nav>
  <div class="top-right">
    <span class="status-badge" id="top-preflight-badge">Kontrol: -</span>
  </div>
</header>

<div id="error-banner"></div>

<div class="shell" id="studio-shell">
  <aside class="rail">
    <button class="rail-btn active" data-filter="all">
      <span>Projeler</span>
      <span class="rail-count" id="count-all">0</span>
    </button>
    <button class="rail-btn" data-filter="topics">
      <span>Konu Keşfi</span>
      <span class="rail-count" id="count-topics">-</span>
    </button>
    <button class="rail-btn" data-filter="approved">
      <span>Onaylı Kuyruk</span>
      <span class="rail-count" id="count-approved">0</span>
    </button>
    <button class="rail-btn" data-filter="grid">
      <span>Grid Önizleme</span>
      <span class="rail-count">3x3</span>
    </button>
    <button class="rail-btn" data-filter="published">
      <span>Yayınlananlar</span>
      <span class="rail-count" id="count-published">0</span>
    </button>
    <div class="rail-foot">
      Carousel Stüdyosu V2<br>4:5 · Kırpmasız · Sıfır Em-Dash
    </div>
  </aside>

  <section class="alt-panel" id="topics-panel">
    <div class="alt-head">
      <h2>Konu Keşfi</h2>
      <div style="display:flex;gap:8px;align-items:center">
        <select id="topic-category-filter" style="width:auto;min-width:200px">
          <option value="">Tüm Kategoriler</option>
          <option value="artist_focus">Sanatçı Odağı</option>
          <option value="specific_year">Tek Bir Yıl</option>
          <option value="date_range_period">Dönem ve Çağ</option>
          <option value="historical_event">Tarihsel Dönüm Noktası</option>
          <option value="emotion_human">İnsan Duygusu</option>
          <option value="atmosphere_aesthetic">Atmosfer ve Işık</option>
          <option value="shared_motif">Ortak Motif</option>
          <option value="visual_contrast">Görsel Karşılaştırma</option>
          <option value="medium_technique">Teknik ve Malzeme</option>
          <option value="color_palette">Renk ve Pigment</option>
          <option value="place_city">Mekân ve Şehir</option>
        </select>
        <button class="btn-subtle" id="btn-refresh-topics">Yenile</button>
      </div>
    </div>
    <div class="topic-grid" id="topics-grid"></div>
  </section>

  <section class="alt-panel" id="grid-panel">
    <div class="alt-head">
      <h2>Instagram 3x3 Profil Grid Önizleme</h2>
      <button class="btn-subtle" id="btn-refresh-grid">Grid'i Yenile</button>
    </div>
    <div class="grid-stage">
      <div class="grid-frame">
        <img id="grid-preview-img" src="/api/grid" alt="Instagram 3x3 profil grid önizleme">
      </div>
      <small style="color:var(--muted)">Onaylı ve taslak paketlerin kapak görsellerinden oluşturulan 3:4 profil görünümü.</small>
    </div>
  </section>

  <section class="col-packages" id="col-packages">
    <div class="col-head">
      <h2>Paketler</h2>
      <button class="btn-gold" id="btn-new-pkg">+ Yeni Paket</button>
    </div>
    <div id="pkg-list" class="pkg-list"></div>
  </section>

  <section class="col-stage" id="col-stage">
    <div class="stage-wrap">
      <button class="nav-circle" id="btn-prev" title="Önceki slayt">&#8249;</button>
      <div class="phone-frame" id="phone-frame">
        <span style="color:#a69c8e;font-size:13px">Bir taslak seçin veya yeni taslak üretin</span>
      </div>
      <button class="nav-circle" id="btn-next" title="Sonraki slayt">&#8250;</button>
    </div>
    <div class="stage-counter" id="slide-counter">0 / 0</div>
    <div class="thumbs" id="thumbs"></div>
  </section>

  <section class="col-inspector" id="col-inspector">
    <div class="insp-header">
      <h2 id="pkg-title">Paket seçilmedi</h2>
      <div class="badge-group">
        <span class="pill" id="preflight-badge">Teknik Kontrol: -</span>
        <span class="pill" id="editorial-badge" style="display:none">Editoryal: -</span>
        <span class="pill warn" id="similarity-badge" style="display:none">Benzerlik: -</span>
      </div>
    </div>

    <div class="card similarity-card" id="story-similarity-card" hidden>
      <div class="card-title">
        <span>Hikâye Benzerliği Uyarısı</span>
        <small id="story-similarity-meta" style="color:var(--warn);font-weight:600">Bilgi amaçlı</small>
      </div>
      <div class="similarity-note">Bilgi amaçlı uyarı; onay engellenmez, karar size aittir. Aynı sanatçı veya eser tek başına uyarı üretmez.</div>
      <div class="similarity-list" id="story-similarity-list"></div>
    </div>

    <div class="card" id="headline-editorial-card" hidden>
      <div class="card-title">
        <span>Kapak Başlığı ve Editoryal Dayanak</span>
        <span class="mini-badge" id="headline-editorial-badge"></span>
      </div>
      <div id="headline-editorial-body" style="font-size:13px;line-height:1.5"></div>
    </div>

    <div class="card" id="cover-alignment-card" hidden>
      <div class="card-title">
        <span>Başlık ve Slayt Uyumu</span>
        <span class="mini-badge" id="cover-alignment-badge" hidden></span>
      </div>
      <div id="cover-alignment-body" style="font-size:13px;line-height:1.5" aria-live="polite"></div>
      <button type="button" id="btn-cover-alignment">Gemini ile incele</button>
      <small id="cover-alignment-cost" style="color:var(--muted)">Bir ücretli model isteği gönderir.</small>
    </div>

    <div class="card" id="review-cover-card" hidden>
      <div class="card-title"><span>Kapak Seçimi</span><span id="review-cover-source"></span></div>
      <div class="review-covers" id="review-covers"></div>
    </div>

    <div class="card" id="cover-design-card" hidden>
      <div class="card-title">
        <span>Kapak Tasarımı · Cover Lab</span>
        <span class="mini-badge" id="cover-design-badge"></span>
      </div>
      <p class="cover-design-warn" id="cover-design-warn" hidden></p>
      <div class="cover-design-grid" id="cover-design-info"></div>
      <p class="cover-design-note" id="cover-design-note"></p>
      <div class="cover-design-row">
        <select id="cover-family-select" aria-label="Tasarım ailesi"></select>
        <button type="button" class="btn-subtle" id="btn-cover-family">Bu aileyle çiz</button>
      </div>
      <div class="cover-design-row">
        <button type="button" class="btn-subtle" id="btn-cover-options">4 alternatif üret</button>
        <button type="button" class="btn-subtle" id="btn-cover-auto">Otomatik seçim</button>
      </div>
      <div class="cover-design-row">
        <button type="button" class="btn-subtle" id="btn-cover-legacy">Klasik kapağa geç</button>
      </div>
      <div class="cover-options-grid" id="cover-options-grid"></div>
    </div>

    <div class="card" id="cover-history-card" hidden>
      <div class="card-title">
        <span>Kapak Geçmişi</span>
        <small id="cover-history-meta" style="color:var(--muted);font-weight:500">Önceki kapak saklandı</small>
      </div>
      <div class="review-covers" id="cover-history-compare"></div>
      <div class="cover-history-actions">
        <button type="button" class="btn-subtle" id="btn-undo-cover">Önceki Kapağı Geri Al</button>
      </div>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Açıklama (Caption)</span>
        <div style="display:flex;align-items:center;gap:8px">
          <div class="tab-bar">
            <button class="tab-btn active" id="tab-cap-en" data-lang="en">EN</button>
            <button class="tab-btn" id="tab-cap-tr" data-lang="tr">TR</button>
          </div>
          <small id="caption-len" style="color:var(--muted);font-weight:500"></small>
        </div>
      </div>
      <div class="caption-box" id="caption-box"></div>
      <ul class="violations" id="violations-list"></ul>
      <ul class="fact-check" id="fact-check-list" aria-label="Caption olgu kontrolü"></ul>
    </div>

    <div class="card">
      <div class="card-title"><span>Kapak ve Tasarım Stüdyosu V2</span></div>
      <div class="style-grid">
        <div class="field">
          <label for="cover-template">Kapak Ailesi</label>
          <select id="cover-template">
            <option value="classic_dark">Koyu Artfolio</option>
            <option value="warm_editorial">Sıcak Artfolio</option>
            <option value="bold_accent">Vurgulu Artfolio</option>
            <option value="full_bleed">Tam Ekran Görsel</option>
            <option value="editorial_split">Editoryal Bölünmüş</option>
            <option value="diptych">İkili Diptik</option>
            <option value="curated_collage">Küratöryel Kolaj</option>
            <option value="typography_first">Tipografi Odaklı</option>
            <option value="horizontal_cover">Yatay Galeri</option>
            <option value="artist_feature">Sanatçı Vurgusu</option>
            <option value="timeline_cover">Zaman Çizelgesi</option>
            <option value="question_cover">Görsel Soru</option>
            <option value="minimal_gallery">Minimal Galeri</option>
            <option value="hero_triptych">Üçlü Kapak (Klasik)</option>
            <option value="single_editorial">Editoryal Dergi (Klasik)</option>
            <option value="split_duo">İkili Bölünmüş (Klasik)</option>
          </select>
        </div>
        <div class="field">
          <label for="palette-mode">Renk Paleti</label>
          <select id="palette-mode">
            <option value="warm_ivory">Sıcak Fildişi</option>
            <option value="gallery_white">Galeri Beyazı</option>
            <option value="charcoal">Kömür Grisi</option>
            <option value="ink_black">Mürekkep Siyahı</option>
            <option value="deep_burgundy">Derin Bordo</option>
            <option value="midnight_blue">Gece Mavisi</option>
            <option value="muted_olive">Mat Zeytin</option>
            <option value="cool_stone">Soğuk Taş</option>
            <option value="soft_sand">Yumuşak Kum</option>
            <option value="light">Açık Kağıt (Klasik)</option>
            <option value="dark">Koyu Galeri (Klasik)</option>
          </select>
        </div>
      </div>
      <div class="style-grid-bottom">
        <div class="field">
          <label for="slide-style">İç Slayt Stili</label>
          <select id="slide-style">
            <option value="artfolio_gallery">Artfolio Galeri</option>
            <option value="auto">Otomatik</option>
            <option value="full_work">Tam Eser</option>
            <option value="editorial_context">Editoryal Bağlam</option>
            <option value="chronological">Kronolojik</option>
            <option value="detail_callout">Detay Vurgulu</option>
          </select>
        </div>
        <button id="btn-apply-style" class="btn-gold">Uygula</button>
      </div>
      <div class="swatch-row" id="palette-swatches"></div>
      <div class="regen-row">
        <button class="btn-subtle" id="btn-alt-covers">Alternatif Kapaklar</button>
        <button class="btn-subtle" id="btn-regen-cover">Sadece Kapağı Yenile</button>
        <button class="btn-subtle" id="btn-regen-caption">Sadece Caption'ı Yenile</button>
      </div>
      <div class="alt-covers-strip" id="alt-covers-strip"></div>
    </div>

    <div class="card" id="selection-audit-card" hidden>
      <div class="card-title">
        <span>Yedek Eser Değişimleri</span>
        <small id="selection-audit-count" style="color:var(--muted);font-weight:500"></small>
      </div>
      <div id="selection-audit-list"></div>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Slaytlar ve Eser Seçkisi</span>
        <small id="slides-count-label" style="color:var(--muted);font-weight:500"></small>
      </div>
      <div id="artworks-list"></div>
    </div>

    <form class="card" id="review-note-form" hidden>
      <div class="card-title"><span>Taslağa düzeltme notu</span></div>
      <label for="review-note-scope">Düzeltilmesi gereken</label>
      <select id="review-note-scope">
        <option value="cover">Kapak</option>
        <option value="artworks">Eser dizilimi</option>
        <option value="topic">Konu</option>
      </select>
      <label for="review-note-text">Not (isteğe bağlı)</label>
      <textarea id="review-note-text" maxlength="500" rows="2" style="display:block;width:100%;margin-bottom:8px"></textarea>
      <button type="submit" class="btn-subtle" id="btn-save-review-note">Notu kaydet</button>
      <button type="button" class="btn-subtle" id="btn-clear-review-note" hidden>Notu kaldır</button>
      <span id="review-note-status" role="status"></span>
    </form>

    <div class="card preference-suggestions-card" id="preference-suggestions-card" hidden>
      <div class="card-title">
        <span>Düzeltme Notlarından Tercih Önerileri</span>
        <small id="preference-suggestions-meta" style="color:var(--muted);font-weight:600">Bilgi amaçlı</small>
      </div>
      <div class="preference-suggestions-note">Bilgi amaçlıdır; varsayılanları, tasarımı, onay akışını veya promptları otomatik değiştirmez. Yalnızca birden fazla ayrı taslakta tekrarlanan notlardan üretilir.</div>
      <div class="preference-suggestions-list" id="preference-suggestions-list"></div>
    </div>

    <div class="card" id="review-decision-card">
      <div class="card-title"><span>İnceleme Kararı</span><small id="production-status" style="color:var(--muted);font-weight:600"></small></div>
      <div id="production-detail" style="font-size:12px;line-height:1.5;margin-bottom:8px;color:var(--muted)"></div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">
        <button type="button" class="btn-subtle" id="btn-cover-like">Kapak tasarımını beğendim</button>
        <button type="button" class="btn-subtle" id="btn-cover-dislike">Kapak tasarımını beğenmedim</button>
        <button type="button" class="btn-subtle" id="btn-cover-retract">Kapak oyunu geri al</button>
        <span id="cover-vote-status" role="status" style="font-size:12px"></span>
      </div>
      <label for="edit-headline">Başlık (EN)</label>
      <input id="edit-headline" maxlength="90" style="display:block;width:100%;margin-bottom:6px">
      <label for="edit-caption">Caption (EN)</label>
      <textarea id="edit-caption" rows="5" maxlength="2200" style="display:block;width:100%;margin-bottom:6px"></textarea>
      <button type="button" class="btn-subtle" id="btn-save-copy">Başlık ve caption'ı kaydet</button>
      <fieldset style="margin-top:10px;border:1px solid var(--line, #ddd);padding:6px 8px">
        <legend style="font-size:12px">Ret gerekçesi (isteğe bağlı)</legend>
        <label><input type="checkbox" name="reject-reason" value="cover_design"> Kapak tasarımı</label>
        <label><input type="checkbox" name="reject-reason" value="artwork_selection"> Eser seçimi</label>
        <label><input type="checkbox" name="reject-reason" value="headline"> Başlık</label>
        <label><input type="checkbox" name="reject-reason" value="caption"> Caption</label>
        <label><input type="checkbox" name="reject-reason" value="research_accuracy"> Bilgi doğruluğu</label>
        <label><input type="checkbox" name="reject-reason" value="topic"> Konu</label>
        <label><input type="checkbox" name="reject-reason" value="other"> Diğer</label>
        <textarea id="reject-note" rows="2" maxlength="500" placeholder="Not" style="display:block;width:100%;margin-top:6px"></textarea>
        <label><input type="checkbox" id="reject-replace" checked> Reddedince yenisini üret</label>
      </fieldset>
    </div>

    <div class="action-bar">
      <button class="approve" id="btn-approve">R2 Kuyruğu İçin Onayla</button>
      <button id="btn-review-override" title="Hakem incelemesini yazılı gerekçeyle geç">İncelemeyi Gerekçeyle Geç</button>
      <button id="btn-recheck" title="Ön kontrolü ve kapıları güncel kurallarla yeniden hesapla (model çağrısı yok)">Kapıyı Yeniden Hesapla</button>
      <button class="reject" id="btn-reject">Reddet ve Yenisini Üret</button>
    </div>
  </section>
</div>

<footer class="footerbar">
  <div class="foot-status">
    <span class="foot-pill" id="buffer-pill">Kuyruk: 0 / 7</span>
    <span class="foot-pill" id="next-slot-pill">Sonraki yayın: planlanmadı</span>
    <span class="foot-pill" id="last-pub-pill">Son paylaşım: yok</span>
  </div>
  <div class="foot-gen">
    <label>Taslak
      <select id="gen-count">
        <option value="1">1</option>
        <option value="2">2</option>
        <option value="3">3</option>
        <option value="5">5</option>
      </select>
    </label>
    <label><input type="checkbox" id="use-gemini"> Gemini metni kullan</label>
    <button class="btn-gold" id="btn-generate">&#10022; Taslak Üret</button>
  </div>
</footer>

<script>
(function() {{
  const cfg = JSON.parse(document.getElementById("studio-config").textContent || "{{}}");
  const TOKEN = cfg.token || "";
  let state = {{
    packages: [],
    topics: [],
    activeId: null,
    slideIdx: 0,
    filter: "all",
    captionLang: "en",
    altCovers: [],
    coverDesign: {{ status: null, catalog: null, options: {{}} }},
    preferenceSuggestions: null
  }};
  let inFlight = false;

  const PALETTE_SWATCHES = {{
    warm_ivory:    ["#f6f1e8", "#cec6ba", "#6c665e", "#262420"],
    gallery_white: ["#fafaf8", "#d6d4ce", "#60605e", "#181818"],
    charcoal:      ["#1c1916", "#4a443c", "#aca498", "#f4efe6"],
    ink_black:     ["#0e0e10", "#404046", "#a8a6a0", "#f5f3ee"],
    deep_burgundy: ["#3a161c", "#8e565c", "#ceb6b2", "#f8f1ea"],
    midnight_blue: ["#141f30", "#566c8a", "#acb8c8", "#f2f5f8"],
    muted_olive:   ["#2c3428", "#727c66", "#babeae", "#f4f3eb"],
    cool_stone:    ["#e4e6e8", "#b0b6be", "#585e66", "#1a1e24"],
    soft_sand:     ["#ece2d2", "#bcac94", "#685c4e", "#28211a"],
    light:         ["#f6f1e8", "#ded5c8", "#a8803e", "#262420"],
    dark:          ["#191715", "#2d2823", "#c59b56", "#f2ece1"]
  }};

  const COVER_LABELS = {{
    classic_dark: "Koyu Artfolio",
    warm_editorial: "Sıcak Artfolio",
    bold_accent: "Vurgulu Artfolio",
    full_bleed: "Tam Ekran Görsel",
    editorial_split: "Editoryal Bölünmüş",
    diptych: "İkili Diptik",
    curated_collage: "Küratöryel Kolaj",
    typography_first: "Tipografi Odaklı",
    horizontal_cover: "Yatay Galeri",
    artist_feature: "Sanatçı Vurgusu",
    timeline_cover: "Zaman Çizelgesi",
    question_cover: "Görsel Soru",
    minimal_gallery: "Minimal Galeri",
    hero_triptych: "Üçlü Kapak",
    single_editorial: "Editoryal Dergi",
    split_duo: "İkili Bölünmüş"
  }};

  const PALETTE_LABELS = {{
    warm_ivory: "Sıcak Fildişi",
    gallery_white: "Galeri Beyazı",
    charcoal: "Kömür Grisi",
    ink_black: "Mürekkep Siyahı",
    deep_burgundy: "Derin Bordo",
    midnight_blue: "Gece Mavisi",
    muted_olive: "Mat Zeytin",
    cool_stone: "Soğuk Taş",
    soft_sand: "Yumuşak Kum",
    light: "Açık Kağıt",
    dark: "Koyu Galeri"
  }};

  const REVIEW_SCOPE_LABELS = {{
    cover: "Kapak",
    artworks: "Eser dizilimi",
    topic: "Konu"
  }};

  function esc(str) {{
    return String(str || "").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;","'":"&#39;"}})[c]);
  }}

  function showError(msg) {{
    const el = document.getElementById("error-banner");
    if (!msg) {{ el.style.display = "none"; el.textContent = ""; return; }}
    el.textContent = msg;
    el.style.display = "block";
  }}

  function setActionBusy(busy) {{
    inFlight = busy;
    [
      "btn-generate", "btn-new-pkg", "btn-apply-style", "btn-approve", "btn-reject",
      "btn-alt-covers", "btn-regen-cover", "btn-regen-caption", "btn-refresh-topics",
      "btn-refresh-grid", "btn-undo-cover", "btn-cover-alignment",
      "btn-cover-family", "btn-cover-options", "btn-cover-auto", "btn-cover-legacy",
      "btn-cover-like", "btn-cover-dislike", "btn-cover-retract", "btn-save-copy"
    ].forEach(id => {{
      const el = document.getElementById(id);
      if (el) el.disabled = busy;
    }});
    if (busy) {{
      document.querySelectorAll("#artworks-list button, #topics-grid button, #review-covers button, #cover-options-grid button").forEach(btn => {{ btn.disabled = true; }});
    }} else {{
      document.querySelectorAll("#review-covers button").forEach(btn => {{ btn.disabled = false; }});
      render();
    }}
  }}

  async function apiPost(url, body) {{
    showError("");
    const resp = await fetch(url, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json", "X-Artfolio-Studio": TOKEN }},
      body: JSON.stringify(body || {{}})
    }});
    let data = {{}};
    try {{
      data = await resp.json();
    }} catch (_) {{
      data = {{}};
    }}
    if (!resp.ok) {{
      const detail = data.violations ? " (" + data.violations.join(", ") + ")" : "";
      const message = (data.error || ("İstek başarısız oldu (HTTP " + resp.status + ")")) + detail;
      showError(message);
      throw new Error(message);
    }}
    return data;
  }}

  function statusLabel(status) {{
    const map = {{ draft: "Taslak", approved: "Onaylı", rejected: "Reddedildi", published: "Paylaşıldı" }};
    return map[status] || status || "";
  }}

  function filteredPackages() {{
    if (state.filter === "approved") return state.packages.filter(p => p.status === "approved");
    if (state.filter === "published") return state.packages.filter(p => p.status === "published");
    return state.packages;
  }}

  function activePkg() {{
    const visible = filteredPackages();
    return visible.find(p => p.id === state.activeId) || state.packages.find(p => p.id === state.activeId) || null;
  }}

  function renderSwatches(palette) {{
    const colors = PALETTE_SWATCHES[palette] || PALETTE_SWATCHES.warm_ivory;
    document.getElementById("palette-swatches").innerHTML = colors
      .map(c => `<span class="swatch" style="background:${{c}}"></span>`).join("");
  }}

  async function loadTopics() {{
    const cat = document.getElementById("topic-category-filter").value || "";
    const qs = cat ? `?category=${{encodeURIComponent(cat)}}&limit=40` : "?limit=40";
    try {{
      const resp = await fetch(`/api/topics${{qs}}`);
      const data = await resp.json();
      state.topics = data.topics || [];
      document.getElementById("count-topics").textContent = String(state.topics.length);
      renderTopics();
    }} catch (err) {{
      showError((err && err.message) || "Konular yüklenemedi");
    }}
  }}

  function renderTopics() {{
    const grid = document.getElementById("topics-grid");
    if (!grid) return;
    grid.innerHTML = state.topics.map(t => {{
      const verified = t.verification_status === "verified_ready";
      const verCls = verified ? "mini-badge ok" : "mini-badge";
      const verTxt = verified ? "Hazır" : "Doğrulama Gerekli";
      return `<div class="topic-card">
        <div class="topic-top">
          <span class="topic-cat">${{esc(t.category)}}</span>
          <span class="mini-badge ok">${{esc(t.editorial_score)}}/100</span>
        </div>
        <div class="topic-title-en">${{esc(t.title_en)}}</div>
        <div class="topic-title-tr">${{esc(t.title_tr)}}</div>
        <div class="topic-desc">${{esc(t.description_tr || t.description_en)}}</div>
        <div class="topic-foot">
          <span class="${{verCls}}">${{verTxt}} · ${{esc(t.estimated_slides || 6)}} slayt</span>
          <button class="btn-gold" data-topic-id="${{esc(t.topic_id)}}">Bu Konudan Üret</button>
        </div>
      </div>`;
    }}).join("") || "<small style='color:var(--muted)'>Bu kategoride konu bulunamadı.</small>";

    grid.querySelectorAll("button[data-topic-id]").forEach(btn => {{
      btn.addEventListener("click", async () => {{
        if (inFlight) return;
        const topicId = btn.dataset.topicId;
        const useGemini = document.getElementById("use-gemini").checked;
        setActionBusy(true);
        try {{
          const res = await apiPost("/api/generate", {{ count: 1, topic_id: topicId, use_gemini: useGemini }});
          const firstId = res.generated && res.generated.length ? res.generated[0].id : null;
          state.filter = "all";
          state.altCovers = [];
          await refreshStatus(firstId);
        }} catch (err) {{
          showError((err && err.message) || "Konudan taslak üretimi başarısız oldu");
        }} finally {{
          setActionBusy(false);
        }}
      }});
    }});
  }}

  function renderHeadlineEditorial(pkg) {{
    const card = document.getElementById("headline-editorial-card");
    const badge = document.getElementById("headline-editorial-badge");
    const body = document.getElementById("headline-editorial-body");
    if (!card || !badge || !body) return;
    const editor = pkg?.cover_headline_editor;
    if (!editor) {{
      card.hidden = true;
      body.replaceChildren();
      return;
    }}
    card.hidden = false;
    const renderedHeadline = pkg?.copy_bundle?.cover_headline || editor.headline_en || pkg?.theme_title || "";
    const isGrounded = editor.status === "grounded";
    badge.className = isGrounded ? "mini-badge ok" : "mini-badge warn";
    badge.textContent = isGrounded ? "Dayanaklı" : "Başlık İncelemesi Gerekli";
    const sourceLabels = {{
      existing_gemini_multimodal: "Canlı Gemini (Görsel + Müze Kaydı)",
      existing_gemini_metadata_only: "Canlı Gemini (Yalnızca Metadata)",
      editorial_brief: "Editoryal Brief",
      manual_studio_edit: "Studio Manuel Düzenleme",
      needs_review: "Model Erişimsiz / İnceleme",
    }};
    const sourceText = sourceLabels[editor.source] || editor.source || "";
    const visualNote = editor.visual_access === "metadata_only"
      ? " · Görsel görülmedi (yalnızca müze kaydı)"
      : (editor.images_sent_count > 0 ? ` · ${{editor.images_sent_count}}/${{editor.total_artworks_count || editor.images_sent_count}} görsel incelendi` : "");
    const parts = [];
    parts.push(`<div style="margin-bottom:6px"><strong>Kapak başlığı (EN):</strong> ${{esc(renderedHeadline)}}</div>`);
    if (editor.headline_tr) {{
      parts.push(`<div style="margin-bottom:6px;color:var(--muted)"><strong>TR kontrol:</strong> ${{esc(editor.headline_tr)}}</div>`);
    }}
    parts.push(`<div style="margin-bottom:8px;font-size:12px;color:var(--muted)"><strong>Kaynak:</strong> ${{esc(sourceText)}}${{esc(visualNote)}}</div>`);
    if (!isGrounded && editor.review_note_tr) {{
      parts.push(`<div style="margin-bottom:8px;padding:8px 10px;border-radius:6px;background:rgba(198,125,35,0.12);color:var(--text)">${{esc(editor.review_note_tr)}}</div>`);
    }}
    const grounding = editor.grounding;
    if (grounding) {{
      if (grounding.evidence_summary) {{
        parts.push(`<div style="margin-bottom:8px"><strong>Dayanak:</strong> ${{esc(grounding.evidence_summary)}}</div>`);
      }}
      const payoffs = Array.isArray(grounding.payoff_artworks) ? grounding.payoff_artworks : [];
      if (payoffs.length) {{
        const items = payoffs.map(p => {{
          const slideLabel = p.present && p.slide_number
            ? (p.role === "cover" ? "Slayt 1 (Kapak)" : `Slayt ${{p.slide_number}}`)
            : "Seçkiden çıkarıldı";
          const titleLine = [p.artwork_title || p.artwork_id, p.artist].filter(Boolean).join(" · ");
          const noteLine = p.payoff_note ? `: ${{esc(p.payoff_note)}}` : "";
          return `<li style="margin-bottom:4px"><strong>${{esc(slideLabel)}}:</strong> ${{esc(titleLine)}}${{noteLine}}</li>`;
        }}).join("");
        parts.push(`<ul style="margin:0;padding-left:18px">${{items}}</ul>`);
      }}
    }}
    // Title candidates from the same headline call (launch prep 2026-12-09). The first one is
    // used by default; "Bu başlığı kullan" only fills the edit field, saving stays manual.
    const candidates = Array.isArray(editor.headline_candidates) ? editor.headline_candidates : [];
    if (candidates.length > 1) {{
      const rows = candidates.map((c, i) => {{
        const current = c.headline_en === renderedHeadline;
        const action = current
          ? `<span class="mini-badge ok">Kullanılıyor</span>`
          : `<button type="button" class="btn" data-use-headline="${{esc(c.headline_en)}}">Bu başlığı kullan</button>`;
        const angle = c.angle ? `<div style="font-size:12px;color:var(--muted)">${{esc(c.angle)}}</div>` : "";
        return `<li style="margin-bottom:6px"><strong>${{i + 1}}. ${{esc(c.headline_en)}}</strong> ${{action}}${{angle}}</li>`;
      }}).join("");
      parts.push(`<div style="margin-top:8px"><strong>Başlık adayları</strong><ol style="margin:4px 0 0;padding-left:18px">${{rows}}</ol></div>`);
    }}
    body.innerHTML = parts.join("");
    body.querySelectorAll("[data-use-headline]").forEach(btn => {{
      btn.addEventListener("click", () => {{
        const field = document.getElementById("edit-headline");
        if (!field) return;
        const details = field.closest("details");
        if (details) details.open = true;
        field.value = btn.dataset.useHeadline || "";
        field.focus();
        field.scrollIntoView({{ block: "center" }});
      }});
    }});
  }}

  function renderCoverAlignment(pkg) {{
    const card = document.getElementById("cover-alignment-card");
    const badge = document.getElementById("cover-alignment-badge");
    const body = document.getElementById("cover-alignment-body");
    const button = document.getElementById("btn-cover-alignment");
    const cost = document.getElementById("cover-alignment-cost");
    const report = pkg?.cover_alignment;
    const canReview = pkg?.status === "draft";
    card.hidden = !canReview && !report;
    button.hidden = cost.hidden = !canReview || Boolean(report);
    button.disabled = inFlight;
    badge.hidden = !report;
    if (!report) {{
      body.textContent = pkg?.cover_alignment_stale
        ? "Kapak veya slaytlar değişti. Güncel taslağı yeniden inceleyebilirsiniz."
        : "Kapağın uyandırdığı merakı hangi slaytlar karşılıyor?";
      return;
    }}
    const revise = report.verdict === "revise";
    badge.className = revise ? "mini-badge warn" : "mini-badge ok";
    badge.textContent = revise ? "Revizyon önerisi" : "Başlık slaytlarla uyumlu";
    const items = report.slides.map(item => {{
      const role = item.role === "payoff" ? "Dayanak" : "Zayıf halka";
      return `<li><strong>Slayt ${{esc(item.slide_number)}} · ${{role}}</strong> ${{esc(item.note_tr)}}</li>`;
    }}).join("");
    body.innerHTML = [
      `<p>${{esc(report.hook_tr)}}</p><ul>${{items}}</ul>`,
      report.recommendation_tr ? `<p><strong>Revizyon</strong> ${{esc(report.recommendation_tr)}}</p>` : "",
      report.suggested_headline_en ? `<p><strong>Başlık önerisi (EN)</strong> ${{esc(report.suggested_headline_en)}}</p>` : "",
      `<small style="color:var(--muted)">${{esc(report.images_reviewed)}} slayt · ${{esc(report.model)}}</small>`,
    ].join("");
  }}

  function renderReviewCovers(pkg) {{
    const card = document.getElementById("review-cover-card");
    const covers = document.getElementById("review-covers");
    const source = document.getElementById("review-cover-source");
    const alternative = pkg?.review_cover;
    card.hidden = !alternative;
    document.getElementById("btn-alt-covers").hidden = Boolean(alternative);
    if (!alternative) {{
      delete card.dataset.preview;
      covers.replaceChildren();
      source.replaceChildren();
      return;
    }}
    if (card.dataset.preview === alternative.url) return;
    card.dataset.preview = alternative.url;
    const sourceUrl = pkg.cover_artwork?.source_url || "";
    source.innerHTML = sourceUrl.startsWith("https://")
      ? `<a class="art-link" href="${{esc(sourceUrl)}}" target="_blank" rel="noopener noreferrer">Kapak eseri kaynağı</a>`
      : "";
    covers.innerHTML = `
      <div class="alt-cover-card selected">
        <img src="${{esc(pkg.slide_urls[0])}}" alt="Seçili kapak">
        <span>${{esc(COVER_LABELS[pkg.cover_template])}} · Seçili</span>
      </div>
      <button type="button" class="alt-cover-card">
        <img src="${{esc(alternative.url)}}" alt="Alternatif kapak">
        <span>${{esc(COVER_LABELS[alternative.template])}} · Seç</span>
      </button>
    `;
    covers.querySelector("button").addEventListener("click", async () => {{
      if (inFlight) return;
      setActionBusy(true);
      try {{
        await apiPost(`/api/packages/${{pkg.id}}/regenerate`, {{
          mode: "select_review_cover",
          revision: pkg.revision || 1
        }});
        state.slideIdx = 0;
        await refreshStatus(pkg.id);
      }} catch (err) {{
        showError((err && err.message) || "Kapak seçilemedi");
      }} finally {{
        setActionBusy(false);
      }}
    }});
  }}

  // One editorial state for the header and the package list: a caption fact error blocks
  // (editorial_blocked), the selection judge flag only asks for review. A clean score alone
  // must never read as "ready" while either is present.
  function editorialState(pkg) {{
    const eq = pkg.editorial_quality;
    const score = eq && typeof eq.score === "number" ? eq.score : null;
    const factErrors = ((pkg.caption_fact_check || {{}}).errors || []).length;
    const judge = pkg.selection_audit?.judge;
    const judgeReview = !!(judge && judge.enabled && judge.needs_human_review);
    const pfPassed = !!(pkg.preflight && pkg.preflight.passed);
    const eqPassed = !eq || !!eq.passed;
    const blocked = !pfPassed || !eqPassed || factErrors > 0;
    const parts = [];
    if (score !== null) parts.push(`Editoryal ${{score}}/100`);
    if (factErrors > 0) parts.push(`BLOKLU: caption olgu hatası (${{factErrors}})`);
    else if (!eqPassed) parts.push("BLOKLU: editoryal QA");
    if (judgeReview) parts.push("Hakem: inceleme gerekli");
    // Round 4: a result computed with older rules is stale and cannot be approved on.
    const stale = ((pkg.gate_rule_status || {{}}).stale || []).length > 0;
    if (stale) parts.push("ESKİ kapı sonucu: yeniden hesaplayın");
    const supersededBy = pkg.superseded_by && pkg.superseded_by.package_id;
    if (supersededBy) parts.push(`Yerine yenisi geldi: ${{supersededBy}}`);
    const cls = blocked ? "bad" : ((judgeReview || stale || supersededBy) ? "warn" : "ok");
    return {{ score, factErrors, judgeReview, blocked, stale, supersededBy, label: parts.join(" · "), cls }};
  }}

  // Selection judge (review flag only; never removes a work or blocks publishing).
  const JUDGE_FLAG_LABELS = {{ ok: "Uygun", warn: "Uyar", unsure: "Emin değil", not_evaluated: "Değerlendirilemedi" }};
  function renderJudgeSummary(judge) {{
    if (!judge) return "";
    const counts = judge.counts || {{}};
    const head = judge.status === "error"
      ? "Hakem çalışamadı; eserleri elle kontrol edin."
      : `Uygun ${{counts.ok || 0}} · Uyar ${{counts.warn || 0}} · Emin değil ${{counts.unsure || 0}} · Değerlendirilemedi ${{counts.not_evaluated || 0}}`;
    const flagged = (judge.works || []).filter((w) => w.flag !== "ok");
    const suggestions = Object.fromEntries((judge.suggestions || []).map((s) => [s.replace, s]));
    const rows = flagged.map((w) => {{
      const sug = suggestions[w.canonical_id];
      const sugText = sug ? (sug.with ? ` · Önerilen yedek: ${{esc(sug.with)}}` : ` · Yedek yok (${{esc(sug.reason)}})`) : "";
      const why = w.reason || w.not_evaluated_reason || "";
      return `<div class="selection-audit-row"><span class="art-tag art-tag-fallback">${{esc(JUDGE_FLAG_LABELS[w.flag] || w.flag)}}</span> ${{esc(w.canonical_id)}}: ${{esc(why)}}${{sugText}}</div>`;
    }}).join("");
    const review = judge.needs_human_review ? "İnsan incelemesi gerekli" : "Hakem uyarısı yok";
    return `
      <div class="selection-audit-item">
        <div class="selection-audit-head"><span>Model hakemi (${{esc(judge.prompt_version || "")}})</span><span class="art-tag">${{esc(review)}}</span></div>
        <div class="selection-audit-row">${{esc(head)}}</div>
        ${{rows}}
      </div>`;
  }}

  function renderSelectionAudit(pkg) {{
    const card = document.getElementById("selection-audit-card");
    const list = document.getElementById("selection-audit-list");
    const countEl = document.getElementById("selection-audit-count");
    if (!card || !list) return;
    const audit = pkg?.selection_audit || null;
    const replacements = audit?.replacements || [];
    const sourceLabel = audit?.source_label || (pkg?.library_origin === "sqlite" ? "SQLite Arşiv" : pkg?.library_origin === "local_pool" ? "Yerel Havuz" : "");
    const judge = audit?.judge && audit.judge.enabled ? audit.judge : null;
    if (!replacements.length && !sourceLabel && !judge) {{
      card.hidden = true;
      list.innerHTML = "";
      if (countEl) countEl.textContent = "";
      return;
    }}
    card.hidden = false;
    if (countEl) {{
      const parts = [];
      if (sourceLabel) parts.push(sourceLabel);
      if (replacements.length) parts.push(`${{replacements.length}} değişim`);
      if (judge && judge.needs_human_review) parts.push("Hakem: inceleme gerekli");
      countEl.textContent = parts.join(" · ");
    }}
    const sourceSummary = sourceLabel
      ? `<div class="selection-audit-row"><strong>Kaynak:</strong> ${{esc(sourceLabel)}}${{audit?.source_fallback_reason ? ` (${{esc(audit.source_fallback_reason)}})` : ""}}</div>`
      : "";
    list.innerHTML = sourceSummary + renderJudgeSummary(judge) + replacements.map((rep) => {{
      const slotLabel = rep.slot === "cover"
        ? "Kapak (Slayt 1)"
        : `Slayt ${{rep.slide_number || (Number(rep.slot_index || 0) + 1)}}`;
      const prev = rep.replaced_artwork || {{}};
      const next = rep.selected_artwork || {{}};
      const prevMeta = [prev.artist, prev.museum || prev.source, prev.canonical_id].filter(Boolean).join(" · ");
      const nextMeta = [next.artist, next.museum || next.source, next.canonical_id].filter(Boolean).join(" · ");
      const prevLink = (prev.source_url || "").startsWith("https://")
        ? ` <a class="art-link" href="${{esc(prev.source_url)}}" target="_blank" rel="noopener noreferrer">Eski Kaynak ↗</a>`
        : "";
      const nextLink = (next.source_url || "").startsWith("https://")
        ? ` <a class="art-link" href="${{esc(next.source_url)}}" target="_blank" rel="noopener noreferrer">Seçilen Kaynak ↗</a>`
        : "";
      return `
        <div class="selection-audit-item">
          <div class="selection-audit-head">
            <span>${{esc(slotLabel)}}</span>
            <span class="art-tag art-tag-fallback">${{esc(rep.reason || "İndirme hatası")}}</span>
          </div>
          <div class="selection-audit-row"><strong>Değişen:</strong> ${{esc(prev.title || prev.canonical_id || "-")}} (${{esc(prevMeta)}})${{prevLink}}</div>
          <div class="selection-audit-row"><strong>Seçilen yedek:</strong> ${{esc(next.title || next.canonical_id || "-")}} (${{esc(nextMeta)}})${{nextLink}}</div>
        </div>
      `;
    }}).join("");
  }}

  function formatCoverMeta(template, palette) {{
    const tpl = COVER_LABELS[template] || template || "";
    const pal = PALETTE_LABELS[palette] || palette || "";
    return pal ? `${{tpl}} · ${{pal}}` : tpl;
  }}

  function coverFamilyName(id) {{
    const fam = (state.coverDesign.catalog?.families || []).find(f => f.id === id);
    return fam ? fam.name : (id || "");
  }}

  function coverCatalogName(kind, id) {{
    const items = state.coverDesign.catalog?.[kind] || [];
    const item = items.find(x => x.id === id);
    return item ? item.name : (id || "");
  }}

  function renderCoverDesign(pkg) {{
    const card = document.getElementById("cover-design-card");
    const cfg = state.coverDesign.status;
    const eligible = Boolean(cfg && cfg.configured && pkg && pkg.cover_artwork);
    card.hidden = !eligible;
    if (!eligible) return;
    const design = pkg.cover_design || {{}};
    const isLab = design.engine === "cover_lab";
    const badge = document.getElementById("cover-design-badge");
    badge.textContent = isLab ? (design.selection_mode === "manual" ? "Manuel" : "Otomatik") : "Klasik";
    const warn = document.getElementById("cover-design-warn");
    warn.hidden = !design.fallback_reason && cfg.enabled;
    warn.textContent = !cfg.enabled
      ? "Cover Lab devre dışı: eksik modüller " + (cfg.missing_dependencies || []).join(", ")
      : (design.fallback_reason ? "Cover Lab kapağı üretilemedi, klasik kapak korundu: " + design.fallback_reason : "");
    const info = document.getElementById("cover-design-info");
    info.innerHTML = isLab ? `
      <span>Aile</span><b>${{esc(coverFamilyName(design.family_id))}}</b>
      <span>Kompozisyon</span><b>${{esc(design.composition_id)}}</b>
      <span>Palet</span><b>${{esc(coverCatalogName("palettes", design.palette_id))}}</b>
      <span>Tipografi</span><b>${{esc(coverCatalogName("typography_pairings", design.typography_id))}}</b>
      <span>Teknik QA</span><b>${{design.qa_passed ? "Geçti" : "Kontrol et"}}</b>
      <span>Render</span><b>${{esc(String(design.render_ms || "-"))}} ms</b>
    ` : "<span>Motor</span><b>Klasik Pillow kapağı</b>";
    document.getElementById("cover-design-note").textContent = isLab ? (design.differentiation_note || "") : "";
    const select = document.getElementById("cover-family-select");
    const families = state.coverDesign.catalog?.families || [];
    const optKey = families.map(f => f.id).join(",");
    if (select.dataset.key !== optKey) {{
      select.dataset.key = optKey;
      select.innerHTML = families.map(f => `<option value="${{esc(f.id)}}">${{esc(f.name)}}</option>`).join("");
    }}
    if (isLab && design.family_id) select.value = design.family_id;
    const isDraft = pkg.status === "draft";
    ["btn-cover-family", "btn-cover-options", "btn-cover-auto", "btn-cover-legacy"].forEach(id => {{
      document.getElementById(id).disabled = inFlight || !isDraft || !cfg.enabled;
    }});
    const grid = document.getElementById("cover-options-grid");
    const opts = state.coverDesign.options[pkg.id];
    if (!opts || !opts.length || !isDraft) {{
      grid.replaceChildren();
      return;
    }}
    grid.innerHTML = opts.map(o => `
      <button type="button" class="alt-cover-card" data-option="${{esc(o.option_id)}}">
        <img src="${{esc(o.url)}}" alt="Cover Lab alternatifi">
        <span>${{esc(coverFamilyName(o.family_id))}} · Seç</span>
      </button>
    `).join("");
    grid.querySelectorAll("button").forEach(btn => {{
      btn.disabled = inFlight;
      btn.addEventListener("click", () => coverDesignAction(pkg, `/api/packages/${{pkg.id}}/cover-option-select`,
        {{ option_id: btn.dataset.option, revision: pkg.revision || 1 }}, true));
    }});
  }}

  async function coverDesignAction(pkg, url, body, clearOptions) {{
    if (inFlight || !pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(url, body);
      if (clearOptions) delete state.coverDesign.options[pkg.id];
      state.slideIdx = 0;
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Kapak tasarımı güncellenemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }}

  async function loadCoverCatalog() {{
    const cfg = state.coverDesign.status;
    if (!cfg || !cfg.configured || state.coverDesign.catalog) return;
    try {{
      const resp = await fetch("/api/cover-design/catalog");
      if (resp.ok) {{
        state.coverDesign.catalog = await resp.json();
        render();
      }}
    }} catch (_) {{
      /* catalog is optional for rendering the card */
    }}
  }}

  function renderCoverHistory(pkg) {{
    const card = document.getElementById("cover-history-card");
    const compare = document.getElementById("cover-history-compare");
    const undoBtn = document.getElementById("btn-undo-cover");
    const prev = pkg?.status === "draft" ? pkg.previous_cover : null;
    card.hidden = !prev;
    if (!prev) {{
      delete card.dataset.historyKey;
      compare.replaceChildren();
      return;
    }}
    undoBtn.disabled = inFlight;
    const currentUrl = (pkg.slide_urls && pkg.slide_urls[0]) ? pkg.slide_urls[0] : "";
    const currentPalette = pkg.cover_palette || pkg.palette || "";
    const key = JSON.stringify([pkg.id, pkg.revision || 1, currentUrl, prev.url]);
    if (card.dataset.historyKey === key) return;
    card.dataset.historyKey = key;
    const curDesign = pkg.cover_design || {{}};
    const currentMeta = curDesign.engine === "cover_lab"
      ? "Cover Lab · " + coverFamilyName(curDesign.family_id)
      : formatCoverMeta(pkg.cover_template, currentPalette);
    const prevMeta = prev.cover_design_family
      ? "Cover Lab · " + coverFamilyName(prev.cover_design_family)
      : formatCoverMeta(prev.cover_template, prev.cover_palette);
    compare.innerHTML = `
      <div class="alt-cover-card selected">
        <img src="${{esc(currentUrl)}}" alt="Mevcut kapak">
        <span>Mevcut · ${{esc(currentMeta)}}</span>
      </div>
      <div class="alt-cover-card selected">
        <img src="${{esc(prev.url)}}" alt="Önceki kapak">
        <span>Önceki · ${{esc(prevMeta)}}</span>
      </div>
    `;
  }}

  function renderStorySimilarity(pkg) {{
    const card = document.getElementById("story-similarity-card");
    const list = document.getElementById("story-similarity-list");
    const meta = document.getElementById("story-similarity-meta");
    const badge = document.getElementById("similarity-badge");
    const sim = pkg && pkg.story_similarity;
    const warnings = Array.isArray(sim && sim.warnings) ? sim.warnings : [];
    if (!pkg || !sim || !sim.has_warnings || !warnings.length) {{
      card.hidden = true;
      list.innerHTML = "";
      badge.style.display = "none";
      return;
    }}
    card.hidden = false;
    badge.style.display = "inline-block";
    badge.textContent = `Benzer Hikâye (${{warnings.length}})`;
    meta.textContent = `${{warnings.length}} benzer geçmiş taslak · Bilgi amaçlı`;
    list.innerHTML = warnings.map(w => {{
      const title = w.title || w.draft_id || "Adsız taslak";
      const pct = Math.round((Number(w.similarity_score) || 0) * 100);
      const level = w.warning_level === "high" ? "Yüksek" : "Orta";
      const reasons = Array.isArray(w.reasons) && w.reasons.length
        ? `<ul class="similarity-reasons">${{w.reasons.map(r => `<li>${{esc(r)}}</li>`).join("")}}</ul>`
        : "";
      const chips = [];
      if (Array.isArray(w.shared_concepts) && w.shared_concepts.length) {{
        chips.push(...w.shared_concepts.slice(0, 8).map(c => `<span class="similarity-chip">${{esc(c)}}</span>`));
      }}
      if (Array.isArray(w.shared_motifs) && w.shared_motifs.length) {{
        chips.push(...w.shared_motifs.map(m => `<span class="similarity-chip">Motif: ${{esc(m)}}</span>`));
      }}
      if (w.same_narrative_format) {{
        chips.push(`<span class="similarity-chip">Aynı anlatı biçimi</span>`);
      }}
      const chipsHtml = chips.length ? `<div class="similarity-chips">${{chips.join("")}}</div>` : "";
      return `
        <div class="similarity-item">
          <div class="similarity-item-head">
            <span class="similarity-item-title">${{esc(title)}}</span>
            <span class="mini-badge warn">${{esc(level)}} · %${{pct}}</span>
          </div>
          ${{reasons}}
          ${{chipsHtml}}
        </div>
      `;
    }}).join("");
  }}

  function renderReviewNote(pkg) {{
    const form = document.getElementById("review-note-form");
    form.hidden = pkg?.status !== "draft";
    if (form.hidden) return;
    const note = pkg.review_note;
    const key = JSON.stringify([pkg.id, note || null]);
    if (form.dataset.note === key) return;
    form.dataset.note = key;
    document.getElementById("review-note-scope").value = note?.scope || "cover";
    document.getElementById("review-note-text").value = note?.note || "";
    document.getElementById("btn-clear-review-note").hidden = !note;
    document.getElementById("review-note-status").textContent = note ? "Not kayıtlı" : "";
  }}

  function renderPreferenceSuggestions(report) {{
    const card = document.getElementById("preference-suggestions-card");
    const list = document.getElementById("preference-suggestions-list");
    const meta = document.getElementById("preference-suggestions-meta");
    if (!card || !list) return;
    const suggestions = Array.isArray(report && report.suggestions) ? report.suggestions : [];
    if (!report || report.insufficient_data || !suggestions.length) {{
      card.hidden = true;
      list.replaceChildren();
      if (meta) meta.textContent = "";
      return;
    }}
    card.hidden = false;
    if (meta) meta.textContent = `${{suggestions.length}} öneri · Bilgi amaçlı`;
    list.innerHTML = suggestions.map(item => {{
      const scopeLabel = REVIEW_SCOPE_LABELS[item.scope] || item.scope || "";
      const count = Number(item.example_count) || (Array.isArray(item.draft_ids) ? item.draft_ids.length : 0);
      const supporting = Array.isArray(item.supporting_drafts) ? item.supporting_drafts : [];
      const fallbackIds = Array.isArray(item.draft_ids) ? item.draft_ids : [];
      const draftItems = supporting.length
        ? supporting.map(d => {{
            const label = d.theme_title ? `${{d.theme_title}} (${{d.draft_id}})` : (d.draft_id || "Taslak");
            const excerpt = d.note_excerpt ? `<span class="pref-draft-excerpt">: ${{esc(d.note_excerpt)}}</span>` : "";
            return `<li><strong>${{esc(label)}}</strong>${{excerpt}}</li>`;
          }}).join("")
        : fallbackIds.map(id => `<li><strong>${{esc(id)}}</strong></li>`).join("");
      return `
        <div class="preference-suggestion-item">
          <div class="preference-suggestion-head">
            <span class="mini-badge">${{esc(scopeLabel)}}</span>
            <span class="mini-badge">${{count}} ayrı taslak</span>
          </div>
          <div class="preference-suggestion-text">${{esc(item.suggestion || "")}}</div>
          <div class="preference-suggestion-evidence">
            <div class="preference-evidence-label">Dayandığı taslaklar:</div>
            <ul class="preference-evidence-list">${{draftItems}}</ul>
          </div>
        </div>
      `;
    }}).join("");
  }}

  function renderAltCovers(pkg) {{
    const strip = document.getElementById("alt-covers-strip");
    if (!strip) return;
    if (!pkg || !state.altCovers.length) {{
      strip.classList.remove("visible");
      strip.innerHTML = "";
      return;
    }}
    strip.classList.add("visible");
    strip.innerHTML = state.altCovers.map(alt => `
      <div class="alt-cover-card" data-cover="${{esc(alt.cover_template)}}">
        <img src="${{esc(alt.url)}}" alt="${{esc(alt.cover_template)}}">
        <span>${{esc(COVER_LABELS[alt.cover_template] || alt.cover_template)}}</span>
      </div>
    `).join("");
    strip.querySelectorAll(".alt-cover-card").forEach(card => {{
      card.addEventListener("click", async () => {{
        if (inFlight) return;
        const fam = card.dataset.cover;
        setActionBusy(true);
        try {{
          await apiPost(`/api/packages/${{pkg.id}}/style`, {{
            cover_template: fam,
            revision: pkg.revision || 1
          }});
          state.altCovers = [];
          await refreshStatus(pkg.id);
        }} catch (err) {{
          showError((err && err.message) || "Alternatif kapak uygulanamadı");
        }} finally {{
          setActionBusy(false);
        }}
      }});
    }});
  }}

  function render() {{
    document.getElementById("count-all").textContent = String(state.packages.length);
    document.getElementById("count-approved").textContent = String(state.packages.filter(p => p.status === "approved").length);
    document.getElementById("count-published").textContent = String(state.packages.filter(p => p.status === "published").length);

    document.querySelectorAll(".rail-btn").forEach(btn => {{
      btn.classList.toggle("active", btn.dataset.filter === state.filter);
    }});

    const shell = document.getElementById("studio-shell");
    const isTopics = state.filter === "topics";
    const isGrid = state.filter === "grid";
    const isAlt = isTopics || isGrid;
    shell.classList.toggle("alt-view", isAlt);
    document.getElementById("topics-panel").classList.toggle("active", isTopics);
    document.getElementById("grid-panel").classList.toggle("active", isGrid);
    ["col-packages", "col-stage", "col-inspector"].forEach(id => {{
      document.getElementById(id).style.display = isAlt ? "none" : "";
    }});

    if (isTopics) {{
      renderTopics();
      return;
    }}
    if (isGrid) {{
      document.getElementById("grid-preview-img").src = `/api/grid?t=${{Date.now()}}`;
      return;
    }}

    const visible = filteredPackages();
    const listEl = document.getElementById("pkg-list");
    listEl.innerHTML = visible.map(p => {{
      const est = editorialState(p);
      const badgeText = est.factErrors > 0 ? "BLOKLU" : (est.blocked ? "HATA" : (est.supersededBy ? "ESKİ TASLAK"
        : (est.stale ? "ESKİ" : (est.judgeReview ? "İNCELE" : "GEÇTİ"))));
      const badgeCls = "mini-badge " + est.cls;
      const simBadge = (p.story_similarity && p.story_similarity.has_warnings)
        ? `<span class="mini-badge warn">Benzer</span>`
        : "";
      const cls = p.id === state.activeId ? "pkg-item active" : "pkg-item";
      const coverUrl = (p.slide_urls && p.slide_urls[0]) ? p.slide_urls[0] : "";
      const slideCount = (p.slide_urls || []).length;
      const thumbHtml = coverUrl
        ? `<img class="pkg-thumb" src="${{esc(coverUrl)}}" alt="Kapak">`
        : `<div class="pkg-thumb"></div>`;
      return `<button class="${{cls}}" data-id="${{esc(p.id)}}">
        ${{thumbHtml}}
        <div class="pkg-body">
          <div class="pkg-title-txt">${{esc(p.theme_title)}}</div>
          <div class="pkg-meta">
            <span>${{esc(statusLabel(p.status))}} · ${{slideCount}} slayt</span>
            <span style="display:inline-flex;gap:4px">${{simBadge}}<span class="${{badgeCls}}">${{badgeText}}</span></span>
          </div>
        </div>
      </button>`;
    }}).join("") || "<small style='color:var(--muted)'>Bu görünümde paket yok.</small>";

    listEl.querySelectorAll(".pkg-item").forEach(btn => {{
      btn.addEventListener("click", () => {{
        state.activeId = btn.dataset.id;
        state.slideIdx = 0;
        state.altCovers = [];
        render();
      }});
    }});

    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    const frame = document.getElementById("phone-frame");
    const thumbs = document.getElementById("thumbs");
    const topBadge = document.getElementById("top-preflight-badge");
    const edBadge = document.getElementById("editorial-badge");
    if (!pkg) {{
      frame.innerHTML = "<span style='color:#a69c8e;font-size:13px'>Bir taslak seçin veya yeni taslak üretin</span>";
      thumbs.innerHTML = "";
      document.getElementById("slide-counter").textContent = "0 / 0";
      document.getElementById("pkg-title").textContent = "Paket seçilmedi";
      document.getElementById("preflight-badge").textContent = "Teknik Kontrol: -";
      document.getElementById("preflight-badge").className = "pill";
      edBadge.style.display = "none";
      topBadge.textContent = "Kontrol: -";
      topBadge.className = "status-badge";
      document.getElementById("slides-count-label").textContent = "";
      document.getElementById("caption-box").textContent = "";
      document.getElementById("caption-len").textContent = "";
      document.getElementById("artworks-list").innerHTML = "";
      document.getElementById("violations-list").innerHTML = "";
      renderAltCovers(null);
      renderHeadlineEditorial(null);
      renderCoverAlignment(null);
      renderReviewCovers(null);
      renderCoverHistory(null);
      renderStorySimilarity(null);
      renderReviewNote(null);
      renderSelectionAudit(null);
      renderSwatches("warm_ivory");
      return;
    }}

    const urls = pkg.slide_urls || [];
    if (state.slideIdx >= urls.length) state.slideIdx = Math.max(0, urls.length - 1);
    frame.innerHTML = urls[state.slideIdx]
      ? `<img src="${{esc(urls[state.slideIdx])}}" alt="Slayt önizleme">`
      : "<span style='color:#a69c8e'>Slayt yok</span>";
    document.getElementById("slide-counter").textContent = `${{state.slideIdx + 1}} / ${{urls.length}}`;
    thumbs.innerHTML = urls.map((u, i) => `
      <div class="thumb-slot ${{i === state.slideIdx ? "active" : ""}}" data-idx="${{i}}">
        <img src="${{esc(u)}}" class="${{i === state.slideIdx ? "active" : ""}}" alt="Slayt ${{i + 1}}">
        <span class="thumb-num">${{i + 1}}</span>
      </div>
    `).join("");
    thumbs.querySelectorAll(".thumb-slot").forEach(slot => {{
      slot.addEventListener("click", () => {{ state.slideIdx = Number(slot.dataset.idx); render(); }});
    }});

    document.getElementById("pkg-title").textContent = `${{pkg.theme_title}} (${{statusLabel(pkg.status)}})`;
    const pf = pkg.preflight || {{ passed: false, errors: [] }};
    const pfText = pf.passed ? "Teknik Kontrol: GEÇTİ" : `Teknik Kontrol: HATA (${{(pf.errors || []).length}})`;
    const pfBadge = document.getElementById("preflight-badge");
    pfBadge.textContent = pfText;
    pfBadge.className = "pill " + (pf.passed ? "ok" : "bad");

    const est = editorialState(pkg);
    if (est.label) {{
      edBadge.style.display = "inline-block";
      edBadge.textContent = `Editoryal: ${{est.label.replace(/^Editoryal /, "")}}`;
      edBadge.className = "pill " + est.cls;
      topBadge.textContent = `${{pf.passed ? "Teknik GEÇTİ" : "Teknik HATA"}} · ${{est.label}}`;
      topBadge.className = "status-badge " + (est.blocked ? "bad" : (est.judgeReview ? "warn" : "ok"));
    }} else {{
      edBadge.style.display = "none";
      topBadge.textContent = pfText;
      topBadge.className = "status-badge " + (pf.passed ? "ok" : "bad");
    }}

    document.getElementById("cover-template").value = pkg.cover_template || "full_bleed";
    const pal = pkg.palette || "warm_ivory";
    document.getElementById("palette-mode").value = pal;
    document.getElementById("slide-style").value = pkg.slide_style || "auto";
    renderSwatches(pal);
    renderAltCovers(pkg);
    renderHeadlineEditorial(pkg);
    renderCoverAlignment(pkg);
    renderReviewCovers(pkg);
    renderCoverDesign(pkg);
    renderCoverHistory(pkg);
    renderStorySimilarity(pkg);
    renderReviewNote(pkg);
    renderReviewDecision(pkg);
    renderSelectionAudit(pkg);

    const artworks = pkg.artworks || [];
    document.getElementById("slides-count-label").textContent = `${{artworks.length}} eser`;
    const artEl = document.getElementById("artworks-list");
    artEl.innerHTML = artworks.map((a, idx) => {{
      const slideUrl = urls[idx + 1] || "";
      const miniHtml = slideUrl
        ? `<img class="art-mini" src="${{esc(slideUrl)}}" alt="">`
        : `<div class="art-mini"></div>`;
      const metaLine = [a.artist, a.year, a.museum].filter(Boolean).join(" · ");
      const reasonTr = a.inclusion_reason_tr || a.inclusion_reason_en || "";
      const fb = a.fallback_replacement;
      const fbNote = fb
        ? `<div class="art-reason">Yedek seçim: ${{esc(fb.replaced_artwork?.title || fb.replaced_artwork?.canonical_id || "Önceki eser")}} yerine (${{esc(fb.reason || "indirme hatası")}})</div>`
        : "";
      const reasonHtml = (reasonTr ? `<div class="art-reason">${{esc(reasonTr)}}</div>` : "") + fbNote;
      const fbBadge = fb ? `<span class="art-tag art-tag-fallback">Yedek Eser</span>` : "";
      const rightsBadge = a.rights_status ? `<span class="art-tag">${{esc(a.rights_status)}}</span>` : "";
      const srcUrl = a.source_url || a.artwork_url || "";
      const srcLink = srcUrl ? `<a class="art-link" href="${{esc(srcUrl)}}" target="_blank" rel="noopener noreferrer">Müze Kaynağı ↗</a>` : "";
      const badgesHtml = (fbBadge || rightsBadge || srcLink) ? `<div class="art-badges">${{fbBadge}}${{rightsBadge}}${{srcLink}}</div>` : "";
      return `
        <div class="artwork-row">
          <div class="art-left">
            ${{miniHtml}}
            <div class="art-info">
              <div class="art-title">${{idx + 1}}. ${{esc(a.title)}}</div>
              <div class="art-sub">${{esc(metaLine)}}</div>
              ${{reasonHtml}}
              ${{badgesHtml}}
            </div>
          </div>
          <div class="art-actions">
            <button class="icon-btn" data-act="up" data-idx="${{idx}}" ${{idx === 0 ? "disabled" : ""}} title="Yukarı">&#8593;</button>
            <button class="icon-btn" data-act="down" data-idx="${{idx}}" ${{idx === artworks.length - 1 ? "disabled" : ""}} title="Aşağı">&#8595;</button>
            <button class="icon-btn" data-act="replace" data-aid="${{esc(a.id)}}" title="Değiştir">Değiştir</button>
            <button class="icon-btn del" data-act="remove" data-aid="${{esc(a.id)}}" ${{artworks.length <= 3 ? "disabled" : ""}} title="Çıkar">&#10005;</button>
          </div>
        </div>
      `;
    }}).join("");
    artEl.querySelectorAll("button").forEach(btn => {{
      btn.addEventListener("click", async () => {{
        if (inFlight) return;
        const act = btn.dataset.act;
        setActionBusy(true);
        try {{
          if (act === "remove") {{
            await apiPost(`/api/packages/${{pkg.id}}/slides`, {{ action: "remove", artwork_id: btn.dataset.aid }});
          }} else if (act === "replace") {{
            await apiPost(`/api/packages/${{pkg.id}}/slides`, {{ action: "replace", artwork_id: btn.dataset.aid }});
          }} else {{
            const idx = Number(btn.dataset.idx);
            const to = act === "up" ? idx - 1 : idx + 1;
            await apiPost(`/api/packages/${{pkg.id}}/slides`, {{ action: "reorder", from_index: idx, to_index: to }});
          }}
          await refreshStatus(pkg.id);
        }} catch (err) {{
          showError((err && err.message) || "Slayt güncellenemedi");
        }} finally {{
          setActionBusy(false);
        }}
      }});
    }});

    document.getElementById("tab-cap-en").classList.toggle("active", state.captionLang === "en");
    document.getElementById("tab-cap-tr").classList.toggle("active", state.captionLang === "tr");
    const capEn = pkg.caption || "";
    const capTr = pkg.caption_tr || "Türkçe önizleme metni henüz üretilmedi. 'Sadece Caption\\'ı Yenile' ile oluşturabilirsiniz.";
    document.getElementById("caption-box").textContent = state.captionLang === "tr" ? capTr : capEn;
    document.getElementById("caption-len").textContent = `${{capEn.length}} / 2200 karakter`;

    const allViolations = [...(pf.errors || []), ...((eq && eq.blocking_reasons) || [])];
    document.getElementById("violations-list").innerHTML = allViolations
      .map(e => `<li>${{esc(e)}}</li>`).join("");
    const facts = pkg.caption_fact_check || {{ errors: [], unverified: [] }};
    const factEl = document.getElementById("fact-check-list");
    const factLine = (f, label) =>
      `<li class="fact-${{f.severity}}">${{label}} [${{esc(f.lang.toUpperCase())}}] ${{esc(f.code)}}: ${{esc(f.detail)}}` +
      (f.excerpt ? ` <em>"${{esc(f.excerpt)}}"</em>` : "") + `</li>`;
    factEl.innerHTML = [
      ...(facts.errors || []).map(f => factLine(f, "KESİN HATA")),
      ...(facts.unverified || []).map(f => factLine(f, "DOĞRULANAMADI")),
    ].join("");
    factEl.classList.toggle("has-unverified", (facts.unverified || []).length > 0);
  }}

  async function refreshStatus(preferId) {{
    const resp = await fetch("/api/status");
    const data = await resp.json();
    const buf = document.getElementById("buffer-pill");
    buf.textContent = `Kuyruk: ${{data.approved_count}} / ${{data.buffer_target}}`;
    buf.className = "foot-pill " + (data.approved_count >= data.buffer_target ? "ok" : "");
    document.getElementById("next-slot-pill").textContent =
      "Sonraki yayın: " + (data.next_scheduled_slot || "planlanmadı");
    document.getElementById("last-pub-pill").textContent =
      "Son paylaşım: " + (data.last_published ? (data.last_published.theme_title || data.last_published.id) : "yok");
    if (data.error) showError(data.error);
    state.packages = data.packages || [];
    state.preferenceSuggestions = data.preference_suggestions || null;
    state.coverDesign.status = data.cover_design || null;
    loadCoverCatalog();
    if (preferId && state.packages.some(p => p.id === preferId)) {{
      state.activeId = preferId;
    }} else if (!state.activeId || !state.packages.some(p => p.id === state.activeId)) {{
      state.activeId = state.packages.length ? state.packages[0].id : null;
    }}
    render();
  }}

  async function triggerGenerate(overrideCount) {{
    if (inFlight) return;
    const count = overrideCount || Number(document.getElementById("gen-count").value || 1);
    const useGemini = document.getElementById("use-gemini").checked;
    setActionBusy(true);
    try {{
      const res = await apiPost("/api/generate", {{ count, use_gemini: useGemini }});
      const firstId = res.generated && res.generated.length ? res.generated[0].id : null;
      state.filter = "all";
      state.altCovers = [];
      await refreshStatus(firstId);
    }} catch (err) {{
      showError((err && err.message) || "Taslak üretimi başarısız oldu");
    }} finally {{
      setActionBusy(false);
    }}
  }}

  document.querySelectorAll(".rail-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      state.filter = btn.dataset.filter || "all";
      if (state.filter === "topics") {{
        loadTopics();
      }} else if (state.filter !== "grid") {{
        const visible = filteredPackages();
        if (visible.length && !visible.some(p => p.id === state.activeId)) {{
          state.activeId = visible[0].id;
          state.slideIdx = 0;
        }}
      }}
      render();
    }});
  }});
  document.getElementById("topic-category-filter").addEventListener("change", () => loadTopics());
  document.getElementById("btn-refresh-topics").addEventListener("click", () => loadTopics());
  document.getElementById("btn-refresh-grid").addEventListener("click", () => {{
    document.getElementById("grid-preview-img").src = `/api/grid?t=${{Date.now()}}`;
  }});
  document.getElementById("tab-cap-en").addEventListener("click", () => {{ state.captionLang = "en"; render(); }});
  document.getElementById("tab-cap-tr").addEventListener("click", () => {{ state.captionLang = "tr"; render(); }});
  document.getElementById("palette-mode").addEventListener("change", e => {{
    renderSwatches(e.target.value);
  }});
  document.getElementById("btn-prev").addEventListener("click", () => {{
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (!pkg || !pkg.slide_urls.length) return;
    state.slideIdx = (state.slideIdx - 1 + pkg.slide_urls.length) % pkg.slide_urls.length;
    render();
  }});
  document.getElementById("btn-next").addEventListener("click", () => {{
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (!pkg || !pkg.slide_urls.length) return;
    state.slideIdx = (state.slideIdx + 1) % pkg.slide_urls.length;
    render();
  }});
  document.addEventListener("keydown", e => {{
    if (e.key === "ArrowLeft") document.getElementById("btn-prev").click();
    if (e.key === "ArrowRight") document.getElementById("btn-next").click();
  }});
  document.getElementById("btn-generate").addEventListener("click", () => triggerGenerate());
  document.getElementById("btn-new-pkg").addEventListener("click", () => triggerGenerate(1));
  document.getElementById("btn-apply-style").addEventListener("click", async () => {{
    if (inFlight) return;
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/style`, {{
        cover_template: document.getElementById("cover-template").value,
        palette: document.getElementById("palette-mode").value,
        slide_style: document.getElementById("slide-style").value,
        revision: pkg.revision || 1
      }});
      state.altCovers = [];
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Stil güncellenemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-cover-family").addEventListener("click", () => {{
    const pkg = activePkg();
    const fam = document.getElementById("cover-family-select").value;
    if (!pkg || !fam) return;
    coverDesignAction(pkg, `/api/packages/${{pkg.id}}/style`,
      {{ cover_design: {{ engine: "cover_lab", family_id: fam }}, revision: pkg.revision || 1 }}, true);
  }});
  document.getElementById("btn-cover-auto").addEventListener("click", () => {{
    const pkg = activePkg();
    if (!pkg) return;
    coverDesignAction(pkg, `/api/packages/${{pkg.id}}/style`,
      {{ cover_design: {{ engine: "cover_lab" }}, revision: pkg.revision || 1 }}, true);
  }});
  document.getElementById("btn-cover-legacy").addEventListener("click", () => {{
    const pkg = activePkg();
    if (!pkg) return;
    coverDesignAction(pkg, `/api/packages/${{pkg.id}}/style`,
      {{ cover_design: {{ engine: "legacy" }}, revision: pkg.revision || 1 }}, true);
  }});
  document.getElementById("btn-cover-options").addEventListener("click", async () => {{
    const pkg = activePkg();
    if (inFlight || !pkg || pkg.status !== "draft") return;
    setActionBusy(true);
    try {{
      const data = await apiPost(`/api/packages/${{pkg.id}}/cover-options`, {{ count: 4 }});
      state.coverDesign.options[pkg.id] = data.options || [];
    }} catch (err) {{
      showError((err && err.message) || "Kapak alternatifleri üretilemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-undo-cover").addEventListener("click", async () => {{
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (inFlight || !pkg || pkg.status !== "draft" || !pkg.previous_cover) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/undo-cover`, {{
        revision: pkg.revision || 1
      }});
      state.slideIdx = 0;
      state.altCovers = [];
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Önceki kapak geri alınamadı");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-cover-alignment").addEventListener("click", async () => {{
    const pkg = activePkg();
    if (inFlight || pkg?.status !== "draft") return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/cover-alignment`, {{
        revision: pkg.revision || 1,
        use_gemini: true
      }});
      await refreshStatus();
    }} catch (err) {{
      showError(err?.message || "Editoryal inceleme alınamadı.");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-alt-covers").addEventListener("click", async () => {{
    if (inFlight) return;
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      const res = await apiPost(`/api/packages/${{pkg.id}}/regenerate`, {{ mode: "alt_covers" }});
      state.altCovers = res.alternatives || [];
      render();
    }} catch (err) {{
      showError((err && err.message) || "Alternatif kapaklar üretilemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-regen-cover").addEventListener("click", async () => {{
    if (inFlight) return;
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/regenerate`, {{
        mode: "cover_only",
        revision: pkg.revision || 1
      }});
      state.altCovers = [];
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Kapak yenilenemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-regen-caption").addEventListener("click", async () => {{
    if (inFlight) return;
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (!pkg) return;
    const useGemini = document.getElementById("use-gemini").checked;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/regenerate`, {{ mode: "caption_only", use_gemini: useGemini }});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Caption yenilenemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  function renderReviewDecision(pkg) {{
    const prod = pkg?.production || null;
    const statusEl = document.getElementById("production-status");
    const detailEl = document.getElementById("production-detail");
    if (prod) {{
      const labels = {{ ready_for_review: "İncelemeye hazır", awaiting_model: "Model bekliyor (şablon metin)",
        needs_research: "Araştırma yetersiz", editorial_blocked: "Editoryal QA başarısız", technical_failed: "Teknik QA başarısız" }};
      statusEl.textContent = "Otonom üretim: " + (labels[prod.editorial_status] || prod.editorial_status || "");
      const reasons = (prod.fallback_reasons || []).join(", ");
      detailEl.innerHTML = `Konu: ${{esc(prod.topic_id || "")}} · Model: ${{esc(prod.model_status || "")}}` +
        (reasons ? ` · Fallback: ${{esc(reasons)}}` : "") + ` · Kullanıcı onayı zorunlu`;
    }} else {{
      statusEl.textContent = "";
      detailEl.textContent = "";
    }}
    const vote = pkg?.cover_feedback?.vote || null;
    document.getElementById("cover-vote-status").textContent = vote ? (vote === "like" ? "Kapak beğenildi" : "Kapak beğenilmedi") : "";
    document.getElementById("edit-headline").value = pkg?.copy_bundle?.cover_headline || "";
    document.getElementById("edit-caption").value = pkg?.caption || "";
    document.querySelectorAll('input[name="reject-reason"]').forEach(box => {{ box.checked = false; }});
    document.getElementById("reject-note").value = "";
  }}
  async function sendCoverVote(vote) {{
    const pkg = activePkg();
    if (inFlight || !pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/cover-feedback`, {{ vote: vote, note: "" }});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Kapak geri bildirimi kaydedilemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }}
  document.getElementById("btn-cover-like").addEventListener("click", () => sendCoverVote("like"));
  document.getElementById("btn-cover-dislike").addEventListener("click", () => sendCoverVote("dislike"));
  document.getElementById("btn-cover-retract").addEventListener("click", () => sendCoverVote(null));
  document.getElementById("btn-save-copy").addEventListener("click", async () => {{
    const pkg = activePkg();
    if (inFlight || !pkg || pkg.status !== "draft") return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/regenerate`, {{
        mode: "edit_copy", revision: pkg.revision || 1,
        headline: document.getElementById("edit-headline").value,
        caption: document.getElementById("edit-caption").value
      }});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Metin kaydedilemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});

  async function saveReviewNote(clear) {{
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (inFlight || !pkg || pkg.status !== "draft") return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/review-note`, {{
        revision: pkg.revision || 1,
        scope: clear ? null : document.getElementById("review-note-scope").value,
        note: clear ? "" : document.getElementById("review-note-text").value
      }});
      await refreshStatus(pkg.id);
      document.getElementById("review-note-status").textContent = clear ? "Not kaldırıldı" : "Not kaydedildi";
    }} catch (err) {{
      showError((err && err.message) || "Düzeltme notu kaydedilemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }}
  document.getElementById("review-note-form").addEventListener("submit", event => {{
    event.preventDefault();
    saveReviewNote(false);
  }});
  document.getElementById("btn-clear-review-note").addEventListener("click", () => saveReviewNote(true));
  document.getElementById("btn-approve").addEventListener("click", async () => {{
    if (inFlight) return;
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/approve`, {{}});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Onaylama başarısız oldu");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-recheck").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/recheck`, {{}});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Kapı yeniden hesaplanamadı");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-review-override").addEventListener("click", async () => {{
    if (inFlight) return;
    const pkg = activePkg();
    if (!pkg) return;
    const reason = window.prompt("Hakem incelemesini neden geçiyorsunuz? (en az 15 karakter)");
    if (!reason) return;
    setActionBusy(true);
    try {{
      await apiPost(`/api/packages/${{pkg.id}}/review-override`, {{ reason: reason }});
      await refreshStatus(pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "İnceleme geçilemedi");
    }} finally {{
      setActionBusy(false);
    }}
  }});
  document.getElementById("btn-reject").addEventListener("click", async () => {{
    if (inFlight) return;
    renderPreferenceSuggestions(state.preferenceSuggestions);

    const pkg = activePkg();
    if (!pkg) return;
    const useGemini = document.getElementById("use-gemini").checked;
    setActionBusy(true);
    try {{
      const reasons = Array.from(document.querySelectorAll('input[name="reject-reason"]:checked')).map(box => box.value);
      const res = await apiPost(`/api/packages/${{pkg.id}}/reject`, {{
        use_gemini: useGemini, reasons: reasons,
        note: document.getElementById("reject-note").value,
        replace: document.getElementById("reject-replace").checked
      }});
      state.altCovers = [];
      await refreshStatus(res.replacement ? res.replacement.id : pkg.id);
    }} catch (err) {{
      showError((err && err.message) || "Reddetme başarısız oldu");
    }} finally {{
      setActionBusy(false);
    }}
  }});

  refreshStatus(new URLSearchParams(window.location.search).get("draft"));
}})();
</script>
</body>
</html>
"""
