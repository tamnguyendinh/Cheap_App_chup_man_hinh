# QuickCap

Công cụ chụp màn hình và chú thích vector nhanh gọn cho Windows 10/11 — kéo chọn vùng trực tiếp qua lớp phủ trong suốt, vẽ chú thích sắc nét 1:1, chia sẻ tức thì sang ứng dụng chat PC và chạy ngầm nhẹ nhàng dưới khay hệ thống.

<p align="center">
  <img src="assets/quickcap-ui.png" alt="Giao diện QuickCap v0.1.2" width="460" />
</p>

## Tải về & Cài đặt (Windows x64)

- **Trang tải chính thức:** [Tải QuickCap mới nhất (GitHub Releases)](https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/latest)
- **Phiên bản hiện tại:** <!-- quickcap:version:start -->`0.1.5`<!-- quickcap:version:end -->
- **Bộ cài Windows x64:** <!-- quickcap:package:start -->`quickcap-0.1.5-windows-x64.msi`<!-- quickcap:package:end -->

### Hướng dẫn cài đặt nhanh

1. Tải tệp bộ cài `.msi` từ liên kết **GitHub Releases** phía trên.
2. *(Khuyến nghị)* Đối chiếu mã băm `SHA-256` của tệp `.msi` với tệp `checksums.txt` đi kèm trong cùng bản phát hành.
3. Mở tệp `.msi` để cài đặt theo từng người dùng (per-user tại `%LocalAppData%\Programs\QuickCap`), **không cần quyền Quản trị viên (Admin)**. Trình cài đặt tự tạo lối tắt trên Start Menu / Desktop và hỗ trợ nâng cấp đè lên phiên bản cũ.
4. Xem chi tiết các thay đổi qua từng phiên bản tại [change.md](change.md).

## Tính năng nổi bật

1. **Chụp vùng lớp phủ trong suốt (giống Zalo):** Kéo chuột chọn vùng trực tiếp trên màn hình đang hiển thị, hỗ trợ đa màn hình với nhiều tỷ lệ DPI khác nhau (Per-Monitor DPI). Ngay khi thả chuột, nền vùng chụp được khóa sắc nét 1:1 không nháy và bạn vẫn có thể chỉnh lại kích thước khung chọn qua 8 điểm cạnh/góc.
2. **Vẽ chú thích trực tiếp:** Hỗ trợ đầy đủ **ô vuông / chữ nhật**, **hình tròn / elip**, **mũi tên** và **ghi chú chữ** — tùy chỉnh to/nhỏ, dài/ngắn cả trong lúc đang vẽ lẫn sau khi đã vẽ (chuyển sang công cụ **Chọn** hoặc nhấn đúp vào chữ để sửa nội dung). Tùy biến nhanh với bảng **6 màu** (`#FF3B30`, `#FFCC00`, `#34C759`, `#007AFF`, `#FFFFFF`, `#1C1C1E`), **4 cỡ nét** (`2 / 4 / 6 / 8 px`), **4 cỡ chữ** (`14 / 18 / 24 / 32 pt`), **Hoàn tác / Làm lại (`Undo` / `Redo`)**, xóa đối tượng và xuất ảnh chất lượng gốc 1:1.
   - **Bôi sáng văn bản (Highlighter — phím `H`):** Kéo hình chữ nhật phủ màu (`Highlight Box`, giữ `Shift` khóa vuông), hòa trộn `Multiply` giữ chữ đen sắc nét với **5 màu dạ quang** tách riêng (**Vàng** mặc định, **Xanh lá**, **Xanh lơ**, **Hồng**, **Cam**); có nút icon đặt ngay trên Hàng 1 thanh công cụ nổi.
   - **Làm mờ Mosaic kiểu Zalo (phím `M`):** Kéo hình chữ nhật che thông tin nhạy cảm (giữ `Shift` khóa vuông) với **3 mức độ mờ** (`Nhẹ` / `Vừa` / `Mạnh`, tự chuẩn hóa theo DPI), dựng ảnh theo đúng thứ tự lớp (**True Z-Order 1:1 WYSIWYG**) và chỉnh sửa hoàn toàn không phá hủy (chọn, di chuyển, đổi kích thước, `Undo` / `Redo`, nới khung chọn).
