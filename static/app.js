"use strict";

const $ = (id) => document.getElementById(id);

const CLASS_META = [
  { key: "motorcycle", label: "Xe máy", color: "#ffc107" },
  { key: "car", label: "Xe hơi", color: "#29b6f6" },
  { key: "truck", label: "Xe tải", color: "#ff5252" },
  { key: "bus", label: "Xe buýt", color: "#ce93d8" },
  { key: "bicycle", label: "Xe đạp", color: "#66bb6a" },
];

const LANE_PRESET_ROI = [
  [0.21, 0.34],
  [0.72, 0.35],
  [0.90, 0.98],
  [0.04, 0.98],
  [0.04, 0.47],
];

const state = {
  videos: [],
  selectedVideo: null,
  polygon: [],
  image: null,
  frameToken: 0,
  drag: null,
  skipClick: false,
  hoverVertex: -1,
  activeJobId: null,
  viewingJobId: null,
  viewingJob: null,
  busy: false,
  pollTimer: null,
  chartTimeline: [],
  chartHoverIdx: -1,
  layoutMode: "split",
};

const LAYOUT_MODES = ["split", "calibrate", "monitor"];

function setWorkspaceLayout(mode) {
  const next = LAYOUT_MODES.includes(mode) ? mode : "split";
  state.layoutMode = next;
  const workspace = $("main-workspace");
  if (workspace) workspace.setAttribute("data-layout", next);
  const radios = Array.from(document.querySelectorAll('[role="radio"][data-layout]'));
  radios.forEach((btn) => {
    const active = btn.getAttribute("data-layout") === next;
    btn.setAttribute("aria-checked", active ? "true" : "false");
  });
}

function initLayoutSegmentedControl() {
  const radios = Array.from(document.querySelectorAll('[role="radio"][data-layout]'));
  radios.forEach((btn, idx) => {
    btn.addEventListener("click", () => {
      setWorkspaceLayout(btn.getAttribute("data-layout"));
    });
    btn.addEventListener("keydown", (ev) => {
      if (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft") return;
      ev.preventDefault();
      const delta = ev.key === "ArrowRight" ? 1 : -1;
      const target = radios[(idx + delta + radios.length) % radios.length];
      if (!target) return;
      setWorkspaceLayout(target.getAttribute("data-layout"));
      if (typeof target.focus === "function") target.focus();
    });
  });
}

initLayoutSegmentedControl();

const roiCanvas = $("roi-canvas");
const roiCtx = roiCanvas.getContext("2d");
const chartCanvas = $("density-chart");
const chartCtx = chartCanvas.getContext("2d");

function formatClock(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const mins = Math.floor(s / 60);
  const rem = s - mins * 60;
  return `${String(mins).padStart(2, "0")}:${rem.toFixed(1).padStart(4, "0")}`;
}

function showError(msg) {
  const banner = $("error-banner");
  $("error-text").textContent = msg || "";
  banner.hidden = !msg;
}

$("error-close").onclick = () => showError("");

async function api(url, options) {
  const res = await fetch(url, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : `Lỗi HTTP ${res.status}`);
  }
  return data;
}

function updateStepper() {
  const hasVideo = Boolean(state.selectedVideo);
  const hasRoi = state.polygon.length >= 3;
  const hasResult = Boolean(state.viewingJob && state.viewingJob.status === "complete");

  const setChip = (id, mode) => {
    const el = $(id);
    el.classList.remove("active", "done");
    if (mode) el.classList.add(mode);
  };

  setChip("step-1", hasVideo ? "done" : "active");
  setChip("step-2", hasRoi ? "done" : hasVideo ? "active" : "");
  setChip("step-3", hasResult ? "done" : state.busy || hasRoi ? "active" : "");
}

function updateConfigSummary() {
  const start = Number($("opt-start").value || 0);
  const dur = $("opt-duration").value.trim();
  const fps = $("opt-fps").value;
  const width = $("opt-width").value;
  $("config-summary-pill").textContent =
    `${start}s · ${dur ? dur + "s" : "hết video"} · ${fps ? fps + " FPS" : "FPS gốc"} · ${width}px`;
}

