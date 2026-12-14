"use strict";

const $ = (id) => document.getElementById(id);

const CLASS_META = [
  { key: "motorcycle", label: "Xe máy", color: "#ffc107" },
  { key: "car", label: "Xe hơi", color: "#29b6f6" },
  { key: "truck", label: "Xe tải", color: "#ff5252" },
  { key: "bus", label: "Xe buýt", color: "#ce93d8" },
  { key: "bicycle", label: "Xe đạp", color: "#66bb6a" },
];

const state = {
  videos: [],
  selectedVideo: null,
  polygon: [],
  image: null,
  frameToken: 0,
  drag: null,
  skipClick: false,
  activeJobId: null,
  viewingJobId: null,
  busy: false,
  pollTimer: null,
};

const canvas = $("roi-canvas");
const ctx = canvas.getContext("2d");

function showError(msg) {
  const el = $("error-banner");
  el.textContent = msg || "";
  el.hidden = !msg;
}

async function api(url, options) {
  const res = await fetch(url, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : `Lỗi HTTP ${res.status}`);
  }
  return data;
}

function updateRunButton() {
  const ready = Boolean(state.selectedVideo && state.polygon.length >= 3 && !state.busy);
  $("btn-run").disabled = !ready;
  $("btn-cancel").disabled = !state.busy || !state.activeJobId;
  $("roi-hint").textContent =
    state.polygon.length < 3
      ? `Đã chấm ${state.polygon.length}/3 đỉnh. Click lên mặt đường để khoanh vùng đo mật độ.`
      : `Vùng ROI gồm ${state.polygon.length} đỉnh (tự đóng). Giữ & kéo đỉnh để tinh chỉnh.`;
}

function drawRoiCanvas() {
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  if (state.image) {
    ctx.drawImage(state.image, 0, 0, w, h);
  } else {
    ctx.fillStyle = "#080d16";
    ctx.fillRect(0, 0, w, h);
  }

  const pts = state.polygon;
  if (!pts.length) return;

  ctx.beginPath();
  pts.forEach(([x, y], i) => (i ? ctx.lineTo(x * w, y * h) : ctx.moveTo(x * w, y * h)));
  if (pts.length >= 3) {
    ctx.closePath();
    ctx.fillStyle = "rgba(0, 230, 170, 0.22)";
    ctx.fill();
  }
  ctx.strokeStyle = "#00e6aa";
  ctx.lineWidth = 3;
  ctx.stroke();

  pts.forEach(([x, y], i) => {
    ctx.beginPath();
    ctx.arc(x * w, y * h, 6, 0, Math.PI * 2);
    ctx.fillStyle = i === 0 ? "#ffc107" : "#ffffff";
    ctx.fill();
    ctx.strokeStyle = "#08121a";
    ctx.lineWidth = 2;
    ctx.stroke();
  });
}

async function loadPreviewFrame() {
  const video = state.selectedVideo;
  if (!video) return;
  const sec = Number($("frame-second").value || 0);
  $("frame-second-val").textContent = `${sec.toFixed(1)}s`;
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

function selectVideoByKey(key) {
  const video = state.videos.find((v) => v.video_key === key) || null;
  state.selectedVideo = video;
  if (!video) {
    $("video-meta").textContent = "Chưa có video. Hãy tải video lên hoặc kiểm tra thư mục Demo_Data.";
    state.image = null;
    drawRoiCanvas();
    updateRunButton();
    return;
  }
  $("video-select").value = video.video_key;
  $("video-meta").textContent =
    `${video.source === "demo" ? "Demo_Data (chỉ đọc)" : "Đã tải lên"} · ` +
    `${video.width}×${video.height} · ${video.fps} FPS · ${video.duration_sec.toFixed(1)} giây · ${video.size_mb} MB`;

  const maxSec = Math.max(0, Math.floor(video.duration_sec - 0.5));
  $("frame-second").max = String(maxSec);
  $("frame-second").value = String(Math.min(5, maxSec));
  $("opt-start").max = String(maxSec);
  if (!state.polygon.length) {
    state.polygon = [[0.15, 0.35], [0.85, 0.35], [0.92, 0.92], [0.08, 0.92]];
  }
  updateRunButton();
  loadPreviewFrame().catch((err) => showError(err.message));
}

function canvasPoint(ev) {
  const rect = canvas.getBoundingClientRect();
  return [
    Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width)),
    Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height)),
  ];
}

function findNearVertex(pt, radiusPx, excludeIdx = -1) {
  const rect = canvas.getBoundingClientRect();
  return state.polygon.findIndex(
    ([x, y], i) =>
      i !== excludeIdx &&
      Math.hypot((x - pt[0]) * rect.width, (y - pt[1]) * rect.height) < radiusPx
  );
}

