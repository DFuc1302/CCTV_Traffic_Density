# CCTV Traffic Density — Chọn vùng ROI, Đếm xe & Embed Video

Ứng dụng xử lý video giao thông CCTV tinh gọn theo một luồng duy nhất:

**Chọn/Upload Video → Khoanh vùng đo mật độ (ROI) → Nhận diện & Theo dõi 5 loại xe (YOLOv8m + ByteTrack) → Xuất video MP4 đã embed kết quả**

## Demo sản phẩm (Web UI mới — OLED Operations Console)

![Demo thao tác trọn quy trình trên Web UI mới: chọn video → vẽ 5 đỉnh ROI → xử lý GPU → xem video embed & biểu đồ tương tác](docs/demo.gif)

> Xem thêm video giới thiệu có giọng đọc tiếng Việt & phụ đề trên Vimolabs: **[Xem video giới thiệu HD (0:51) →](https://vimolabs.net/xem/549094a7-5ac9-45c3-967a-ba43d1a865fd)**

### Giao diện vận hành (OLED Operations Console) & Khung hình output thực tế

![Giao diện Web UI OLED Operations Console của CCTV Traffic Density](docs/ui_console.png)

![Khung hình output thực tế với vùng ROI 5 đỉnh ôm sát làn đường, bounding box 5 màu và bảng HUD mật độ](docs/preview.jpg)

---

Project này được tách độc lập và tái cấu trúc gọn nhẹ từ nền tảng thị giác máy tính của `CCTV_keyframes_retrieving`, chỉ giữ lại phần lõi cần thiết cho bài toán đo mật độ và phân loại phương tiện trong vùng quan tâm (ROI).

---

## Tính năng chính

* **Chọn vùng ROI trực quan**: Click chọn đa giác ROI trực tiếp trên khung hình video (tự đóng từ ≥ 3 đỉnh), giữ và kéo đỉnh để chỉnh theo làn đường, hỗ trợ thanh trượt chọn mốc giây tham chiếu.
* **Nhận diện & bám vết 5 loại phương tiện**:
  * `motorcycle` (**Xe máy**)
  * `car` (**Xe hơi**)
  * `truck` (**Xe tải**)
  * `bus` (**Xe buýt**)
  * `bicycle` (**Xe đạp**)
* **Đo mật độ chính xác theo vùng ROI**:
  * **Mật độ chiếm dụng (`Occupancy %`)**: tính bằng tỷ lệ **hợp diện tích (union)** các bounding box cắt với vùng ROI trên tổng diện tích ROI, tránh đếm trùng diện tích khi xe đứng chồng lên nhau.
  * **Đếm tức thời (`Trong ROI`)**: số lượng từng loại xe đang nằm trong ROI tại frame hiện tại (kiểm tra theo điểm tâm đáy bounding box).
  * **Đếm tích lũy (`Đã qua`)**: tổng số lượt xe duy nhất (theo ByteTrack ID, có ổn định nhãn đa số để hạn chế nhảy lớp) đã đi qua vùng ROI.
* **Video MP4 Output đã embed trực tiếp**:
  * Mã hóa chuẩn H.264 (`yuv420p`, `+faststart`) xem mượt ngay trên trình duyệt.
  * Vẽ vùng đa giác ROI bán trong suốt, bounding box màu riêng từng loại xe kèm nhãn & Track ID, và bảng HUD hiển thị trực tiếp mật độ %, số xe trong ROI và tổng lượt xe đã qua.
* **Xuất kèm báo cáo JSON (`summary.json`)**: Lưu mật độ trung bình, mật độ cao nhất, số xe đông nhất cùng lúc, phân loại lượt xe và timeline mật độ từng giây.

---

## Cấu trúc mã nguồn

```text
CCTV_Traffic_Density/
├── app/
│   ├── main.py          # FastAPI server (REST API, upload, stream & tải MP4)
│   ├── jobs.py          # Quản lý tác vụ xử lý nền, tiến độ realtime, hủy job
│   └── security.py      # Bảo vệ localhost (TrustedHost, Origin, Pure ASGI Headers)
├── core/
│   ├── roi.py           # Validate ROI, RasterROI union occupancy, TrafficCounter
│   ├── tracker.py       # YOLOv8m (CUDA FP16 / CPU) + ByteTrack cho 5 lớp xe
│   ├── renderer.py      # Embed đa giác ROI, bbox 5 màu, nhãn và bảng HUD lên frame
│   └── pipeline.py      # Single-pass pipeline: Decode (PyAV) → Track → Render MP4
├── static/              # Giao diện Web 1 trang (HTML / CSS / Vanilla JS)
├── scripts/
│   ├── Setup-Windows.ps1
│   └── Start-App.ps1
├── tests/               # Unit tests & FastAPI integration tests
├── cli.py               # Chạy xử lý nhanh qua dòng lệnh
├── Open-TrafficDemo.cmd # Nhấp đúp chạy nhanh trên Windows
└── requirements.txt     # Dependency tối giản
```

---

## Hướng dẫn cài đặt & chạy nhanh (Windows)

### 1. Cài đặt môi trường (máy mới)
```powershell
.\scripts\Setup-Windows.ps1
# Hoặc nếu máy không có GPU NVIDIA:
.\scripts\Setup-Windows.ps1 -CpuOnly
```

### 2. Chạy Web UI
Nhấp đúp **`Open-TrafficDemo.cmd`** hoặc chạy PowerShell:
```powershell
.\scripts\Start-App.ps1
```
Mở trình duyệt tại `http://127.0.0.1:8080`:
1. Chọn video có sẵn từ `../Demo_Data` (luôn ở chế độ chỉ đọc) hoặc bấm **Tải video lên**.
2. Click lên khung hình để vẽ vùng ROI (≥ 3 đỉnh) và kéo chỉnh đỉnh theo mặt đường.
3. Nhấn **Bắt đầu đo mật độ & Embed Video**, xem trực tiếp kết quả và tải file MP4 / JSON.

### 3. Chạy qua CLI (tùy chọn)
```powershell
.\.venv\Scripts\python.exe cli.py `
  --video ..\Demo_Data\N001-V001.mov `
  --roi "0.12,0.35;0.88,0.35;0.95,0.95;0.05,0.95" `
  --duration 15 `
  --output outputs\demo_embedded.mp4
```

---

## Kiểm thử

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