function updateRunControls() {
  const ready = Boolean(state.selectedVideo && state.polygon.length >= 3 && !state.busy);
  $("btn-run").disabled = !ready;
  $("btn-cancel").disabled = !state.busy || !state.activeJobId;
  $("roi-vertex-badge").textContent = `${state.polygon.length} đỉnh`;
  $("roi-hint").textContent =
    state.polygon.length < 3
      ? `Đã đặt ${state.polygon.length}/3 đỉnh — click thêm lên mặt đường.`
      : `Vùng ROI sẵn sàng (${state.polygon.length} đỉnh). Kéo đỉnh để chỉnh.`;
  updateStepper();
}

function drawRoiCanvas() {
  const w = roiCanvas.width;
  const h = roiCanvas.height;
  roiCtx.clearRect(0, 0, w, h);

  if (state.image) {
    roiCtx.drawImage(state.image, 0, 0, w, h);
  } else {
    roiCtx.fillStyle = "#04070d";
    roiCtx.fillRect(0, 0, w, h);
  }

  // Subtle corner reticles for operations monitor feel.
  roiCtx.strokeStyle = "rgba(148, 163, 184, 0.28)";
  roiCtx.lineWidth = 1.5;
  const m = 14, len = 18;
  [
    [m, m + len, m, m, m + len, m],
    [w - m - len, m, w - m, m, w - m, m + len],
    [m, h - m - len, m, h - m, m + len, h - m],
    [w - m - len, h - m, w - m, h - m, w - m, h - m - len],
  ].forEach(([x1, y1, x2, y2, x3, y3]) => {
    roiCtx.beginPath();
    roiCtx.moveTo(x1, y1);
    roiCtx.lineTo(x2, y2);
    roiCtx.lineTo(x3, y3);
    roiCtx.stroke();
  });

  const pts = state.polygon;
  if (!pts.length) return;

  roiCtx.beginPath();
  pts.forEach(([x, y], i) => (i ? roiCtx.lineTo(x * w, y * h) : roiCtx.moveTo(x * w, y * h)));
  if (pts.length >= 3) {
    roiCtx.closePath();
    roiCtx.fillStyle = "rgba(0, 230, 170, 0.22)";
    roiCtx.fill();
  }
  roiCtx.strokeStyle = "#00e6aa";
  roiCtx.lineWidth = 2.8;
  roiCtx.stroke();

  pts.forEach(([x, y], i) => {
    const px = x * w;
    const py = y * h;
    const active = i === state.hoverVertex || (state.drag && state.drag.index === i);
    const r = active ? 9 : 7;

    roiCtx.beginPath();
    roiCtx.arc(px, py, r, 0, Math.PI * 2);
    roiCtx.fillStyle = active ? "#38bdf8" : i === 0 ? "#f59e0b" : "#f8fafc";
    roiCtx.fill();
    roiCtx.strokeStyle = "#040a14";
    roiCtx.lineWidth = 2;
    roiCtx.stroke();

    roiCtx.fillStyle = "#040a14";
    roiCtx.font = "700 10px Consolas, monospace";
    roiCtx.textAlign = "center";
    roiCtx.textBaseline = "middle";
    roiCtx.fillText(String(i + 1), px, py + 0.5);
  });
  roiCtx.textAlign = "start";
  roiCtx.textBaseline = "alphabetic";
}

async function loadPreviewFrame() {
  const video = state.selectedVideo;
  if (!video) return;
  const sec = Number($("frame-second").value || 0);
  $("frame-second-val").textContent = formatClock(sec);
  const token = ++state.frameToken;
  const url = `/api/videos/${video.video_key}/frame?second=${encodeURIComponent(sec)}`;
  const res = await fetch(url);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showError(err.detail || "Không thể trích ảnh xem trước từ video này.");
    return;
  }
  showError("");
  const blobUrl = URL.createObjectURL(await res.blob());
  try {
    const img = new Image();
    img.src = blobUrl;
    await img.decode();
    if (token === state.frameToken) {
      state.image = img;
      drawRoiCanvas();
    }
  } finally {
    URL.revokeObjectURL(blobUrl);
  }
}

