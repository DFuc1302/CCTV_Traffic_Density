import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const appJsPath = path.resolve("static/app.js");

function createMockElement(id, attrs = {}) {
  const listeners = new Map();
  const classes = new Set();
  const dataset = { ...(attrs.dataset || {}) };
  const el = {
    id,
    tagName: (attrs.tagName || "DIV").toUpperCase(),
    value: attrs.value ?? "",
    checked: Boolean(attrs.checked),
    disabled: false,
    hidden: false,
    textContent: "",
    href: "",
    src: "",
    max: "100",
    width: 960,
    height: 540,
    style: {},
    dataset,
    attributes: { ...(attrs.attributes || {}) },
    className: "",
    classList: {
      add(...names) {
        names.forEach((n) => classes.add(n));
      },
      remove(...names) {
        names.forEach((n) => classes.delete(n));
      },
      contains(n) {
        return classes.has(n);
      },
    },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name.startsWith("data-")) {
        const camel = name
          .slice(5)
          .replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = String(value);
      }
    },
    getAttribute(name) {
      return this.attributes[name] ?? null;
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(type, ev = {}) {
      const event = { preventDefault() {}, ...ev };
      for (const fn of listeners.get(type) || []) fn(event);
    },
    focus() {
      el._focused = true;
    },
    replaceChildren() {},
    append() {},
    getBoundingClientRect() {
      return { left: 0, top: 0, width: 960, height: 540 };
    },
    getContext() {
      return {
        clearRect() {},
        fillRect() {},
        drawImage() {},
        beginPath() {},
        moveTo() {},
        lineTo() {},
        closePath() {},
        fill() {},
        stroke() {},
        arc() {},
        fillText() {},
        setLineDash() {},
        createLinearGradient() {
          return { addColorStop() {} };
        },
      };
    },
    setPointerCapture() {},
    hasPointerCapture() {
      return false;
    },
    releasePointerCapture() {},
  };
  return el;
}

function loadAppInSandbox() {
  const elements = new Map();

  const mainWorkspace = createMockElement("main-workspace", {
    tagName: "MAIN",
  });
  elements.set("main-workspace", mainWorkspace);

  const defaults = {
    "opt-start": { value: "0" },
    "opt-duration": { value: "15" },
    "opt-fps": { value: "" },
    "opt-width": { value: "960" },
    "opt-conf": { value: "0.25" },
    "opt-device": { value: "auto" },
    "opt-outside": { checked: true },
  };
  for (const [id, cfg] of Object.entries(defaults)) {
    elements.set(id, createMockElement(id, cfg));
  }

  const getById = (id) => {
    if (!elements.has(id)) elements.set(id, createMockElement(id));
    return elements.get(id);
  };

  const docListeners = new Map();
  const document = {
    activeElement: null,
    getElementById: getById,
    querySelectorAll() {
      return [];
    },
    createElement(tag) {
      return createMockElement(`created-${tag}`, { tagName: tag });
    },
    createTextNode(text) {
      return { textContent: text };
    },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
  };

  const sandbox = {
    document,
    window: {},
    console,
    setTimeout: () => 1,
    clearTimeout: () => {},
    URL: { createObjectURL: () => "blob:mock", revokeObjectURL: () => {} },
    Image: class {},
    fetch: async (url) => ({
      ok: true,
      status: 200,
      async json() {
        if (url === "/api/health") return { status: "ok", cuda_available: false };
        if (url === "/api/videos") return { videos: [] };
        if (url === "/api/jobs") return { busy: false, jobs: [] };
        return {};
      },
      async blob() {
        return {};
      },
    }),
  };

  const code = fs.readFileSync(appJsPath, "utf8");
  const wrapped = `${code}\n;globalThis.__testExports = {
    formatClock,
    updateConfigSummary,
    updateStepper,
    state,
    CLASS_META,
    setWorkspaceLayout: typeof setWorkspaceLayout === "function" ? setWorkspaceLayout : null,
  };`;

  vm.runInNewContext(wrapped, sandbox, { filename: "static/app.js" });
  return {
    exports: sandbox.__testExports,
    elements,
    getById,
    mainWorkspace,
  };
}

test("single fixed layout: setWorkspaceLayout is removed", () => {
  const { exports } = loadAppInSandbox();
  assert.equal(exports.setWorkspaceLayout, null);
});

test("formatClock and updateConfigSummary produce English telemetry strings", () => {
  const { exports, getById } = loadAppInSandbox();
  assert.equal(exports.formatClock(0), "00:00.0");
  assert.equal(exports.formatClock(75.5), "01:15.5");

  exports.updateConfigSummary();
  assert.equal(
    getById("config-summary-pill").textContent,
    "0s · 15s · Native FPS · 960px"
  );
});

test("CLASS_META uses English labels for all 5 vehicle classes", () => {
  const { exports } = loadAppInSandbox();
  assert.deepEqual(
    Array.from(exports.CLASS_META, (c) => c.label),
    ["Motorcycle", "Car", "Truck", "Bus", "Bicycle"]
  );
});

test("updateStepper highlights steps based on video, ROI, and result state", () => {
  const { exports, getById } = loadAppInSandbox();
  exports.state.selectedVideo = { video_key: "demo/sample.mp4" };
  exports.state.polygon = [
    [0.1, 0.2],
    [0.9, 0.2],
    [0.9, 0.9],
  ];
  exports.updateStepper(false);
  assert.equal(getById("step-1").classList.contains("done"), true);
  assert.equal(getById("step-2").classList.contains("done"), true);
  assert.equal(getById("step-3").classList.contains("active"), true);
});
