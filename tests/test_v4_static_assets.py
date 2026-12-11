"""v4 asset budget and cockpit contract: uPlot instead of Plotly, four themes,
no remote URLs, and a template whose ids the modules really use.
"""

from __future__ import annotations

import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
WEB = PROJECT / "home_fleet_monitor" / "web"
STATIC = WEB / "static"
TEMPLATE = WEB / "templates" / "cockpit.html"
CSS = STATIC / "css" / "cockpit.css"
JS_DIR = STATIC / "js"
UPLOT_DIR = STATIC / "vendor" / "uplot"

THEME_TOKENS = (
    "--bg-canvas", "--bg-surface", "--border-subtle", "--text-primary",
    "--text-muted", "--accent-primary", "--state-ok", "--state-warn",
    "--state-crit",
)

REQUIRED_IDS = (
    "host-label", "clock", "conn-badge", "sum-online", "sum-vram", "sum-power",
    "alert-badge", "alert-count", "pause-switch", "theme-select",
    "alert-banner", "alert-text", "alert-dismiss", "alert-mute", "view-root",
)


def _js_files() -> list[Path]:
    return sorted(JS_DIR.rglob("*.js"))


def test_uplot_is_vendored_locally():
    script = UPLOT_DIR / "uPlot.iife.min.js"
    style = UPLOT_DIR / "uPlot.min.css"
    assert script.is_file(), "uPlot must be vendored under static/vendor/uplot"
    assert script.stat().st_size > 30_000, "uPlot bundle looks truncated"
    assert style.is_file() and style.stat().st_size > 500
    assert (UPLOT_DIR / "LICENSE.txt").is_file(), "vendor licence must ship with the asset"
    html = TEMPLATE.read_text(encoding="utf-8")
    assert "uPlot.iife.min.js" in html
    assert "uPlot.min.css" in html


def test_the_v4_ui_does_not_use_plotly():
    for path in [TEMPLATE, *_js_files(), CSS,
                 *STATIC.glob("css/*.css")]:
        assert "plotly" not in path.read_text(encoding="utf-8").lower(), path


def test_four_themes_define_the_shared_tokens():
    css = CSS.read_text(encoding="utf-8")
    for theme in ("steel", "avionics", "carbon", "cic"):
        assert f'[data-theme="{theme}"]' in css, f"missing palette {theme}"
    for token in THEME_TOKENS:
        assert token in css, f"missing CSS variable {token}"
    assert "tabular-nums" in css
    assert "backdrop-filter" not in css
    assert "box-shadow" not in css


def test_no_remote_runtime_urls():
    files = [TEMPLATE, CSS, *_js_files()]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "http://" not in text, f"{path} references an http:// URL"
        assert "https://" not in text, f"{path} references an https:// URL"
        assert not re.search(r"src=[\"']//", text)


def test_icon_and_favicon_budget():
    icon = PROJECT / "assets" / "app-icon.png"
    web_icon = STATIC / "img" / "app-icon.png"
    favicon = STATIC / "img" / "favicon.png"
    for path, limit in ((icon, 40_000), (web_icon, 40_000), (favicon, 8_000)):
        assert path.is_file(), f"missing {path}"
        assert path.stat().st_size < limit, f"{path.name} exceeds its budget"


def test_template_ids_match_the_module_contract():
    html = TEMPLATE.read_text(encoding="utf-8")
    for element_id in REQUIRED_IDS:
        assert f'id="{element_id}"' in html, f"template lost #{element_id}"
    for view in ("fleet", "node", "mcc", "diagnostics", "ailab"):
        assert f'data-view="{view}"' in html

    used: set[str] = set()
    for path in _js_files():
        used |= set(re.findall(r'getElementById\("([A-Za-z0-9_-]+)"\)',
                               path.read_text(encoding="utf-8")))
    missing = sorted(used - set(REQUIRED_IDS))
    assert not missing, f"ids used by the modules but absent from cockpit.html: {missing}"


def test_legacy_dashboard_and_bundles_are_gone():
    for name in ("static", "templates", "ai-lab", "sampler.py", "gpu.py",
                 "mcc.py", "diagnostics.py", "fleet.py", "ai.py",
                 "utils.py", "app.py"):
        assert not (PROJECT / name).exists(), f"legacy path still present: {name}"
    assert (PROJECT / "run_monitor.py").is_file()
    assert not (PROJECT / "static" / "js" / "plotly.min.js").exists()


def test_all_five_view_modules_exist():
    for name in ("fleet_matrix", "node_detail", "mcc", "diagnostics", "ai_lab"):
        assert (JS_DIR / "views" / f"{name}.js").is_file(), f"missing view {name}"
    assert (JS_DIR / "main.js").is_file()
    assert (JS_DIR / "state.js").is_file()
    assert (JS_DIR / "charts.js").is_file()
    assert (JS_DIR / "alerts.js").is_file()
