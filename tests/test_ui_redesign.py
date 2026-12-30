"""UI contract, accessibility, CSP, English-only copy, and locked Bento Split layout tests.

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

VIETNAMESE_DIACRITICS_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ"
    r"ÀÁẠẢÃÂẦẤẬẨẪĂẰẮẶẨẴÈÉẸẺẼÊỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕÔỒỐỘỔỖƠỜỚỢỞỠÙÚỤỦŨƯỪỨỰỬỮỲÝỴỶỸĐ]"
)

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

    def test_single_fixed_layout_no_switcher(self) -> None:
        radiogroups = [
            attrs
            for _, attrs in self.dom.elements
            if attrs.get("role") == "radiogroup"
        ]
        self.assertEqual(
            radiogroups,
            [],
            "Expected layout switcher radiogroup to be removed for single fixed layout",
        )

        layout_radios = [
            attrs
            for _, attrs in self.dom.elements
            if attrs.get("data-layout") is not None
        ]
        self.assertEqual(
            layout_radios,
            [],
            "Expected no data-layout attributes in HTML for single locked layout",
        )
        self.assertNotIn('data-layout="calibrate"', self.css)
        self.assertNotIn('data-layout="monitor"', self.css)
        self.assertNotIn("setWorkspaceLayout", self.js)

    def test_english_only_ui_copy(self) -> None:
        html_tags = [attrs for tag, attrs in self.dom.elements if tag == "html"]
        self.assertEqual(len(html_tags), 1)
        self.assertEqual(html_tags[0].get("lang"), "en", "Expected <html lang='en'>")

        for label, content in (("index.html", self.html), ("style.css", self.css), ("app.js", self.js)):
            self.assertIsNone(
                VIETNAMESE_DIACRITICS_RE.search(content),
                f"Expected English-only copy in static/{label}, found Vietnamese diacritics",
            )

    def test_swiss_technical_bento_css_tokens_and_grid(self) -> None:
        self.assertIn("--bento-gap:", self.css, "Expected --bento-gap design token in style.css")
        self.assertIn("--bg-canvas:", self.css, "Expected --bg-canvas design token in style.css")
        self.assertRegex(
            self.css,
            r"\.bento-grid\s*\{[^}]*grid-template-columns\s*:\s*repeat\(12\s*,",
            "Expected .bento-grid to use an explicit 12-column Swiss grid",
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

    def test_video_upload_input_is_keyboard_accessible(self) -> None:
        upload_inputs = [
            attrs
            for tag, attrs in self.dom.elements
            if tag == "input" and attrs.get("id") == "video-upload"
        ]
        self.assertEqual(len(upload_inputs), 1, "Expected single #video-upload input")
        attrs = upload_inputs[0]
        self.assertNotIn(
            "hidden",
            attrs,
            "#video-upload must not use hidden attribute (blocks Tab keyboard access)",
        )
        classes = (attrs.get("class") or "").split()
        self.assertIn(
            "sr-only",
            classes,
            "#video-upload should use .sr-only for visually-hidden keyboard focusability",
        )
        self.assertRegex(
            self.css,
            r"\.sr-only\s*\{",
            "Expected .sr-only utility rule in style.css",
        )
        self.assertRegex(
            self.css,
            r"#dropzone-trigger:focus-within\s*\{",
            "Expected #dropzone-trigger:focus-within keyboard focus outline in style.css",
        )

    def test_processing_input_constraints_aligned_with_backend(self) -> None:
        conf_inputs = [
            attrs
            for tag, attrs in self.dom.elements
            if tag == "input" and attrs.get("id") == "opt-conf"
        ]
        self.assertEqual(len(conf_inputs), 1)
        self.assertEqual(conf_inputs[0].get("min"), "0.05")
        self.assertEqual(conf_inputs[0].get("max"), "0.95")

        dur_inputs = [
            attrs
            for tag, attrs in self.dom.elements
            if tag == "input" and attrs.get("id") == "opt-duration"
        ]
        self.assertEqual(len(dur_inputs), 1)
        self.assertEqual(dur_inputs[0].get("min"), "0.1")
        self.assertEqual(dur_inputs[0].get("max"), "7200")
        self.assertEqual(dur_inputs[0].get("step"), "any")

    def test_chart_tooltip_is_positioned_overlay(self) -> None:
        self.assertRegex(
            self.css,
            r"\.chart-wrap\s*\{[^}]*position\s*:\s*relative",
            "Expected .chart-wrap to be position: relative",
        )
        self.assertRegex(
            self.css,
            r"\.chart-tooltip\s*\{[^}]*position\s*:\s*absolute",
            "Expected .chart-tooltip to use position: absolute to avoid vertical layout shift",
        )


if __name__ == "__main__":
    unittest.main()
