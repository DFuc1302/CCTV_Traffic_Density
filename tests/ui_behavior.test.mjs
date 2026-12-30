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
    children: [],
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
    replaceChildren(...nodes) {
      el.children = nodes;
    },
    append(...nodes) {
      el.children.push(...nodes);
    },
    getBoundingClientRect() {
      return { left: 0, top: 0, width: 960, height: 540 };
    },
    getContext() {
      if (attrs.ctx) return attrs.ctx;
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

function loadAppInSandbox(options = {}) {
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
  if (options.chartCtx) {
    elements.set("density-chart", createMockElement("density-chart", { ctx: options.chartCtx }));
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

  const defaultFetch = async (url) => ({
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
  });

  const scheduledTimers = [];
  let nextTimerId = 1;
  const mockSetTimeout =
    options.setTimeout ||
    ((fn, ms) => {
      const id = nextTimerId++;
      scheduledTimers.push({ id, fn, ms, cleared: false });
      return id;
    });
  const mockClearTimeout =
    options.clearTimeout ||
    ((id) => {
      const entry = scheduledTimers.find((t) => t.id === id);
      if (entry) entry.cleared = true;
    });

  class DefaultImage {
    async decode() {}
  }

  const sandbox = {
    document,
    window: {},
    console,
    setTimeout: mockSetTimeout,
    clearTimeout: mockClearTimeout,
    URL: { createObjectURL: () => "blob:mock", revokeObjectURL: () => {} },
    Image: options.Image || DefaultImage,
    XMLHttpRequest: options.XMLHttpRequest,
    fetch: options.fetch || defaultFetch,
  };

  const code = fs.readFileSync(appJsPath, "utf8");
  const wrapped = `${code}\n;globalThis.__testExports = {
    formatClock,
    updateConfigSummary,
    updateStepper,
    updateRunControls,
    handleFileUpload,
    refreshJobs,
    refreshVideos,
    renderHistory,
    drawDensityChart,
    loadPreviewFrame,
    selectVideoByKey,
    chartIndexAtEvent,
    canvasPoint,
    showError,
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
    scheduledTimers,
    sandbox,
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

// Bug 1: Unhandled JSON.parse() in handleFileUpload (xhr.onload) hangs on non-JSON 502 HTML
test("Bug 1: handleFileUpload handles non-JSON HTTP 502 HTML response without hanging", async () => {
  let onloadThrew = null;
  class MockXHR {
    constructor() {
      this.upload = {};
      this.status = 502;
      this.responseText = "<html><body>502 Bad Gateway</body></html>";
    }
    open() {}
    setRequestHeader() {}
    send() {
      queueMicrotask(() => {
        try {
          if (this.onload) this.onload();
        } catch (err) {
          onloadThrew = err;
        }
      });
    }
  }

  const { exports, getById } = loadAppInSandbox({ XMLHttpRequest: MockXHR });
  getById("video-upload").value = "C:\\fakepath\\sample.mp4";

  const outcome = await Promise.race([
    exports.handleFileUpload({ name: "sample.mp4" }).then(() => "settled"),
    new Promise((resolve) => setTimeout(() => resolve("timeout"), 80)),
  ]);

  assert.equal(onloadThrew, null, "xhr.onload must not throw on non-JSON response");
  assert.equal(outcome, "settled", "handleFileUpload must settle instead of hanging");
  assert.equal(getById("upload-progress").hidden, true);
  assert.equal(getById("error-banner").hidden, false);
  assert.match(getById("error-text").textContent, /502/);
  assert.equal(getById("video-upload").value, "");
});

// Bug 2: refreshJobs() permanently kills polling on transient network error
test("Bug 2: refreshJobs reschedules polling on transient network error and recovers", async () => {
  let jobsCallCount = 0;
  const mockFetch = async (url) => {
    if (url === "/api/health") {
      return { ok: true, status: 200, async json() { return { status: "ok", cuda_available: false }; } };
    }
    if (url === "/api/videos") {
      return { ok: true, status: 200, async json() { return { videos: [] }; } };
    }
    if (url === "/api/jobs") {
      jobsCallCount++;
      if (jobsCallCount === 1) {
        return { ok: true, status: 200, async json() { return { busy: false, jobs: [] }; } };
      }
      if (jobsCallCount === 2) {
        throw new Error("Failed to fetch");
      }
      return { ok: true, status: 200, async json() { return { busy: false, jobs: [] }; } };
    }
    return { ok: true, status: 200, async json() { return {}; } };
  };

  const { exports, getById, scheduledTimers } = loadAppInSandbox({ fetch: mockFetch });
  // Wait for initial boot() microtasks
  await new Promise((r) => setTimeout(r, 10));

  exports.state.busy = true;
  exports.state.activeJobId = "job-123";
  const timersBefore = scheduledTimers.length;

  // Simulate transient network failure during polling
  await exports.refreshJobs().catch(() => {});

  assert.equal(
    scheduledTimers.length,
    timersBefore + 1,
    "refreshJobs must reschedule polling after a transient network error while busy"
  );
  assert.equal(getById("error-banner").hidden, false, "Should show transient connection error");

  // Simulate recovery on next poll
  await scheduledTimers[scheduledTimers.length - 1].fn();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(exports.state.busy, false, "UI should recover busy=false after reconnect");
  assert.equal(getById("error-banner").hidden, true, "Transient error banner should clear on recovery");
});

// Bug 3: Unencoded video.video_key in loadPreviewFrame breaks filenames with # or ?
test("Bug 3: loadPreviewFrame encodes each path segment of video_key", async () => {
  const fetchedUrls = [];
  const mockFetch = async (url) => {
    fetchedUrls.push(url);
    if (url === "/api/health") {
      return { ok: true, status: 200, async json() { return { status: "ok", cuda_available: false }; } };
    }
    if (url === "/api/videos") {
      return { ok: true, status: 200, async json() { return { videos: [] }; } };
    }
    if (url === "/api/jobs") {
      return { ok: true, status: 200, async json() { return { busy: false, jobs: [] }; } };
    }
    return { ok: true, status: 200, async blob() { return {}; } };
  };

  const { exports, getById } = loadAppInSandbox({ fetch: mockFetch });
  await new Promise((r) => setTimeout(r, 10));

  exports.state.selectedVideo = { video_key: "uploads/cam#1?v=2.mp4" };
  getById("frame-second").value = "3";
  await exports.loadPreviewFrame();

  const frameReq = fetchedUrls.find((u) => u.includes("/frame?second="));
  assert.equal(
    frameReq,
    "/api/videos/uploads/cam%231%3Fv%3D2.mp4/frame?second=3"
  );
});

// Bug 4: loadPreviewFrame stale-response race and selectVideoByKey("") frameToken
test("Bug 4: stale loadPreviewFrame responses do not overwrite error banner and clearing selection bumps frameToken", async () => {
  const resolvers = [];
  const mockFetch = (url) => {
    if (url === "/api/health") {
      return Promise.resolve({ ok: true, status: 200, async json() { return { status: "ok", cuda_available: false }; } });
    }
    if (url === "/api/videos") {
      return Promise.resolve({ ok: true, status: 200, async json() { return { videos: [] }; } });
    }
    if (url === "/api/jobs") {
      return Promise.resolve({ ok: true, status: 200, async json() { return { busy: false, jobs: [] }; } });
    }
    return new Promise((resolve) => {
      resolvers.push({ url, resolve });
    });
  };

  const { exports, getById } = loadAppInSandbox({ fetch: mockFetch });
  await new Promise((r) => setTimeout(r, 10));

  exports.state.selectedVideo = { video_key: "demo/a.mp4" };
  const p1 = exports.loadPreviewFrame();
  exports.state.selectedVideo = { video_key: "demo/b.mp4" };
  const p2 = exports.loadPreviewFrame();

  assert.equal(resolvers.length, 2);

  // Second (newer) request fails first -> shows error banner
  resolvers[1].resolve({
    ok: false,
    status: 500,
    async json() {
      return { detail: "Corrupt video B" };
    },
  });
  await p2;
  assert.equal(getById("error-text").textContent, "Corrupt video B");
  assert.equal(getById("error-banner").hidden, false);

  // First (stale) request resolves ok later -> must NOT clear video B's error banner
  resolvers[0].resolve({
    ok: true,
    status: 200,
    async blob() {
      return {};
    },
  });
  await p1;
  assert.equal(
    getById("error-text").textContent,
    "Corrupt video B",
    "Stale preview response must not clear active error banner"
  );
  assert.equal(getById("error-banner").hidden, false);

  // Clearing selection must increment frameToken
  const tokenBefore = exports.state.frameToken;
  exports.selectVideoByKey("");
  assert.equal(
    exports.state.frameToken,
    tokenBefore + 1,
    "selectVideoByKey('') must increment frameToken to invalidate in-flight loads"
  );
});

// Bug 5: btn-run double-click fires duplicate POST /api/jobs & invalid config values sent unvalidated
test("Bug 5: btn-run prevents duplicate submission, validates config inputs, and avoids NaNs summary", async () => {
  let postJobCalls = 0;
  let resolvePost;
  const mockFetch = (url, opts) => {
    if (url === "/api/health") {
      return Promise.resolve({ ok: true, status: 200, async json() { return { status: "ok", cuda_available: false }; } });
    }
    if (url === "/api/videos") {
      return Promise.resolve({ ok: true, status: 200, async json() { return { videos: [] }; } });
    }
    if (url === "/api/jobs" && opts?.method === "POST") {
      postJobCalls++;
      return new Promise((resolve) => {
        resolvePost = () =>
          resolve({ ok: true, status: 200, async json() { return { job_id: "job-1" }; } });
      });
    }
    if (url === "/api/jobs") {
      return Promise.resolve({ ok: true, status: 200, async json() { return { busy: false, jobs: [] }; } });
    }
    return Promise.resolve({ ok: true, status: 200, async json() { return {}; } });
  };

  const { exports, getById } = loadAppInSandbox({ fetch: mockFetch });
  await new Promise((r) => setTimeout(r, 10));

  exports.state.selectedVideo = { video_key: "demo/sample.mp4" };
  exports.state.polygon = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]];

  // Invalid config checks: start_sec < 0, duration_sec < 1, conf out of range, NaN
  getById("opt-start").value = "-5";
  await getById("btn-run").onclick();
  assert.equal(postJobCalls, 0, "Negative start_sec must be rejected before POST");
  assert.equal(getById("error-banner").hidden, false);

  getById("opt-start").value = "abc";
  exports.updateConfigSummary();
  assert.doesNotMatch(
    getById("config-summary-pill").textContent,
    /NaN/,
    "updateConfigSummary must not render NaNs"
  );

  getById("opt-start").value = "0";
  getById("opt-duration").value = "0";
  await getById("btn-run").onclick();
  assert.equal(postJobCalls, 0, "duration_sec < 1 must be rejected before POST");

  getById("opt-duration").value = "15";
  getById("opt-conf").value = "1.5";
  await getById("btn-run").onclick();
  assert.equal(postJobCalls, 0, "conf > 0.9 must be rejected before POST");

  // Valid double-click must only fire one POST /api/jobs and disable btn-run while submitting
  getById("opt-conf").value = "0.25";
  const firstClick = getById("btn-run").onclick();
  assert.equal(getById("btn-run").disabled, true, "btn-run must disable immediately while submitting");
  const secondClick = getById("btn-run").onclick();
  assert.equal(postJobCalls, 1, "Double-clicking btn-run must not send duplicate POST /api/jobs");

  resolvePost();
  await Promise.all([firstClick, secondClick]);
  assert.equal(exports.state.submitting, false);
});

// Bug 7: ROI toolbar buttons remain enabled and mutate polygon while busy
test("Bug 7: ROI toolbar buttons disable and ignore clicks while busy or no video selected", () => {
  const { exports, getById } = loadAppInSandbox();
  exports.state.selectedVideo = { video_key: "demo/sample.mp4" };
  exports.state.polygon = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]];
  exports.state.busy = true;
  exports.updateRunControls();

  const roiButtons = ["btn-roi-undo", "btn-roi-clear", "btn-roi-preset", "btn-roi-full"];
  for (const id of roiButtons) {
    assert.equal(getById(id).disabled, true, `${id} must be disabled while busy`);
  }

  // Clicking while busy must not mutate state.polygon
  getById("btn-roi-undo").onclick();
  getById("btn-roi-clear").onclick();
  getById("btn-roi-preset").onclick();
  getById("btn-roi-full").onclick();
  assert.deepEqual(exports.state.polygon, [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]]);
});

// Bug 8: Zero-sized bounding rect causes NaN / TypeError in chartIndexAtEvent and canvasPoint
test("Bug 8: chartIndexAtEvent and canvasPoint guard against zero width/height bounding rects", () => {
  const { exports, getById } = loadAppInSandbox();
  exports.state.chartTimeline = [
    { second: 0, mean_occupancy_pct: 10, mean_in_roi: 1, unique_total: 1 },
    { second: 1, mean_occupancy_pct: 20, mean_in_roi: 2, unique_total: 2 },
  ];

  const chartCanvas = getById("density-chart");
  chartCanvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 0, height: 0 });
  assert.equal(exports.chartIndexAtEvent({ clientX: 50, clientY: 50 }), -1);
  assert.doesNotThrow(() => {
    chartCanvas.dispatchEvent("mousemove", { clientX: 50, clientY: 50 });
    chartCanvas.dispatchEvent("click", { clientX: 50, clientY: 50 });
  });

  const roiCanvas = getById("roi-canvas");
  roiCanvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 0, height: 0 });
  const pt = exports.canvasPoint({ clientX: 50, clientY: 50 });
  assert.deepEqual(Array.from(pt), [0, 0]);
  assert.equal(Number.isNaN(pt[0]), false);
  assert.equal(Number.isNaN(pt[1]), false);
});

// HIGH-3: handleFileUpload hangs on onabort/ontimeout & treats status === 0 / non-2xx as success
test("HIGH-3: handleFileUpload rejects onabort, ontimeout, and status 0 without hanging", async () => {
  for (const scenario of [
    {
      name: "onabort",
      trigger: (xhr) => xhr.onabort?.(),
      expectedMsg: "Upload cancelled.",
    },
    {
      name: "ontimeout",
      trigger: (xhr) => xhr.ontimeout?.(),
      expectedMsg: "Upload timed out.",
    },
    {
      name: "status 0",
      status: 0,
      responseText: "",
      trigger: (xhr) => xhr.onload?.(),
      expectedMsg: /HTTP 0/,
    },
  ]) {
    class MockXHR {
      constructor() {
        this.upload = {};
        this.status = scenario.status ?? 0;
        this.responseText = scenario.responseText ?? "";
      }
      open() {}
      setRequestHeader() {}
      send() {
        queueMicrotask(() => scenario.trigger(this));
      }
    }

    const { exports, getById } = loadAppInSandbox({ XMLHttpRequest: MockXHR });
    getById("video-upload").value = "C:\\fakepath\\sample.mp4";

    const outcome = await Promise.race([
      exports.handleFileUpload({ name: "sample.mp4" }).then(() => "settled"),
      new Promise((resolve) => setTimeout(() => resolve("timeout"), 80)),
    ]);

    assert.equal(outcome, "settled", `${scenario.name} must settle instead of hanging`);
    assert.equal(getById("upload-progress").hidden, true, `${scenario.name} must hide progress`);
    assert.equal(getById("video-upload").value, "", `${scenario.name} must clear file input`);
    assert.equal(getById("error-banner").hidden, false, `${scenario.name} must show error banner`);
    if (scenario.expectedMsg instanceof RegExp) {
      assert.match(getById("error-text").textContent, scenario.expectedMsg);
    } else {
      assert.equal(getById("error-text").textContent, scenario.expectedMsg);
    }
  }
});

// MEDIUM-10: refreshJobs timer leaks, transient error wiping unrelated errors, busy=true polling, undismissable failed banner
test("MEDIUM-10: refreshJobs clears pollTimer, preserves unrelated errors, polls while busy, and respects dismissed terminal error", async () => {
  let jobsResponse = { busy: false, jobs: [] };
  let failNext = false;
  const mockFetch = async (url) => {
    if (url === "/api/health") {
      return { ok: true, status: 200, async json() { return { status: "ok", cuda_available: false }; } };
    }
    if (url === "/api/videos") {
      return { ok: true, status: 200, async json() { return { videos: [] }; } };
    }
    if (url === "/api/jobs") {
      if (failNext) {
        failNext = false;
        throw new Error("network blip");
      }
      return { ok: true, status: 200, async json() { return jobsResponse; } };
    }
    return { ok: true, status: 200, async json() { return {}; } };
  };

  const { exports, getById, scheduledTimers } = loadAppInSandbox({ fetch: mockFetch });
  await new Promise((r) => setTimeout(r, 10));

  // (a) Completing/cancelling via direct refreshJobs() clears active state.pollTimer
  jobsResponse = { busy: true, jobs: [{ job_id: "j1", status: "running", video_name: "a.mp4", processed_frames: 1, estimated_frames: 10, percent: 10 }] };
  await exports.refreshJobs();
  const activeTimerEntry = scheduledTimers[scheduledTimers.length - 1];
  assert.ok(activeTimerEntry && !activeTimerEntry.cleared, "Expected active pollTimer while running");

  jobsResponse = { busy: false, jobs: [{ job_id: "j1", status: "cancelled", video_name: "a.mp4", error: "Cancelled" }] };
  await exports.refreshJobs();
  assert.equal(activeTimerEntry.cleared, true, "refreshJobs must clear active pollTimer when job ends");
  assert.equal(exports.state.pollTimer, null, "state.pollTimer must be reset to null when not polling");

  // (b) Unrelated error banner set before poll recovery is NOT wiped
  exports.state.busy = true;
  exports.state.activeJobId = "j2";
  failNext = true;
  await exports.refreshJobs();
  assert.match(getById("error-text").textContent, /Connection interrupted/);
  exports.showError("Unrelated upload failure");
  jobsResponse = { busy: false, jobs: [] };
  await exports.refreshJobs();
  assert.equal(getById("error-text").textContent, "Unrelated upload failure");
  assert.equal(getById("error-banner").hidden, false);

  // (c) busy=true with no running/queued job keeps polling scheduled
  const timersBeforeBusy = scheduledTimers.length;
  jobsResponse = { busy: true, jobs: [] };
  await exports.refreshJobs();
  assert.equal(scheduledTimers.length, timersBeforeBusy + 1, "Must keep polling when busy=true even with no running job");
  assert.equal(scheduledTimers[scheduledTimers.length - 1].ms, 600);

  // (d) Dismissing a failed-job error banner prevents it from popping back up on next refreshJobs()
  exports.state.viewingJobId = "jf";
  jobsResponse = { busy: false, jobs: [{ job_id: "jf", status: "failed", video_name: "bad.mp4", error: "Decoder crash" }] };
  await exports.refreshJobs();
  assert.equal(getById("error-text").textContent, "Decoder crash");
  assert.equal(getById("error-banner").hidden, false);

  getById("error-close").onclick();
  assert.equal(getById("error-banner").hidden, true);
  await exports.refreshJobs();
  assert.equal(getById("error-banner").hidden, true, "Dismissed failed-job banner must not reappear for same (job_id, status)");
});

// MEDIUM-11: queued jobs render with .tag-run, QUEUED, and meta "Queued"
test("MEDIUM-11: renderHistory styles queued jobs with .tag-run, QUEUED, and Queued meta", () => {
  const { exports, getById } = loadAppInSandbox();
  exports.renderHistory([{ job_id: "q1", status: "queued", video_name: "a.mp4" }]);
  const list = getById("history-list");
  assert.equal(list.children.length, 1);
  const btn = list.children[0].children[0];
  const left = btn.children[0];
  const meta = left.children[1];
  const tag = btn.children[1];
  assert.equal(meta.textContent, "Queued");
  assert.equal(tag.textContent, "QUEUED");
  assert.match(tag.className, /\btag-run\b/);
  assert.doesNotMatch(tag.className, /\btag-err\b/);
});

// MEDIUM-12: Stale #video-select.value in refreshVideos(missing) and selectVideoByKey("")
test("MEDIUM-12: selectVideoByKey('') clears #video-select.value and refreshVideos(missing) falls back to option 0", async () => {
  const mockFetch = async (url) => {
    if (url === "/api/health") {
      return { ok: true, status: 200, async json() { return { status: "ok", cuda_available: false }; } };
    }
    if (url === "/api/videos") {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            videos: [
              { video_key: "demo/first.mp4", name: "first.mp4", source: "demo", width: 640, height: 360, fps: 30, duration_sec: 12, size_mb: 1.5 },
              { video_key: "demo/second.mp4", name: "second.mp4", source: "demo", width: 640, height: 360, fps: 30, duration_sec: 12, size_mb: 1.5 },
            ],
          };
        },
      };
    }
    if (url === "/api/jobs") {
      return { ok: true, status: 200, async json() { return { busy: false, jobs: [] }; } };
    }
    return { ok: true, status: 200, async blob() { return {}; } };
  };

  const { exports, getById } = loadAppInSandbox({ fetch: mockFetch });
  await new Promise((r) => setTimeout(r, 10));

  getById("video-select").value = "demo/second.mp4";
  exports.selectVideoByKey("");
  assert.equal(exports.state.selectedVideo, null);
  assert.equal(getById("video-select").value, "");

  await exports.refreshVideos("missing/key.mp4");
  assert.equal(exports.state.selectedVideo?.video_key, "demo/first.mp4");
  assert.equal(getById("video-select").value, "demo/first.mp4");
});

// MEDIUM-13: #roi-canvas resizes to match natural video aspect ratio (capped at width 960)
test("MEDIUM-13: loadPreviewFrame resizes #roi-canvas to natural aspect ratio and caps width at 960", async () => {
  let nextDims = { w: 360, h: 640 };
  class SizedImage {
    constructor() {
      this.naturalWidth = nextDims.w;
      this.naturalHeight = nextDims.h;
    }
    async decode() {}
  }

  const { exports, getById } = loadAppInSandbox({ Image: SizedImage });
  await new Promise((r) => setTimeout(r, 10));
  exports.state.selectedVideo = { video_key: "demo/portrait.mp4" };

  nextDims = { w: 360, h: 640 };
  await exports.loadPreviewFrame();
  assert.equal(getById("roi-canvas").width, 360);
  assert.equal(getById("roi-canvas").height, 640);

  nextDims = { w: 1920, h: 1080 };
  await exports.loadPreviewFrame();
  assert.equal(getById("roi-canvas").width, 960);
  assert.equal(getById("roi-canvas").height, 540);
});

// MEDIUM-14 & LOW-10, LOW-11, LOW-12, LOW-16
test("MEDIUM-14: btn-run aligns conf (0.05-0.95), duration (>0..7200), and polygon (<=64) validation", async () => {
  let postJobCalls = 0;
  const mockFetch = async (url, opts) => {
    if (url === "/api/health") {
      return { ok: true, status: 200, async json() { return { status: "ok", cuda_available: false }; } };
    }
    if (url === "/api/videos") {
      return { ok: true, status: 200, async json() { return { videos: [] }; } };
    }
    if (url === "/api/jobs" && opts?.method === "POST") {
      postJobCalls++;
      return { ok: true, status: 200, async json() { return { job_id: `job-${postJobCalls}` }; } };
    }
    if (url === "/api/jobs") {
      return { ok: true, status: 200, async json() { return { busy: false, jobs: [] }; } };
    }
    return { ok: true, status: 200, async json() { return {}; } };
  };

  const { exports, getById } = loadAppInSandbox({ fetch: mockFetch });
  await new Promise((r) => setTimeout(r, 10));
  exports.state.selectedVideo = { video_key: "demo/sample.mp4" };
  exports.state.polygon = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]];

  // Boundary rejects
  getById("opt-conf").value = "0.04";
  await getById("btn-run").onclick();
  assert.equal(postJobCalls, 0);

  getById("opt-conf").value = "0.96";
  await getById("btn-run").onclick();
  assert.equal(postJobCalls, 0);

  getById("opt-conf").value = "0.05";
  getById("opt-duration").value = "7201";
  await getById("btn-run").onclick();
  assert.equal(postJobCalls, 0);

  // >64 vertices rejected on btn-run and click
  getById("opt-duration").value = "0.5";
  exports.state.polygon = Array.from({ length: 64 }, (_, i) => [i / 100, (i % 10) / 100]);
  getById("roi-canvas").dispatchEvent("click", { clientX: 800, clientY: 500 });
  assert.equal(exports.state.polygon.length, 64, "roi-canvas click must cap polygon at 64 vertices");
  assert.equal(getById("error-text").textContent, "ROI polygon cannot exceed 64 vertices.");

  exports.state.polygon.push([0.8, 0.8]);
  await getById("btn-run").onclick();
  assert.equal(postJobCalls, 0, "btn-run must reject polygon with >64 vertices");
  assert.equal(getById("error-text").textContent, "ROI polygon cannot exceed 64 vertices.");

  // Valid boundary values accepted
  exports.state.polygon = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]];
  getById("opt-conf").value = "0.95";
  getById("opt-duration").value = "0.5";
  await getById("btn-run").onclick();
  assert.equal(postJobCalls, 1, "conf=0.95 and duration=0.5 must be accepted");
});

test("LOW-10: updateConfigSummary renders -- for negative/NaN start and invalid/non-positive duration", () => {
  const { exports, getById } = loadAppInSandbox();
  getById("opt-start").value = "-2";
  getById("opt-duration").value = "0";
  exports.updateConfigSummary();
  assert.equal(getById("config-summary-pill").textContent, "-- · -- · Native FPS · 960px");

  getById("opt-start").value = "abc";
  getById("opt-duration").value = "-5";
  exports.updateConfigSummary();
  assert.equal(getById("config-summary-pill").textContent, "-- · -- · Native FPS · 960px");

  getById("opt-start").value = "3";
  getById("opt-duration").value = "xyz";
  exports.updateConfigSummary();
  assert.equal(getById("config-summary-pill").textContent, "3s · -- · Native FPS · 960px");
});

test("LOW-11: drawDensityChart draws a circle marker and omits duplicate right timestamp for 1-point timeline", () => {
  const arcs = [];
  const texts = [];
  const spyCtx = {
    clearRect() {},
    fillRect() {},
    drawImage() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    closePath() {},
    fill() {},
    stroke() {},
    arc(...args) { arcs.push(args); },
    fillText(...args) { texts.push(args); },
    setLineDash() {},
    createLinearGradient() { return { addColorStop() {} }; },
  };
  const { exports } = loadAppInSandbox({ chartCtx: spyCtx });
  exports.state.chartTimeline = [
    { second: 5, mean_occupancy_pct: 25, mean_in_roi: 3, unique_total: 4 },
  ];
  exports.drawDensityChart();
  assert.equal(arcs.length, 1, "Expected 1 circle marker for single-point timeline");
  const clockLabels = texts.map((t) => t[0]).filter((txt) => /^\d{2}:\d{2}\.\d$/.test(txt));
  assert.deepEqual(clockLabels, ["00:05.0"], "Expected only one x-axis timestamp for single-point timeline");
});

test("LOW-16: selectVideoByKey computes short-clip maxSec and disables scrub buttons when maxSec === 0 or !video", () => {
  const { exports, getById } = loadAppInSandbox();
  exports.state.videos = [
    { video_key: "demo/tiny.mp4", name: "tiny.mp4", source: "demo", width: 640, height: 360, fps: 30, duration_sec: 0.1, size_mb: 0.1 },
    { video_key: "demo/short.mp4", name: "short.mp4", source: "demo", width: 640, height: 360, fps: 30, duration_sec: 0.4, size_mb: 0.2 },
  ];

  exports.selectVideoByKey("demo/tiny.mp4");
  assert.equal(getById("frame-second").max, "0");
  assert.equal(getById("btn-scrub-back").disabled, true);
  assert.equal(getById("btn-scrub-fwd").disabled, true);

  exports.selectVideoByKey("demo/short.mp4");
  assert.equal(getById("frame-second").max, "0.3");
  assert.equal(getById("btn-scrub-back").disabled, false);
  assert.equal(getById("btn-scrub-fwd").disabled, false);

  exports.selectVideoByKey("");
  assert.equal(getById("btn-scrub-back").disabled, true);
  assert.equal(getById("btn-scrub-fwd").disabled, true);
});