function renderVideoMeta(video) {
  const strip = $("video-meta");
  strip.replaceChildren();
  if (!video) {
    const s = document.createElement("span");
    s.className = "meta-placeholder";
    s.textContent = "Chưa có video. Hãy tải video lên hoặc kiểm tra thư mục Demo_Data.";
    strip.append(s);
    return;
  }

  const addChip = (label, val, extraClass = "") => {
    const chip = document.createElement("span");
    chip.className = `meta-chip ${extraClass}`.trim();
    if (label) {
      chip.append(document.createTextNode(label + " "));
    }
    if (val) {
      const strong = document.createElement("strong");
      strong.textContent = val;
      chip.append(strong);
    }
    strip.append(chip);
  };

  addChip(
    video.source === "demo" ? "DEMO READ-ONLY" : "UPLOADED",
    "",
    video.source === "demo" ? "badge-ro" : "badge-up"
  );
  addChip("Khung hình", `${video.width}×${video.height}`);
  addChip("FPS", `${video.fps}`);
  addChip("Thời lượng", formatClock(video.duration_sec));
  addChip("Dung lượng", `${video.size_mb} MB`);
}

function selectVideoByKey(key) {
  const video = state.videos.find((v) => v.video_key === key) || null;
  state.selectedVideo = video;
  renderVideoMeta(video);
  if (!video) {
    state.image = null;
    drawRoiCanvas();
    updateRunControls();
    return;
  }
  $("video-select").value = video.video_key;
  const maxSec = Math.max(0, Math.floor(video.duration_sec - 0.5));
  $("frame-second").max = String(maxSec);
  $("frame-second").value = String(Math.min(5, maxSec));
  $("opt-start").max = String(maxSec);

  if (!state.polygon.length) {
    state.polygon = LANE_PRESET_ROI.map(([x, y]) => [x, y]);
  }
  updateRunControls();
  loadPreviewFrame().catch((err) => showError(err.message));
}

function canvasPoint(ev) {
  const rect = roiCanvas.getBoundingClientRect();
  return [
    Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width)),
    Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height)),
  ];
}

function findNearVertex(pt, radiusPx, excludeIdx = -1) {
  const rect = roiCanvas.getBoundingClientRect();
  return state.polygon.findIndex(
    ([x, y], i) =>
      i !== excludeIdx &&
      Math.hypot((x - pt[0]) * rect.width, (y - pt[1]) * rect.height) < radiusPx
  );
}

roiCanvas.addEventListener("pointerdown", (ev) => {
  if (state.busy || ev.button !== 0 || !state.selectedVideo) return;
  state.skipClick = false;
  const pt = canvasPoint(ev);
  const idx = findNearVertex(pt, 14);
  if (idx < 0) return;
  state.drag = { index: idx, original: [...state.polygon[idx]], pointerId: ev.pointerId };
  roiCanvas.setPointerCapture(ev.pointerId);
  roiCanvas.style.cursor = "grabbing";
  ev.preventDefault();
});

roiCanvas.addEventListener("pointermove", (ev) => {
  const pt = canvasPoint(ev);
  $("cursor-coords").textContent = `X: ${pt[0].toFixed(2)} · Y: ${pt[1].toFixed(2)}`;
  if (state.drag && ev.pointerId === state.drag.pointerId) {
    state.polygon[state.drag.index] = pt;
    drawRoiCanvas();
    return;
  }
  const idx = findNearVertex(pt, 14);
  if (idx !== state.hoverVertex) {
    state.hoverVertex = idx;
    drawRoiCanvas();
  }
  roiCanvas.style.cursor = idx >= 0 ? "grab" : "crosshair";
});

roiCanvas.addEventListener("pointerleave", () => {
  $("cursor-coords").textContent = "X: — · Y: —";
  if (state.hoverVertex !== -1) {
    state.hoverVertex = -1;
    drawRoiCanvas();
  }
});

function finishDrag(ev) {
  if (!state.drag || ev.pointerId !== state.drag.pointerId) return;
  const drag = state.drag;
  state.drag = null;
  if (
    ev.type !== "pointerup" ||
    findNearVertex(state.polygon[drag.index], 8, drag.index) >= 0
  ) {
    state.polygon[drag.index] = drag.original;
  }
  state.skipClick = true;
  roiCanvas.style.cursor = "crosshair";
  if (roiCanvas.hasPointerCapture(ev.pointerId)) roiCanvas.releasePointerCapture(ev.pointerId);
  drawRoiCanvas();
  updateRunControls();
}