3. **Thanh công cụ bám mép:** Thanh công cụ nổi 2 hàng tự động bám sát cạnh vùng chụp và né biên màn hình (kể cả khi chụp toàn màn hình) để các nút công cụ luôn hiển thị rõ ràng, không bao giờ bị che khuất. Hàng 1 tích hợp sẵn nút icon **Bôi sáng văn bản** và **Làm mờ Mosaic**, còn Hàng 2 tự chuyển đổi gọn gàng theo ngữ cảnh công cụ hoặc đối tượng đang chọn.
4. **Lưu chọn thư mục:** Mở hộp thoại chọn thư mục lưu định dạng `PNG` hoặc `JPG`, tự động ghi nhớ thư mục lưu gần nhất và cho phép chọn thư mục lưu mặc định trên cửa sổ điều khiển. Nếu bấm hủy lưu, toàn bộ nét vẽ và vùng chọn vẫn được giữ nguyên.
5. **Chia sẻ nhanh sang ứng dụng chat PC:**
   - **Copy đa định dạng (`Ctrl+C`)** vào Windows Clipboard để dán nhanh vào mọi trình soạn thảo và ứng dụng chat.
   - **Bật nhanh cửa sổ ứng dụng chat đang mở:** Tự nhận diện **Zalo**, **Telegram**, **Discord**, **Microsoft Teams**, **Messenger**, **WhatsApp**, **Slack**, **Viber** và các tab chat trên trình duyệt (**Chrome**, **Edge**, **Brave**, **Firefox**, **Cốc Cốc**). Hỗ trợ tùy chọn tự dán `Ctrl+V` nhưng **tuyệt đối không tự bấm Enter** để bạn luôn kiểm soát trước khi gửi.
   - **Kéo-thả trực tiếp tệp `PNG`** từ nút `Kéo thả` thẳng vào khung chat, hỗ trợ **Windows Share** và mở nhanh vị trí tệp trong **Windows Explorer**.
6. **Chạy ngầm tiện lợi:** Ẩn gọn dưới **khay hệ thống (System Tray)**, kích hoạt nhanh bằng phím tắt toàn cục mặc định `Ctrl+Shift+A` (tùy chỉnh tự do, có phản hồi khi phím đang bị ứng dụng khác chiếm dụng trên Windows), chống mở trùng nhiều bản thể (Single Instance), hỗ trợ **khởi động cùng Windows** và đóng gói bằng bộ cài `.msi`.
7. **Đa ngôn ngữ Anh – Việt (`Tiếng Việt` / `English`):** Dropdown chọn ngôn ngữ ngay góc trên bên phải bảng điều khiển, chuyển đổi nóng tức thì không cần khởi động lại ứng dụng (áp dụng đồng bộ cho bảng điều khiển, thanh công cụ nổi, khay hệ thống và các hộp thoại) và tự lưu vào cấu hình.

## Phím tắt nhanh

| Phím tắt | Chức năng |
| :--- | :--- |
| `Ctrl+Shift+A` | Bắt đầu chụp màn hình toàn cục *(mặc định, tùy chỉnh trong cửa sổ điều khiển)* |
| `V` | Chọn & chỉnh sửa đối tượng chú thích *(kéo di chuyển, đổi kích thước 8 cạnh/góc hoặc 2 đầu mũi tên; nhấn đúp chữ để sửa)* |
| `R` | Vẽ ô vuông / chữ nhật *(giữ `Shift` để vẽ hình vuông)* |
| `E` | Vẽ hình tròn / elip *(giữ `Shift` để vẽ hình tròn đều)* |
| `A` | Vẽ mũi tên *(giữ `Shift` để khóa góc `45°`)* |
| `T` | Thêm ghi chú chữ *(`Ctrl+Enter` xác nhận, `Esc` hủy hộp chữ)* |
| `H` | Bôi sáng văn bản / Highlighter *(kéo `Highlight Box`, giữ `Shift` để khóa hình vuông)* |
| `M` | Làm mờ Mosaic *(kéo hình chữ nhật che thông tin nhạy cảm, giữ `Shift` để khóa hình vuông)* |
| `Ctrl+Z` | Hoàn tác (`Undo`) |
| `Ctrl+Y` hoặc `Ctrl+Shift+Z` | Làm lại (`Redo`) |
| `Delete` hoặc `Backspace` | Xóa đối tượng chú thích đang chọn |
| `Ctrl+C` | Copy ảnh đa định dạng vào Clipboard |
| `Ctrl+S` | Mở hộp thoại lưu ảnh (`PNG` / `JPG`) |
| `Esc` | Đóng menu chia sẻ *(nếu đang mở)* hoặc đóng phiên chụp |

## Chạy từ mã nguồn (dành cho nhà phát triển)

> **Lưu ý:** Mục này chỉ áp dụng khi bạn làm việc trực tiếp trong kho mã nguồn trên **Windows 10/11** với **Python `>= 3.13`** và **PowerShell**. Nếu bạn chỉ cần cài đặt để sử dụng, hãy tải tệp `.msi` tại mục **Tải về & Cài đặt** phía trên.

Mở PowerShell tại thư mục gốc của kho mã nguồn và thực thi các lệnh chuẩn sau:

```powershell
# 1. Khởi tạo môi trường ảo .venv và cài đặt các gói phụ thuộc
.\scripts\setup_env.ps1

# 2. Chạy QuickCap ở chế độ nền (không hiện cửa sổ console)
.\scripts\run_app.ps1

# Chạy kèm cửa sổ console (hỗ trợ thêm tùy chọn -Tray, -DebugLog)
.\scripts\run_app.ps1 -Console

# 3. Chạy toàn bộ bộ kiểm thử tự động
.\scripts\test.ps1
```

## Lịch sử thay đổi

Xem chi tiết lịch sử các phiên bản tại [change.md](change.md).
