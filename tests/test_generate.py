from pathlib import Path
import sys

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
from generate import write_atomic

SOURCE = (ROOT / "generate.py").read_text(encoding="utf-8")


def test_preview_data_is_attached_to_direct_cover_rules():
    assert "--pvCover:url({url})" in SOURCE
    assert "preview.append" not in SOURCE
    assert "pv = [f\"--pvCover:url({url})\"]" not in SOURCE


def test_theme_has_no_catbox_dependencies():
    theme = (ROOT / "theme.css").read_text(encoding="utf-8")
    assert "catbox.moe" not in theme.lower()


def test_atomic_writer_replaces_complete_output(tmp_path):
    target = tmp_path / "covers.css"
    target.write_text("old", encoding="utf-8")

    write_atomic(target, "new css")

    assert target.read_text(encoding="utf-8") == "new css"
    assert not list(tmp_path.glob("*.tmp"))
