"""Vietnamese (default) UI message catalog for QuickCap."""

from __future__ import annotations

VI_MESSAGES: dict[str, str] = {
    "app.cli_description": "QuickCap — Công cụ chụp màn hình & chú thích nhanh cho Windows.",
    "app.cli_help_tray": "Khởi chạy ẩn ngay dưới System Tray không hiện bảng điều khiển.",
    "app.cli_help_debug": "Bật ghi log mức DEBUG (kèm stderr nếu chạy với python.exe).",
    "app.notify_autostart_failed": "Không thể cập nhật tự khởi động cùng Windows: {error}",
    "app.notify_hidden_to_tray": "QuickCap vẫn đang chạy ngầm dưới khay hệ thống",
    "autostart.err_dev_mode": (
        "Đang chạy từ mã nguồn (.venv) — tính năng khởi động cùng Windows chỉ khả dụng "
        "trên bản đóng gói QuickCap (.exe)."
    ),
    "control.header_title": "{app} — Chụp màn hình & chú thích nhanh",
    "control.btn_update_ready": "Cập nhật",
    "control.btn_update_ready_tip": "Phiên bản mới QuickCap v{version} đã sẵn sàng — bấm để cập nhật",
    "control.language_tooltip": "Chọn ngôn ngữ giao diện / Select interface language",
    "control.btn_capture_now": "Chụp màn hình ngay  ({hotkey})",
    "control.hotkey_card_title": "Phím tắt toàn cục",
    "control.btn_apply": "Áp dụng",
    "control.hotkey_initializing": "Đang khởi tạo phím tắt...",
    "control.hotkey_active": "Đang hoạt động: {hotkey}",
    "control.hotkey_conflict_default": "Xung đột phím tắt — hãy chọn tổ hợp phím khác.",
    "control.hotkey_kept_suffix": " (Phím hiện tại vẫn giữ: {hotkey})",
    "control.hotkey_conflict_status": "Xung đột phím tắt: {detail}{suffix}",
    "control.hotkey_hint_default": (
        "Nhấp vào ô rồi nhấn tổ hợp phím. Nếu không hiện, phím đó đang bị ứng dụng khác "
        "chiếm giữ trên Windows."
    ),
    "control.save_dir_title": "Thư mục lưu mặc định",
    "control.btn_browse_dir": "Chọn thư mục...",
    "control.dialog_browse_dir": "Chọn thư mục lưu ảnh mặc định",
    "control.chk_auto_paste": "Tự dán (Ctrl+V) sau khi mở app chat (tuyệt đối không tự gửi Enter)",
    "control.chk_share_original_file": "Gửi file PNG gốc không nén khi chia sẻ lên app chat",
    "control.chk_autostart": "Khởi động cùng Windows (chạy ngầm dưới khay hệ thống)",
    "control.chk_autostart_dev_mode_tip": (
        "Chỉ khả dụng trên bản đóng gói QuickCap (.exe), không áp dụng khi chạy từ mã nguồn (.venv)."
    ),
    "control.chk_autostart_disabled_by_windows_tip": (
        "QuickCap đang bị tắt khởi động trong Windows Task Manager / Startup Settings — tick lại để bật."
    ),
    "control.btn_hide_tray": "Ẩn xuống khay hệ thống",
    "control.btn_quit": "Thoát hoàn toàn",
    "hotkey_edit.placeholder": "Nhấn tổ hợp phím (vd: Ctrl+Shift+A)",
    "hotkey_edit.tooltip": (
        "Bấm vào ô này rồi nhấn tổ hợp phím mới (vd: Ctrl+Shift+A hoặc PrintScreen).\n"
        "Nếu tổ hợp phím không hiện khi nhấn, phím đó đang được ứng dụng khác chiếm giữ "
        "trên Windows — hãy thử tổ hợp khác."
    ),
    "hotkey_edit.occupied_hint": (
        "Tổ hợp phím không được chuyển vào ô nhập — có thể đang bị ứng dụng khác chiếm giữ "
        "trên Windows. Hãy chọn tổ hợp khác."
    ),
    "hotkey.err_must_be_string": "Phím tắt phải là chuỗi ký tự.",
    "hotkey.err_empty": "Phím tắt không được để trống.",
    "hotkey.err_invalid_format": "Định dạng phím tắt không hợp lệ: '{hotkey}'.",
    "hotkey.err_duplicate_modifier": "Phím bổ trợ bị lặp trong '{hotkey}'.",
    "hotkey.err_multiple_main_keys": "Chỉ được phép có một phím chính trong '{hotkey}'.",
    "hotkey.err_unsupported_key": "Phím không được hỗ trợ trong '{hotkey}': '{token}'.",
    "hotkey.err_missing_main_key": "Thiếu phím chính trong '{hotkey}'.",
    "hotkey.err_modifier_required": (
        "Phím '{key}' bắt buộc đi kèm ít nhất một phím bổ trợ (Ctrl/Alt/Shift/Win)."
    ),
    "hotkey.err_already_registered": (
        "Phím tắt '{hotkey}' đang bị ứng dụng khác chiếm dụng — hãy chọn tổ hợp phím khác."
    ),
    "hotkey.err_win32_register_failed": "Không thể đăng ký phím tắt '{hotkey}' (Win32 error {code}).",
    "tray.action_capture": "Chụp màn hình ({hotkey})",
    "tray.action_open": "Mở bảng điều khiển",
    "tray.action_check_update": "Kiểm tra cập nhật",
    "tray.action_apply_update": "Cập nhật lên v{version}...",
    "tray.action_quit": "Thoát",
    "tray.tooltip_active": "{app} — Phím tắt: {hotkey}",
    "tray.tooltip_conflict": "{app} — Cảnh báo: phím tắt '{hotkey}' bị xung đột",
    "toolbar.tool_select": "Chọn",
    "toolbar.tool_select_tip": "Chọn & chỉnh sửa (V)",
    "toolbar.tool_rect_tip": "Ô vuông / chữ nhật (R) — giữ Shift để vẽ vuông",
    "toolbar.tool_ellipse_tip": "Hình tròn / elip (E) — giữ Shift để vẽ tròn đều",
    "toolbar.tool_arrow_tip": "Mũi tên (A) — giữ Shift khóa góc 45°",
    "toolbar.tool_text_tip": "Ghi chú chữ (T)",
    "toolbar.tool_highlighter_tip": "Bôi sáng văn bản (H) — kéo hình chữ nhật, giữ Shift vẽ vuông",
    "toolbar.tool_mosaic_tip": (
        "Làm mờ Mosaic (M) — kéo hình chữ nhật che thông tin, giữ Shift vẽ vuông"
    ),
    "toolbar.undo_tip": "Hoàn tác (Ctrl+Z)",
    "toolbar.redo_tip": "Làm lại (Ctrl+Y)",
    "toolbar.copy": "Copy",
    "toolbar.copy_tip": "Copy vào Clipboard (Ctrl+C)",
    "toolbar.save": "Lưu",
    "toolbar.save_tip": "Lưu ảnh chọn thư mục (Ctrl+S)",
    "toolbar.share": "Chia sẻ ▾",
    "toolbar.share_tip": "Chia sẻ nhanh lên app chat PC / Windows Share",
    "toolbar.drag": "Kéo thả",
    "toolbar.drag_tip": "Nhấn giữ và kéo thả trực tiếp file PNG vào khung chat",
    "toolbar.close_tip": "Đóng phiên chụp (Esc)",
    "toolbar.lbl_color": "Màu:",
    "toolbar.swatch_tip": "Màu {hex}",
    "toolbar.lbl_stroke": "Nét:",
    "toolbar.stroke_tip": "Độ dày nét {width}px",
    "toolbar.lbl_font": "Cỡ chữ:",
    "toolbar.font_tip": "Cỡ chữ {size}pt",
    "toolbar.lbl_hl_color": "Màu dạ quang:",
    "toolbar.hl_swatch_tip": "Bôi sáng màu {name} ({hex})",
    "color.hl_yellow": "Vàng",
    "color.hl_green": "Xanh lá",
    "color.hl_cyan": "Xanh lơ",
    "color.hl_pink": "Hồng",
    "color.hl_orange": "Cam",
    "toolbar.lbl_mosaic": "Độ mờ:",
    "toolbar.mosaic_low": "Nhẹ",
    "toolbar.mosaic_low_tip": "Làm mờ nhẹ (ô 8px)",
    "toolbar.mosaic_medium": "Vừa",
    "toolbar.mosaic_medium_tip": "Làm mờ vừa — mặc định (ô 12px)",
    "toolbar.mosaic_high": "Mạnh",
    "toolbar.mosaic_high_tip": "Làm mờ mạnh (ô 18px)",
    "toolbar.select_empty_hint": "Chọn đối tượng để sửa thuộc tính, di chuyển hoặc nhấn Del để xóa",
    "share.header": "Chia sẻ nhanh lên ứng dụng chat",
    "share.empty_targets": "Không phát hiện app chat nào đang mở — bấm Copy hoặc kéo thả ảnh",
    "share.btn_drag": "Kéo thả ảnh PNG vào khung chat",
    "share.btn_drag_tip": "Nhấn giữ chuột trái và kéo thả trực tiếp file ảnh PNG vào Zalo/Telegram/Discord",
    "share.btn_win_share": "Chia sẻ qua Windows...",
    "share.btn_copy": "Copy vào Clipboard (Ctrl+C)",
    "share.minimized_suffix": " (thu nhỏ)",
    "share.minimized_tooltip_suffix": " (đang thu nhỏ)",
    "dialog.save_title": "Lưu ảnh chụp QuickCap",
    "dialog.save_filter": "Ảnh PNG (*.png);;Ảnh JPEG (*.jpg *.jpeg)",
    "notify.capture_failed": "Không thể chụp vùng màn hình: {error}",
    "notify.recapture_failed": "Không thể chụp lại vùng chọn: {error}",
    "notify.save_error_title": "QuickCap — Lỗi lưu ảnh",
    "notify.save_error_default": "Không thể lưu file ảnh.",
    "notify.save_success": "Đã lưu ảnh tại {path}",
    "notify.drag_success": "Đã kéo thả ảnh thành công",
    "notify.drag_failed": "Không thể kéo thả ảnh: {error}",
    "export.err_empty_image": "Ảnh rỗng không thể lưu.",
    "export.err_save_failed": "QImage.save({fmt}) tạo file rỗng hoặc thất bại.",
    "export.clipboard_failed": "Không thể ghi vào Clipboard ({error}).",
    "export.clipboard_success": "Đã copy ảnh vào Clipboard",
    "export.chat_clipboard_failed": "Không thể copy ảnh vào Clipboard ({error}).",
    "export.chat_focus_blocked": (
        "Đã copy ảnh vào Clipboard — không thể tự bật {target} (ứng dụng chạy quyền cao hơn), "
        "hãy mở cửa sổ chat và nhấn Ctrl+V."
    ),
    "export.chat_autopaste_success": (
        "Đã dán ảnh (Ctrl+V) vào {target} — hãy kiểm tra và tự nhấn Enter để gửi."
    ),
    "export.chat_autopaste_fallback": "Đã copy ảnh & bật {target} — nhấn Ctrl+V để dán.",
    "export.chat_focus_success": "Đã copy ảnh & bật {target} — nhấn Ctrl+V để dán",
    "export.win_share_opened": "Đã mở bảng Chia sẻ Windows.",
    "export.explorer_fallback_success": "Đã copy ảnh và mở thư mục chứa file để chia sẻ",
    "export.explorer_fallback_failed": "Đã copy ảnh vào Clipboard nhưng không thể mở Explorer.",
    "update.dialog_title": "Cập nhật QuickCap",
    "update.dialog_heading": "Phiên bản mới QuickCap v{target} đã sẵn sàng",
    "update.dialog_body": (
        "Bản cập nhật v{target} đã được tải sẵn và xác thực (hiện tại: v{current}). "
        "Nhấn OK để cập nhật và khởi động lại ứng dụng."
    ),
    "update.dialog_notes_label": "Nội dung thay đổi:",
    "update.dialog_notes_empty": "Không có ghi chú phát hành bổ sung.",
    "update.dialog_btn_ok": "OK",
    "update.dialog_btn_later": "Để sau",
    "update.notify_ready": (
        "QuickCap v{version} đã tải sẵn — bấm nút Cập nhật trên bảng điều khiển "
        "hoặc chọn Cập nhật ở khay hệ thống."
    ),
    "update.notify_up_to_date": "QuickCap v{version} là phiên bản mới nhất.",
    "update.notify_checking": "Đang kiểm tra bản cập nhật mới...",
    "update.notify_check_failed": "Không thể kiểm tra cập nhật lúc này ({reason}).",
    "update.notify_succeeded": "QuickCap đã được cập nhật thành công lên v{version}.",
    "update.notify_apply_failed": (
        "Cập nhật lên v{target} chưa hoàn tất ({detail}). Xem log: {log_path}"
    ),
    "update.err_capture_active": (
        "Vui lòng hoàn tất hoặc đóng phiên chụp màn hình hiện tại trước khi cập nhật."
    ),
    "update.err_msi_busy": (
        "Windows Installer đang bận cài đặt ứng dụng khác — vui lòng thử lại sau vài giây."
    ),
    "update.err_dev_mode": (
        "Đang chạy từ mã nguồn (.venv) — không hỗ trợ tự chạy bộ cài MSI đè lên bản cài đặt hệ thống."
    ),
    "update.err_verify_failed": (
        "Gói cập nhật không vượt qua bước xác thực toàn vẹn ({detail}). "
        "Hệ thống sẽ tải lại ở lần kiểm tra kế tiếp."
    ),
    "update.err_launch_failed": "Không thể khởi chạy trình cài đặt Windows Installer ({detail}).",
}
