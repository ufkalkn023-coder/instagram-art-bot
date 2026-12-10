#!/usr/bin/env python3
"""Artfolio Local Visual Archive Browser (127.0.0.1).

Serves an editorial museum gallery Web UI over Artfolio's local SQLite
FTS5 knowledge library (`data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3`).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.carousel_preflight import MAX_CAROUSEL_SLIDES, MIN_CAROUSEL_SLIDES  # noqa: E402
from src.carousel_studio_server import DEFAULT_STUDIO_DIR, DEFAULT_STUDIO_PORT  # noqa: E402

DEFAULT_DB = REPO_ROOT / "data" / "knowledge_engine_v1_4_1" / "artfolio_knowledge_v1_4_1.sqlite3"

HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Artfolio Archive Browser</title>
  <style>
    :root {
      --bg: #0d0d10;
      --surface: #16161b;
      --surface-2: #1f1f27;
      --border: #2c2c36;
      --text: #f2efe9;
      --muted: #9e9aa6;
      --accent: #d4b483;
      --accent-soft: rgba(212, 180, 131, 0.14);
      --ok: #7bc47f;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
      line-height: 1.45;
    }
    header {
      position: sticky;
      top: 0;
      z-index: 30;
      background: rgba(13, 13, 16, 0.92);
      backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--border);
      padding: 16px 24px;
    }
    .top-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }
    .brand {
      display: flex;
      align-items: baseline;
      gap: 12px;
    }
    .brand h1 {
      margin: 0;
      font-family: Georgia, "Times New Roman", serif;
      font-size: 22px;
      letter-spacing: 0.04em;
      color: var(--accent);
      font-weight: 500;
    }
    .stats-pill {
      font-size: 13px;
      color: var(--muted);
    }
    .controls {
      display: grid;
      grid-template-columns: minmax(190px, 1.6fr) repeat(7, minmax(110px, 1fr));
      gap: 10px;
    }
    @media (max-width: 980px) {
      .controls { grid-template-columns: 1fr 1fr; }
    }
    input, select, button {
      background: var(--surface);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 9px 12px;
      font-size: 13px;
      outline: none;
    }
    input:focus, select:focus { border-color: var(--accent); }
    button {
      cursor: pointer;
      transition: background 0.15s, border-color 0.15s;
    }
    button:hover { background: var(--surface-2); border-color: var(--accent); }
    button.primary {
      background: var(--accent);
      color: #141210;
      border-color: var(--accent);
      font-weight: 600;
    }
    button.primary:hover { opacity: 0.92; }
    main {
      padding: 20px 24px 120px;
      max-width: 1680px;
      margin: 0 auto;
    }
    .meta-bar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      color: var(--muted);
      font-size: 13px;
      margin-bottom: 16px;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
      gap: 18px;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      transition: transform 0.16s ease, border-color 0.16s ease;
    }
    .card:hover { transform: translateY(-2px); border-color: #464255; }
    .card.selected { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
    .thumb-wrap {
      position: relative;
      background: #09090b;
      aspect-ratio: 4 / 5;
      overflow: hidden;
      cursor: zoom-in;
    }
    .thumb-wrap img {
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }
    .badge-score {
      position: absolute;
      top: 10px;
      left: 10px;
      background: rgba(13, 13, 16, 0.82);
      border: 1px solid rgba(212, 180, 131, 0.45);
      color: var(--accent);
      font-size: 11px;
      font-weight: 600;
      padding: 3px 7px;
      border-radius: 999px;
    }
    .badge-color {
      position: absolute;
      top: 10px;
      right: 10px;
      width: 18px;
      height: 18px;
      border-radius: 50%;
      border: 2px solid rgba(255, 255, 255, 0.85);
      box-shadow: 0 2px 6px rgba(0, 0, 0, 0.55);
    }
    .badge-museum {
      position: absolute;
      bottom: 10px;
      left: 10px;
      right: 10px;
      background: rgba(13, 13, 16, 0.82);
      color: #ddd8ce;
      font-size: 11px;
      padding: 4px 8px;
      border-radius: 6px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .card-body {
      padding: 12px 14px 14px;
      display: flex;
      flex-direction: column;
      gap: 4px;
      flex: 1;
    }
    .title {
      font-family: Georgia, "Times New Roman", serif;
      font-size: 15px;
      color: var(--text);
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }
    .artist { font-size: 13px; color: var(--accent); }
    .sub { font-size: 12px; color: var(--muted); }
    .card-actions {
      margin-top: auto;
      padding-top: 10px;
      display: flex;
      gap: 8px;
    }
    .card-actions button { flex: 1; padding: 7px 8px; font-size: 12px; }
    .pager {
      display: flex;
      justify-content: center;
      align-items: center;
      gap: 12px;
      margin-top: 28px;
    }
    /* Carousel Tray */
    .tray {
      position: fixed;
      bottom: 0;
      left: 0;
      right: 0;
      z-index: 40;
      background: rgba(22, 22, 27, 0.96);
      backdrop-filter: blur(12px);
      border-top: 1px solid var(--accent);
      padding: 12px 24px;
      display: none;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
    }
    .tray.visible { display: flex; }
    .tray-items {
      display: flex;
      align-items: center;
      gap: 8px;
      overflow-x: auto;
      max-width: 68vw;
    }
    .tray-chip {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 4px 8px;
      font-size: 12px;
      white-space: nowrap;
    }
    .tray-chip img { width: 24px; height: 24px; object-fit: cover; border-radius: 4px; }
    .tray-chip span.rm { cursor: pointer; color: var(--muted); margin-left: 4px; }
    .tray-chip span.rm:hover { color: #ff7b7b; }
    /* Lightbox */
    .modal {
      position: fixed;
      inset: 0;
      z-index: 50;
      background: rgba(8, 8, 10, 0.88);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 24px;
    }
    .modal.open { display: flex; }
    .modal-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      max-width: 1080px;
      width: 100%;
      max-height: 90vh;
      display: grid;
      grid-template-columns: minmax(300px, 1.3fr) minmax(280px, 1fr);
      overflow: hidden;
    }
    @media (max-width: 760px) { .modal-card { grid-template-columns: 1fr; } }
    .modal-img {
      background: #060608;
      display: flex;
      align-items: center;
      justify-content: center;
      max-height: 85vh;
    }
    .modal-img img { max-width: 100%; max-height: 85vh; object-fit: contain; }
    .modal-info {
      padding: 22px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .modal-info h2 { margin: 0; font-family: Georgia, serif; font-weight: 500; font-size: 21px; }
    .kv { font-size: 13px; color: var(--muted); }
    .kv b { color: var(--text); font-weight: 500; }
    a { color: var(--accent); text-decoration: none; }
    a:hover { text-decoration: underline; }
  </style>
</head>
<body>
  <header>
    <div class="top-row">
      <div class="brand">
        <h1>ARTFOLIO ARCHIVE</h1>
        <span class="stats-pill" id="statsPill">Loading archive...</span>
      </div>
      <div style="display:flex;gap:8px;">
        <button onclick="resetFilters()">Filtreleri Sıfırla</button>
        <button class="primary" onclick="surpriseMe()">Rastgele Keşif</button>
      </div>
    </div>
    <div class="controls">
      <input id="q" type="search" placeholder="Sanatçı, eser, şehir, tema ara (örn. caravaggio, venice, ukiyo-e, moon)..." />
      <select id="tier">
        <option value="non_dup">Katman: Tekilsiz Tümü</option>
        <option value="publish_ready">Sadece Yayına Hazır (Doğrulanmış)</option>
        <option value="official_museum">Sadece Resmî Müzeler</option>
        <option value="aggregator_discovery">Keşif Kaynakları (Wikidata/Japan)</option>
      </select>
      <select id="museum"><option value="">Tüm Kaynaklar</option></select>
      <select id="region"><option value="">Tüm Bölgeler</option></select>
      <select id="century"><option value="">Tüm Yüzyıllar</option></select>
      <select id="mood">
        <option value="">Tüm Renk / Atmosferler</option>
        <option value="chiaroscuro_dark">Chiaroscuro / Karanlık</option>
        <option value="midnight_blue">Gece Mavisi</option>
        <option value="warm_gold">Sıcak Altın</option>
        <option value="crimson_dramatic">Kızıl / Dramatik</option>
        <option value="emerald_nature">Zümrüt / Doğa</option>
        <option value="soft_pastel">Pastel / Aydınlık</option>
        <option value="earth_sepia">Toprak / Sepya</option>
        <option value="monochrome">Monokrom / Gravür</option>
      </select>
      <select id="aspect">
        <option value="">Tüm Türler & Oranlar</option>
        <option value="paintings_only">Sadece Tablolar (Yağlıboya/Suluboya)</option>
        <option value="portrait_4_5">4:5 / Dikey Uygun</option>
        <option value="square">Kareye Yakın</option>
        <option value="landscape">Yatay</option>
      </select>
      <select id="sort">
        <option value="relevance">Sıra: Alaka + Kalite</option>
        <option value="score">Sıra: En Yüksek Kalite</option>
        <option value="century_asc">Sıra: Eskiden Yeniye</option>
        <option value="century_desc">Sıra: Yeniden Eskiye</option>
        <option value="random">Sıra: Rastgele</option>
      </select>
    </div>
  </header>

  <main>
    <div class="meta-bar">
      <span id="resultCount">Yükleniyor...</span>
      <span id="elapsedInfo"></span>
    </div>
    <div class="grid" id="grid"></div>
    <div class="pager">
      <button id="prevBtn" onclick="changePage(-1)">← Önceki</button>
      <span id="pageInfo" style="font-size:13px;color:var(--muted);">Sayfa 1</span>
      <button id="nextBtn" onclick="changePage(1)">Sonraki →</button>
    </div>
  </main>

  <div class="tray" id="tray">
    <div style="display:flex;align-items:center;gap:12px;">
      <strong style="color:var(--accent);font-size:13px;" id="trayCount">0 eser seçildi</strong>
      <div class="tray-items" id="trayItems"></div>
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
      <button class="primary" onclick="openCarouselModal()">✦ Bu Eserlerle Karusel Oluştur</button>
      <button onclick="copySelectedIds()">ID'leri Kopyala</button>
      <button onclick="downloadSelectedJson()">JSON İndir</button>
      <button onclick="clearTray()">Temizle</button>
    </div>
  </div>

  <div class="modal" id="carouselModal" onclick="if(event.target===this) closeCarouselModal()">
    <div class="modal-card" style="max-width:960px;grid-template-columns:1fr;">
      <div class="modal-info" style="max-height:88vh;">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <h2 style="margin:0;">Artfolio Karusel Taslağı Oluştur</h2>
          <button onclick="closeCarouselModal()">Kapat ✕</button>
        </div>
        <div class="sub" id="cmSummary">Seçili eserler hazırlanıyor...</div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:8px;">
          <input id="cmHeadline" type="text" style="flex:1;min-width:260px;" placeholder="Kapak başlığı (İngilizce, örn. Nocturnal Light Across Centuries)" />
          <button class="primary" id="cmRunBtn" onclick="runCarouselGeneration()">Studio Taslağı Oluştur</button>
        </div>
        <div id="cmStatus" class="kv" style="margin-top:6px;"></div>
        <div id="cmResult" style="display:none;margin-top:12px;display:flex;flex-direction:column;gap:12px;">
          <a id="cmStudioLink" target="_blank" rel="noopener">Taslağı Studio'da Aç ↗</a>
          <img id="cmPreviewImg" src="" alt="Carousel Preview" style="width:100%;border-radius:10px;border:1px solid var(--border);" />
          <div class="kv"><b>Çıktı Klasörü:</b> <code id="cmOutDir" style="color:var(--accent);"></code></div>
          <pre id="cmCaption" style="white-space:pre-wrap;background:var(--surface-2);padding:12px;border-radius:8px;font-size:12px;color:var(--text);margin:0;"></pre>
        </div>
      </div>
    </div>
  </div>

  <div class="modal" id="modal" onclick="if(event.target===this) closeModal()">
    <div class="modal-card">
      <div class="modal-img"><img id="mImg" src="" alt="" /></div>
      <div class="modal-info">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <span class="sub" id="mId"></span>
          <button onclick="closeModal()">Kapat ✕</button>
        </div>
        <h2 id="mTitle"></h2>
        <div class="artist" id="mArtist"></div>
        <div class="kv"><b>Müze:</b> <span id="mMuseum"></span></div>
        <div class="kv"><b>Tarih / Yüzyıl:</b> <span id="mDate"></span></div>
        <div class="kv"><b>Teknik:</b> <span id="mMedium"></span></div>
        <div class="kv"><b>Bölge / Kültür:</b> <span id="mRegion"></span></div>
        <div class="kv"><b>Kalite Puanı:</b> <span id="mScore"></span></div>
        <div class="kv"><b>Lisans:</b> <span id="mLicense"></span></div>
        <div class="kv"><b>Etiketler:</b> <span id="mSubjects"></span></div>
        <div style="margin-top:auto;padding-top:12px;display:flex;gap:8px;flex-wrap:wrap;">
          <button class="primary" id="mSelectBtn" onclick="toggleCurrentModalSelect()">Karuseline Ekle</button>
          <a id="mLink" href="#" target="_blank" rel="noopener"><button>Müze Sayfasını Aç ↗</button></a>
          <a id="mImgLink" href="#" target="_blank" rel="noopener"><button>Tam Görseli Aç ↗</button></a>
        </div>
      </div>
    </div>
  </div>

  <script>
    let page = 1;
    let totalResults = 0;
    const limit = 36;
    const minCarouselSlides = __MIN_CAROUSEL_SLIDES__;
    const maxCarouselSlides = __MAX_CAROUSEL_SLIDES__;
    const selectedMap = new Map();
    let currentModalItem = null;
    let debounceTimer = null;

    const $ = (id) => document.getElementById(id);

    async function init() {
      const res = await fetch('/api/stats');
      const data = await res.json();
      $('statsPill').textContent = `Yayına Hazır: ${data.publish_ready.toLocaleString()} · Resmî Müze: ${data.official_museum.toLocaleString()} · Keşif: ${data.aggregator_discovery.toLocaleString()} (Mükerrer gizli: ${data.duplicate_shadow.toLocaleString()})`;

      for (const [code, cnt] of data.museums) {
        const opt = document.createElement('option');
        opt.value = code;
        opt.textContent = `${code.toUpperCase()} (${cnt.toLocaleString()})`;
        $('museum').appendChild(opt);
      }
      for (const [reg, cnt] of data.regions) {
        const opt = document.createElement('option');
        opt.value = reg;
        opt.textContent = `${reg} (${cnt.toLocaleString()})`;
        $('region').appendChild(opt);
      }
      for (const [cen, cnt] of data.centuries) {
        const opt = document.createElement('option');
        opt.value = cen;
        opt.textContent = `${cen}. yüzyıl (${cnt.toLocaleString()})`;
        $('century').appendChild(opt);
      }

      ['tier', 'museum', 'region', 'century', 'mood', 'aspect', 'sort'].forEach(id => {
        $(id).addEventListener('change', () => { page = 1; search(); });
      });
      $('q').addEventListener('input', () => {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => { page = 1; search(); }, 220);
      });
      search();
    }

    async function search() {
      const params = new URLSearchParams({
        q: $('q').value.trim(),
        tier: $('tier').value,
        museum: $('museum').value,
        region: $('region').value,
        century: $('century').value,
        mood: $('mood').value,
        aspect: $('aspect').value,
        sort: $('sort').value,
        page: String(page),
        limit: String(limit),
      });
      const t0 = performance.now();
      const res = await fetch('/api/search?' + params.toString());
      const data = await res.json();
      const ms = Math.round(performance.now() - t0);

      totalResults = data.total;
      $('resultCount').textContent = `${totalResults.toLocaleString()} eser bulundu`;
      $('elapsedInfo').textContent = `${ms} ms`;
      $('pageInfo').textContent = `Sayfa ${page} / ${Math.max(1, Math.ceil(totalResults / limit))}`;
      $('prevBtn').disabled = page <= 1;
      $('nextBtn').disabled = page * limit >= totalResults;

      const grid = $('grid');
      grid.innerHTML = '';
      for (const item of data.items) {
        const isSel = selectedMap.has(item.canonical_id);
        const card = document.createElement('div');
        card.className = 'card' + (isSel ? ' selected' : '');
        card.innerHTML = `
          <div class="thumb-wrap">
            <img loading="lazy" src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.title)}" onerror="this.style.opacity=0.2" />
            <span class="badge-score">★ ${item.curator_score ?? '-'}</span>
            ${item.dominant_hex ? `<span class="badge-color" title="${escapeHtml(item.color_mood || '')} (${escapeHtml(item.dominant_hex)})" style="background:${escapeHtml(item.dominant_hex)};"></span>` : ''}
            <span class="badge-museum">${escapeHtml(item.museum_name)}</span>
          </div>
          <div class="card-body">
            <div class="title">${escapeHtml(item.title)}</div>
            <div class="artist">${escapeHtml(item.artist_name)}</div>
            <div class="sub">${escapeHtml(item.creation_date || 'Tarih bilinmiyor')} · ${escapeHtml(item.region || '')}</div>
            <div class="card-actions">
              <button class="sel-btn">${isSel ? '✓ Seçildi' : '+ Karuseline Ekle'}</button>
              <button class="det-btn">Detay</button>
            </div>
          </div>
        `;
        card.querySelector('.thumb-wrap').onclick = () => openModal(item);
        card.querySelector('.det-btn').onclick = () => openModal(item);
        card.querySelector('.sel-btn').onclick = () => { toggleSelect(item); search(); };
        grid.appendChild(card);
      }
    }

    function escapeHtml(s) {
      return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    function toggleSelect(item) {
      if (selectedMap.has(item.canonical_id)) selectedMap.delete(item.canonical_id);
      else selectedMap.set(item.canonical_id, item);
      renderTray();
    }

    function renderTray() {
      const tray = $('tray');
      const items = Array.from(selectedMap.values());
      tray.classList.toggle('visible', items.length > 0);
      $('trayCount').textContent = `${items.length} eser seçildi`;
      $('trayItems').innerHTML = '';
      for (const it of items) {
        const chip = document.createElement('div');
        chip.className = 'tray-chip';
        chip.innerHTML = `<img src="${escapeHtml(it.image_url)}" /><span>${escapeHtml(it.title.slice(0, 26))}</span><span class="rm">✕</span>`;
        chip.querySelector('.rm').onclick = () => { selectedMap.delete(it.canonical_id); renderTray(); search(); };
        $('trayItems').appendChild(chip);
      }
    }

    function openModal(item) {
      currentModalItem = item;
      $('mImg').src = item.image_url;
      $('mId').textContent = item.canonical_id;
      $('mTitle').textContent = item.title;
      $('mArtist').textContent = item.artist_name;
      $('mMuseum').textContent = item.museum_name;
      $('mDate').textContent = `${item.creation_date || 'Unknown'} (${item.century ? item.century + '. yy' : '-'})`;
      $('mMedium').textContent = item.medium || '-';
      $('mRegion').textContent = `${item.region || '-'} ${item.culture ? '· ' + item.culture : ''}`;
      $('mScore').textContent = `${item.curator_score ?? '-'} / 100`;
      $('mLicense').textContent = item.image_license;
      $('mSubjects').textContent = item.subjects || '-';
      $('mLink').href = item.museum_record_url || '#';
      $('mImgLink').href = item.image_url;
      $('mSelectBtn').textContent = selectedMap.has(item.canonical_id) ? '✓ Karuselden Çıkar' : '+ Karuseline Ekle';
      $('modal').classList.add('open');
    }
    function closeModal() { $('modal').classList.remove('open'); }
    function toggleCurrentModalSelect() {
      if (!currentModalItem) return;
      toggleSelect(currentModalItem);
      $('mSelectBtn').textContent = selectedMap.has(currentModalItem.canonical_id) ? '✓ Karuselden Çıkar' : '+ Karuseline Ekle';
      search();
    }
    function changePage(delta) { page = Math.max(1, page + delta); search(); window.scrollTo({top: 0, behavior: 'smooth'}); }
    function resetFilters() {
      $('q').value = ''; $('tier').value = 'non_dup'; $('museum').value = ''; $('region').value = '';
      $('century').value = ''; $('mood').value = ''; $('aspect').value = ''; $('sort').value = 'relevance';
      page = 1; search();
    }
    function openCarouselModal() {
      const items = Array.from(selectedMap.values());
      if (items.length < minCarouselSlides || items.length > maxCarouselSlides) {
        alert(`Karusel için ${minCarouselSlides} ile ${maxCarouselSlides} arasında eser seç. İlk eser kapak olur.`);
        return;
      }
      $('cmSummary').textContent = `${items.length} eser seçildi (1 kapak + ${items.length - 1} iç slayt). İlk eser kapak olur: "${items[0].title}"`;
      $('cmStatus').textContent = '';
      $('cmResult').style.display = 'none';
      $('cmRunBtn').disabled = false;
      $('carouselModal').classList.add('open');
    }
    function closeCarouselModal() { $('carouselModal').classList.remove('open'); }
    async function runCarouselGeneration() {
      const ids = Array.from(selectedMap.keys());
      const headline = $('cmHeadline').value.trim();
      $('cmRunBtn').disabled = true;
      $('cmStatus').textContent = 'Görseller indiriliyor ve Artfolio karusel slaytları üretiliyor (yaklaşık 10-25 sn)...';
      $('cmResult').style.display = 'none';
      try {
        const res = await fetch('/api/generate-carousel', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ canonical_ids: ids, headline }),
        });
        const data = await res.json();
        if (!res.ok || data.error) {
          $('cmStatus').textContent = 'Hata: ' + (data.error || 'Bilinmeyen hata');
          $('cmRunBtn').disabled = false;
          return;
        }
        const check = data.preflight_passed ? 'Teknik kontrol geçti.' : 'Teknik kontrol uyarılarını Studio’da incele.';
        $('cmStatus').textContent = `Studio taslağı oluşturuldu. ${data.slide_count} slayt · ${data.elapsed_s} sn. ${check}`;
        $('cmPreviewImg').src = '/api/draft-file?path=' + encodeURIComponent(data.preview_rel_path) + '&t=' + Date.now();
        $('cmStudioLink').href = data.studio_url;
        $('cmOutDir').textContent = data.output_dir;
        $('cmCaption').textContent = data.caption_en;
        $('cmResult').style.display = 'flex';
      } catch (err) {
        $('cmStatus').textContent = 'İstek hatası: ' + err;
      } finally {
        $('cmRunBtn').disabled = false;
      }
    }
    function surpriseMe() { $('sort').value = 'random'; page = 1; search(); }
    function clearTray() { selectedMap.clear(); renderTray(); search(); }
    function copySelectedIds() {
      const ids = Array.from(selectedMap.keys()).join(', ');
      navigator.clipboard.writeText(ids);
      alert('Kopyalandı: ' + ids);
    }
    function downloadSelectedJson() {
      const payload = { artworks: Array.from(selectedMap.values()) };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'artfolio_carousel_selection.json';
      a.click();
    }

    init();
  </script>
</body>
</html>
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def query_stats(db_path: Path) -> dict[str, Any]:
    conn = _connect(db_path)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(normalized_artworks)")}
        total = int(conn.execute("SELECT COUNT(*) FROM normalized_artworks").fetchone()[0])
        unique_museums = int(conn.execute("SELECT COUNT(DISTINCT museum_name) FROM normalized_artworks").fetchone()[0])
        if "archive_tier" in cols and "source_tier" in cols:
            publish_ready = int(conn.execute("SELECT COUNT(*) FROM normalized_artworks WHERE archive_tier = 'publish_ready'").fetchone()[0])
            official_museum = int(conn.execute("SELECT COUNT(*) FROM normalized_artworks WHERE source_tier = 'official_museum'").fetchone()[0])
            aggregator_discovery = int(conn.execute("SELECT COUNT(*) FROM normalized_artworks WHERE source_tier = 'aggregator_discovery' AND archive_tier != 'duplicate_shadow'").fetchone()[0])
            duplicate_shadow = int(conn.execute("SELECT COUNT(*) FROM normalized_artworks WHERE archive_tier = 'duplicate_shadow'").fetchone()[0])
        else:
            publish_ready = 0
            official_museum = total
            aggregator_discovery = 0
            duplicate_shadow = 0
        museums = conn.execute(
            "SELECT museum_code, COUNT(*) FROM normalized_artworks GROUP BY museum_code ORDER BY COUNT(*) DESC"
        ).fetchall()
        regions = conn.execute(
            "SELECT region, COUNT(*) FROM normalized_artworks WHERE region IS NOT NULL AND region != '' "
            "GROUP BY region ORDER BY COUNT(*) DESC"
        ).fetchall()
        centuries = conn.execute(
            "SELECT century, COUNT(*) FROM normalized_artworks WHERE century IS NOT NULL "
            "GROUP BY century ORDER BY century DESC"
        ).fetchall()
        return {
            "total": total,
            "publish_ready": publish_ready,
            "official_museum": official_museum,
            "aggregator_discovery": aggregator_discovery,
            "duplicate_shadow": duplicate_shadow,
            "unique_museums": unique_museums,
            "museums": [[r[0], r[1]] for r in museums],
            "regions": [[r[0], r[1]] for r in regions],
            "centuries": [[r[0], r[1]] for r in centuries],
        }
    finally:
        conn.close()


def query_artworks(
    db_path: Path,
    *,
    q: str = "",
    tier: str = "non_dup",
    museum: str = "",
    region: str = "",
    century: str = "",
    mood: str = "",
    aspect: str = "",
    sort: str = "relevance",
    page: int = 1,
    limit: int = 36,
) -> dict[str, Any]:
    conn = _connect(db_path)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(normalized_artworks)")}
        where: list[str] = ["n.rights_state = 'verified_open_usable'"]
        params: list[Any] = []
        if "archive_tier" in cols and "source_tier" in cols:
            if tier == "publish_ready":
                where.append("n.archive_tier = 'publish_ready'")
            elif tier == "official_museum":
                where.append("n.source_tier = 'official_museum' AND n.archive_tier NOT IN ('broken_image', 'low_quality_excluded')")
            elif tier == "aggregator_discovery":
                where.append("n.source_tier = 'aggregator_discovery' AND n.archive_tier NOT IN ('duplicate_shadow', 'broken_image', 'low_quality_excluded')")
            else:
                where.append("n.archive_tier NOT IN ('duplicate_shadow', 'broken_image', 'low_quality_excluded')")
        use_fts = False

        tokens = [re.sub(r"[^a-zA-Z0-9]", "", t) for t in re.findall(r"[a-zA-Z0-9]{2,}", q)]
        tokens = [t for t in tokens if len(t) >= 2][:6]
        if tokens:
            use_fts = True
            fts_query = " AND ".join(f'"{t}"*' for t in tokens)
            where.append("artworks_fts MATCH ?")
            params.append(fts_query)

        if museum:
            where.append("n.museum_code = ?")
            params.append(museum)
        if region:
            where.append("n.region = ?")
            params.append(region)
        if century and century.isdigit():
            where.append("n.century = ?")
            params.append(int(century))
        if mood and "color_mood" in cols:
            where.append("n.color_mood = ?")
            params.append(mood)
        if aspect == "paintings_only":
            where.append("LOWER(COALESCE(n.classification, '')) LIKE '%paint%'")
        elif aspect == "portrait_4_5":
            where.append("n.aspect_ratio IS NOT NULL AND n.aspect_ratio BETWEEN 0.55 AND 0.98")
        elif aspect == "square":
            where.append("n.aspect_ratio IS NOT NULL AND n.aspect_ratio BETWEEN 0.90 AND 1.15")
        elif aspect == "landscape":
            where.append("n.aspect_ratio IS NOT NULL AND n.aspect_ratio > 1.15")

        from_clause = (
            "artworks_fts f JOIN normalized_artworks n ON n.canonical_id = f.canonical_id"
            if use_fts
            else "normalized_artworks n"
        )
        where_sql = " AND ".join(where)

        if sort == "random":
            order_sql = "RANDOM()"
        elif sort == "score":
            order_sql = "COALESCE(n.curator_score, 0) DESC, SUBSTR(n.canonical_id, -3), n.title"
        elif sort == "century_asc":
            order_sql = "COALESCE(n.century, 99) ASC, COALESCE(n.curator_score, 0) DESC"
        elif sort == "century_desc":
            order_sql = "COALESCE(n.century, 0) DESC, COALESCE(n.curator_score, 0) DESC"
        elif use_fts:
            order_sql = "(bm25(artworks_fts) - COALESCE(n.curator_score, 0) * 0.04)"
        else:
            order_sql = "COALESCE(n.curator_score, 0) DESC, SUBSTR(n.canonical_id, -3), n.title"

        total = int(conn.execute(f"SELECT COUNT(*) FROM {from_clause} WHERE {where_sql}", params).fetchone()[0])
        offset = max(0, (max(1, page) - 1) * limit)
        rows = conn.execute(
            f"SELECT n.* FROM {from_clause} WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()

        items = []
        for r in rows:
            d = dict(r)
            try:
                medium = ", ".join(json.loads(d.get("artistic_technique_json") or "[]"))
            except Exception:
                medium = ""
            try:
                subjects = ", ".join(json.loads(d.get("subjects_json") or "[]")[:8])
            except Exception:
                subjects = ""
            img_url = d["image_url"]
            if d["museum_code"] == "aic" and "/full/1686,/" in img_url:
                img_url = img_url.replace("/full/1686,/", "/full/843,/")
            items.append(
                {
                    "canonical_id": d["canonical_id"],
                    "museum_code": d["museum_code"],
                    "museum_name": d["museum_name"],
                    "museum_record_url": d.get("museum_record_url") or "",
                    "title": d["title"],
                    "artist_name": d["artist_name"],
                    "creation_date": d.get("creation_date") or "",
                    "century": d.get("century"),
                    "region": d.get("region") or "",
                    "culture": d.get("culture") or "",
                    "medium": medium,
                    "subjects": subjects,
                    "image_url": img_url,
                    "image_license": d["image_license"],
                    "curator_score": d.get("curator_score"),
                    "aspect_ratio": d.get("aspect_ratio"),
                    "dominant_hex": d.get("dominant_hex") or "",
                    "color_mood": d.get("color_mood") or "",
                }
            )
        return {"total": total, "page": page, "limit": limit, "items": items}
    finally:
        conn.close()


def generate_carousel_from_ids(
    db_path: Path,
    canonical_ids: list[str],
    *,
    headline: str = "",
    output_root: Path = DEFAULT_STUDIO_DIR,
) -> dict[str, Any]:
    """Generate a local Artfolio carousel draft from selected archive canonical_ids (never publishes)."""
    import time

    from scripts.generate_carousel_post import _render_contact_sheet
    from src.carousel_caption import format_ordered_museum_credits
    from src.carousel_copy import CarouselCopyBundle
    from src.carousel_design import ARTFOLIO_COVER_PALETTES, choose_palette_for_artworks
    from src.carousel_studio_server import CarouselStudioService
    from src.curatorial_selector import _ensure_cached_image_with_reason

    t0 = time.perf_counter()
    if not isinstance(canonical_ids, list) or any(not isinstance(cid, str) or not cid.strip() for cid in canonical_ids):
        raise ValueError("Artwork selection must be a list of non-empty IDs.")
    clean_ids = [cid.strip() for cid in canonical_ids]
    if not MIN_CAROUSEL_SLIDES <= len(clean_ids) <= MAX_CAROUSEL_SLIDES:
        raise ValueError(f"Select between {MIN_CAROUSEL_SLIDES} and {MAX_CAROUSEL_SLIDES} artworks, including the cover.")
    if len(set(clean_ids)) != len(clean_ids):
        raise ValueError("Select each artwork only once.")

    conn = _connect(db_path)
    try:
        placeholders = ",".join("?" for _ in clean_ids)
        rows = conn.execute(
            f"SELECT * FROM normalized_artworks WHERE canonical_id IN ({placeholders}) "
            "AND rights_state = 'verified_open_usable' AND work_copyright_status = 'public_domain' "
            "AND image_license IN ('CC0-1.0', 'PDM-1.0', 'OPEN_ACCESS')",
            clean_ids,
        ).fetchall()
    finally:
        conn.close()

    by_id = {dict(r)["canonical_id"]: dict(r) for r in rows}
    if missing_ids := [cid for cid in clean_ids if cid not in by_id]:
        raise ValueError(f"Selected artworks are missing or lack verified rights: {', '.join(missing_ids)}")
    ordered = [by_id[cid] for cid in clean_ids]

    cache_dir = REPO_ROOT / "output" / "image_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    prepared: list[dict[str, Any]] = []
    for row in ordered:
        cid = row["canonical_id"]
        safe = re.sub(r"[^a-zA-Z0-9_.-]+", "_", cid)
        pool_path = REPO_ROOT / "data" / "pool" / "images" / f"{safe}.jpg"
        asset = {"id": cid, "image_url": row["image_url"], "image_path": str(pool_path)}
        ok, reason = _ensure_cached_image_with_reason(asset, cache_dir=cache_dir, allow_download=True)
        if not ok:
            raise ValueError(f"Could not download verified image for {cid}: {reason}")
        try:
            medium = ", ".join(json.loads(row.get("artistic_technique_json") or "[]"))
        except Exception:
            medium = "Painting"
        prepared.append(
            {
                "canonical_id": cid,
                "id": cid,
                "source": row["museum_code"],
                "source_id": row["source_object_id"],
                "title": row["title"],
                "artist": row["artist_name"],
                "artist_name": row["artist_name"],
                "year": row.get("creation_date") or "Unknown Date",
                "creation_date": row.get("creation_date") or "Unknown Date",
                "medium": medium or "Painting",
                "museum": row["museum_name"],
                "museum_name": row["museum_name"],
                "source_url": row.get("museum_record_url") or "",
                "image_url": row["image_url"],
                "image_path": asset["local_path"],
                "width": asset["image_width"],
                "height": asset["image_height"],
                "license": row["image_license"],
                "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
                "is_public_domain": True,
                "library_origin": "sqlite",
            }
        )

    cover = prepared[0]
    works = prepared[1:]
    cover_headline = (headline or "").strip() or f"{cover['artist'].split()[-1]} and Curated Studies"
    # Enforce zero em-dashes in English viewer copy
    cover_headline = cover_headline.replace("\u2014", ",").replace("\u2013", "-")

    topic = {
        "topic_id": f"archive_custom_{int(time.time())}",
        "category": "curated_archive",
        "title_en": cover_headline,
        "title_tr": cover_headline,
        "theme_angle_en": f"Curated visual dialogue across {len(works)} museum works.",
    }
    hook_en = f"{len(works)} museum works selected from the Artfolio verified public-domain archive."
    body_en = (
        f"From {works[0]['artist']} ({works[0]['year']}) to {works[-1]['artist']} ({works[-1]['year']}), "
        f"each painting invites a slower look at light, surface, and composition."
    )
    bundle = CarouselCopyBundle(
        cover_headline=cover_headline,
        opening_hook=hook_en,
        narrative_paragraph=body_en,
        hashtags=["#arthistory", "#artfolio", "#museumcollection"],
        closing_question=None,
        seo_keywords=[],
    )
    credits = format_ordered_museum_credits(works)
    cover_credit = format_ordered_museum_credits([cover]).removeprefix("1. ")
    caption_en = "\n\n".join(
        [bundle.opening_hook, bundle.narrative_paragraph, " ".join(bundle.hashtags), credits, f"Cover: {cover_credit}"]
    )
    caption_tr = f"{cover_headline}\n\n{credits}\n\nKapak: {cover_credit}"

    allowed_palettes = tuple(p for pair in ARTFOLIO_COVER_PALETTES.values() for p in pair)
    palette = choose_palette_for_artworks([cover], recent_palettes=[], allowed_palettes=allowed_palettes)
    cover_template = next(mode for mode, palettes in ARTFOLIO_COVER_PALETTES.items() if palette in palettes)

    draft = dict(
        artworks=works,
        topic=topic,
        cover_artwork=cover,
        copy_bundle=bundle,
        caption=caption_en,
        caption_tr=caption_tr,
        cover_template=cover_template,
        palette=palette,
        slide_style="artfolio_gallery",
    )

    output_root.mkdir(parents=True, exist_ok=True)
    studio = CarouselStudioService(output_root, draft_generator=lambda: draft)
    package = studio.generate_drafts()[0]
    post_dir = studio.package_slides_dir(package["id"]).parent
    slide_paths = [post_dir / "slides" / name for name in package["slides"]]
    (post_dir / "caption_en.txt").write_text(caption_en + "\n", encoding="utf-8")
    (post_dir / "caption_tr.txt").write_text(caption_tr + "\n", encoding="utf-8")
    preview_path = post_dir / "preview_all_slides.jpg"
    _render_contact_sheet(slide_paths, cover_headline, preview_path)

    rel_preview = str(preview_path.resolve().relative_to(output_root.resolve()))
    return {
        "package_id": package["id"],
        "slide_count": len(slide_paths),
        "preflight_passed": package["preflight"]["passed"],
        "palette": palette,
        "cover_template": cover_template,
        "output_dir": str(post_dir),
        "preview_rel_path": rel_preview,
        "caption_en": caption_en,
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }


def make_handler(
    db_path: Path, *, studio_dir: Path = DEFAULT_STUDIO_DIR, studio_port: int = DEFAULT_STUDIO_PORT,
):
    html_page = (
        HTML_PAGE.replace("__MIN_CAROUSEL_SLIDES__", str(MIN_CAROUSEL_SLIDES))
        .replace("__MAX_CAROUSEL_SLIDES__", str(MAX_CAROUSEL_SLIDES))
    )
    generation_lock = threading.Lock()

    class ArchiveHandler(BaseHTTPRequestHandler):
        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/generate-carousel":
                if self.headers.get("Origin") != f"http://{self.headers.get('Host', '')}":
                    self._send_json({"error": "Use the local archive page to create a draft."}, status=403)
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                    if not 0 < length <= 100_000 or self.headers.get_content_type() != "application/json":
                        raise ValueError("Expected a JSON selection.")
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError("Expected a JSON selection object.")
                    with generation_lock:
                        res = generate_carousel_from_ids(
                            db_path,
                            body.get("canonical_ids") or [],
                            headline=str(body.get("headline") or ""),
                            output_root=studio_dir,
                        )
                    res["studio_url"] = f"http://127.0.0.1:{studio_port}/?draft={res['package_id']}"
                    self._send_json(res, status=200)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=400)
                return
            self.send_error(404)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path in {"/", "/index.html"}:
                body = html_page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/api/stats":
                self._send_json(query_stats(db_path))
                return
            if parsed.path == "/api/search":
                qs = parse_qs(parsed.query)
                result = query_artworks(
                    db_path,
                    q=(qs.get("q") or [""])[0],
                    tier=(qs.get("tier") or ["non_dup"])[0],
                    museum=(qs.get("museum") or [""])[0],
                    region=(qs.get("region") or [""])[0],
                    century=(qs.get("century") or [""])[0],
                    mood=(qs.get("mood") or [""])[0],
                    aspect=(qs.get("aspect") or [""])[0],
                    sort=(qs.get("sort") or ["relevance"])[0],
                    page=int((qs.get("page") or ["1"])[0]),
                    limit=min(100, max(1, int((qs.get("limit") or ["36"])[0]))),
                )
                self._send_json(result)
                return
            if parsed.path == "/api/draft-file":
                qs = parse_qs(parsed.query)
                rel = (qs.get("path") or [""])[0]
                if not re.fullmatch(r"packages/pkg-[0-9a-f]{8}/preview_all_slides\.jpg", rel):
                    self.send_error(404)
                    return
                root = studio_dir.resolve()
                target = (root / rel).resolve()
                if not target.is_file() or not target.is_relative_to(root):
                    self.send_error(404)
                    return
                data = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_error(404)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    return ArchiveHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Artfolio Visual Archive Browser.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--studio-dir", type=Path, default=DEFAULT_STUDIO_DIR)
    parser.add_argument("--studio-port", type=int, default=DEFAULT_STUDIO_PORT)
    args = parser.parse_args()
    handler = make_handler(args.db, studio_dir=args.studio_dir, studio_port=args.studio_port)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"Artfolio Archive Browser running at http://{args.host}:{args.port} (DB: {args.db})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
