"""Loopback-only Cover Lab Studio HTTP server, REST API, and editorial web UI.

Can run standalone (`python3 scripts/cover_lab.py serve`) OR be dispatched cleanly
from Artfolio's existing Studio server under `/cover-lab` and `/api/cover-lab/*`
without altering any existing carousel production routes.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from src.cover_lab.studio_service import CoverLabService

DEFAULT_COVER_LAB_PORT = 38146
_COVER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
MAX_BODY_BYTES = 256_000
_TOKEN_MARKER = '<script id="cover-lab-config" type="application/json">{}</script>'


def render_cover_lab_ui_html(csrf_token: str = "") -> str:
    """Self-contained modern editorial Turkish Cover Lab workbench UI."""
    token_tag = (
        '<script id="cover-lab-config" type="application/json">'
        + json.dumps({"token": csrf_token})
        + "</script>"
    )
    return _COVER_LAB_HTML_TEMPLATE.replace(_TOKEN_MARKER, token_tag, 1)


_COVER_LAB_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Artfolio Cover Lab — Deneysel Kapak Atölyesi V1</title>
  <style>
    :root {
      --bg: #F4F1EA;
      --surface: #FCFBF8;
      --surface-2: #EAE4D8;
      --ink: #151517;
      --muted: #5F5B53;
      --border: #DDD6C8;
      --accent: #7B1926;
      --cobalt: #1943D6;
      --ok: #1D633A;
      --warn: #A84A16;
      --radius: 12px;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Inter", "Helvetica Neue", sans-serif;
      background: var(--bg);
      color: var(--ink);
      line-height: 1.45;
    }
    header {
      position: sticky; top: 0; z-index: 40;
      background: rgba(244, 241, 234, 0.94);
      backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--border);
      padding: 14px 28px;
      display: flex; justify-content: space-between; align-items: center; gap: 16px;
    }
    .brand-title { display: flex; align-items: baseline; gap: 12px; }
    .brand-title h1 { font-size: 18px; letter-spacing: 0.22em; font-weight: 800; }
    .pill {
      font-size: 11px; font-weight: 700; letter-spacing: 0.1em; text-transform: uppercase;
      padding: 4px 10px; border-radius: 999px; background: var(--accent); color: #FAF6EE;
    }
    .tabs { display: flex; gap: 8px; }
    .tab-btn {
      border: 1px solid var(--border); background: var(--surface); color: var(--ink);
      padding: 8px 14px; border-radius: 999px; cursor: pointer; font-size: 13px; font-weight: 600;
    }
    .tab-btn.active { background: var(--ink); color: #FAF6EE; border-color: var(--ink); }
    .layout {
      display: grid; grid-template-columns: 340px 1fr; gap: 22px;
      max-width: 1640px; margin: 0 auto; padding: 22px 28px 60px;
    }
    @media (max-width: 1024px) { .layout { grid-template-columns: 1fr; } }
    .panel {
      background: var(--surface); border: 1px solid var(--border);
      border-radius: var(--radius); padding: 18px;
    }
    .panel h2 { font-size: 13px; letter-spacing: 0.12em; text-transform: uppercase; color: var(--muted); margin-bottom: 12px; }
    .field { margin-bottom: 12px; }
    .field label { display: block; font-size: 12px; font-weight: 600; color: var(--muted); margin-bottom: 4px; }
    input[type="text"], select, textarea {
      width: 100%; border: 1px solid var(--border); border-radius: 8px;
      padding: 9px 11px; background: #fff; color: var(--ink); font-size: 13px; font-family: inherit;
    }
    .btn-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 12px; }
    .btn {
      border: 1px solid var(--ink); background: var(--ink); color: #FAF6EE;
      padding: 10px 12px; border-radius: 8px; cursor: pointer; font-size: 13px; font-weight: 600;
      transition: opacity 0.15s;
    }
    .btn:hover { opacity: 0.88; }
    .btn:disabled { opacity: 0.45; cursor: wait; }
    .btn.secondary { background: var(--surface); color: var(--ink); border-color: var(--border); }
    .btn.accent { background: var(--accent); border-color: var(--accent); }
    .btn.cobalt { background: var(--cobalt); border-color: var(--cobalt); }
    .stats-bar {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 18px;
    }
    .stat-card {
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px;
    }
    .stat-card .k { font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); }
    .stat-card .v { font-size: 20px; font-weight: 700; margin-top: 2px; }
    .toolbar {
      display: flex; justify-content: space-between; align-items: center; gap: 12px;
      flex-wrap: wrap; margin-bottom: 14px;
    }
    .filter-chips { display: flex; gap: 6px; flex-wrap: wrap; }
    .chip {
      border: 1px solid var(--border); background: var(--surface); color: var(--ink);
      padding: 5px 11px; border-radius: 999px; font-size: 12px; cursor: pointer;
    }
    .chip.active { background: var(--accent); color: #fff; border-color: var(--accent); }
    .gallery-grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 18px;
    }
    .cover-card {
      background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
      overflow: hidden; display: flex; flex-direction: column;
    }
    .cover-card.compare-selected { outline: 3px solid var(--cobalt); }
    .thumb-wrap { position: relative; aspect-ratio: 4 / 5; background: var(--surface-2); cursor: zoom-in; overflow: hidden; }
    .thumb-wrap img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .badge-row {
      position: absolute; top: 8px; left: 8px; right: 8px;
      display: flex; justify-content: space-between; pointer-events: none;
    }
    .mini-badge {
      font-size: 10px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase;
      padding: 3px 8px; border-radius: 6px; background: rgba(21,21,23,0.82); color: #fff;
    }
    .mini-badge.ok { background: rgba(29,99,58,0.9); }
    .mini-badge.fail { background: rgba(168,74,22,0.92); }
    .card-body { padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; flex: 1; }
    .card-title { font-size: 15px; font-weight: 700; line-height: 1.25; }
    .card-meta { font-size: 12px; color: var(--muted); }
    .actions { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
    .icon-btn {
      border: 1px solid var(--border); background: #fff; color: var(--ink);
      padding: 5px 9px; border-radius: 7px; cursor: pointer; font-size: 12px; font-weight: 600;
    }
    .icon-btn.liked { background: #E4F4EA; border-color: var(--ok); color: var(--ok); }
    .icon-btn.disliked { background: #FBE9E7; border-color: var(--warn); color: var(--warn); }
    .icon-btn.fav { background: #FFF5D6; border-color: #C7960C; color: #7C5C00; }
    .stars { display: inline-flex; gap: 2px; margin-left: auto; }
    .star { cursor: pointer; font-size: 15px; color: #C9C2B6; border: none; background: none; padding: 0 1px; }
    .star.on { color: #D49A14; }
    .sb-list { font-size: 12px; display: flex; flex-direction: column; gap: 6px; margin-top: 10px; }
    .sb-row { display: flex; justify-content: space-between; padding: 4px 0; border-bottom: 1px dashed var(--border); }
    .weight-pos { color: var(--ok); font-weight: 700; }
    .weight-neg { color: var(--warn); font-weight: 700; }
    .toast {
      position: fixed; right: 24px; bottom: 24px; background: var(--ink); color: #fff;
      padding: 11px 16px; border-radius: 10px; font-size: 13px; display: none; z-index: 90;
    }
    /* IG Grid Preview */
    .ig-phone {
      max-width: 460px; margin: 0 auto; background: #fff; border: 2px solid var(--border);
      border-radius: 28px; padding: 18px;
    }
    .ig-header { display: flex; align-items: center; gap: 14px; padding-bottom: 14px; border-bottom: 1px solid #eee; margin-bottom: 12px; }
    .ig-avatar { width: 52px; height: 52px; border-radius: 50%; background: var(--accent); color: #FAF6EE; display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 20px; }
    .ig-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 3px; }
    .ig-cell { overflow: hidden; background: #eee; }
    .ig-cell.ratio-34 { aspect-ratio: 3 / 4; }
    .ig-cell.ratio-11 { aspect-ratio: 1 / 1; }
    .ig-cell img { width: 100%; height: 100%; object-fit: cover; display: block; }
    /* Modal */
    .modal-backdrop {
      position: fixed; inset: 0; background: rgba(15,15,18,0.78);
      display: none; align-items: center; justify-content: center; z-index: 80; padding: 24px;
    }
    .modal-backdrop.open { display: flex; }
    .modal {
      background: var(--surface); border-radius: 14px; max-width: 1180px; width: 100%;
      max-height: 92vh; overflow: auto; display: grid; grid-template-columns: 480px 1fr; gap: 22px; padding: 22px;
    }
    @media (max-width: 960px) { .modal { grid-template-columns: 1fr; } }
    .modal img { width: 100%; border-radius: 8px; border: 1px solid var(--border); }
    .brief-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin: 12px 0; }
    .brief-box { background: var(--bg); padding: 10px 12px; border-radius: 8px; font-size: 12px; }
    .brief-box b { display: block; font-size: 10px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); margin-bottom: 3px; }
    .compare-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 18px; }
    .hidden { display: none !important; }
    /* Design Library Management */
    .dl-controls { display: grid; grid-template-columns: 2fr repeat(5, 1fr); gap: 8px; margin-bottom: 12px; }
    @media (max-width: 1180px) { .dl-controls { grid-template-columns: repeat(2, 1fr); } }
    .dl-table { width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 8px; }
    .dl-table th, .dl-table td { text-align: left; padding: 7px 9px; border-bottom: 1px solid var(--border); }
    .dl-table th { font-size: 10px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); }
    .dl-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(235px, 1fr)); gap: 14px; margin-top: 14px; }
    .dl-card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; display: flex; flex-direction: column; }
    .dl-thumb { aspect-ratio: 4 / 3; background: var(--surface-2); position: relative; overflow: hidden; display: flex; align-items: center; justify-content: center; padding: 10px; }
    .dl-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .dl-swatch-row { display: flex; gap: 4px; margin-top: 4px; }
    .dl-swatch { width: 16px; height: 16px; border-radius: 4px; border: 1px solid rgba(0,0,0,0.15); }
    .bar-track { height: 8px; background: var(--surface-2); border-radius: 999px; overflow: hidden; margin-top: 6px; }
    .bar-fill { height: 100%; background: var(--accent); transition: width 0.25s; }
    .status-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; }
    .status-connected { background: var(--ok); }
    .status-pending_connection { background: #C7960C; }
    .status-error { background: var(--warn); }
    .status-stopped { background: #777; }
  </style>
</head>
<body>
  <header>
    <div class="brand-title">
      <h1>ARTFOLIO</h1>
      <span class="pill">Cover Lab V1 · Deneysel</span>
    </div>
    <div class="tabs">
      <button class="tab-btn active" onclick="switchView('gallery')">Kapak Atölyesi</button>
      <button class="tab-btn" onclick="switchView('compare')">Karşılaştır (<span id="cmp-count">0</span>)</button>
      <button class="tab-btn" onclick="switchView('ig-grid')">Instagram Profil Grid</button>
      <button class="tab-btn" onclick="switchView('design-lib')">Tasarım Kütüphanesi</button>
      <button class="tab-btn" onclick="switchView('brain')">İkinci Beyin & Sistem</button>
    </div>
  </header>

  <div class="layout">
    <aside style="display:flex; flex-direction:column; gap:16px;">
      <section class="panel">
        <h2>Kreatif Üretim Paneli</h2>
        <div class="field">
          <label>Konu / Hikâye Başlığı (Boş bırakırsan otomatik seçilir)</label>
          <input id="inp-topic" type="text" placeholder="Örn: Silence Inside Empty Rooms" />
        </div>
        <div class="field">
          <label>Özel Kapak Başlığı (İngilizce, 2–8 kelime, opsiyonel)</label>
          <input id="inp-headline" type="text" placeholder="Örn: The Weight of Quiet Light" />
        </div>
        <div class="field">
          <label>Sanatçı veya Eser Filtresi (opsiyonel)</label>
          <input id="inp-artist" type="text" placeholder="Örn: Hammershøi, Vermeer, Goya, Monet" />
        </div>
        <div class="field">
          <label>Tasarım Ailesi</label>
          <select id="sel-family">
            <option value="">Otomatik Kreatif Direktör Modu</option>
          </select>
        </div>
        <div class="field">
          <label>Kompozisyon (opsiyonel)</label>
          <select id="sel-composition">
            <option value="">Kreatif Direktör Seçsin</option>
          </select>
        </div>
        <div class="field">
          <label>Renk Paleti (opsiyonel)</label>
          <select id="sel-palette">
            <option value="">Otomatik Renk Uyumu</option>
          </select>
        </div>
        <div class="field">
          <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
            <input id="chk-use-dl" type="checkbox" style="width:auto;" />
            <span>Design Library ile zenginleştir (OFL font + CC0 doku + SVG)</span>
          </label>
        </div>
        <div class="btn-row">
          <button class="btn accent" id="btn-gen-single" onclick="generateSingle(false)">Tekli Üret</button>
          <button class="btn cobalt" id="btn-gen-options" onclick="generateOptions()">4 Farklı Seçenek</button>
        </div>
        <div class="btn-row">
          <button class="btn secondary" id="btn-gen-auto" onclick="generateSingle(true)">Otomatik Konu</button>
          <button class="btn secondary" id="btn-gen-batch" onclick="generateBatch()">Toplu 4 Kapak</button>
        </div>
      </section>

      <section class="panel">
        <h2>İkinci Beyin Tercih Ağırlıkları</h2>
        <p style="font-size:12px;color:var(--muted);">Beğeni, favori ve puanların sonraki Kreatif Direktör seçimlerini canlı olarak etkiler.</p>
        <div id="sb-sidebar" class="sb-list">Yükleniyor...</div>
      </section>
    </aside>

    <main>
      <div class="stats-bar">
        <div class="stat-card"><div class="k">Üretilen Kapak</div><div class="v" id="st-covers">-</div></div>
        <div class="stat-card"><div class="k">Tasarım Sistemi</div><div class="v" id="st-system">9 Aile / 36</div></div>
        <div class="stat-card"><div class="k">Eser Arşivi</div><div class="v" id="st-archive">-</div></div>
        <div class="stat-card"><div class="k">Beğeni / Favori</div><div class="v" id="st-likes">-</div></div>
      </div>

      <section id="view-gallery">
        <div class="toolbar">
          <div class="filter-chips" id="family-chips"></div>
          <div style="display:flex;gap:8px;">
            <button class="chip" id="chip-favs" onclick="toggleFavFilter()">★ Yalnız Favoriler</button>
            <button class="chip" onclick="refreshAll()">Yenile</button>
          </div>
        </div>
        <div class="gallery-grid" id="gallery-grid"></div>
      </section>

      <section id="view-compare" class="hidden">
        <div class="toolbar">
          <div style="font-size:14px;font-weight:600;">Seçili Kapakları Yan Yana Karşılaştır</div>
          <button class="btn secondary" onclick="clearCompare()">Seçimi Temizle</button>
        </div>
        <div class="compare-grid" id="compare-grid"></div>
      </section>

      <section id="view-ig-grid" class="hidden">
        <div class="toolbar">
          <div style="display:flex;gap:8px;">
            <button class="chip active" id="ig-34" onclick="setIgRatio('34')">Modern 3:4 Profil Grid</button>
            <button class="chip" id="ig-11" onclick="setIgRatio('11')">Klasik 1:1 Kare Kırpma</button>
          </div>
          <a class="btn secondary" href="/api/cover-lab/grid.png" target="_blank" style="text-decoration:none;">PNG Grid Simülasyonu Aç</a>
        </div>
        <div class="ig-phone">
          <div class="ig-header">
            <div class="ig-avatar">A</div>
            <div>
              <div style="font-weight:700;font-size:15px;">artfolio.db</div>
              <div style="font-size:12px;color:var(--muted);">Independent art history & visual culture.</div>
            </div>
          </div>
          <div class="ig-grid" id="ig-grid-cells"></div>
        </div>
      </section>

      <section id="view-design-lib" class="hidden">
        <div class="stats-bar">
          <div class="stat-card"><div class="k">Kabul Edilen Kayıt</div><div class="v" id="dl-st-acc">-</div></div>
          <div class="stat-card"><div class="k">Yerel Varlık</div><div class="v" id="dl-st-local">-</div></div>
          <div class="stat-card">
            <div class="k">Depolama (5 GB Limit)</div>
            <div class="v" id="dl-st-storage">-</div>
            <div class="bar-track"><div class="bar-fill" id="dl-storage-bar" style="width:0%"></div></div>
          </div>
          <div class="stat-card"><div class="k">Toplama Durumu</div><div class="v" id="dl-st-job" style="font-size:15px;">Hazır</div></div>
        </div>

        <div class="panel" style="margin-bottom:16px;">
          <div class="toolbar" style="margin-bottom:8px;">
            <h2 style="margin:0;">Veri Kaynakları & Toplama Kontrolü</h2>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button class="btn accent" onclick="dlStartHarvest('pilot', true)">Pilot Başlat</button>
              <button class="btn cobalt" onclick="dlStartHarvest('scale', true)">Ölçekli Devam Et</button>
              <button class="btn secondary" onclick="dlStopHarvest()">Durdur</button>
              <button class="btn secondary" onclick="dlSyncBrain()">İkinci Beyne Aktar</button>
              <button class="btn secondary" onclick="loadDesignLibrary()">Yenile</button>
            </div>
          </div>
          <div style="overflow-x:auto;">
            <table class="dl-table">
              <thead>
                <tr>
                  <th>Kaynak</th>
                  <th>Durum</th>
                  <th>Bulunan</th>
                  <th>Kabul</th>
                  <th>BY-SA / İnceleme</th>
                  <th>Ret</th>
                  <th>Tekrar</th>
                  <th>Yerel Dosya</th>
                  <th>API / Hata Notu</th>
                </tr>
              </thead>
              <tbody id="dl-sources-tbody"><tr><td colspan="9">Yükleniyor...</td></tr></tbody>
            </table>
          </div>
        </div>

        <div class="panel">
          <div class="toolbar" style="margin-bottom:10px;">
            <h2 style="margin:0;">Tasarım Materyalleri (<span id="dl-total-match">0</span>)</h2>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <button class="chip" id="dl-chip-fav" onclick="dlToggleQuick('fav')">★ Favoriler</button>
              <button class="chip" id="dl-chip-rej" onclick="dlToggleQuick('rej')">✕ Reddedilenler</button>
              <button class="chip" id="dl-chip-miss" onclick="dlToggleQuick('miss')">⚠ Eksik / BY-SA Lisans</button>
            </div>
          </div>
          <div class="dl-controls">
            <input id="dl-q" type="text" placeholder="Ara (FTS5: bauhaus, serif, poster, paper...)" onkeydown="if(event.key==='Enter') loadDesignAssets()" />
            <select id="dl-source" onchange="loadDesignAssets()"><option value="">Tüm Kaynaklar</option></select>
            <select id="dl-cat" onchange="loadDesignAssets()">
              <option value="">Tüm Kategoriler</option>
              <option value="graphic_design_poster">Grafik Tasarım & Afiş</option>
              <option value="illustration">İllüstrasyon</option>
              <option value="book_magazine_cover">Kitap & Dergi Kapağı</option>
              <option value="graphic_component">Grafik Bileşen</option>
              <option value="pattern_motif">Desen & Motif</option>
              <option value="texture_effect">Doku & Efekt</option>
              <option value="font_family">Font Ailesi</option>
              <option value="editable_template">Düzenlenebilir Şablon</option>
            </select>
            <select id="dl-lic" onchange="loadDesignAssets()">
              <option value="">Tüm Lisanslar</option>
              <option value="CC0">CC0</option>
              <option value="PUBLIC-DOMAIN">Public Domain</option>
              <option value="PDM">PDM</option>
              <option value="OFL">SIL OFL</option>
              <option value="MIT">MIT</option>
              <option value="CC-BY">CC BY</option>
            </select>
            <select id="dl-fam" onchange="loadDesignAssets()"><option value="">Tüm Tasarım Aileleri</option></select>
            <input id="dl-color" type="text" placeholder="Renk (#D7261E)" onkeydown="if(event.key==='Enter') loadDesignAssets()" />
          </div>
          <div style="display:flex;gap:8px;margin-bottom:8px;">
            <button class="btn secondary" onclick="loadDesignAssets()">Filtrele</button>
            <button class="btn secondary" onclick="dlResetFilters()">Filtreleri Temizle</button>
          </div>
          <div class="dl-grid" id="dl-assets-grid"></div>
        </div>
      </section>

      <section id="view-brain" class="hidden">
        <div class="panel">
          <h2>İkinci Beyin, Çeşitlilik & Sistem Durumu</h2>
          <pre id="brain-json" style="font-size:12px;overflow:auto;max-height:640px;background:var(--bg);padding:14px;border-radius:8px;"></pre>
        </div>
      </section>
    </main>
  </div>

  <div class="modal-backdrop" id="modal-backdrop" onclick="if(event.target===this) closeModal()">
    <div class="modal" id="modal-content"></div>
  </div>
  <div class="toast" id="toast"></div>
  <script id="cover-lab-config" type="application/json">{}</script>

  <script>
    const API = '/api/cover-lab';
    const CSRF_TOKEN = (() => {
      try { return JSON.parse(document.getElementById('cover-lab-config').textContent || '{}').token || ''; }
      catch (_) { return ''; }
    })();
    let CATALOG = null;
    let COVERS = [];
    let STATUS = null;
    let activeFamilyFilter = '';
    let favOnly = false;
    let compareSet = new Set();
    let igRatio = '34';

    function esc(val) {
      return String(val ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    function safeId(id) {
      return encodeURIComponent(String(id ?? ''));
    }

    function toast(msg) {
      const el = document.getElementById('toast');
      el.textContent = msg; el.style.display = 'block';
      clearTimeout(window._tt); window._tt = setTimeout(() => el.style.display = 'none', 3200);
    }

    function setBusy(busy) {
      ['btn-gen-single','btn-gen-options','btn-gen-auto','btn-gen-batch'].forEach(id => {
        const b = document.getElementById(id); if (b) b.disabled = busy;
      });
    }

    async function api(path, opts = {}) {
      const headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
      if (CSRF_TOKEN) headers['X-Cover-Lab-Token'] = CSRF_TOKEN;
      const res = await fetch(API + path, { ...opts, headers });
      if (!res.ok) {
        const t = await res.text();
        throw new Error(t || ('HTTP ' + res.status));
      }
      return res.json();
    }

    async function refreshAll() {
      const [st, cat, list] = await Promise.all([
        api('/status'),
        CATALOG ? Promise.resolve(CATALOG) : api('/catalog'),
        api('/covers')
      ]);
      STATUS = st; CATALOG = cat; COVERS = list.covers || [];
      renderSelectors();
      renderStats();
      renderGallery();
      renderIgGrid();
      renderCompare();
      document.getElementById('brain-json').textContent = JSON.stringify(STATUS, null, 2);
    }

    function renderSelectors() {
      const famSel = document.getElementById('sel-family');
      if (famSel.options.length <= 1) {
        CATALOG.families.forEach(f => {
          const o = document.createElement('option');
          o.value = f.id; o.textContent = f.name + ' (' + f.compositions.length + ')';
          famSel.appendChild(o);
        });
        famSel.onchange = populateCompositions;
      }
      populateCompositions();

      const palSel = document.getElementById('sel-palette');
      if (palSel.options.length <= 1) {
        CATALOG.palettes.forEach(p => {
          const o = document.createElement('option');
          o.value = p.id; o.textContent = p.name + ' (' + p.color_family + ')';
          palSel.appendChild(o);
        });
      }

      const chips = document.getElementById('family-chips');
      chips.innerHTML = '';
      const allBtn = document.createElement('button');
      allBtn.className = 'chip ' + (activeFamilyFilter === '' ? 'active' : '');
      allBtn.textContent = 'Tümü (' + COVERS.length + ')';
      allBtn.onclick = () => { activeFamilyFilter = ''; renderGallery(); renderSelectors(); };
      chips.appendChild(allBtn);
      CATALOG.families.forEach(f => {
        const cnt = COVERS.filter(c => c.family_id === f.id).length;
        if (cnt === 0) return;
        const b = document.createElement('button');
        b.className = 'chip ' + (activeFamilyFilter === f.id ? 'active' : '');
        b.textContent = f.name + ' (' + cnt + ')';
        b.onclick = () => { activeFamilyFilter = f.id; renderGallery(); renderSelectors(); };
        chips.appendChild(b);
      });
    }

    function populateCompositions() {
      const famId = document.getElementById('sel-family').value;
      const compSel = document.getElementById('sel-composition');
      const prev = compSel.value;
      compSel.innerHTML = '<option value="">Kreatif Direktör Seçsin</option>';
      CATALOG.families.forEach(f => {
        if (famId && f.id !== famId) return;
        f.compositions.forEach(c => {
          const o = document.createElement('option');
          o.value = c.id; o.textContent = c.name;
          compSel.appendChild(o);
        });
      });
      compSel.value = prev;
    }

    function renderStats() {
      document.getElementById('st-covers').textContent = STATUS.covers_count;
      const ds = STATUS.design_system;
      document.getElementById('st-system').textContent = `${ds.families_count} Aile / ${ds.compositions_count} Komp.`;
      const lib = STATUS.library;
      document.getElementById('st-archive').textContent = `${lib.sqlite_publish_ready.toLocaleString()} Yayın Hazır`;
      const sb = STATUS.second_brain;
      document.getElementById('st-likes').textContent = `${sb.liked_count} Beğeni · ${sb.favorite_count} ★`;

      const sbBox = document.getElementById('sb-sidebar');
      const weights = Object.entries(sb.family_weights || {});
      if (!weights.length) {
        sbBox.innerHTML = '<div style="color:var(--muted)">Henüz kullanıcı oyu yok (Prototype B başlangıç bonusu aktif).</div>';
      } else {
        sbBox.innerHTML = weights.map(([k, v]) =>
          `<div class="sb-row"><span>${esc(k)}</span><span class="${v >= 0 ? 'weight-pos' : 'weight-neg'}">${v >= 0 ? '+' : ''}${Number(v).toFixed(2)}</span></div>`
        ).join('');
      }
    }

    function renderGallery() {
      const grid = document.getElementById('gallery-grid');
      const filtered = COVERS.filter(c => {
        if (activeFamilyFilter && c.family_id !== activeFamilyFilter) return false;
        if (favOnly && !(c.feedback && c.feedback.favorite)) return false;
        return true;
      });
      if (!filtered.length) {
        grid.innerHTML = '<div class="panel" style="grid-column:1/-1;text-align:center;color:var(--muted);">Henüz bu filtrede kapak yok. Sol panelden üretmeye başla.</div>';
        return;
      }
      grid.innerHTML = filtered.map(c => {
        const fb = c.feedback || {};
        const cmp = compareSet.has(c.cover_id);
        const qaOk = c.qa_passed !== false;
        const cidAttr = esc(c.cover_id);
        const cidUrl = safeId(c.cover_id);
        const stars = [1,2,3,4,5].map(n =>
          `<button class="star ${(fb.rating || 0) >= n ? 'on' : ''}" data-action="rate" data-cid="${cidAttr}" data-val="${n}" title="${n} puan">★</button>`
        ).join('');
        return `
        <article class="cover-card ${cmp ? 'compare-selected' : ''}">
          <div class="thumb-wrap" data-action="detail" data-cid="${cidAttr}">
            <img src="${API}/covers/${cidUrl}.png" loading="lazy" alt="${esc(c.headline)}" />
            <div class="badge-row">
              <span class="mini-badge">${esc(c.family_id)}</span>
              <span class="mini-badge ${qaOk ? 'ok' : 'fail'}">${qaOk ? 'QA OK' : 'QA WARN'} · ${esc(c.render_ms ?? 0)}ms</span>
            </div>
          </div>
          <div class="card-body">
            <div class="card-title">${esc(c.headline)}</div>
            <div class="card-meta">${esc(c.artist || '')} · ${esc(c.composition_id)} · ${esc(c.palette_id)}</div>
            <div class="actions">
              <button class="icon-btn ${fb.vote==='like'?'liked':''}" data-action="vote" data-cid="${cidAttr}" data-val="like">Beğen</button>
              <button class="icon-btn ${fb.vote==='dislike'?'disliked':''}" data-action="vote" data-cid="${cidAttr}" data-val="dislike">Beğenme</button>
              <button class="icon-btn ${fb.favorite?'fav':''}" data-action="fav" data-cid="${cidAttr}" data-val="${fb.favorite ? '0' : '1'}">★</button>
              <div class="stars">${stars}</div>
            </div>
            <div class="actions">
              <button class="icon-btn" data-action="compare" data-cid="${cidAttr}">${cmp ? 'Karşılaştırmada ✓' : 'Karşılaştır'}</button>
              <button class="icon-btn" data-action="regen" data-cid="${cidAttr}">Yeniden Üret</button>
              <a class="icon-btn" href="${API}/covers/${cidUrl}.png" download="${cidAttr}.png" style="text-decoration:none;">PNG</a>
            </div>
          </div>
        </article>`;
      }).join('');
    }

    function openDetail(id) {
      const c = COVERS.find(x => x.cover_id === id);
      if (!c) return;
      const b = c.brief || {};
      const qa = (c.qa_report && c.qa_report.technical_metrics) || {};
      const fb = c.feedback || {};
      const cidAttr = esc(c.cover_id);
      const cidUrl = safeId(c.cover_id);
      const lastNote = (fb.notes || []).slice(-1)[0] || '';
      const modal = document.getElementById('modal-content');
      modal.innerHTML = `
        <div>
          <img src="${API}/covers/${cidUrl}.png" alt="${esc(c.headline)}" />
          <div style="display:flex;gap:8px;margin-top:12px;">
            <a class="btn accent" style="text-decoration:none;flex:1;text-align:center;" href="${API}/covers/${cidUrl}.png" download="${cidAttr}.png">1080×1350 PNG İndir</a>
            <button class="btn secondary" data-action="regen-close" data-cid="${cidAttr}">Yeniden Üret</button>
            <button class="btn secondary" onclick="closeModal()">Kapat</button>
          </div>
        </div>
        <div>
          <div style="font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:0.1em;">${esc(b.family_id || c.family_id)} · ${esc(b.composition_id || c.composition_id)}</div>
          <h2 style="font-size:24px;margin:6px 0 4px;">${esc(c.headline)}</h2>
          <div style="font-size:13px;color:var(--muted);margin-bottom:12px;">${esc(c.artist || '')} — ${esc(c.artwork_title || '')} (${esc(c.museum || '')}) · Süre: ${esc(c.render_ms ?? 0)} ms</div>
          <div class="brief-grid">
            <div class="brief-box"><b>Hikâye & Duygu</b>${esc(b.story_core || '')}<br/><em>Duygu: ${esc(b.target_emotion || '')}</em></div>
            <div class="brief-box"><b>Görsel Metafor</b>${esc(b.visual_metaphor || '')}</div>
            <div class="brief-box"><b>Palet & Tipografi</b>${esc(b.palette_id || c.palette_id)}<br/>${esc(b.typography_id || c.typography_id)}</div>
            <div class="brief-box"><b>Kırpma & Katmanlama</b>${esc(b.crop_mode || '')} · ${esc(b.layering_mode || '')}<br/>${esc(b.effects_plan || '')}</div>
            <div class="brief-box"><b>Farklılaşma Kararı</b>${esc(b.differentiation_note || '')}</div>
            <div class="brief-box"><b>Teknik QA (Ölçülen)</b>APCA: ${esc(qa.apca_headline_lc ?? '-')} Lc · Overflow: ${esc(qa.dom_max_overflow_px ?? 0)}px<br/>Boyut: ${esc(qa.width ?? 1080)}×${esc(qa.height ?? 1350)} · Estetik: İnsan incelemesi bekleniyor</div>
          </div>
          <div class="field" style="margin-top:12px;">
            <label>Kısa Tasarım Geri Bildirimi (İkinci Beyne Kaydedilir)</label>
            <textarea id="fb-note" rows="2" placeholder="Örn: Tipografi katmanı çok güçlü, renk biraz daha sıcak olabilir..."></textarea>
          </div>
          <button class="btn" data-action="save-note" data-cid="${cidAttr}">Geri Bildirimi Kaydet</button>
        </div>
      `;
      const ta = document.getElementById('fb-note');
      if (ta) ta.value = lastNote;
      document.getElementById('modal-backdrop').classList.add('open');
    }

    function closeModal() { document.getElementById('modal-backdrop').classList.remove('open'); }

    function renderCompare() {
      document.getElementById('cmp-count').textContent = compareSet.size;
      const box = document.getElementById('compare-grid');
      const chosen = COVERS.filter(c => compareSet.has(c.cover_id));
      if (!chosen.length) {
        box.innerHTML = '<div class="panel" style="color:var(--muted);">Karşılaştırmak için galeriden 2 veya daha fazla kapakta "Karşılaştır" butonuna tıkla.</div>';
        return;
      }
      box.innerHTML = chosen.map(c => `
        <div class="cover-card">
          <img src="${API}/covers/${safeId(c.cover_id)}.png" alt="${esc(c.headline)}" style="width:100%;display:block;" />
          <div class="card-body">
            <div class="card-title">${esc(c.headline)}</div>
            <div class="card-meta">${esc(c.family_id)} / ${esc(c.composition_id)} / ${esc(c.palette_id)}</div>
            <div class="card-meta">${esc(c.artist || '')} · ${esc(c.render_ms ?? 0)}ms</div>
          </div>
        </div>`).join('');
    }

    function renderIgGrid() {
      const box = document.getElementById('ig-grid-cells');
      const cls = igRatio === '34' ? 'ratio-34' : 'ratio-11';
      box.innerHTML = COVERS.slice(0, 15).map(c =>
        `<div class="ig-cell ${cls}" data-action="detail" data-cid="${esc(c.cover_id)}"><img src="${API}/covers/${safeId(c.cover_id)}.png" alt="${esc(c.headline)}" loading="lazy" /></div>`
      ).join('');
    }

    document.addEventListener('click', (ev) => {
      const target = ev.target.closest('[data-action]');
      if (!target) return;
      const action = target.getAttribute('data-action');
      const cid = target.getAttribute('data-cid') || '';
      const val = target.getAttribute('data-val') || '';
      if (action === 'detail') openDetail(cid);
      else if (action === 'vote') voteCover(cid, val);
      else if (action === 'fav') toggleFav(cid, val === '1');
      else if (action === 'rate') rateCover(cid, parseInt(val, 10));
      else if (action === 'compare') toggleCompare(cid);
      else if (action === 'regen') regenCover(cid);
      else if (action === 'regen-close') { regenCover(cid); closeModal(); }
      else if (action === 'save-note') saveNote(cid);
    });

    function setIgRatio(r) {
      igRatio = r;
      document.getElementById('ig-34').classList.toggle('active', r === '34');
      document.getElementById('ig-11').classList.toggle('active', r === '11');
      renderIgGrid();
    }

    function switchView(name) {
      ['gallery','compare','ig-grid','design-lib','brain'].forEach(v => {
        document.getElementById('view-' + v).classList.toggle('hidden', v !== name);
      });
      document.querySelectorAll('.tab-btn').forEach((b, i) => {
        b.classList.toggle('active', ['gallery','compare','ig-grid','design-lib','brain'][i] === name);
      });
      if (name === 'design-lib') loadDesignLibrary();
    }

    let dlQuickMode = '';
    async function loadDesignLibrary() {
      try {
        const st = await api('/design-library/status');
        const lib = st.library || {};
        const stor = st.storage || {};
        const job = st.job || {};
        document.getElementById('dl-st-acc').textContent = (lib.accepted_records ?? 0).toLocaleString();
        document.getElementById('dl-st-local').textContent = (lib.local_files_indexed ?? 0).toLocaleString();
        document.getElementById('dl-st-storage').textContent = `${stor.total_mb ?? 0} MB / ${stor.limit_gb ?? 5} GB`;
        document.getElementById('dl-storage-bar').style.width = Math.min(100, stor.utilization_pct || 0) + '%';
        document.getElementById('dl-st-job').textContent = job.running ? `Çalışıyor: ${job.current_source || job.mode}` : 'Hazır';

        const srcSel = document.getElementById('dl-source');
        if (srcSel.options.length <= 1) {
          (lib.sources || []).forEach(s => {
            const o = document.createElement('option');
            o.value = s.source_platform; o.textContent = `${s.display_name} (${s.accepted_count})`;
            srcSel.appendChild(o);
          });
        }
        const famSel = document.getElementById('dl-fam');
        if (famSel.options.length <= 1 && CATALOG) {
          CATALOG.families.forEach(f => {
            const o = document.createElement('option');
            o.value = f.id; o.textContent = f.name;
            famSel.appendChild(o);
          });
        }

        const tbody = document.getElementById('dl-sources-tbody');
        tbody.innerHTML = (lib.sources || []).map(s => `
          <tr>
            <td><b>${esc(s.display_name)}</b><div style="color:var(--muted);font-size:11px;">${esc(s.source_platform)}</div></td>
            <td><span class="status-dot status-${esc(s.connection_status)}"></span>${esc(s.connection_status)}</td>
            <td>${s.found_count}</td>
            <td><b>${s.accepted_count}</b></td>
            <td>${(s.review_sa_count || 0) + (s.needs_review_count || 0)}</td>
            <td>${s.rejected_count}</td>
            <td>${s.duplicate_count}</td>
            <td>${s.downloaded_files_count} (${(s.downloaded_bytes / 1048576).toFixed(1)} MB)</td>
            <td style="max-width:260px;font-size:11px;color:${s.last_error ? 'var(--warn)' : 'var(--muted)'};">${esc(s.last_error || s.api_requirements)}</td>
          </tr>
        `).join('') || '<tr><td colspan="9">Henüz kaynak çalıştırılmadı.</td></tr>';
        await loadDesignAssets();
      } catch (e) { toast('Tasarım kütüphanesi yüklenemedi: ' + e.message); }
    }

    function dlToggleQuick(mode) {
      dlQuickMode = (dlQuickMode === mode) ? '' : mode;
      ['fav','rej','miss'].forEach(k => document.getElementById('dl-chip-' + k).classList.toggle('active', dlQuickMode === k));
      loadDesignAssets();
    }

    function dlResetFilters() {
      document.getElementById('dl-q').value = '';
      document.getElementById('dl-source').value = '';
      document.getElementById('dl-cat').value = '';
      document.getElementById('dl-lic').value = '';
      document.getElementById('dl-fam').value = '';
      document.getElementById('dl-color').value = '';
      dlQuickMode = '';
      ['fav','rej','miss'].forEach(k => document.getElementById('dl-chip-' + k).classList.remove('active'));
      loadDesignAssets();
    }

    async function loadDesignAssets() {
      const p = new URLSearchParams();
      const q = document.getElementById('dl-q').value.trim();
      const src = document.getElementById('dl-source').value;
      const cat = document.getElementById('dl-cat').value;
      const lic = document.getElementById('dl-lic').value;
      const fam = document.getElementById('dl-fam').value;
      const col = document.getElementById('dl-color').value.trim();
      if (q) p.set('q', q);
      if (src) p.set('source', src);
      if (cat) p.set('category', cat);
      if (lic) p.set('license_type', lic);
      if (fam) p.set('family', fam);
      if (col) p.set('color', col);
      if (dlQuickMode === 'fav') p.set('favorites', '1');
      if (dlQuickMode === 'rej') p.set('rejected', '1');
      if (dlQuickMode === 'miss') p.set('missing_license', '1');
      p.set('limit', '48');
      try {
        const res = await api('/design-library/assets?' + p.toString());
        document.getElementById('dl-total-match').textContent = (res.total ?? 0).toLocaleString();
        const grid = document.getElementById('dl-assets-grid');
        grid.innerHTML = (res.items || []).map(a => {
          const hasLocalVisual = a.local_file_path && /\\.(jpg|jpeg|png|webp|svg)$/i.test(a.local_file_path);
          const imgSrc = hasLocalVisual
            ? `${API}/design-library/file?id=${safeId(a.record_id)}`
            : (a.preview_url && /^https?:\\/\\//i.test(a.preview_url) && a.design_category !== 'font_family' ? a.preview_url : '');
          const thumbHtml = imgSrc
            ? `<img src="${esc(imgSrc)}" loading="lazy" alt="${esc(a.title)}" onerror="this.style.display='none'" />`
            : `<div style="text-align:center;padding:8px;"><div style="font-size:26px;font-weight:800;letter-spacing:0.04em;">Aa</div><div style="font-size:11px;color:var(--muted);margin-top:4px;">${esc(a.typography_character || a.design_category)}</div></div>`;
          const swatches = (a.dominant_colors || []).slice(0, 5).map(c => `<span class="dl-swatch" style="background:${esc(c)}" title="${esc(c)}"></span>`).join('');
          const fams = (a.compatible_families || []).slice(0, 3).join(', ');
          const licBadgeClass = a.license_status === 'accepted' ? 'ok' : 'fail';
          return `
            <div class="dl-card">
              <div class="dl-thumb">
                ${thumbHtml}
                <div class="badge-row">
                  <span class="mini-badge">${esc(a.source_platform)}</span>
                  <span class="mini-badge ${licBadgeClass}">${esc(a.license_type)}</span>
                </div>
              </div>
              <div class="card-body">
                <div class="card-title" style="font-size:13px;">${esc(a.title)}</div>
                <div class="card-meta">${esc(a.designer || '—')} · ${esc(a.design_category)}</div>
                <div class="card-meta">Aileler: ${esc(fams)} · Kalite: ${a.quality_score}</div>
                ${swatches ? `<div class="dl-swatch-row">${swatches}</div>` : ''}
                ${a.rejection_reason ? `<div style="font-size:11px;color:var(--warn);">Not: ${esc(a.rejection_reason)}</div>` : ''}
                <div class="actions" style="margin-top:auto;">
                  <button class="icon-btn ${a.is_favorite ? 'fav' : ''}" data-dl-action="fav" data-record-id="${esc(a.record_id)}" data-next-val="${!a.is_favorite ? '1' : '0'}">★</button>
                  <button class="icon-btn ${a.is_rejected_by_user ? 'disliked' : ''}" data-dl-action="rej" data-record-id="${esc(a.record_id)}" data-next-val="${!a.is_rejected_by_user ? '1' : '0'}">${a.is_rejected_by_user ? 'Geri Al' : 'Reddet'}</button>
                  ${a.license_status !== 'accepted' ? `<button class="icon-btn liked" data-dl-action="approve" data-record-id="${esc(a.record_id)}">Lisansı Onayla</button>` : ''}
                </div>
              </div>
            </div>
          `;
        }).join('') || '<p style="color:var(--muted);font-size:13px;">Bu filtreye uyan materyal bulunamadı.</p>';
      } catch (e) { toast('Arama hatası: ' + e.message); }
    }

    async function dlCurate(recordId, patch) {
      try {
        await api('/design-library/curate', { method: 'POST', body: JSON.stringify({ record_id: recordId, ...patch }) });
        toast('Kayıt güncellendi.');
        await loadDesignLibrary();
      } catch (e) { toast('Hata: ' + e.message); }
    }

    document.addEventListener('click', (ev) => {
      const btn = ev.target.closest('[data-dl-action]');
      if (!btn) return;
      const rid = btn.dataset.recordId;
      const act = btn.dataset.dlAction;
      if (!rid) return;
      if (act === 'fav') dlCurate(rid, { is_favorite: btn.dataset.nextVal === '1' });
      else if (act === 'rej') dlCurate(rid, { is_rejected_by_user: btn.dataset.nextVal === '1' });
      else if (act === 'approve') dlCurate(rid, { license_status: 'accepted' });
    });

    async function dlStartHarvest(mode, resume) {
      try {
        const res = await api('/design-library/harvest/start', { method: 'POST', body: JSON.stringify({ mode, resume }) });
        toast(res.started ? `Veri toplama başlatıldı (${mode}).` : 'Zaten çalışan bir toplama işlemi var.');
        await loadDesignLibrary();
      } catch (e) { toast('Hata: ' + e.message); }
    }

    async function dlStopHarvest() {
      try {
        await api('/design-library/harvest/stop', { method: 'POST', body: JSON.stringify({}) });
        toast('Durdurma sinyali gönderildi.');
        await loadDesignLibrary();
      } catch (e) { toast('Hata: ' + e.message); }
    }

    async function dlSyncBrain() {
      try {
        await api('/design-library/sync-brain', { method: 'POST', body: JSON.stringify({}) });
        toast('Kalıcı tasarım bilgileri İkinci Beyne aktarıldı.');
        await refreshAll();
      } catch (e) { toast('Hata: ' + e.message); }
    }

    function toggleFavFilter() {
      favOnly = !favOnly;
      document.getElementById('chip-favs').classList.toggle('active', favOnly);
      renderGallery();
    }
    function toggleCompare(id) {
      if (compareSet.has(id)) compareSet.delete(id); else compareSet.add(id);
      renderGallery(); renderCompare();
    }
    function clearCompare() { compareSet.clear(); renderGallery(); renderCompare(); }

    async function generateSingle(autoTopic) {
      setBusy(true); toast('Kapak üretiliyor...');
      try {
        const res = await api('/generate', {
          method: 'POST',
          body: JSON.stringify({
            auto_topic: autoTopic,
            topic_title: document.getElementById('inp-topic').value,
            headline: document.getElementById('inp-headline').value,
            artist: document.getElementById('inp-artist').value,
            family_id: document.getElementById('sel-family').value || null,
            composition_id: document.getElementById('sel-composition').value || null,
            palette_id: document.getElementById('sel-palette').value || null,
            use_design_library: Boolean(document.getElementById('chk-use-dl')?.checked),
          })
        });
        toast(`Üretildi: ${res.cover.family_id} (${res.cover.render_ms} ms)`);
        await refreshAll();
      } catch (e) { toast('Hata: ' + e.message); }
      finally { setBusy(false); }
    }

    async function generateOptions() {
      const topic = document.getElementById('inp-topic').value.trim() || 'Quiet Light in Painting';
      setBusy(true); toast('Aynı konu için 4 farklı yönelim üretiliyor...');
      try {
        const res = await api('/generate-options', {
          method: 'POST',
          body: JSON.stringify({
            topic_title: topic,
            headline: document.getElementById('inp-headline').value,
            artist: document.getElementById('inp-artist').value,
            count: 4
          })
        });
        compareSet.clear();
        (res.covers || []).forEach(c => compareSet.add(c.cover_id));
        toast(`${(res.covers || []).length} farklı tasarım seçeneği hazır!`);
        await refreshAll();
        switchView('compare');
      } catch (e) { toast('Hata: ' + e.message); }
      finally { setBusy(false); }
    }

    async function generateBatch() {
      setBusy(true); toast('4 farklı konuda toplu kapak üretiliyor...');
      try {
        const res = await api('/generate-batch', { method: 'POST', body: JSON.stringify({ count: 4 }) });
        toast(`${(res.covers || []).length} kapak üretildi!`);
        await refreshAll();
      } catch (e) { toast('Hata: ' + e.message); }
      finally { setBusy(false); }
    }

    async function regenCover(id) {
      setBusy(true); toast('Yeni varyasyon üretiliyor...');
      try {
        await api('/regenerate', { method: 'POST', body: JSON.stringify({ cover_id: id }) });
        toast('Yeni tasarım varyasyonu oluşturuldu.');
        await refreshAll();
      } catch (e) { toast('Hata: ' + e.message); }
      finally { setBusy(false); }
    }

    async function voteCover(id, vote) {
      try {
        await api('/feedback', { method: 'POST', body: JSON.stringify({ cover_id: id, vote }) });
        toast(vote === 'like' ? 'Beğeni İkinci Beyne işlendi.' : 'Olumsuz tercih İkinci Beyne işlendi.');
        await refreshAll();
      } catch (e) { toast('Hata: ' + e.message); }
    }
    async function toggleFav(id, favorite) {
      try {
        await api('/feedback', { method: 'POST', body: JSON.stringify({ cover_id: id, favorite }) });
        toast(favorite ? 'Favorilere eklendi.' : 'Favorilerden çıkarıldı.');
        await refreshAll();
      } catch (e) { toast('Hata: ' + e.message); }
    }
    async function rateCover(id, rating) {
      try {
        await api('/feedback', { method: 'POST', body: JSON.stringify({ cover_id: id, rating }) });
        toast(`${rating}/5 puan kaydedildi.`);
        await refreshAll();
      } catch (e) { toast('Hata: ' + e.message); }
    }
    async function saveNote(id) {
      try {
        const note = document.getElementById('fb-note').value;
        await api('/feedback', { method: 'POST', body: JSON.stringify({ cover_id: id, note }) });
        toast('Geri bildirim notu İkinci Beyne kaydedildi.');
        await refreshAll();
      } catch (e) { toast('Hata: ' + e.message); }
    }

    refreshAll();
  </script>
</body>
</html>
"""


