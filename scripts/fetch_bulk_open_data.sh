#!/usr/bin/env bash
# Download official CC0 / public-domain bulk datasets that museums publish on GitHub
# into the knowledge-engine source cache. Resumable (curl -C -), never overwrites a
# complete file, writes via .part + rename. Re-run any time to refresh missing files.
#   scripts/fetch_bulk_open_data.sh            # fetch everything missing
#   scripts/fetch_bulk_open_data.sh nga met    # only some sources (nga walters met cleveland aic mia)
set -euo pipefail
cd "$(dirname "$0")/.."
CACHE="data/knowledge_engine_v1_4_1/source_cache"
mkdir -p "$CACHE"

NGA="https://raw.githubusercontent.com/NationalGalleryOfArt/opendata/main/data"
WAL="https://raw.githubusercontent.com/WaltersArtMuseum/api-thewalters-org/master"
LFS="https://media.githubusercontent.com/media"

# name|url
declare -a FILES=(
  "nga|nga_objects.csv|$NGA/objects.csv"
  "nga|nga_published_images.csv|$NGA/published_images.csv"
  "nga|nga_constituents.csv|$NGA/constituents.csv"
  "nga|nga_objects_constituents.csv|$NGA/objects_constituents.csv"
  "nga|nga_objects_text_entries.csv|$NGA/objects_text_entries.csv"
  "nga|nga_objects_dimensions.csv|$NGA/objects_dimensions.csv"
  "nga|nga_objects_terms.csv|$NGA/objects_terms.csv"
  "nga|nga_alternative_identifiers.csv|$NGA/alternative_identifiers.csv"
  "walters|walters_art.csv|$WAL/art.csv"
  "walters|walters_creators.csv|$WAL/creators.csv"
  "walters|walters_relationships.csv|$WAL/relationships.csv"
  "walters|walters_media.csv|$WAL/media.csv"
  "met|met_objects.csv|$LFS/metmuseum/openaccess/master/MetObjects.csv"
  "cleveland|cleveland_data.csv|$LFS/ClevelandMuseumArt/openaccess/master/data.csv"
)

# Archives: source|target dir|url  (downloaded, extracted, archive removed)
declare -a ARCHIVES=(
  "aic|aic|https://artic-api-data.s3.amazonaws.com/artic-api-data.tar.bz2"
  "mia|mia|https://codeload.github.com/artsmia/collection/tar.gz/refs/heads/main"
)

want=" ${*:-nga walters met cleveland aic mia} "
for entry in "${FILES[@]}"; do
  IFS='|' read -r src name url <<<"$entry"
  [[ "$want" == *" $src "* ]] || continue
  out="$CACHE/$name"
  if [ -s "$out" ]; then echo "skip   $name (exists)"; continue; fi
  echo "fetch  $name"
  curl -fL --retry 3 --retry-delay 5 -C - -A "ArtfolioBulkFetch/1.0" -o "$out.part" "$url"
  mv "$out.part" "$out"
done
for entry in "${ARCHIVES[@]}"; do
  IFS='|' read -r src dir url <<<"$entry"
  [[ "$want" == *" $src "* ]] || continue
  out="$CACHE/$dir"
  if [ -f "$out/.complete" ]; then echo "skip   $dir/ (exists)"; continue; fi
  echo "fetch  $dir/ (archive)"
  tmp="$CACHE/$dir.archive.part"
  rm -f "$tmp"
  curl -fL --retry 3 --retry-delay 5 -A "ArtfolioBulkFetch/1.0" -o "$tmp" "$url"
  mkdir -p "$out"
  echo "unpack $dir/"
  case "$url" in
    *.tar.bz2) tar -xjf "$tmp" -C "$out" ;;
    *) tar -xzf "$tmp" -C "$out" ;;
  esac
  rm -f "$tmp"
  date -u +%FT%TZ > "$out/.complete"
done

echo; ls -lh "$CACHE"; du -sh "$CACHE"