roiCanvas.addEventListener("pointerup", finishDrag);
roiCanvas.addEventListener("pointercancel", finishDrag);

roiCanvas.addEventListener("click", (ev) => {
  if (state.skipClick) {
    state.skipClick = false;
    return;
  }
  if (state.busy || !state.selectedVideo) return;
  const pt = canvasPoint(ev);
  if (findNearVertex(pt, 10) >= 0) return;
  state.polygon.push(pt);
  drawRoiCanvas();
  updateRunControls();
});

// Keyboard shortcuts for fast ROI calibration when not typing in an input.
document.addEventListener("keydown", (ev) => {
  const tag = document.activeElement?.tagName;
  if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || state.busy) return;
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") {
    ev.preventDefault();
    state.polygon.pop();
    drawRoiCanvas();
    updateRunControls();
  } else if (ev.key === "Delete" && state.polygon.length) {
    state.polygon = [];
    drawRoiCanvas();
    updateRunControls();
  }
});

$("btn-roi-undo").onclick = () => {
  state.polygon.pop();
  drawRoiCanvas();
  updateRunControls();
};
$("btn-roi-clear").onclick = () => {
  state.polygon = [];
  drawRoiCanvas();
  updateRunControls();
};
$("btn-roi-preset").onclick = () => {
  state.polygon = LANE_PRESET_ROI.map(([x, y]) => [x, y]);
  drawRoiCanvas();
  updateRunControls();
};
$("btn-roi-full").onclick = () => {
  state.polygon = [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]];
  drawRoiCanvas();
  updateRunControls();
};

function scrubBy(deltaSec) {
  const slider = $("frame-second");
  const max = Number(slider.max || 0);
  const next = Math.max(0, Math.min(max, Number(slider.value || 0) + deltaSec));
  slider.value = String(next);
  loadPreviewFrame().catch((err) => showError(err.message));
}
$("btn-scrub-back").onclick = () => scrubBy(-5);
$("btn-scrub-fwd").onclick = () => scrubBy(5);

$("frame-second").oninput = () => {
  $("frame-second-val").textContent = formatClock($("frame-second").value);
};
$("frame-second").onchange = () => loadPreviewFrame().catch((err) => showError(err.message));
$("video-select").onchange = () => selectVideoByKey($("video-select").value);

["opt-start", "opt-duration", "opt-fps", "opt-width"].forEach((id) => {
  $(id).addEventListener("input", updateConfigSummary);
  $(id).addEventListener("change", updateConfigSummary);
});

