# 🎓 Phần Mềm Đọc Bảng Điểm Từ Ảnh Chụp & Xét Miễn Trừ Học Phần

Ứng dụng web viết bằng **Python + Streamlit**, thiết kế chuyên biệt cho bài toán **trích xuất bảng điểm đại học/cao đẳng Việt Nam từ ảnh chụp điện thoại** và **tự động đối chiếu Chương trình đào tạo (CTĐT) để đề xuất miễn trừ học phần**.

---

## ✨ Tính năng nổi bật

1. **Tiền xử lý Thị giác Máy tính (OpenCV)**:
   - Tự động chỉnh hướng EXIF, cân bằng ánh sáng/bóng đổ (`CLAHE`), và **khử lớp dấu mộc đỏ/xanh công chứng** trong không gian màu `HSV` mà vẫn bảo toàn nét chữ đen bên dưới.
   - Đánh giá độ nét ảnh và tỷ lệ dấu mộc để tự động gửi song song *ảnh gốc + ảnh sạch* cho AI khi gặp dấu đè nặng.
2. **Trích xuất bảng điểm Dual-Mode AI (Cloud & Offline)**:
   - Đọc chính xác bảng 1 cột, 2 cột song song, bảng nhiều phần (Trung cấp / Bổ sung / Liên thông) và **gộp nhiều trang ảnh**.
   - Tự động nhận diện `TC` / `ĐVHT` / `Hệ số`, điểm thi lại `L1 / L2`, điểm miễn `M`, môn không tính GPA `(*)`, và cảnh báo sót STT / chênh lệch tổng tín chỉ.
   - Chuyển đổi linh hoạt giữa **Gemini Cloud API** và **Local VLM Offline (Ollama / Qwen2.5-VL)** ngay trên giao diện hoặc qua `.env`.
3. **Đọc Chương trình Đào tạo PDF/Excel**:
   - Tự động tách nhiều hệ đào tạo trong cùng 1 file PDF (VD: *Văn bằng 1*, *Văn bằng 2*, *Liên thông*), nhận diện nhóm môn tự chọn, môn thay thế khóa luận và cảnh báo dòng trùng lặp.
4. **Engine So khớp 3 Tầng & Quy chế Cấu hình Linh hoạt**:
   - **Tầng 1**: Từ điển đồng nghĩa/viết tắt (`CNXHKH`, `Tâm lý học ĐC`, `Cầu lông 1`...) & gộp môn **N → 1** (`GDQP HP1..HP4` → `Giáo dục quốc phòng`).
   - **Tầng 2**: Fuzzy matching có rào chắn chuyên ngành (tránh ghép nhầm *Ngữ âm tiếng Việt* với *Ngữ âm và âm vị học tiếng Anh*).
   - **Tầng 3**: Suy luận học thuật bằng LLM kèm giải trình tiếng Việt.
   - **Quy chế linh hoạt ngay trên giao diện**: Điểm tối thiểu (`>= 5.0`), quy đổi `ĐVHT → TC` (`1.5`), xử lý môn điểm `M` (cờ vàng 🟡), cảnh báo thời hạn bảng điểm và ngưỡng `%` miễn tối đa.
5. **Human-in-the-Loop & Xuất Excel**:
   - Đối chiếu song song **Ảnh gốc / Ảnh đã lọc dấu ↔ Bảng chỉnh sửa trực tiếp**.
   - Duyệt thủ công & lưu cặp môn mới vào Từ điển (**Active Learning**).
   - Xuất **Phiếu Đề Xuất Xét Miễn Trừ Học Phần (.xlsx)** gồm 2 sheet chuẩn hành chính.

---

## 🚀 Cách đưa lên GitHub & Chạy miễn phí trên Streamlit Community Cloud

> **Lưu ý bảo mật**: File `.gitignore` đã tự động chặn không đẩy thư mục `bang-diem-mau/` (chứa thông tin cá nhân sinh viên) và `.env` (chứa API Key) lên GitHub.

### Bước 1: Đẩy mã nguồn lên GitHub
```bash
git init
git add .
git commit -m "Initial commit: Transcript OCR & Course Exemption App"
git branch -M main
git remote add origin https://github.com/<ten-github-cua-ban>/<ten-repo>.git
git push -u origin main
```

### Bước 2: Triển khai miễn phí (3 phút)
1. Truy cập **[share.streamlit.io](https://share.streamlit.io/)** và đăng nhập bằng tài khoản GitHub.
2. Bấm **Create app** → chọn repository vừa đẩy → Main file path: `app.py` → bấm **Deploy**.
3. (Tùy chọn) Để dùng sẵn Gemini API không cần nhập tay mỗi lần vào web:
   - Mở **Settings → Secrets** trên Streamlit Cloud và dán:
   ```toml
   AI_PROVIDER = "gemini"
   GEMINI_API_KEY = "AIzaSy..."
   GEMINI_MODEL = "gemini-2.5-flash"
   ```
   *(Hoặc để trống và nhập trực tiếp API Key ở thanh bên trái giao diện mỗi khi dùng.)*

---

## 💻 Chạy cục bộ trên Windows (Cloud hoặc Offline hoàn toàn)

### Cách nhanh (1-click)
1. Sao chép `.env.example` thành `.env` và điền `GEMINI_API_KEY` (hoặc cấu hình `AI_PROVIDER=local_vlm` nếu chạy Offline với Ollama).
2. Nhấp đúp file **`run.bat`** (hoặc chạy trong PowerShell):
```powershell
.\.venv\Scripts\streamlit.exe run app.py
```

### Chạy chế độ Offline (Bảo mật tuyệt đối, không gửi ảnh ra ngoài)
1. Cài đặt [Ollama](https://ollama.com/) và tải mô hình thị giác:
   ```bash
   ollama pull qwen2.5vl:7b
   ```
2. Trong file `.env`, đặt:
   ```env
   AI_PROVIDER=local_vlm
   LOCAL_VLM_BASE_URL=http://localhost:11434/v1
   LOCAL_VLM_MODEL=qwen2.5vl:7b
   ```
3. Chạy `run.bat` và sử dụng bình thường!