canvas.addEventListener("pointerdown", (ev) => {
  if (state.busy || ev.button !== 0 || !state.selectedVideo) return;
  state.skipClick = false;
  const pt = canvasPoint(ev);
  const idx = findNearVertex(pt, 12);
  if (idx < 0) return;
  state.drag = { index: idx, original: [...state.polygon[idx]], pointerId: ev.pointerId };
  canvas.setPointerCapture(ev.pointerId);
  canvas.style.cursor = "grabbing";
  ev.preventDefault();
});

canvas.addEventListener("pointermove", (ev) => {
  if (state.drag && ev.pointerId === state.drag.pointerId) {
    state.polygon[state.drag.index] = canvasPoint(ev);
    drawRoiCanvas();
    return;
  }
  const idx = findNearVertex(canvasPoint(ev), 12);
  canvas.style.cursor = idx >= 0 ? "grab" : "crosshair";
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
  canvas.style.cursor = "crosshair";
  if (canvas.hasPointerCapture(ev.pointerId)) canvas.releasePointerCapture(ev.pointerId);
  drawRoiCanvas();
  updateRunButton();
}

canvas.addEventListener("pointerup", finishDrag);
canvas.addEventListener("pointercancel", finishDrag);

canvas.addEventListener("click", (ev) => {
  if (state.skipClick) {
    state.skipClick = false;
    return;
  }
  if (state.busy || !state.selectedVideo) return;
  const pt = canvasPoint(ev);
  if (findNearVertex(pt, 8) >= 0) return;
  state.polygon.push(pt);
  drawRoiCanvas();
  updateRunButton();
});

$("btn-roi-undo").onclick = () => {
  state.polygon.pop();
  drawRoiCanvas();
  updateRunButton();
};
$("btn-roi-clear").onclick = () => {
  state.polygon = [];
  drawRoiCanvas();
  updateRunButton();
};
$("btn-roi-full").onclick = () => {
  state.polygon = [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]];
  drawRoiCanvas();
  updateRunButton();
};

$("frame-second").oninput = () => {
  $("frame-second-val").textContent = `${Number($("frame-second").value).toFixed(1)}s`;
};
$("frame-second").onchange = () => loadPreviewFrame().catch((err) => showError(err.message));
$("video-select").onchange = () => selectVideoByKey($("video-select").value);

$("video-upload").onchange = async () => {
  const file = $("video-upload").files[0];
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
};

function drawDensityChart(timeline) {
  const c = $("density-chart");
  const g = c.getContext("2d");
  const w = c.width;
  const h = c.height;
  g.clearRect(0, 0, w, h);

  if (!timeline || !timeline.length) {
    g.fillStyle = "#93a4be";
    g.font = "13px Segoe UI, sans-serif";
    g.fillText("Chưa có dữ liệu timeline.", 16, h / 2);
    return;
  }

  const padL = 36, padR = 12, padT = 14, padB = 24;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxVal = Math.max(25, ...timeline.map((t) => t.mean_occupancy_pct));

  g.strokeStyle = "rgba(255,255,255,0.08)";
  g.lineWidth = 1;
  [0, 0.5, 1].forEach((frac) => {
    const y = padT + plotH * (1 - frac);
    g.beginPath();
    g.moveTo(padL, y);
    g.lineTo(w - padR, y);
    g.stroke();
    g.fillStyle = "#8a9bb5";
    g.font = "11px Segoe UI, sans-serif";
    g.fillText(`${Math.round(maxVal * frac)}%`, 4, y + 4);
  });

  const barW = Math.max(2, plotW / timeline.length - 2);
  timeline.forEach((pt, idx) => {
    const bh = (pt.mean_occupancy_pct / maxVal) * plotH;
    const x = padL + idx * (plotW / timeline.length);
    const y = padT + plotH - bh;
    g.fillStyle =
      pt.mean_occupancy_pct < 20
        ? "#00e6aa"
        : pt.mean_occupancy_pct < 45
        ? "#ffc107"
        : "#ff5252";
    g.fillRect(x, y, barW, bh);
  });

  g.fillStyle = "#8a9bb5";
  g.font = "11px Segoe UI, sans-serif";
  g.fillText(`${timeline[0].second}s`, padL, h - 6);
  const lastSec = timeline[timeline.length - 1].second;
  g.fillText(`${lastSec}s`, w - padR - 28, h - 6);
}

