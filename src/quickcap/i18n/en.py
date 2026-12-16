"""English UI message catalog for QuickCap."""

from __future__ import annotations

EN_MESSAGES: dict[str, str] = {
    "app.cli_description": "QuickCap — Windows screenshot & fast annotation utility.",
    "app.cli_help_tray": "Start minimized in the System Tray without showing the control window.",
    "app.cli_help_debug": "Enable DEBUG logging (with stderr when launched via python.exe).",
    "app.notify_autostart_failed": "Failed to update Windows startup setting: {error}",
    "app.notify_hidden_to_tray": "QuickCap is still running in the system tray",
    "autostart.err_dev_mode": (
        "Running from source (.venv) — Start with Windows is only available in the packaged QuickCap (.exe) app."
    ),
    "control.header_title": "{app} — Screenshot & Quick Annotation",
    "control.btn_update_ready": "Update",
    "control.btn_update_ready_tip": "QuickCap v{version} is ready — click to update",
    "control.language_tooltip": "Select interface language / Chọn ngôn ngữ giao diện",
    "control.btn_capture_now": "Capture Screen Now  ({hotkey})",
    "control.hotkey_card_title": "Global Hotkey",
    "control.btn_apply": "Apply",
    "control.hotkey_initializing": "Initializing hotkey...",
    "control.hotkey_active": "Active: {hotkey}",
    "control.hotkey_conflict_default": "Hotkey conflict — please choose another shortcut.",
    "control.hotkey_kept_suffix": " (Current hotkey kept: {hotkey})",
    "control.hotkey_conflict_status": "Hotkey conflict: {detail}{suffix}",
    "control.hotkey_hint_default": (
        "Click the box and press a key combination. If nothing appears, another Windows app "
        "has already claimed that shortcut."
    ),
    "control.save_dir_title": "Default Save Folder",
    "control.btn_browse_dir": "Browse...",
    "control.dialog_browse_dir": "Select Default Save Folder",
    "control.chk_auto_paste": "Auto-paste (Ctrl+V) after focusing chat app (never auto-sends Enter)",
    "control.chk_share_original_file": "Send original uncompressed PNG file to chat apps",
    "control.chk_autostart": "Start with Windows (run minimized in system tray)",
    "control.chk_autostart_dev_mode_tip": (
        "Only available in the packaged QuickCap (.exe) app; disabled when running from source (.venv)."
    ),
    "control.chk_autostart_disabled_by_windows_tip": (
        "QuickCap startup is disabled in Windows Task Manager / Startup Settings — check again to re-enable."
    ),
    "control.btn_hide_tray": "Hide to System Tray",
    "control.btn_quit": "Quit Completely",
    "hotkey_edit.placeholder": "Press shortcut (e.g. Ctrl+Shift+A)",
    "hotkey_edit.tooltip": (
        "Click here and press a new key combination (e.g. Ctrl+Shift+A or PrintScreen).\n"
        "If nothing appears when pressed, another app on Windows has already claimed that "
        "shortcut — try another combination."
    ),
    "hotkey_edit.occupied_hint": (
        "The shortcut was not delivered to this input — it may already be claimed by another "
        "Windows app. Please choose another shortcut."
    ),
    "hotkey.err_must_be_string": "Hotkey must be a text string.",
    "hotkey.err_empty": "Hotkey cannot be empty.",
    "hotkey.err_invalid_format": "Invalid hotkey format: '{hotkey}'.",
    "hotkey.err_duplicate_modifier": "Duplicate modifier key in '{hotkey}'.",
    "hotkey.err_multiple_main_keys": "Only one main key is allowed in '{hotkey}'.",
    "hotkey.err_unsupported_key": "Unsupported key in '{hotkey}': '{token}'.",
    "hotkey.err_missing_main_key": "Missing main key in '{hotkey}'.",
    "hotkey.err_modifier_required": (
        "Key '{key}' requires at least one modifier key (Ctrl/Alt/Shift/Win)."
    ),
    "hotkey.err_already_registered": (
        "Hotkey '{hotkey}' is already in use by another app — please choose another combination."
    ),
    "hotkey.err_win32_register_failed": "Unable to register hotkey '{hotkey}' (Win32 error {code}).",
    "tray.action_capture": "Capture Screen ({hotkey})",
    "tray.action_open": "Open Control Panel",
    "tray.action_check_update": "Check for Updates",
    "tray.action_apply_update": "Update to v{version}...",
    "tray.action_quit": "Exit",
    "tray.tooltip_active": "{app} — Hotkey: {hotkey}",
    "tray.tooltip_conflict": "{app} — Warning: hotkey '{hotkey}' has a conflict",
    "toolbar.tool_select": "Select",
    "toolbar.tool_select_tip": "Select & edit (V)",
    "toolbar.tool_rect_tip": "Rectangle / Square (R) — hold Shift for square",
    "toolbar.tool_ellipse_tip": "Ellipse / Circle (E) — hold Shift for circle",
    "toolbar.tool_arrow_tip": "Arrow (A) — hold Shift to snap 45°",
    "toolbar.tool_text_tip": "Text note (T)",
    "toolbar.tool_highlighter_tip": "Highlighter (H) — drag a rectangle, hold Shift for square",
    "toolbar.tool_mosaic_tip": (
        "Mosaic Blur (M) — drag a rectangle to redact, hold Shift for square"
    ),
    "toolbar.undo_tip": "Undo (Ctrl+Z)",
    "toolbar.redo_tip": "Redo (Ctrl+Y)",
    "toolbar.copy": "Copy",
    "toolbar.copy_tip": "Copy to Clipboard (Ctrl+C)",
    "toolbar.save": "Save",
    "toolbar.save_tip": "Save image to folder (Ctrl+S)",
    "toolbar.share": "Share ▾",
    "toolbar.share_tip": "Quick-share to PC chat apps / Windows Share",
    "toolbar.drag": "Drag",
    "toolbar.drag_tip": "Press and drag PNG file directly into a chat window",
    "toolbar.close_tip": "Close capture session (Esc)",
    "toolbar.lbl_color": "Color:",
    "toolbar.swatch_tip": "Color {hex}",
    "toolbar.lbl_stroke": "Width:",
    "toolbar.stroke_tip": "Stroke width {width}px",
    "toolbar.lbl_font": "Size:",
    "toolbar.font_tip": "Font size {size}pt",
    "toolbar.lbl_hl_color": "Highlight:",
    "toolbar.hl_swatch_tip": "Highlight {name} ({hex})",
    "color.hl_yellow": "Yellow",
    "color.hl_green": "Green",
    "color.hl_cyan": "Cyan",
    "color.hl_pink": "Pink",
    "color.hl_orange": "Orange",
    "toolbar.lbl_mosaic": "Blur:",
    "toolbar.mosaic_low": "Low",
    "toolbar.mosaic_low_tip": "Light mosaic (8px blocks)",
    "toolbar.mosaic_medium": "Med",
    "toolbar.mosaic_medium_tip": "Medium mosaic — default (12px blocks)",
    "toolbar.mosaic_high": "High",
    "toolbar.mosaic_high_tip": "Strong mosaic (18px blocks)",
    "toolbar.select_empty_hint": "Click an item to edit, drag to move, or press Del to delete",
    "share.header": "Quick-Share to Chat Apps",
    "share.empty_targets": "No running chat apps detected — use Copy or Drag & Drop",
    "share.btn_drag": "Drag PNG image into chat window",
    "share.btn_drag_tip": "Hold left mouse button and drag the PNG file directly into Zalo/Telegram/Discord",
    "share.btn_win_share": "Share via Windows...",
    "share.btn_copy": "Copy to Clipboard (Ctrl+C)",
    "share.minimized_suffix": " (minimized)",
    "share.minimized_tooltip_suffix": " (minimized)",
    "dialog.save_title": "Save QuickCap Screenshot",
    "dialog.save_filter": "PNG Image (*.png);;JPEG Image (*.jpg *.jpeg)",
    "notify.capture_failed": "Failed to capture screen region: {error}",
    "notify.recapture_failed": "Failed to re-capture selection: {error}",
    "notify.save_error_title": "QuickCap — Save Error",
    "notify.save_error_default": "Could not save image file.",
    "notify.save_success": "Saved image to {path}",
    "notify.drag_success": "Dragged image successfully",
    "notify.drag_failed": "Failed to drag image: {error}",
    "export.err_empty_image": "Cannot save an empty image.",
    "export.err_save_failed": "QImage.save({fmt}) produced an empty file or failed.",
    "export.clipboard_failed": "Failed to write to Clipboard ({error}).",
    "export.clipboard_success": "Copied image to Clipboard",
    "export.chat_clipboard_failed": "Failed to copy image to Clipboard ({error}).",
    "export.chat_focus_blocked": (
        "Copied image to Clipboard — could not focus {target} (elevated app), "
        "please open the chat window and press Ctrl+V."
    ),
    "export.chat_autopaste_success": (
        "Pasted image (Ctrl+V) into {target} — please review and press Enter manually to send."
    ),
    "export.chat_autopaste_fallback": "Copied image & focused {target} — press Ctrl+V to paste.",
    "export.chat_focus_success": "Copied image & focused {target} — press Ctrl+V to paste",
    "export.win_share_opened": "Opened Windows Share sheet.",
    "export.explorer_fallback_success": "Copied image and opened file folder for sharing",
    "export.explorer_fallback_failed": "Copied image to Clipboard, but could not open Explorer.",
    "update.dialog_title": "QuickCap Update",
    "update.dialog_heading": "QuickCap v{target} is ready to install",
    "update.dialog_body": (
        "Update v{target} has been downloaded and verified (current: v{current}). "
        "Click OK to install and restart QuickCap."
    ),
    "update.dialog_notes_label": "Release notes:",
    "update.dialog_notes_empty": "No additional release notes.",
    "update.dialog_btn_ok": "OK",
    "update.dialog_btn_later": "Later",
    "update.notify_ready": (
        "QuickCap v{version} is ready — click Update in the control panel or system tray."
    ),
    "update.notify_up_to_date": "QuickCap v{version} is up to date.",
    "update.notify_checking": "Checking for updates...",
    "update.notify_check_failed": "Could not check for updates right now ({reason}).",
    "update.notify_succeeded": "QuickCap has been updated to v{version}.",
    "update.notify_apply_failed": (
        "Update to v{target} did not complete ({detail}). See log: {log_path}"
    ),
    "update.err_capture_active": (
        "Please finish or close the active capture session before updating."
    ),
    "update.err_msi_busy": (
        "Windows Installer is busy with another installation — please try again in a few seconds."
    ),
    "update.err_dev_mode": (
        "Running from source (.venv) — automatic MSI installation is disabled in development mode."
    ),
    "update.err_verify_failed": (
        "The update package failed integrity verification ({detail}). "
        "QuickCap will re-download it on the next check."
    ),
    "update.err_launch_failed": "Could not launch Windows Installer ({detail}).",
}
