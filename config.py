import os

# Reels Video Settings (Instagram 9:16 vertical)
REELS_WIDTH = 1080

# File Paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
HISTORY_FILE = os.path.join(DATA_DIR, "posted_history.json")
OUTPUT_IMAGE_PATH = os.path.join(DATA_DIR, "output_post.jpg")
OUTPUT_RAW_IMAGE_PATH = os.path.join(DATA_DIR, "raw_artwork.jpg")

# API Base URLs - Metropolitan Museum of Art (no IP restrictions).
# Object details remain on v1; search is independently versioned and paginated.
MET_API_BASE = "https://collectionapi.metmuseum.org/public/collection/v1"
MET_SEARCH_API_BASE = "https://collectionapi.metmuseum.org/public/collection/v1.1"

# Gemini AI Settings
GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_ENABLED = True
COVER_HEADLINE_GEMINI_MODEL = "gemini-4-hydrogen"

# Selection judge (src/selection_judge.py): review flag only, never a publish gate.
# "off" (default), "cache" (cached verdicts only, no calls) or "live" (paid calls).
# ARTFOLIO_SELECTION_JUDGE or the Studio --selection-judge flag override it at run time.
SELECTION_JUDGE_MODE = "off"

# Inner carousel slides from the owner-approved editorial slide library (src/editorial_slides,
# selection 2026-12-08). "on" (default) or "off" (legacy Pillow inner slides, exactly as before).
# ARTFOLIO_EDITORIAL_SLIDES overrides it at run time. Covers are not affected.
EDITORIAL_SLIDES_MODE = "on"

# Cover Lab families that selection never uses (owner decision K2, 2026-12-09: no ornament is
# drawn over the original artwork). The design system JSON and the design library database
# keep them; ARTFOLIO_COVER_DISABLED_FAMILIES (comma list) can only add families.
COVER_DISABLED_FAMILIES = ("sy_generative_form",)

# Instagram Graph API Version & Endpoints. Keep one version source for publish
# and read-only analytics; deployments can pin a newer tested version. Meta silently
# upgrades calls to an expired version: on 2026-12-13 requests to v22.0 and v25.0 were
# both answered as v26.0 (facebook-api-version header). v27.0 was the newest version and
# returned the same account, media and insights data in a live read-only probe.
DEFAULT_GRAPH_API_VERSION = "v27.0"
INSTAGRAM_GRAPH_API_VERSION = (
    os.environ.get("INSTAGRAM_GRAPH_API_VERSION", DEFAULT_GRAPH_API_VERSION).strip()
    or DEFAULT_GRAPH_API_VERSION
)
GRAPH_API_BASE_URL = f"https://graph.facebook.com/{INSTAGRAM_GRAPH_API_VERSION}"