def _is_loopback_host(handler: BaseHTTPRequestHandler) -> bool:
    host_hdr = (handler.headers.get("Host") or "").strip().lower()
    if not host_hdr:
        return True
    host_only = host_hdr.split(":", 1)[0]
    return host_only in ("127.0.0.1", "localhost")


def _verify_post_security(handler: BaseHTTPRequestHandler, csrf_token: str | None) -> bool:
    if not _is_loopback_host(handler):
        _send_json(handler, 403, {"error": "Forbidden host header"})
        return False
    ctype = (handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        _send_json(handler, 415, {"error": "Content-Type must be application/json"})
        return False
    origin = (handler.headers.get("Origin") or "").strip()
    if origin:
        parsed_o = urlsplit(origin)
        if parsed_o.scheme != "http" or (parsed_o.hostname or "").lower() not in ("127.0.0.1", "localhost"):
            _send_json(handler, 403, {"error": "Forbidden cross-origin request"})
            return False
    if csrf_token:
        supplied = (handler.headers.get("X-Cover-Lab-Token") or "").strip()
        if not supplied or not hmac.compare_digest(supplied, csrf_token):
            _send_json(handler, 403, {"error": "Missing or invalid X-Cover-Lab-Token"})
            return False
    return True


def dispatch_cover_lab_get(
    handler: BaseHTTPRequestHandler,
    service: CoverLabService,
    path: str,
    query: dict[str, list[str]],
    *,
    csrf_token: str = "",
) -> bool:
    """Handle Cover Lab GET requests. Returns True if handled, False otherwise."""
    if not _is_loopback_host(handler):
        _send_json(handler, 403, {"error": "Forbidden host header"})
        return True

    if path in ("/", "/cover-lab", "/cover-lab/"):
        body = render_cover_lab_ui_html(csrf_token=csrf_token).encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Referrer-Policy", "no-referrer")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)
        return True

    if path == "/api/cover-lab/status":
        _send_json(handler, 200, service.status())
        return True

    if path == "/api/cover-lab/catalog":
        _send_json(handler, 200, service.list_catalog())
        return True

    if path == "/api/cover-lab/covers":
        _send_json(handler, 200, {"covers": service.list_covers()})
        return True

    if path == "/api/cover-lab/artworks":
        q = (query.get("q") or [""])[0]
        artist = (query.get("artist") or [""])[0]
        raw_limit = (query.get("limit") or ["16"])[0].strip()
        try:
            limit = min(40, max(1, int(raw_limit)))
        except ValueError:
            _send_json(handler, 400, {"error": "limit must be an integer"})
            return True
        _send_json(handler, 200, {"artworks": service.search_artworks(q, artist, limit)})
        return True

    if path == "/api/cover-lab/grid.png":
        try:
            grid_path = service.render_live_grid_preview()
            _send_png(handler, grid_path)
        except Exception as exc:
            _send_json(handler, 404, {"error": str(exc)})
        return True

    if path == "/api/cover-lab/contact-sheet.png":
        try:
            cs_path = service.render_live_contact_sheet()
            _send_png(handler, cs_path)
        except Exception as exc:
            _send_json(handler, 404, {"error": str(exc)})
        return True

    if path == "/api/cover-lab/design-library/status":
        eng = service.get_design_harvest_engine()
        _send_json(
            handler,
            200,
            {
                "library": eng.db.stats(),
                "storage": eng.storage.snapshot().to_dict(),
                "job": eng.job_status(),
                "families": eng.db.list_design_families(),
            },
        )
        return True

    if path == "/api/cover-lab/design-library/assets":
        eng = service.get_design_harvest_engine()
        raw_lim = (query.get("limit") or ["48"])[0].strip()
        raw_off = (query.get("offset") or ["0"])[0].strip()
        try:
            lim = min(120, max(1, int(raw_lim)))
            off = max(0, int(raw_off))
        except ValueError:
            _send_json(handler, 400, {"error": "limit and offset must be integers"})
            return True
        res = eng.db.search_assets(
            q=(query.get("q") or [""])[0],
            source_platform=(query.get("source") or [""])[0],
            design_category=(query.get("category") or [""])[0],
            license_status=(query.get("license_status") or [""])[0],
            license_type=(query.get("license_type") or [""])[0],
            family_id=(query.get("family") or [""])[0],
            color_hex=(query.get("color") or [""])[0],
            favorites_only=(query.get("favorites") or [""])[0] == "1",
            rejected_only=(query.get("rejected") or [""])[0] == "1",
            missing_license_only=(query.get("missing_license") or [""])[0] == "1",
            limit=lim,
            offset=off,
        )
        _send_json(handler, 200, res)
        return True

    if path == "/api/cover-lab/design-library/file":
        eng = service.get_design_harvest_engine()
        rid = (query.get("id") or [""])[0].strip()
        asset = eng.db.get_asset(rid) if rid else None
        if not asset or not asset.get("local_file_path"):
            _send_json(handler, 404, {"error": "Local asset file not found"})
            return True
        fpath = Path(str(asset["local_file_path"])).resolve()
        if not fpath.is_file() or not fpath.is_relative_to(eng.paths.assets_root.resolve()):
            _send_json(handler, 403, {"error": "Forbidden asset path"})
            return True
        ext = fpath.suffix.lower()
        ctype_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}
        ctype = ctype_map.get(ext)
        if not ctype:
            _send_json(handler, 415, {"error": "Unsupported preview file type"})
            return True
        data = fpath.read_bytes()
        handler.send_response(200)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Content-Security-Policy", "sandbox")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(data)
        return True

    if path.startswith("/api/cover-lab/covers/") and path.endswith(".png"):
        cid = unquote(path[len("/api/cover-lab/covers/") : -len(".png")])
        if not _COVER_ID_RE.fullmatch(cid):
            _send_json(handler, 400, {"error": "Invalid cover_id"})
            return True
        png_path = service.resolve_cover_png(cid)
        if png_path is None:
            _send_json(handler, 404, {"error": "Cover PNG not found"})
            return True
        _send_png(handler, png_path)
        return True

    return False