// Upload via file input or drag-and-drop onto source bar.
async function handleFileUpload(file) {
  if (!file) return;
  showError("");
  const bar = $("upload-progress");
  bar.hidden = false;
  bar.value = 0;
  try {
    const uploaded = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/videos/upload?filename=${encodeURIComponent(file.name)}`);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) bar.value = (e.loaded / e.total) * 100;
      };
      xhr.onerror = () => reject(new Error("Upload bị gián đoạn."));
      xhr.onload = () => {
        const data = JSON.parse(xhr.responseText || "{}");
        if (xhr.status >= 400) reject(new Error(data.detail || "Upload thất bại."));
        else resolve(data);
      };
      xhr.send(file);
    });
    await refreshVideos(uploaded.video_key);
  } catch (err) {
    showError(err.message);
  } finally {
    bar.hidden = true;
    $("video-upload").value = "";
  }
}

$("video-upload").onchange = () => handleFileUpload($("video-upload").files[0]);

const dropzone = $("upload-dropzone");
["dragenter", "dragover"].forEach((evName) => {
  dropzone.addEventListener(evName, (ev) => {
    ev.preventDefault();
    dropzone.classList.add("dragover");
  });
});
["dragleave", "drop"].forEach((evName) => {
  dropzone.addEventListener(evName, (ev) => {
    ev.preventDefault();
    dropzone.classList.remove("dragover");
  });
});
dropzone.addEventListener("drop", (ev) => {
  const file = ev.dataTransfer?.files?.[0];
  if (file) handleFileUpload(file);
});

// Interactive Density Area + Bar Chart with Hover Tooltip & Click-to-Seek.
const CHART_PAD = { l: 42, r: 14, t: 16, b: 26 };

function drawDensityChart() {
  const timeline = state.chartTimeline;
  const w = chartCanvas.width;
  const h = chartCanvas.height;
  chartCtx.clearRect(0, 0, w, h);

  if (!timeline || !timeline.length) {
    chartCtx.fillStyle = "#64748b";
    chartCtx.font = "13px Segoe UI, sans-serif";
    chartCtx.fillText("Chưa có dữ liệu mật độ theo thời gian.", 16, h / 2);
    return;
  }

  const plotW = w - CHART_PAD.l - CHART_PAD.r;
  const plotH = h - CHART_PAD.t - CHART_PAD.b;
  const maxVal = Math.max(30, Math.ceil(Math.max(...timeline.map((t) => t.mean_occupancy_pct)) / 10) * 10);

  // Horizontal grid lines.
  chartCtx.strokeStyle = "rgba(148, 163, 184, 0.12)";
  chartCtx.lineWidth = 1;
  [0, 0.5, 1].forEach((frac) => {
    const y = CHART_PAD.t + plotH * (1 - frac);
    chartCtx.beginPath();
    chartCtx.moveTo(CHART_PAD.l, y);
    chartCtx.lineTo(w - CHART_PAD.r, y);
    chartCtx.stroke();
    chartCtx.fillStyle = "#64748b";
    chartCtx.font = "11px Consolas, monospace";
    chartCtx.fillText(`${Math.round(maxVal * frac)}%`, 4, y + 4);
  });

  const stepX = timeline.length > 1 ? plotW / (timeline.length - 1) : plotW;
  const coords = timeline.map((pt, i) => ({
    x: CHART_PAD.l + (timeline.length > 1 ? i * stepX : plotW / 2),
    y: CHART_PAD.t + plotH - (pt.mean_occupancy_pct / maxVal) * plotH,
    pt,
  }));

  // Gradient area fill.
  const grad = chartCtx.createLinearGradient(0, CHART_PAD.t, 0, CHART_PAD.t + plotH);
  grad.addColorStop(0, "rgba(0, 230, 170, 0.34)");
  grad.addColorStop(1, "rgba(0, 230, 170, 0.02)");

  chartCtx.beginPath();
  chartCtx.moveTo(coords[0].x, CHART_PAD.t + plotH);
  coords.forEach((c) => chartCtx.lineTo(c.x, c.y));
  chartCtx.lineTo(coords[coords.length - 1].x, CHART_PAD.t + plotH);
  chartCtx.closePath();
  chartCtx.fillStyle = grad;
  chartCtx.fill();

  // Crisp line stroke.
  chartCtx.beginPath();
  coords.forEach((c, i) => (i ? chartCtx.lineTo(c.x, c.y) : chartCtx.moveTo(c.x, c.y)));
  chartCtx.strokeStyle = "#00e6aa";
  chartCtx.lineWidth = 2;
  chartCtx.stroke();

  // Hover crosshair & highlighted dot.
  if (state.chartHoverIdx >= 0 && state.chartHoverIdx < coords.length) {
    const active = coords[state.chartHoverIdx];
    const color =
      active.pt.mean_occupancy_pct < 20
        ? "#00e6aa"
        : active.pt.mean_occupancy_pct < 45
        ? "#f59e0b"
        : "#f43f5e";

    chartCtx.strokeStyle = "rgba(56, 189, 248, 0.55)";
    chartCtx.setLineDash([4, 3]);
    chartCtx.beginPath();
    chartCtx.moveTo(active.x, CHART_PAD.t);
    chartCtx.lineTo(active.x, CHART_PAD.t + plotH);
    chartCtx.stroke();
    chartCtx.setLineDash([]);

    chartCtx.beginPath();
    chartCtx.arc(active.x, active.y, 5, 0, Math.PI * 2);
    chartCtx.fillStyle = color;
    chartCtx.fill();
    chartCtx.strokeStyle = "#05080f";
    chartCtx.lineWidth = 2;
    chartCtx.stroke();
  }

  // X-axis start & end timestamps.
  chartCtx.fillStyle = "#94a3b8";
  chartCtx.font = "11px Consolas, monospace";
  chartCtx.fillText(formatClock(timeline[0].second), CHART_PAD.l, h - 7);
  const endLbl = formatClock(timeline[timeline.length - 1].second);
  chartCtx.fillText(endLbl, w - CHART_PAD.r - 48, h - 7);
}

function chartIndexAtEvent(ev) {
  const tl = state.chartTimeline;
  if (!tl.length) return -1;
  const rect = chartCanvas.getBoundingClientRect();
  const relX = ((ev.clientX - rect.left) / rect.width) * chartCanvas.width;
  const plotW = chartCanvas.width - CHART_PAD.l - CHART_PAD.r;
  const ratio = Math.max(0, Math.min(1, (relX - CHART_PAD.l) / plotW));
  return Math.round(ratio * (tl.length - 1));
}

chartCanvas.addEventListener("mousemove", (ev) => {
  const idx = chartIndexAtEvent(ev);
  if (idx < 0) return;
  state.chartHoverIdx = idx;
  drawDensityChart();

  const pt = state.chartTimeline[idx];
  const tip = $("chart-tooltip");
  tip.textContent =
    `${formatClock(pt.second)} · Mật độ ${pt.mean_occupancy_pct.toFixed(1)}% · ` +
    `TB ${pt.mean_in_roi.toFixed(1)} xe trong ROI · Đã qua ${pt.unique_total}`;
  tip.hidden = false;
});

chartCanvas.addEventListener("mouseleave", () => {
  state.chartHoverIdx = -1;
  $("chart-tooltip").hidden = true;
  drawDensityChart();
});

chartCanvas.addEventListener("click", (ev) => {
  const idx = chartIndexAtEvent(ev);
  if (idx < 0) return;
  const pt = state.chartTimeline[idx];
  const videoEl = $("result-video");
  const startSec = Number(state.viewingJob?.summary?.start_sec || 0);
  if (videoEl && Number.isFinite(videoEl.duration)) {
    videoEl.currentTime = Math.max(0, Math.min(videoEl.duration, pt.second - startSec));
  }
});

function renderJobResult(job) {
  if (!job || job.status !== "complete" || !job.summary) return;
  state.viewingJobId = job.job_id;
  state.viewingJob = job;

  $("result-empty").hidden = true;
  $("result-area").hidden = false;
  $("result-actions-top").hidden = false;

  const videoEl = $("result-video");
  const targetSrc = `/api/jobs/${encodeURIComponent(job.job_id)}/video`;
  if (!videoEl.src.endsWith(targetSrc)) {
    videoEl.src = targetSrc;
  }
  $("btn-download-mp4").href = `/api/jobs/${encodeURIComponent(job.job_id)}/download`;
  $("btn-download-json").href = `/api/jobs/${encodeURIComponent(job.job_id)}/summary`;

  const s = job.summary;
  $("result-subtitle").textContent = `${job.video_name} · ${s.frames_processed} frames · ${String(s.device || "").toUpperCase()}`;
  $("run-meta-bar").textContent =
    `Thời gian xử lý: ${s.elapsed_sec}s (${s.processing_fps} FPS) · Độ rộng: ${s.output_width}px · ROI: ${s.roi_polygon.length} đỉnh`;

  $("kpi-mean-occ").textContent = `${s.mean_occupancy_pct.toFixed(1)}%`;
  $("kpi-peak-occ").textContent = `${s.peak_occupancy_pct.toFixed(1)}%`;
  $("kpi-unique-total").textContent = String(s.unique_total);
  $("kpi-peak-in").textContent = String(s.peak_in_roi_total);

  const sev = $("kpi-severity-badge");
  sev.classList.remove("sev-low", "sev-mid", "sev-high");
  if (s.mean_occupancy_pct < 20) {
    sev.textContent = "Thông thoáng";
    sev.classList.add("sev-low");
  } else if (s.mean_occupancy_pct < 45) {
    sev.textContent = "Trung bình";
    sev.classList.add("sev-mid");
  } else {
    sev.textContent = "Đông đúc";
    sev.classList.add("sev-high");
  }

  const totalUnique = Math.max(1, s.unique_total);
  const grid = $("class-breakdown");
  grid.replaceChildren();
  CLASS_META.forEach((item) => {
    const count = Number(s.unique_counts?.[item.key] ?? 0);
    const pct = s.unique_total ? (count / totalUnique) * 100 : 0;

    const card = document.createElement("div");
    card.className = "class-card";

    const top = document.createElement("div");
    top.className = "class-top";
    const dot = document.createElement("span");
    dot.className = "class-dot";
    dot.style.background = item.color;
    const lbl = document.createElement("span");
    lbl.textContent = item.label;
    top.append(dot, lbl);

    const valRow = document.createElement("div");
    valRow.className = "class-val-row";
    const val = document.createElement("strong");
    val.textContent = String(count);
    const pctEl = document.createElement("span");
    pctEl.className = "class-pct";
    pctEl.textContent = `${pct.toFixed(0)}%`;
    valRow.append(val, pctEl);

    const bar = document.createElement("div");
    bar.className = "class-bar";
    const fill = document.createElement("div");
    fill.className = "class-bar-fill";
    fill.style.width = `${Math.min(100, pct)}%`;
    fill.style.background = item.color;
    bar.append(fill);

    card.append(top, valRow, bar);
    grid.append(card);
  });

  state.chartTimeline = s.timeline || [];
  state.chartHoverIdx = -1;
  drawDensityChart();
  updateStepper();
}

function renderJobProgress(job) {
  const box = $("job-progress-box");
  if (!job || (job.status !== "running" && job.status !== "queued")) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  $("job-status-text").textContent =
    `Đang xử lý ${job.video_name} (${job.processed_frames}/${job.estimated_frames} frames)`;
  $("job-percent-text").textContent = `${job.percent.toFixed(1)}%`;
  $("job-progress").value = job.percent;

  const grid = $("live-stats");
  grid.replaceChildren();
  const live = job.live;
  const cells = live
    ? [
        ["Mốc thời gian", formatClock(live.timestamp_sec)],
        ["Mật độ ROI", `${live.occupancy_pct.toFixed(1)}%`],
        ["Trong ROI", `${live.in_roi_total} xe`],
        ["Đã đi qua", `${live.unique_total} xe`],
      ]
    : [
        ["Trạng thái", "Nạp YOLOv8m"],
        ["Tracker", "ByteTrack"],
        ["ROI", `${job.roi_polygon?.length || 0} đỉnh`],
        ["Đầu ra", "H.264 MP4"],
      ];

  cells.forEach(([k, v]) => {
    const cell = document.createElement("div");
    cell.className = "live-cell";
    const s = document.createElement("span");
    s.textContent = k;
    const st = document.createElement("strong");
    st.textContent = v;
    cell.append(s, st);
    grid.append(cell);
  });
}

function renderHistory(jobs) {
  const list = $("history-list");
  list.replaceChildren();
  $("history-count").textContent = String(jobs.length);

  if (!jobs.length) {
    const li = document.createElement("li");
    li.className = "meta-placeholder";
    li.textContent = "Chưa có lịch sử xử lý nào.";
    list.append(li);
    return;
  }

  jobs.forEach((job) => {
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "history-item" + (job.job_id === state.viewingJobId ? " active" : "");

    const left = document.createElement("div");
    const name = document.createElement("div");
    name.className = "history-name";
    name.textContent = job.video_name || job.job_id;

    const meta = document.createElement("div");
    meta.className = "history-meta mono";
    if (job.status === "complete" && job.summary) {
      meta.textContent =
        `${job.summary.unique_total} xe · TB ${job.summary.mean_occupancy_pct}% · ` +
        `${job.summary.frames_processed} frames (${job.summary.elapsed_sec}s)`;
    } else if (job.status === "running") {
      meta.textContent = `Đang xử lý ${job.percent.toFixed(1)}%`;
    } else {
      meta.textContent = job.error || job.status;
    }
    left.append(name, meta);

    const tag = document.createElement("span");
    tag.className =
      "history-tag " +
      (job.status === "complete" ? "tag-done" : job.status === "running" ? "tag-run" : "tag-err");
    tag.textContent =
      job.status === "complete" ? "HOÀN TẤT" : job.status === "running" ? "ĐANG CHẠY" : job.status.toUpperCase();

    btn.append(left, tag);
    btn.onclick = () => {
      if (job.status === "complete") {
        renderJobResult(job);
        renderHistory(jobs);
      }
    };
    li.append(btn);
    list.append(li);
  });
}

async function refreshJobs() {
  const data = await api("/api/jobs");
  state.busy = Boolean(data.busy);
  const running = data.jobs.find((j) => j.status === "running" || j.status === "queued") || null;
  state.activeJobId = running ? running.job_id : null;
  renderJobProgress(running);

  if (state.viewingJobId) {
    const current = data.jobs.find((j) => j.job_id === state.viewingJobId);
    if (current && current.status === "complete") {
      renderJobResult(current);
    } else if (current && (current.status === "failed" || current.status === "cancelled")) {
      showError(current.error || "Tác vụ đã dừng.");
    }
  } else {
    const latestComplete = data.jobs.find((j) => j.status === "complete");
    if (latestComplete) renderJobResult(latestComplete);
  }

  renderHistory(data.jobs);
  updateRunControls();

  if (running) {
    clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(() => refreshJobs().catch(() => {}), 600);
  }
}

$("btn-run").onclick = async () => {
  if (!state.selectedVideo || state.polygon.length < 3) return;
  showError("");
  const durRaw = $("opt-duration").value.trim();
  const fpsRaw = $("opt-fps").value.trim();
  const payload = {
    video_key: state.selectedVideo.video_key,
    polygon: state.polygon,
    start_sec: Number($("opt-start").value || 0),
    duration_sec: durRaw ? Number(durRaw) : null,
    target_fps: fpsRaw ? Number(fpsRaw) : null,
    output_width: Number($("opt-width").value || 960),
    conf: Number($("opt-conf").value || 0.25),
    device: $("opt-device").value,
    show_outside: $("opt-outside").checked,
  };
  try {
    const job = await api("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.viewingJobId = job.job_id;
    state.activeJobId = job.job_id;
    await refreshJobs();
  } catch (err) {
    showError(err.message);
  }
};

$("btn-cancel").onclick = async () => {
  if (!state.activeJobId) return;
  try {
    await api(`/api/jobs/${encodeURIComponent(state.activeJobId)}/cancel`, { method: "POST" });
    await refreshJobs();
  } catch (err) {
    showError(err.message);
  }
};

async function refreshHealth() {
  const pill = $("health-pill");
  const text = $("health-text");
  try {
    const h = await api("/api/health");
    if (h.cuda_available) {
      text.textContent = `GPU sẵn sàng · ${h.gpu_name}`;
      pill.className = "pill pill-ok";
    } else {
      text.textContent = "Chế độ CPU (không có CUDA)";
      pill.className = "pill pill-warn";
    }
  } catch {
    text.textContent = "Mất kết nối server";
    pill.className = "pill pill-warn";
  }
}

async function refreshVideos(preferKey = null) {
  const data = await api("/api/videos");
  state.videos = data.videos || [];
  const select = $("video-select");
  select.replaceChildren();
  if (!state.videos.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "Chưa có video — bấm Tải video lên hoặc kéo thả file";
    select.append(opt);
    selectVideoByKey("");
    return;
  }
  state.videos.forEach((v) => {
    const opt = document.createElement("option");
    opt.value = v.video_key;
    opt.textContent = `${v.name} · ${formatClock(v.duration_sec)} · ${v.source === "demo" ? "Demo" : "Upload"}`;
    select.append(opt);
  });
  const key = preferKey || state.selectedVideo?.video_key || state.videos[0].video_key;
  selectVideoByKey(key);
}

async function boot() {
  updateConfigSummary();
  await Promise.all([refreshHealth(), refreshVideos(), refreshJobs()]);
}

boot().catch((err) => showError(err.message));
