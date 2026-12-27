from pathlib import Path
import re
import sys

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
import pytest
import generate
from generate import write_atomic

SOURCE = (ROOT / "generate.py").read_text(encoding="utf-8")


def test_preview_data_is_attached_to_direct_cover_rules():
    assert "--pvCover:url({url})" in SOURCE
    assert "preview.append" not in SOURCE
    assert "pv = [f\"--pvCover:url({url})\"]" not in SOURCE


def test_theme_has_no_catbox_dependencies():
    theme = (ROOT / "theme.css").read_text(encoding="utf-8")
    assert "catbox.moe" not in theme.lower()
    assert "imgur.com" not in theme.lower()  # visitor images live in assets/ (MAL no longer proxies them)


def test_atomic_writer_replaces_complete_output(tmp_path):
    target = tmp_path / "covers.css"
    target.write_text("old", encoding="utf-8")

    write_atomic(target, "new css")

    assert target.read_text(encoding="utf-8") == "new css"
    assert not list(tmp_path.glob("*.tmp"))


def test_extra_css_has_no_control_characters():
    # a bare "\f" in the Python source becomes a form feed and silently breaks the CSS string it sits in
    from generate import EXTRA_CSS
    bad = sorted({hex(ord(c)) for c in EXTRA_CSS if ord(c) < 32 and c not in "\n\t"})
    assert not bad, f"control characters in EXTRA_CSS: {bad}"


def test_no_pseudo_class_after_pseudo_element():
    # "::after:hover" is invalid CSS, so browsers drop the whole rule; it must be ":hover::after"
    from generate import EXTRA_CSS
    assert not re.search(r"::(?:before|after)[\w-]*:(?:hover|focus|active)", EXTRA_CSS)


def test_side_cover_rules_cover_every_column_range():
    from generate import GRID_COLUMNS, side_cover_rules
    normal, favourites = side_cover_rules().split("@container style(--fav:1){")
    for (lo, hi, n), rule, moved in zip(GRID_COLUMNS, normal.splitlines(), re.findall("@media.*", favourites), strict=True):
        # the right half of the row (columns past the middle) gets the cover on the left
        right_half = list(range(n // 2 + n % 2 + 1, n + 1))
        assert [int(b) - 1 for b in re.findall(rf":nth-child\({n}n\+(\d+)\)", rule)] == right_half
        # favourites first: the same columns, counted once in the favourites and once in the rest
        assert [int(b) for b in re.findall(rf":nth-child\({n}n\+(\d+) of ", moved)] == right_half * 2
    # ranges are contiguous, so every width has exactly one rule
    assert all(GRID_COLUMNS[i][1] == GRID_COLUMNS[i + 1][0] for i in range(len(GRID_COLUMNS) - 1))


def test_cover_colour_picks_the_vivid_hue_and_glow_hsl_tunes_it():
    pytest.importorskip("PIL")
    import io as _io
    from PIL import Image
    im = Image.new("RGB", (40, 56), (40, 40, 40))  # mostly dark grey ...
    im.paste((30, 90, 230), (0, 0, 40, 14))          # ... with a vivid blue band
    buf = _io.BytesIO(); im.save(buf, "PNG")
    raw = generate.cover_colour(buf.getvalue())
    hue = int(raw.split(",")[0])
    assert 215 <= hue <= 230
    assert generate.glow_hsl(raw).endswith("%,64%")
    grey = _io.BytesIO(); Image.new("RGB", (40, 56), (90, 90, 90)).save(grey, "PNG")
    assert generate.cover_colour(grey.getvalue()) == ""


def test_card_details_open_on_click_not_hover():
    from generate import EXTRA_CSS, THEME
    # hover may only zoom, glow and lift the planned dim; anything inside the card belongs to style(--open:1)
    hover = [l for l in re.sub(r"/\*.*?\*/", "", EXTRA_CSS + THEME, flags=re.S).splitlines() if re.search(r"\.list-item(:has\([^)]*\))?:hover", l)]
    assert not [l for l in hover if re.search(r"\.data\.title|\.notes|\.more-info|\.data\.tags span|link::after", l)]
    # nested :has() is invalid and silently drops the whole rule
    assert not re.search(r":has\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*:has\(", EXTRA_CSS)
