"""Design Library V2: museum fields, data gates and the 34 builders (no browser needed)."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
from PIL import Image

from src.contain_policy import WHOLE_WORK_V2_COVERS
from src.design_library_v2 import imagefx, registry
from src.design_library_v2.model import PostData, Work, short_title, viewer_date, viewer_text
from src.design_library_v2.page import missing_font_files
from src.design_library_v2.records import MuseumFacts, from_payload, parse_cm, parse_life
from src.design_library_v2.render import build_html

SPEC = Path(__file__).resolve().parents[1] / "data" / "design_library_v2" / "specs" / "hokusai-02.json"


# ---------------------------------------------------------------- records
def test_parse_cm_prefers_unframed_part():
    assert parse_cm("Framed: 90.8 x 62.2 x 10.2 cm (35 3/4 x 24 1/2 x 4 in.); Unframed: 73 x 59 cm") == (73.0, 59.0)
    assert parse_cm("21.3 × 18.5 cm (8 7/16 × 7 5/16 in.); Mat: 45.8 × 35.6 cm") == (21.3, 18.5)
    assert parse_cm("26 x 36 1/4 in. (66 x 92.1 cm)") == (66.0, 92.1)
    assert parse_cm("no size") is None


def test_parse_life_reads_museum_artist_display():
    assert parse_life("Katsushika Hokusai\nJapanese, 1760–1849") == (1760, 1849)
    assert parse_life("Italian (Venice), 1488/90–1576") is None or parse_life("Italian, 1488–1576") == (1488, 1576)
    assert parse_life("born 1800, active 1950") is None


def test_payload_mapping_per_museum():
    met = from_payload("museum:met", {"accessionNumber": "2011.506", "dimensions": "26 x 36 1/4 in. (66 x 92.1 cm)",
                                      "medium": "Oil on canvas", "creditLine": "Bequest", "artistBeginDate": "1820",
                                      "artistEndDate": "1863"})
    assert (met.accession, met.height_cm, met.width_cm, met.artist_born, met.artist_died) == ("2011.506", 66.0, 92.1, 1820, 1863)
    aic = from_payload("museum:aic", {"main_reference_number": "1954.625", "dimensions": "21.3 × 18.5 cm",
                                      "artist_display": "Hokusai\nJapanese, 1760–1849", "credit_line": "Gift"})
    assert (aic.accession, aic.dimensions_text, aic.artist_born) == ("1954.625", "21.3 × 18.5 cm", 1760)
    assert from_payload("museum:unknown", {"x": 1}) == MuseumFacts()


# ---------------------------------------------------------------- viewer text
def test_viewer_text_has_no_dashes_for_ranges():
    assert viewer_date("c. 1831–33") == "c. 1831 to 33"
    assert viewer_date("1833/34") == "1833 to 34"
    assert viewer_date("1831-32") == "1831 to 32"
    assert "—" not in viewer_text("A — B")


def test_short_title_cuts_series_clause():
    assert short_title('Nihonbashi, from the series "Fifty-three Stations of the Tokaido"') == "Nihonbashi"
    assert short_title("Kohada Koheiji, from the series One Hundred Ghost Tales") == "Kohada Koheiji"
    assert short_title("Self-Portrait as a Fisherman") == "Self-Portrait as a Fisherman"


# ---------------------------------------------------------------- fixtures
def _image(tmp: Path, name: str, size: tuple[int, int]) -> Path:
    path = tmp / f"{name}.jpg"
    Image.new("RGB", size, (180, 150, 120)).save(path)
    return path


AIC_LIFE = dict(artist_born=1760, artist_died=1849)


def _works(tmp: Path) -> dict[str, Work]:
    def w(cid, title, date, size, **facts):
        return Work(cid=cid, title=title, artist="Katsushika Hokusai", date_text=date, museum="Art Institute of Chicago",
                    image=_image(tmp, cid, size), culture="Japan",
                    facts=MuseumFacts(**{**AIC_LIFE, **facts}))
    return {
        "aic_81212": w("aic_81212", "Self-Portrait as a Fisherman", "1835", (843, 982), accession="1954.625",
                       height_cm=21.3, width_cm=18.5, medium="Color woodblock print with metallic pigments",
                       credit_line="Gift of Helen C. Gunsaulus"),
        "aic_23650": w("aic_23650", "Fujieda station on the Tokaido", "c. 1796", (843, 627), accession="1925.2962",
                       height_cm=12.1, width_cm=16.1),
        "aic_2885": w("aic_2885", "Nihonbashi, from the series Fifty-three Stations", "c. 1806", (992, 1400), accession="1929.498"),
        "aic_2906": w("aic_2906", "Odawara, from the series Fifty-three Stations", "c. 1806", (976, 1400), accession="1929.507"),
        "aic_47398": w("aic_47398", "Kohada Koheiji, from the series One Hundred Ghost Tales", "1831-32", (1007, 1400),
                       accession="1943.602", height_cm=25.6, width_cm=18.1),
        "aic_25110": w("aic_25110", "Chrysanthemum and Horsefly, from an untitled series", "c. 1831–33", (1400, 962),
                       accession="1925.3373", height_cm=26.5, width_cm=38.8),
        "aic_3652": w("aic_3652", "Togetsu Bridge at Arashiyama", "c. 1833/34", (1400, 949), accession="1929.752"),
    }


CAPTION = ("Katsushika Hokusai lived from 1760 to 1849. These prints sit on either side of the Wave.\n\n"
           "The earliest, from about 1796, is a surimono, a privately commissioned print.\n\n"
           "Katsushika Hokusai, Self-Portrait as a Fisherman, 1835. Art Institute of Chicago, artic.edu/artworks/81212\n\n"
           "#hokusai #ukiyoe")


def _post(tmp: Path, data: dict | None = None) -> PostData:
    works = _works(tmp)
    cover = works.pop("aic_81212")
    return PostData(key="hokusai-02", headline="Hokusai before the Wave, and after it",
                    kicker="From a road print of 1796 to a self-portrait in 1835", caption=CAPTION,
                    cover=cover, works=list(works.values()),
                    data=copy.deepcopy(json.loads(SPEC.read_text())) if data is None else data)


def _post_for(design_id: str, tmp: Path) -> PostData:
    """The sample post; the divider tabs (V15) need exact years, and most sample dates are circa."""
    post = _post(tmp)
    if design_id == "V15":
        for work in post.all_works:
            work.date_text = str(work.year)
    return post


# ---------------------------------------------------------------- gates and builders
def test_full_spec_offers_every_design(tmp_path):
    assert {d: lack for d in registry.DESIGNS if (lack := registry.missing(d, _post_for(d, tmp_path)))} == {}
    assert registry.missing("V15", _post(tmp_path)) == ["a work without an exact year"]
    assert len(registry.DESIGNS) == 34
    assert sum(1 for d in registry.DESIGNS.values() if d.role == registry.COVER) == 19


def test_poster_covers_need_no_spec_and_stay_out_of_the_experiment(tmp_path):
    from src.cover_experiment import offered_covers

    post = _post(tmp_path, data={})
    poster = {"V37", "V39", "V40", "V42"}
    assert poster <= set(registry.available(post, registry.COVER))
    assert {d.id for d in registry.DESIGNS.values() if not d.experiment} == poster | {"V03"}
    assert poster.isdisjoint(offered_covers(post))


def test_poster_covers_block_on_missing_records(tmp_path):
    post = _post(tmp_path, data={})
    post.cover.facts = MuseumFacts()
    assert registry.missing("V37", post) == ["cover size in cm"]
    assert registry.missing("V39", post) == ["cover medium or size"]


def test_focus_point_finds_the_busy_region(tmp_path):
    im = Image.new("L", (400, 500), 200)
    for x in range(250, 330, 8):
        for y in range(80, 160, 8):
            im.paste(0 if (x + y) // 8 % 2 else 255, (x, y, x + 8, y + 8))
    path = tmp_path / "busy.jpg"
    im.convert("RGB").save(path)
    fx, fy = imagefx.focus_point(path)
    assert 0.55 < fx < 0.85 and 0.12 < fy < 0.4


def test_signal_colour_is_red_for_monochrome_and_stable(tmp_path):
    gray = _image(tmp_path, "gray", (300, 300))
    Image.new("RGB", (300, 300), (128, 128, 128)).save(gray)
    assert imagefx.signal_for(gray)[0] == "red"
    pink = tmp_path / "pink.jpg"
    Image.new("RGB", (300, 300), (225, 140, 120)).save(pink)
    assert imagefx.signal_for(pink) == imagefx.signal_for(pink)
    assert imagefx.signal_for(pink)[0] in {"cobalt", "green"}


def test_without_design_spec_only_record_designs_are_offered(tmp_path):
    post = _post(tmp_path, data={})
    offered = set(registry.available(post))
    spec_only = {d.id for d in registry.DESIGNS.values() if d.needs_spec}
    assert offered.isdisjoint(spec_only)
    assert {"V03", "V04", "V05", "V06", "V10", "V16", "V30"} <= offered


def test_spec_naming_unknown_work_is_blocked(tmp_path):
    data = json.loads(SPEC.read_text())
    data["playbill"]["work"] = "aic_does_not_exist"
    post = _post(tmp_path, data=data)
    assert "spec.playbill.work not in post" in registry.missing("V20", post)


def test_single_year_sets_drop_time_designs(tmp_path):
    post = _post(tmp_path, data={})
    for w in [post.cover, *post.works]:
        w.date_text = "1815"
    for did in ("V05", "V08", "V16"):
        assert registry.missing(did, post), did


def test_broadsheet_prints_a_year_range_only_when_there_is_one(tmp_path):
    post = _post(tmp_path, data={})
    assert "Seven works, 1796 to 1835<" in build_html("V10", post)
    for w in [post.cover, *post.works]:
        w.date_text = "c. 1575/1590s"
    assert "<span>Seven works</span>" in build_html("V10", post)


@pytest.mark.parametrize("design_id", sorted(registry.DESIGNS))
def test_builder_html_is_local_and_house_punctuated(tmp_path, design_id):
    doc = build_html(design_id, _post_for(design_id, tmp_path))
    text = re.sub(r"<[^>]+>", " ", doc.split("<body>", 1)[1])
    assert "—" not in text
    assert "http://" not in doc and "https://" not in doc
    assert "{{" not in doc and "None" not in text
    srcs = re.findall(r'src="([^"]+)"', doc)
    assert all(s.startswith("file://") for s in srcs)
    assert srcs or design_id == "V19"  # the departure board is type only


def test_fonts_are_installed():
    assert missing_font_files() == []


def test_render_passes_qa(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from src.design_library_v2.render import Job, render

    post = _post(tmp_path)
    try:
        results = render([Job(d, post, tmp_path / f"{d}.jpg") for d in ("V03", "V19", "V30", "V37", "V39", "V40", "V42")],
                         cache_dir=tmp_path)
    except Exception as error:  # no Chromium on this machine
        pytest.skip(f"renderer unavailable: {type(error).__name__}")
    assert {Path(k).stem: v["qa_issues"] for k, v in results.items()} == {
        d: [] for d in ("V03", "V19", "V30", "V37", "V39", "V40", "V42")}


# ---------------------------------------------------------------- whole-work covers (src/contain_policy.py)
@pytest.mark.parametrize("design_id", sorted(WHOLE_WORK_V2_COVERS))
def test_whole_work_covers_place_the_uncropped_cover(tmp_path, design_id):
    post = _post_for(design_id, tmp_path)
    body = build_html(design_id, post).split("<body>", 1)[1]
    assert 'class="clip' not in body and "clip-path" not in body  # page.crop() and masks
    plates = re.findall(r'<img class="art" src="([^"]+)"[^>]*width:([\d.]+)px;height:([\d.]+)px', body)
    assert [src for src, _, _ in plates] == [post.cover.uri]
    assert float(plates[0][1]) / float(plates[0][2]) == pytest.approx(post.cover.aspect, rel=0.01)


def test_nothing_is_drawn_over_the_work_on_whole_work_covers(tmp_path):
    """In the browser, the work is the top element across its whole plate, inside the canvas."""
    pytest.importorskip("playwright.sync_api")
    from src.editorial_slides.engine import Renderer

    covered = """() => [...document.querySelectorAll('img.art')].map(i => {
      const r = i.getBoundingClientRect(); let bad = 0;
      for (let a = 0; a < 25; a++) for (let b = 0; b < 25; b++) {
        const top = document.elementFromPoint(r.x + r.width * (a + .5) / 25, r.y + r.height * (b + .5) / 25);
        if (top !== i) bad++;
      } return bad; })"""
    found = {}
    try:
        with Renderer(tmp_path / "cache") as renderer:
            for design_id in [*sorted(WHOLE_WORK_V2_COVERS), "V06"]:
                renderer.render_html(build_html(design_id, _post_for(design_id, tmp_path)), tmp_path / f"{design_id}.jpg")
                found[design_id] = renderer.page.evaluate(covered)
    except Exception as error:  # no Chromium on this machine
        pytest.skip(f"renderer unavailable: {type(error).__name__}")
    assert found.pop("V06")[0] > 0  # the check itself sees the tissue sheet
    assert found == {design_id: [0] for design_id in sorted(WHOLE_WORK_V2_COVERS)}


def _dated(*dates):
    works = [Work(cid=str(i), title=f"Work {i}", artist="A", date_text=d, museum="M", image=Path("/none"))
             for i, d in enumerate(dates)]
    return PostData("k", "h", "k", "", works[0], works[1:])


def test_divider_tabs_need_an_exact_year_for_every_work():
    assert registry.missing("V15", _dated("1597", "1610", "1620")) == []
    for loose in ("c. 1597", "1590s", "after 1597", "1597/98", ""):
        assert "a work without an exact year" in registry.missing("V15", _dated("1605", "1610", "1620", loose))
