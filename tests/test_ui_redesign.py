"""UI contract, accessibility, CSP, and Swiss Technical Bento structure tests.

Uses only the Python standard library so it runs in any environment without
requiring OpenCV, PyAV, or PyTorch.
"""

from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "static"
INDEX_HTML = STATIC_DIR / "index.html"
STYLE_CSS = STATIC_DIR / "style.css"
APP_JS = STATIC_DIR / "app.js"

# All existing DOM IDs that app.js and the backend flow depend on.
REQUIRED_IDS = {
    "main-workspace",
    "step-1",
    "step-2",
    "step-3",
    "health-pill",
    "health-text",
    "error-banner",
    "error-text",
    "error-close",
    "dropzone-trigger",
    "video-upload",
    "upload-dropzone",
    "video-select",
    "upload-progress",
    "video-meta",
    "cursor-coords",
    "roi-canvas",
    "roi-vertex-badge",
    "btn-scrub-back",
    "frame-second",
    "frame-second-val",
    "btn-scrub-fwd",
    "btn-roi-undo",
    "btn-roi-clear",
    "btn-roi-preset",
    "btn-roi-full",
    "roi-hint",
    "config-summary-pill",
    "opt-start",
    "opt-duration",
    "opt-fps",
    "opt-width",
    "opt-conf",
    "opt-device",
    "opt-outside",
    "btn-run",
    "btn-cancel",
    "result-subtitle",
    "result-actions-top",
    "btn-download-mp4",
    "btn-download-json",
    "job-progress-box",
    "job-status-text",
    "job-percent-text",
    "job-progress",
    "live-stats",
    "result-empty",
    "result-area",
    "result-video",
    "run-meta-bar",
    "kpi-mean-occ",
    "kpi-severity-badge",
    "kpi-peak-occ",
    "kpi-unique-total",
    "kpi-peak-in",
    "class-breakdown",
    "density-chart",
    "chart-tooltip",
    "history-count",
    "history-list",
}


class DomInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str | None]]] = []
        self.ids: set[str] = set()
        self.inline_script_bodies: list[str] = []
        self._in_script = False
        self._script_has_src = False
        self._script_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        self.elements.append((tag, attr_map))
        if attr_map.get("id"):
            self.ids.add(attr_map["id"])
        if tag == "script":
            self._in_script = True
            self._script_has_src = bool(attr_map.get("src"))
            self._script_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_script and not self._script_has_src:
            self._script_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_script:
            body = "".join(self._script_buf).strip()
            if body:
                self.inline_script_bodies.append(body)
            self._in_script = False
            self._script_has_src = False
            self._script_buf = []


class TestUiRedesign(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")
        cls.dom = DomInspector()
        cls.dom.feed(cls.html)

    def test_all_required_dom_ids_preserved(self) -> None:
        missing = sorted(REQUIRED_IDS - self.dom.ids)
        self.assertEqual(missing, [], f"Missing required DOM IDs: {missing}")

    def test_csp_compliance_no_inline_scripts_or_external_assets(self) -> None:
        self.assertEqual(
            self.dom.inline_script_bodies,
            [],
            "Inline <script> blocks violate script-src 'self' CSP",
        )
        for tag, attrs in self.dom.elements:
            for key in ("src", "href"):
                val = attrs.get(key) or ""
                if tag in {"script", "link"}:
                    self.assertFalse(
                        val.startswith(("http://", "https://", "//")),
                        f"External asset {tag}[{key}={val!r}] violates strict localhost CSP",
                    )

    def test_bento_grid_structure_and_tiles_present(self) -> None:
        bento_containers = [
            attrs
            for _, attrs in self.dom.elements
            if "bento-grid" in (attrs.get("class") or "").split()
        ]
        self.assertGreaterEqual(
            len(bento_containers),
            1,
            "Expected a .bento-grid container for Swiss Technical Bento layout",
        )

        tiles = {
            attrs.get("data-tile")
            for _, attrs in self.dom.elements
            if attrs.get("data-tile")
        }
        self.assertTrue(
            {"source", "roi", "monitor", "history"}.issubset(tiles),
            f"Expected bento tiles source/roi/monitor/history, got {sorted(tiles)}",
        )

    def test_workspace_layout_segmented_control_accessibility(self) -> None:
        radiogroups = [
            attrs
            for _, attrs in self.dom.elements
            if attrs.get("role") == "radiogroup"
        ]
        self.assertGreaterEqual(
            len(radiogroups),
            1,
            "Expected a role='radiogroup' segmented control for workspace layout",
        )

        radios = [
            attrs
            for _, attrs in self.dom.elements
            if attrs.get("role") == "radio" and attrs.get("data-layout")
        ]
        modes = {r.get("data-layout") for r in radios}
        self.assertEqual(
            modes,
            {"split", "calibrate", "monitor"},
            f"Expected layout radio modes split/calibrate/monitor, got {sorted(modes)}",
        )
        checked = [r for r in radios if r.get("aria-checked") == "true"]
        self.assertEqual(
            len(checked),
            1,
            "Exactly one layout radio must have aria-checked='true' initially",
        )
        self.assertEqual(checked[0].get("data-layout"), "split")

    def test_swiss_technical_bento_css_tokens_and_grid(self) -> None:
        self.assertIn("--bento-gap:", self.css, "Expected --bento-gap design token in style.css")
        self.assertIn("--bg-canvas:", self.css, "Expected --bg-canvas design token in style.css")
        self.assertRegex(
            self.css,
            r"\.bento-grid\s*\{[^}]*grid-template-columns\s*:\s*repeat\(12\s*,",
            "Expected .bento-grid to use an explicit 12-column Swiss grid",
        )
        self.assertIn(
            'data-layout="calibrate"',
            self.css,
            "Expected CSS layout rules for data-layout='calibrate'",
        )
        self.assertIn(
            'data-layout="monitor"',
            self.css,
            "Expected CSS layout rules for data-layout='monitor'",
        )
        self.assertIn(
            "prefers-reduced-motion",
            self.css,
            "Expected prefers-reduced-motion accessibility media query",
        )
        self.assertIn(
            ":focus-visible",
            self.css,
            "Expected :focus-visible keyboard focus styling",
        )

    def test_js_wires_layout_switcher(self) -> None:
        self.assertIn(
            "setWorkspaceLayout",
            self.js,
            "Expected setWorkspaceLayout handler in static/app.js",
        )
        self.assertRegex(
            self.js,
            r"ArrowRight|ArrowLeft",
            "Expected keyboard arrow navigation for the layout segmented control",
        )


if __name__ == "__main__":
    unittest.main()
