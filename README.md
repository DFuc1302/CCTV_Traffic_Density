# CCTV Traffic Density — ROI Calibration, Vehicle Counting & Embedded MP4

A streamlined single-pass CCTV traffic video processing application:

**Select/Upload Video → Draw ROI Density Zone → Detect & Track 5 Vehicle Classes (YOLOv8m + ByteTrack) → Export Embedded H.264 MP4**

## Product Demo

![End-to-end embedded output on N001-V002 night intersection: 4-vertex road-aligned ROI polygon, 5-class YOLOv8m + ByteTrack tracking, and live English HUD](docs/demo.gif)

> Watch the full 1080p English presentation demo on Vimolabs (featuring live `N001-V002` ROI tracking, Operations Console walkthrough, and native English narration): **[Watch HD Classroom Demo (0:47) →](https://vimolabs.net/xem/954ae79c-cce5-43dd-88e4-9d036061d263)**

### Operations Console & Sample Embedded Frame (`N001-V002`)

![CCTV Traffic Density English Operations Console displaying N001-V002 4-vertex ROI, 25.7% mean occupancy, 56.6% peak density, and 172 passed vehicles](docs/ui_console.png)

![Sample output frame from N001-V002 with 4-vertex lane-aligned ROI polygon, color-coded vehicle bounding boxes, and live English density HUD](docs/preview.jpg)

---

This project is a standalone, lightweight extraction from the computer vision core of `CCTV_keyframes_retrieving`, focused strictly on ROI traffic density measurement, multi-class vehicle counting, and direct MP4 overlay embedding.

---

## Key Features

* **Interactive ROI Calibration**: Click directly on a preview frame to plot a polygon ROI (auto-closes at ≥ 3 vertices), drag vertices to align tightly with road lanes, and scrub timestamps to pick a clear reference frame.
* **5-Class Vehicle Detection & Multi-Object Tracking**:
  * `motorcycle` (**Motorcycle**)
  * `car` (**Car**)
  * `truck` (**Truck**)
  * `bus` (**Bus**)
  * `bicycle` (**Bicycle**)
* **Accurate ROI Density Metrics**:
  * **Union Occupancy (`Occupancy %`)**: Computes the exact pixel-level **union area** of vehicle bounding boxes intersecting the ROI divided by total ROI area, preventing double-counting when vehicles overlap.
  * **Instantaneous Count (`In ROI`)**: Number of vehicles per class currently inside the ROI on the active frame (evaluated at each box's bottom-center contact point).
  * **Cumulative Count (`Passed`)**: Total unique vehicles (tracked by ByteTrack ID with majority-vote class stabilization to reduce label flicker) that entered the ROI.
* **Embedded H.264 MP4 Output**:
  * Browser-ready H.264 (`yuv420p`, `+faststart`) encoding for instant HTML5 playback and seeking.
  * Renders the translucent ROI polygon, color-coded bounding boxes with class labels & track IDs, and an on-frame HUD displaying occupancy %, live count, and cumulative passed vehicles.
* **Structured JSON Report (`summary.json`)**: Exports mean occupancy, peak occupancy, peak concurrent vehicles, per-class unique totals, and a per-second density timeline.

---

## Project Structure

```text
CCTV_Traffic_Density/
├── app/
│   ├── main.py          # FastAPI server (REST API, upload, HTTP Range stream & MP4 download)
│   ├── jobs.py          # Single-worker background job manager, live telemetry, cancellation
│   └── security.py      # Localhost hardening (TrustedHost, Origin check, Pure ASGI CSP headers)
├── core/
│   ├── roi.py           # ROI polygon validation, RasterROI union occupancy, TrafficCounter
│   ├── tracker.py       # YOLOv8m (CUDA FP16 / CPU) + ByteTrack for 5 vehicle classes
│   ├── renderer.py      # Renders ROI overlay, 5-color boxes, labels, and HUD onto frames
│   └── pipeline.py      # Single-pass pipeline: Decode (PyAV) → Track → Render MP4
├── static/              # Single-layout Swiss Technical Bento Web UI (HTML / CSS / Vanilla JS)
├── scripts/
│   ├── Setup-Windows.ps1
│   └── Start-App.ps1
├── tests/               # Python unit/integration tests & Node UI behavior tests
├── cli.py               # Standalone command-line processor
├── Open-TrafficDemo.cmd # Double-click launcher for Windows
└── requirements.txt     # Minimal dependencies
```

---

## Quick Start (Windows)

### 1. Environment Setup (Fresh Machine)
```powershell
.\scripts\Setup-Windows.ps1
# Or on machines without an NVIDIA GPU:
.\scripts\Setup-Windows.ps1 -CpuOnly
```

### 2. Launch Web UI
Double-click **`Open-TrafficDemo.cmd`** or run in PowerShell:
```powershell
.\scripts\Start-App.ps1
```
Open `http://127.0.0.1:8080` in your browser:
1. Select an existing clip from `../Demo_Data` (read-only) or click **Upload Video**.
2. Click on the preview canvas to draw an ROI polygon (≥ 3 vertices) and drag vertices along the lane.
3. Click **Start Density Measurement & Embed MP4**, watch the embedded result directly, and download the MP4 or JSON report.

### 3. CLI Usage (Optional)
```powershell
.\.venv\Scripts\python.exe cli.py `
  --video ..\Demo_Data\N001-V001.mov `
  --roi "0.12,0.35;0.88,0.35;0.95,0.95;0.05,0.95" `
  --duration 15 `
  --output outputs\demo_embedded.mp4
```

---

## Testing

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --test tests/ui_behavior.test.mjs
```