def dispatch_cover_lab_post(
    handler: BaseHTTPRequestHandler,
    service: CoverLabService,
    path: str,
    *,
    csrf_token: str | None = None,
) -> bool:
    """Handle Cover Lab POST requests. Returns True if handled, False otherwise."""
    if not path.startswith("/api/cover-lab/"):
        return False

    if not _verify_post_security(handler, csrf_token):
        return True

    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError:
        _send_json(handler, 400, {"error": "Invalid Content-Length"})
        return True
    if length < 0 or length > MAX_BODY_BYTES:
        _send_json(handler, 413, {"error": "Payload too large"})
        return True
    raw = handler.rfile.read(length) if length > 0 else b"{}"
    try:
        body: dict[str, Any] = json.loads(raw.decode("utf-8")) if raw.strip() else {}
    except ValueError:
        _send_json(handler, 400, {"error": "Malformed JSON payload"})
        return True
    if not isinstance(body, dict):
        _send_json(handler, 400, {"error": "JSON body must be an object"})
        return True

    try:
        if path == "/api/cover-lab/generate":
            rec = service.generate_cover(
                topic_title=str(body.get("topic_title") or ""),
                headline=str(body.get("headline") or ""),
                description=str(body.get("description") or ""),
                artist=str(body.get("artist") or ""),
                artwork_id=str(body.get("artwork_id") or ""),
                family_id=body.get("family_id") or None,
                composition_id=body.get("composition_id") or None,
                palette_id=body.get("palette_id") or None,
                typography_id=body.get("typography_id") or None,
                auto_topic=bool(body.get("auto_topic", False)),
                use_design_library=bool(body.get("use_design_library", False)),
            )
            _send_json(handler, 200, {"cover": rec})
            return True

        if path == "/api/cover-lab/design-library/curate":
            eng = service.get_design_harvest_engine()
            rid = str(body.get("record_id") or "").strip()
            if not rid:
                _send_json(handler, 400, {"error": "record_id is required"})
                return True
            updated = eng.db.update_user_curation(
                rid,
                is_favorite=body.get("is_favorite") if "is_favorite" in body else None,
                is_rejected_by_user=body.get("is_rejected_by_user") if "is_rejected_by_user" in body else None,
                user_notes=body.get("user_notes") if "user_notes" in body else None,
                license_status=body.get("license_status") if "license_status" in body else None,
            )
            if updated is None:
                _send_json(handler, 404, {"error": f"Unknown record_id: {rid}"})
                return True
            _send_json(handler, 200, {"asset": updated})
            return True

        if path == "/api/cover-lab/design-library/harvest/start":
            eng = service.get_design_harvest_engine()
            mode = str(body.get("mode") or "pilot")
            if mode not in ("pilot", "scale"):
                mode = "pilot"
            raw_sources = body.get("sources")
            sources = [str(s) for s in raw_sources] if isinstance(raw_sources, list) and raw_sources else None
            res = eng.start_background(mode=mode, sources=sources, resume=bool(body.get("resume", True)))
            _send_json(handler, 200, res)
            return True

        if path == "/api/cover-lab/design-library/harvest/stop":
            eng = service.get_design_harvest_engine()
            _send_json(handler, 200, {"job": eng.stop_harvest()})
            return True

        if path == "/api/cover-lab/design-library/sync-brain":
            from src.design_harvest.second_brain_sync import (
                sync_design_knowledge_to_second_brain,
            )

            eng = service.get_design_harvest_engine()
            knowledge = sync_design_knowledge_to_second_brain(db=eng.db, brain=service.brain, paths=eng.paths)
            _send_json(handler, 200, {"knowledge": knowledge})
            return True

        if path == "/api/cover-lab/generate-options":
            covers = service.generate_options_for_topic(
                topic_title=str(body.get("topic_title") or "Quiet Light in Art"),
                headline=str(body.get("headline") or ""),
                description=str(body.get("description") or ""),
                artist=str(body.get("artist") or ""),
                artwork_id=str(body.get("artwork_id") or ""),
                count=int(body.get("count") or 4),
            )
            _send_json(handler, 200, {"covers": covers})
            return True

        if path == "/api/cover-lab/generate-batch":
            covers = service.generate_batch(count=int(body.get("count") or 4))
            _send_json(handler, 200, {"covers": covers})
            return True

        if path == "/api/cover-lab/regenerate":
            cid = str(body.get("cover_id") or "")
            rec = service.regenerate_cover(
                cid,
                family_id=body.get("family_id") or None,
                palette_id=body.get("palette_id") or None,
            )
            _send_json(handler, 200, {"cover": rec})
            return True

        if path == "/api/cover-lab/feedback":
            cid = str(body.get("cover_id") or "")
            res = service.submit_feedback(
                cover_id=cid,
                vote=body.get("vote"),
                rating=body.get("rating"),
                favorite=body.get("favorite"),
                note=str(body.get("note") or ""),
                problem_tag=str(body.get("problem_tag") or ""),
            )
            _send_json(handler, 200, res)
            return True

        if path == "/api/cover-lab/feedback/retract":
            res = service.retract_feedback(str(body.get("cover_id") or ""))
            _send_json(handler, 200, res)
            return True

        _send_json(handler, 404, {"error": f"Unknown Cover Lab endpoint: {path}"})
        return True
    except KeyError as exc:
        _send_json(handler, 404, {"error": str(exc)})
        return True
    except Exception as exc:
        _send_json(handler, 400, {"error": str(exc)})
        return True


def _send_json(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def _send_png(handler: BaseHTTPRequestHandler, path: Path) -> None:
    data = path.read_bytes()
    handler.send_response(200)
    handler.send_header("Content-Type", "image/png")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def create_cover_lab_server(
    service: CoverLabService | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_COVER_LAB_PORT,
) -> HTTPServer:
    """Create a loopback-only standalone HTTPServer for Artfolio Cover Lab."""
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("Cover Lab server is restricted to loopback addresses only.")
    svc = service or CoverLabService()
    csrf_token = secrets.token_urlsafe(24)

    class CoverLabHandler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query)
            if not dispatch_cover_lab_get(self, svc, parsed.path, query, csrf_token=csrf_token):
                _send_json(self, 404, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            if not dispatch_cover_lab_post(self, svc, parsed.path, csrf_token=csrf_token):
                _send_json(self, 404, {"error": "Not found"})

    server = HTTPServer((host, port), CoverLabHandler)
    server.cover_lab_service = svc  # type: ignore[attr-defined]
    server.cover_lab_token = csrf_token  # type: ignore[attr-defined]
    return server