function renderJobResult(job) {
  if (!job || job.status !== "complete" || !job.summary) return;
  state.viewingJobId = job.job_id;
  $("result-empty").hidden = true;
  $("result-area").hidden = false;

  const videoEl = $("result-video");
  const targetSrc = `/api/jobs/${encodeURIComponent(job.job_id)}/video`;
  if (!videoEl.src.endsWith(targetSrc)) {
    videoEl.src = targetSrc;
  }
  $("btn-download-mp4").href = `/api/jobs/${encodeURIComponent(job.job_id)}/download`;
  $("btn-download-json").href = `/api/jobs/${encodeURIComponent(job.job_id)}/summary`;

  const s = job.summary;
  $("kpi-mean-occ").textContent = `${s.mean_occupancy_pct.toFixed(1)}%`;
  $("kpi-peak-occ").textContent = `${s.peak_occupancy_pct.toFixed(1)}%`;
  $("kpi-unique-total").textContent = String(s.unique_total);
  $("kpi-peak-in").textContent = String(s.peak_in_roi_total);

  const grid = $("class-breakdown");
  grid.replaceChildren();
  CLASS_META.forEach((item) => {
    const card = document.createElement("div");
    card.className = "class-card";
    const top = document.createElement("div");
    top.className = "class-card-top";
    const dot = document.createElement("span");
    dot.className = "class-dot";
    dot.style.background = item.color;
    const lbl = document.createElement("span");
    lbl.textContent = item.label;
    top.append(dot, lbl);
    const val = document.createElement("strong");
    val.textContent = String(s.unique_counts?.[item.key] ?? 0);
    card.append(top, val);
    grid.append(card);
  });

  drawDensityChart(s.timeline || []);
}

function renderJobProgress(job) {
  const box = $("job-progress-box");
  if (!job || (job.status !== "running" && job.status !== "queued")) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  $("job-status-text").textContent =
    `Đang xử lý ${job.video_name} (${job.processed_frames}/${job.estimated_frames} frames)...`;
  $("job-percent-text").textContent = `${job.percent.toFixed(1)}%`;
  $("job-progress").value = job.percent;

  const live = job.live;
  if (live) {
    $("live-stats").textContent =
      `Mốc ${live.timestamp_sec.toFixed(1)}s · Mật độ ROI: ${live.occupancy_pct.toFixed(1)}% · ` +
      `Trong ROI: ${live.in_roi_total} xe · Đã qua: ${live.unique_total} xe ` +
      `(Xe máy: ${live.unique_counts.motorcycle || 0}, Xe hơi: ${live.unique_counts.car || 0}, ` +
      `Tải: ${live.unique_counts.truck || 0}, Buýt: ${live.unique_counts.bus || 0}, Đạp: ${live.unique_counts.bicycle || 0})`;
  } else {
    $("live-stats").textContent = "Đang nạp mô hình YOLOv8m + ByteTrack...";
  }
}

function renderHistory(jobs) {
  const list = $("history-list");
  list.replaceChildren();
  if (!jobs.length) {
    const li = document.createElement("li");
    li.className = "history-meta";
    li.textContent = "Chưa có lịch sử xử lý nào.";
    list.append(li);
    return;
  }
  jobs.forEach((job) => {
    const li = document.createElement("li");
    li.className = "history-item" + (job.job_id === state.viewingJobId ? " active" : "");
    const left = document.createElement("div");
    const title = document.createElement("div");
    title.textContent = job.video_name || job.job_id;
    const meta = document.createElement("div");
    meta.className = "history-meta";
    if (job.status === "complete" && job.summary) {
      meta.textContent =
        `Hoàn tất (${job.summary.elapsed_sec}s) · ${job.summary.unique_total} lượt xe · ` +
        `Mật độ TB ${job.summary.mean_occupancy_pct}%`;
    } else if (job.status === "running") {
      meta.textContent = `Đang chạy ${job.percent}%`;
    } else {
      meta.textContent = `${job.status}${job.error ? " — " + job.error : ""}`;
    }
    left.append(title, meta);
    li.append(left);
    li.onclick = () => {
      if (job.status === "complete") {
        renderJobResult(job);
        renderHistory(jobs);
      }
    };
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
  updateRunButton();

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
  try {
    const h = await api("/api/health");
    if (h.cuda_available) {
      pill.textContent = `GPU sẵn sàng: ${h.gpu_name}`;
      pill.className = "pill pill-ok";
    } else {
      pill.textContent = "Chế độ CPU (không phát hiện CUDA)";
      pill.className = "pill pill-warn";
    }
  } catch {
    pill.textContent = "Mất kết nối server";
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
    opt.textContent = "Chưa có video — hãy bấm Tải video lên";
    select.append(opt);
    selectVideoByKey("");
    return;
  }
  state.videos.forEach((v) => {
    const opt = document.createElement("option");
    opt.value = v.video_key;
    opt.textContent = `${v.name} (${v.duration_sec.toFixed(0)}s · ${v.source === "demo" ? "Demo" : "Upload"})`;
    select.append(opt);
  });
  const key = preferKey || state.selectedVideo?.video_key || state.videos[0].video_key;
  selectVideoByKey(key);
}

async function boot() {
  await Promise.all([refreshHealth(), refreshVideos(), refreshJobs()]);
}

boot().catch((err) => showError(err.message));
