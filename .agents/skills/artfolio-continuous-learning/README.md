# Artfolio Continuous Learning

Artfolio projeleri (`instagram-art-bot-push` ve `artfolio-reels-v3`) için doğrulanmış operasyonel hafıza, tercih koruma ve regresyon önleme sistemi.  
*Verified operational memory, preference enforcement, and regression prevention system for Artfolio repositories (`instagram-art-bot-push` and `artfolio-reels-v3`).*

---

## Mimari / Architecture

```text
+-------------------------------------------------------------------+
|  TASK START: cl_cli.py preflight --cwd "$PWD" --task "<task>"     |
|    -> Repo/branch check + active preferences + selective recall   |
+-------------------------------------------------------------------+
                                 |
                                 v
+-------------------------------------------------------------------+
|  EXECUTION: Reuse verified fixes; avoid blind retries             |
|    -> Long task? cl_cli.py checkpoint save --task ... --summary   |
+-------------------------------------------------------------------+
                                 |
                                 v
+-------------------------------------------------------------------+
|  TASK END: Verify -> Reflect -> Record / Propose                  |
|    - Single agent / Orchestrator -> cl_cli.py record              |
|    - Parallel subagent           -> cl_cli.py propose (isolated)  |
|    - Orchestrator merge          -> cl_cli.py merge               |
+-------------------------------------------------------------------+
                                 |
                                 v
+-------------------------------------------------------------------+
|  knowledge/                                                       |
|    ├── preferences.json      (Non-negotiable user rules)          |
|    ├── experiences.jsonl     (VERIFIED / PREFERRED / OBSOLETE)    |
|    ├── proposals/            (Subagent isolated proposals)        |
|    └── checkpoints/          (Compaction-safe task snapshots)     |
+-------------------------------------------------------------------+
```

---

## Hızlı Başlangıç / Quick Start

`<skill_dir>` yolunu aktif ortama göre kullanın (*Use `<skill_dir>` for your active tool*):
- Codex: `~/.codex/skills/artfolio-continuous-learning`
- Antigravity (global): `~/.gemini/config/skills/artfolio-continuous-learning`
- Antigravity (workspace): `.agents/skills/artfolio-continuous-learning`

```bash
# 1. Görev başlangıcı / Task preflight (repo, preferences, relevant recall)
python3 <skill_dir>/scripts/cl_cli.py preflight --cwd "$PWD" --task "fix bt709 render"

# 2. Seçici hatırlama / Selective recall (never load full archive)
python3 <skill_dir>/scripts/cl_cli.py recall --query "bt709 remotion" --project artfolio-reels-v3

# 3. Uzun görevlerde ara kayıt / Save checkpoint before compaction
python3 <skill_dir>/scripts/cl_cli.py checkpoint save --task "v3-render-fix" --summary "Root cause isolated; next: run v3:test"

# 4. Doğrulanmış deneyimi kaydet / Record verified experience (Orchestrator / single-agent)
python3 <skill_dir>/scripts/cl_cli.py record --file experience.json

# 5. Paralel alt-ajan önerisi / Subagent isolated proposal
python3 <skill_dir>/scripts/cl_cli.py propose --agent-id worker-1 --file proposal.json

# 6. Önerileri birleştir / Orchestrator merges verified proposals
python3 <skill_dir>/scripts/cl_cli.py merge

# 7. Şema ve gizlilik doğrulaması / Validate schema & secret redaction
python3 <skill_dir>/scripts/cl_cli.py validate

# 8. Arama/recall performans testi / Benchmark recall quality & speed
python3 <skill_dir>/scripts/cl_cli.py benchmark
```

---

## Keşif Yolları / Discovery Paths

| Ortam / Tool | Skill Yolu / Skill Path | Kural Dosyası / Rules | Otomasyon / Automation |
| :--- | :--- | :--- | :--- |
| **Antigravity (Workspace)** | `.agents/skills/artfolio-continuous-learning/` | `AGENTS.md` | `.agents/hooks.json` (`SessionStart`) |
| **Antigravity (Global)** | `~/.gemini/config/skills/artfolio-continuous-learning/` | `AGENTS.md` | Repo içi `SessionStart` hook |
| **Codex** | `~/.codex/skills/artfolio-continuous-learning/` | `AGENTS.md` | Otomatik hook yok (`AGENTS.md` zorunlu kılar) |

---

## Bilinen Sınırlamalar / Known Limitations

- **Codex'te otomatik post-turn hook yoktur / No automatic post-turn hook in Codex:** Codex görev sonunda otomatik script çalıştırmaz; preflight ve retrospektif disiplini `AGENTS.md` kuralları ile sağlanır.
- **Doğrulama ajan sorumluluğundadır / Verification is agent-enforced:** `cl_cli.py` şema ve gizli bilgi taraması yapar, ancak bir çözümün gerçekten çalıştığını (test/render çıktısı) doğrulamak ajanın sorumluluğundadır.
- **Yerel metin araması / Local lexical recall:** `recall` yerel indeksleme/anahtar kelime eşleştirme kullanır; belirsiz sorgularda sonuç kalitesi düşebilir.
- **Paralel yazma kısıtı / Subagent write restriction:** Alt-ajanlar `experiences.jsonl` dosyasına doğrudan yazamaz; yalnızca `propose` ile izole öneri bırakabilir.

---

## Referanslar / References

- [SKILL.md](./SKILL.md)
- [references/schema.md](./references/schema.md)
- [references/subagent-protocol.md](./references/subagent-protocol.md)
- [references/security-and-redaction.md](./references/security-and-redaction.md)
- [references/compatibility-and-learn.md](./references/compatibility-and-learn.md)
