"""
主窗口模块
四个页面：实时转写 | 会议纪要 | 历史记录 | 设置
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import (
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    pyqtProperty,
    pyqtSlot,
)
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStatusBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from capture import AudioCapture
from config import (
    APP_NAME, APP_VERSION, SERVER_WS_URL,
    VAD_ENABLED, VAD_START_THRESHOLD, VAD_STOP_THRESHOLD,
    VAD_STOP_DELAY_SEC, VAD_START_CONFIRM_MS,
)
from ws_client import WsClient

# Local storage directory for session JSON files
DATA_DIR = Path(os.path.expanduser("~")) / "MeetingRecorder"
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Settings file for remembering user preferences (e.g. selected mic)
_SETTINGS_FILE = DATA_DIR / "settings.json"

def _load_settings() -> dict:
    try:
        return json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _save_settings(settings: dict):
    try:
        _SETTINGS_FILE.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Custom widgets
# ---------------------------------------------------------------------------


class LevelMeter(QWidget):
    """Vertical bar-graph audio level indicator."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._level = 0
        self.setFixedSize(28, 80)
        self.setToolTip("当前麦克风音量")

    def set_level(self, level: int) -> None:
        self._level = max(0, min(100, level))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        bar_count = 10
        gap = 2
        bar_h = (h - gap * (bar_count - 1)) // bar_count
        filled = int(self._level / 100 * bar_count)

        for i in range(bar_count):
            y = h - (i + 1) * (bar_h + gap)
            rect = QRect(2, y, w - 4, bar_h)
            if i < filled:
                if i >= 8:
                    color = QColor("#E53935")
                elif i >= 6:
                    color = QColor("#FFA726")
                else:
                    color = QColor("#2E9C52")
            else:
                color = QColor("#D0D7E3")
            painter.fillRect(rect, color)


class BlinkButton(QPushButton):
    """A QPushButton that can blink (opacity animation) when recording."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self._blink_timer = QTimer(self)
        self._blink_timer.timeout.connect(self._toggle_blink)
        self._blink_state = True

    def start_blink(self) -> None:
        self._blink_timer.start(600)

    def stop_blink(self) -> None:
        self._blink_timer.stop()
        self.setStyleSheet("")

    def _toggle_blink(self) -> None:
        self._blink_state = not self._blink_state
        if self._blink_state:
            self.setStyleSheet("")
        else:
            self.setStyleSheet("background-color: #b71c1c; color: white;")


# ---------------------------------------------------------------------------
# Page: 实时转写
# ---------------------------------------------------------------------------


class TranscribePage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(12)
        root.setContentsMargins(20, 16, 20, 16)

        # --- Top row: topic + mic
        top_row = QHBoxLayout()

        topic_label = QLabel("会议主题：")
        topic_label.setObjectName("fieldLabel")
        self.topic_input = QLineEdit()
        self.topic_input.setPlaceholderText("请输入会议主题（可选）")
        self.topic_input.setMinimumWidth(260)

        mic_label = QLabel("麦克风：")
        mic_label.setObjectName("fieldLabel")
        self.mic_combo = QComboBox()
        self.mic_combo.setMinimumWidth(200)
        self._refresh_mic_list()
        self.mic_combo.currentIndexChanged.connect(self._on_mic_changed)

        refresh_btn = QPushButton("刷新")
        refresh_btn.setObjectName("smallBtn")
        refresh_btn.setFixedWidth(52)
        refresh_btn.clicked.connect(self._refresh_mic_list)

        top_row.addWidget(topic_label)
        top_row.addWidget(self.topic_input, 2)
        top_row.addSpacing(16)
        top_row.addWidget(mic_label)
        top_row.addWidget(self.mic_combo, 2)
        top_row.addWidget(refresh_btn)
        root.addLayout(top_row)

        # --- Level meter + buttons row
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(12)

        level_group = QVBoxLayout()
        level_lbl = QLabel("音量")
        level_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        level_lbl.setObjectName("smallLabel")
        self.level_meter = LevelMeter()
        level_group.addWidget(self.level_meter, alignment=Qt.AlignmentFlag.AlignHCenter)
        level_group.addWidget(level_lbl)

        ctrl_row.addLayout(level_group)
        ctrl_row.addSpacing(12)

        self.start_btn = BlinkButton("开始录音")
        self.start_btn.setObjectName("startBtn")
        self.start_btn.setFixedHeight(44)
        self.start_btn.setMinimumWidth(110)

        self.pause_btn = QPushButton("暂停")
        self.pause_btn.setObjectName("pauseBtn")
        self.pause_btn.setFixedHeight(44)
        self.pause_btn.setMinimumWidth(90)
        self.pause_btn.setEnabled(False)

        self.stop_btn = QPushButton("停止")
        self.stop_btn.setObjectName("stopBtn")
        self.stop_btn.setFixedHeight(44)
        self.stop_btn.setMinimumWidth(90)
        self.stop_btn.setEnabled(False)

        self.timer_label = QLabel("00:00:00")
        self.timer_label.setObjectName("timerLabel")
        self.timer_label.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        ctrl_row.addWidget(self.start_btn)
        ctrl_row.addWidget(self.pause_btn)
        ctrl_row.addWidget(self.stop_btn)
        ctrl_row.addSpacing(12)
        ctrl_row.addWidget(self.timer_label)
        ctrl_row.addSpacing(16)

        # VAD auto control
        from PyQt6.QtWidgets import QCheckBox
        self.vad_checkbox = QCheckBox("自动启停")
        self.vad_checkbox.setChecked(VAD_ENABLED)
        self.vad_checkbox.setToolTip(
            f"检测到声音自动开始录音，静音{VAD_STOP_DELAY_SEC}秒后自动停止"
        )
        ctrl_row.addWidget(self.vad_checkbox)

        self.vad_status_label = QLabel("")
        self.vad_status_label.setObjectName("smallLabel")
        ctrl_row.addWidget(self.vad_status_label)
        ctrl_row.addStretch()

        root.addLayout(ctrl_row)

        # --- Transcript area
        transcript_lbl = QLabel("实时转写：")
        transcript_lbl.setObjectName("sectionLabel")
        root.addWidget(transcript_lbl)

        self.transcript_edit = QTextEdit()
        self.transcript_edit.setReadOnly(True)
        self.transcript_edit.setObjectName("transcriptEdit")
        self.transcript_edit.setPlaceholderText("转写内容将在这里实时显示…")
        root.addWidget(self.transcript_edit, 1)

        # --- Partial result label
        self.partial_label = QLabel("")
        self.partial_label.setObjectName("partialLabel")
        self.partial_label.setWordWrap(True)
        root.addWidget(self.partial_label)

    def _refresh_mic_list(self):
        self.mic_combo.blockSignals(True)
        self.mic_combo.clear()
        devices = AudioCapture.list_devices()
        if not devices:
            self.mic_combo.addItem("未检测到麦克风", -1)
            self.mic_combo.blockSignals(False)
            return

        # Try to restore saved device by name
        saved = _load_settings()
        saved_name = saved.get("mic_device_name", "")

        preferred = AudioCapture.preferred_device_index()
        saved_match = -1

        for d in devices:
            name = d["name"]
            tag = ""
            if "MAXHUB" in name.upper():
                tag = " [推荐]"
            elif "USB" in name.upper():
                tag = " [USB]"
            self.mic_combo.addItem(f"{name}{tag}", d["index"])
            # Match by saved device name
            if saved_name and saved_name in name:
                saved_match = self.mic_combo.count() - 1

        if saved_match >= 0:
            self.mic_combo.setCurrentIndex(saved_match)
        else:
            # Fallback to auto-preferred
            for i in range(self.mic_combo.count()):
                if self.mic_combo.itemData(i) == preferred:
                    self.mic_combo.setCurrentIndex(i)
                    break
        self.mic_combo.blockSignals(False)

    def _on_mic_changed(self, index: int):
        """Save selected mic name to settings."""
        name = self.mic_combo.currentText().replace(" [推荐]", "").replace(" [USB]", "").strip()
        if name and name != "未检测到麦克风":
            settings = _load_settings()
            settings["mic_device_name"] = name
            _save_settings(settings)

    def get_selected_device_index(self) -> Optional[int]:
        idx = self.mic_combo.currentData()
        return None if idx == -1 else idx

    def append_final(self, text: str) -> None:
        cursor = self.transcript_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if self.transcript_edit.toPlainText():
            cursor.insertText("\n")
        cursor.insertText(text)
        self.transcript_edit.setTextCursor(cursor)
        self.transcript_edit.ensureCursorVisible()
        self.partial_label.setText("")

    def set_partial(self, text: str) -> None:
        self.partial_label.setText(f"…{text}")

    def set_processing(self, msg: str) -> None:
        self.partial_label.setText(f"[{msg}]")

    def clear_transcript(self) -> None:
        self.transcript_edit.clear()
        self.partial_label.setText("")

    def get_transcript(self) -> str:
        return self.transcript_edit.toPlainText()


# ---------------------------------------------------------------------------
# Page: 会议纪要
# ---------------------------------------------------------------------------


class MinutesPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(12)
        root.setContentsMargins(20, 16, 20, 16)

        # Summary
        summary_lbl = QLabel("会议摘要：")
        summary_lbl.setObjectName("sectionLabel")
        root.addWidget(summary_lbl)

        self.summary_edit = QTextEdit()
        self.summary_edit.setObjectName("minutesEdit")
        self.summary_edit.setPlaceholderText("录音结束后，会议摘要将自动填入，也可手动编辑…")
        root.addWidget(self.summary_edit, 2)

        # Action items
        todo_lbl = QLabel("待办事项：")
        todo_lbl.setObjectName("sectionLabel")
        root.addWidget(todo_lbl)

        self.todo_edit = QTextEdit()
        self.todo_edit.setObjectName("minutesEdit")
        self.todo_edit.setPlaceholderText("- 待办事项将自动提取，每行一条，可手动修改…")
        root.addWidget(self.todo_edit, 1)

        # Processing hint
        self.hint_label = QLabel("")
        self.hint_label.setObjectName("hintLabel")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.hint_label)

        # Buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()

        self.copy_btn = QPushButton("复制到剪贴板")
        self.copy_btn.setObjectName("actionBtn")
        self.copy_btn.clicked.connect(self._copy_to_clipboard)

        self.save_btn = QPushButton("保存为 Markdown")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.clicked.connect(self._save_markdown)

        btn_row.addWidget(self.copy_btn)
        btn_row.addSpacing(8)
        btn_row.addWidget(self.save_btn)
        root.addLayout(btn_row)

    def set_minutes(self, data: dict) -> None:
        self.hint_label.setText("")
        summary = data.get("summary", data.get("text", ""))
        self.summary_edit.setPlainText(summary)
        todos = data.get("action_items", data.get("todos", []))
        if isinstance(todos, list):
            lines = []
            for t in todos:
                if isinstance(t, dict):
                    action = t.get("action", "")
                    owner = t.get("owner", "")
                    deadline = t.get("deadline", "")
                    parts = [f"- {action}"]
                    if owner and owner != "unknown":
                        parts.append(f"（{owner}）")
                    if deadline and deadline != "TBD":
                        parts.append(f"  截止：{deadline}")
                    lines.append("".join(parts))
                else:
                    lines.append(f"- {t}")
            self.todo_edit.setPlainText("\n".join(lines))
        else:
            self.todo_edit.setPlainText(str(todos))

    def set_hint(self, msg: str) -> None:
        self.hint_label.setText(msg)

    def build_markdown(self, topic: str = "", timestamp: str = "") -> str:
        lines = [f"# 会议纪要"]
        if topic:
            lines.append(f"\n**主题：** {topic}")
        if timestamp:
            lines.append(f"\n**时间：** {timestamp}")
        lines.append("\n---\n")
        lines.append("## 会议摘要\n")
        lines.append(self.summary_edit.toPlainText())
        lines.append("\n\n## 待办事项\n")
        lines.append(self.todo_edit.toPlainText())
        return "\n".join(lines)

    def _copy_to_clipboard(self) -> None:
        md = self.build_markdown()
        QApplication.clipboard().setText(md)
        QMessageBox.information(self, "已复制", "会议纪要已复制到剪贴板。")

    def _save_markdown(self) -> None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"会议纪要_{ts}.md"
        path, _ = QFileDialog.getSaveFileName(
            self, "保存会议纪要", str(Path.home() / default_name), "Markdown 文件 (*.md)"
        )
        if path:
            Path(path).write_text(self.build_markdown(timestamp=ts), encoding="utf-8")
            QMessageBox.information(self, "已保存", f"文件已保存到：\n{path}")


# ---------------------------------------------------------------------------
# Page: 历史记录
# ---------------------------------------------------------------------------


class HistoryPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._server_url_fn = None  # callable that returns ws URL
        self._build_ui()

    def set_server_url_fn(self, fn):
        """Set a callable that returns the current WS URL (from settings)."""
        self._server_url_fn = fn

    def _get_api_base(self) -> str:
        """Derive HTTP API base URL from the WS URL."""
        ws_url = SERVER_WS_URL
        if self._server_url_fn:
            ws_url = self._server_url_fn()
        # ws://192.168.0.151:8766 -> http://192.168.0.151:8780
        host = ws_url.replace("ws://", "").replace("wss://", "").split(":")[0]
        return f"http://{host}:8780"

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(10)
        root.setContentsMargins(20, 16, 20, 16)

        search_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索会议主题或内容…")
        self.search_input.textChanged.connect(self._filter)
        refresh_btn = QPushButton("刷新列表")
        refresh_btn.setObjectName("smallBtn")
        refresh_btn.clicked.connect(self.refresh)
        search_row.addWidget(self.search_input)
        search_row.addWidget(refresh_btn)
        root.addLayout(search_row)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("historyList")
        self.list_widget.itemDoubleClicked.connect(self._open_item)
        root.addWidget(self.list_widget, 1)

        hint = QLabel("双击条目可查看完整内容")
        hint.setObjectName("smallLabel")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(hint)

    def refresh(self) -> None:
        self._all_items: list[dict] = []
        api_base = self._get_api_base()
        try:
            req = urllib.request.Request(f"{api_base}/api/history", method="GET")
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self._all_items = data.get("records", [])
        except Exception as e:
            print(f"[History] Failed to fetch from server: {e}", flush=True)
            # Fallback to local files
            if DATA_DIR.exists():
                for f in sorted(DATA_DIR.glob("*.json"), reverse=True):
                    try:
                        rec = json.loads(f.read_text(encoding="utf-8"))
                        rec["_file"] = str(f)
                        self._all_items.append(rec)
                    except Exception:
                        pass
        self._render(self._all_items)

    def _render(self, items: list[dict]) -> None:
        self.list_widget.clear()
        for item in items:
            # Support both server format and local format
            ts = item.get("started_at", item.get("timestamp", "未知时间"))
            if "T" in ts:
                try:
                    ts = ts[:19].replace("T", " ")
                except Exception:
                    pass
            topic = item.get("meeting_title", item.get("topic", "（无主题）")) or "（无主题）"
            speaker_count = item.get("speaker_count", "")
            label = f"[{ts}]  {topic}"
            if speaker_count:
                label += f"  —  {speaker_count}人"
            lw_item = QListWidgetItem(label)
            lw_item.setData(Qt.ItemDataRole.UserRole, item)
            self.list_widget.addItem(lw_item)
        if not items:
            self.list_widget.addItem("暂无历史记录")

    def _filter(self, text: str) -> None:
        kw = text.strip().lower()
        if not kw:
            self._render(self._all_items)
            return
        filtered = [
            i
            for i in self._all_items
            if kw in i.get("meeting_title", i.get("topic", "")).lower()
            or kw in i.get("summary", "").lower()
        ]
        self._render(filtered)

    def _open_item(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        # If from server, fetch full detail
        sid = data.get("session_id", "")
        if sid and not data.get("_file"):
            api_base = self._get_api_base()
            try:
                req = urllib.request.Request(f"{api_base}/api/history/{sid}", method="GET")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            except Exception as e:
                print(f"[History] Failed to fetch detail: {e}", flush=True)
        dlg = _HistoryDetailDialog(data, self)
        dlg.exec()


class _HistoryDetailDialog(QDialog):
    def __init__(self, data: dict, parent=None):
        super().__init__(parent)
        title = data.get("meeting_title", data.get("topic", "（无主题）")) or "（无主题）"
        self.setWindowTitle(f"历史记录 — {title}")
        self.resize(680, 580)
        layout = QVBoxLayout(self)

        ts = data.get("started_at", data.get("timestamp", "—"))
        ended = data.get("ended_at", "")
        speaker_count = data.get("speaker_count", "")
        info_parts = [f"时间：{ts}"]
        if ended:
            info_parts.append(f"结束：{ended}")
        if speaker_count:
            info_parts.append(f"说话人：{speaker_count}")
        info = QLabel("　　".join(info_parts))
        info.setObjectName("smallLabel")
        info.setWordWrap(True)
        layout.addWidget(info)

        # Corrected transcript (prefer over raw)
        transcript = data.get("corrected_transcript", data.get("raw_transcript", data.get("transcript", "")))
        transcript_lbl = QLabel("转写内容：")
        transcript_lbl.setObjectName("sectionLabel")
        layout.addWidget(transcript_lbl)

        transcript_edit = QTextEdit()
        transcript_edit.setReadOnly(True)
        transcript_edit.setPlainText(transcript)
        layout.addWidget(transcript_edit, 2)

        summary_lbl = QLabel("摘要：")
        summary_lbl.setObjectName("sectionLabel")
        layout.addWidget(summary_lbl)

        summary_edit = QTextEdit()
        summary_edit.setReadOnly(True)
        summary_edit.setPlainText(data.get("summary", ""))
        layout.addWidget(summary_edit, 1)

        # Todos
        todos = data.get("todos", [])
        if todos:
            todo_lbl = QLabel("待办事项：")
            todo_lbl.setObjectName("sectionLabel")
            layout.addWidget(todo_lbl)
            todo_edit = QTextEdit()
            todo_edit.setReadOnly(True)
            todo_lines = []
            for t in todos:
                action = t.get("action", "")
                owner = t.get("owner", "")
                deadline = t.get("deadline", "")
                todo_lines.append(f"- {action}（负责人：{owner}，截止：{deadline}）")
            todo_edit.setPlainText("\n".join(todo_lines))
            todo_edit.setMaximumHeight(120)
            layout.addWidget(todo_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


# ---------------------------------------------------------------------------
# Dialog: 声纹管理（内嵌网页）
# ---------------------------------------------------------------------------


class SpeakerMgmtDialog(QDialog):
    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("声纹管理")
        self.resize(400, 200)
        self._url = url

        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        layout.setContentsMargins(24, 24, 24, 24)

        hint = QLabel(f"声纹管理页面将在浏览器中打开：\n{url}")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        btn_row = QHBoxLayout()
        open_btn = QPushButton("打开声纹管理")
        open_btn.setObjectName("primaryBtn")
        open_btn.clicked.connect(self._open_browser)
        btn_row.addStretch()
        btn_row.addWidget(open_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        import webbrowser
        webbrowser.open(url)

    def _open_browser(self):
        import webbrowser
        webbrowser.open(self._url)


# ---------------------------------------------------------------------------
# Page: 设置
# ---------------------------------------------------------------------------


class SettingsPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(20)
        root.setContentsMargins(20, 20, 20, 20)

        # Server settings
        server_group = QGroupBox("服务器设置")
        server_group.setObjectName("settingsGroup")
        server_layout = QVBoxLayout(server_group)

        url_row = QHBoxLayout()
        url_label = QLabel("WebSocket 地址：")
        url_label.setObjectName("fieldLabel")
        self.url_input = QLineEdit(SERVER_WS_URL)
        url_row.addWidget(url_label)
        url_row.addWidget(self.url_input)
        server_layout.addLayout(url_row)

        self.test_conn_btn = QPushButton("测试连接")
        self.test_conn_btn.setObjectName("actionBtn")
        self.test_conn_result = QLabel("")
        self.test_conn_result.setObjectName("hintLabel")
        server_layout.addWidget(self.test_conn_btn)
        server_layout.addWidget(self.test_conn_result)

        root.addWidget(server_group)

        # Mic test
        mic_group = QGroupBox("麦克风测试")
        mic_group.setObjectName("settingsGroup")
        mic_layout = QVBoxLayout(mic_group)

        self.test_mic_btn = QPushButton("开始麦克风测试（5 秒）")
        self.test_mic_btn.setObjectName("actionBtn")
        self.test_mic_btn.clicked.connect(self._test_mic)

        self.test_level_meter = LevelMeter()
        self.test_level_label = QLabel("按下按钮后对着麦克风说话")
        self.test_level_label.setObjectName("smallLabel")

        mic_layout.addWidget(self.test_mic_btn)

        meter_row = QHBoxLayout()
        meter_row.addWidget(QLabel("音量："))
        meter_row.addWidget(self.test_level_meter)
        meter_row.addWidget(self.test_level_label)
        meter_row.addStretch()
        mic_layout.addLayout(meter_row)
        root.addWidget(mic_group)

        # Appearance
        appear_group = QGroupBox("外观与模板")
        appear_group.setObjectName("settingsGroup")
        appear_layout = QVBoxLayout(appear_group)
        tmpl_row = QHBoxLayout()
        tmpl_label = QLabel("纪要模板：")
        tmpl_label.setObjectName("fieldLabel")
        self.template_combo = QComboBox()
        self.template_combo.addItems(["标准模板", "简洁模板", "详细模板"])
        tmpl_row.addWidget(tmpl_label)
        tmpl_row.addWidget(self.template_combo)
        tmpl_row.addStretch()
        appear_layout.addLayout(tmpl_row)
        root.addWidget(appear_group)

        # Speaker management
        speaker_group = QGroupBox("声纹管理")
        speaker_group.setObjectName("settingsGroup")
        speaker_layout = QVBoxLayout(speaker_group)

        speaker_hint = QLabel("管理已录入的声纹、录入新声纹、标注未知说话人")
        speaker_hint.setObjectName("smallLabel")
        speaker_hint.setWordWrap(True)
        speaker_layout.addWidget(speaker_hint)

        self.speaker_mgmt_btn = QPushButton("打开声纹管理")
        self.speaker_mgmt_btn.setObjectName("actionBtn")
        self.speaker_mgmt_btn.clicked.connect(self._open_speaker_mgmt)
        speaker_layout.addWidget(self.speaker_mgmt_btn)

        root.addWidget(speaker_group)

        root.addStretch()

        # About
        about = QLabel(f"{APP_NAME} v{APP_VERSION}  |  运行于 Windows")
        about.setObjectName("smallLabel")
        about.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(about)

        # Internal state for mic test
        self._test_capture: Optional[AudioCapture] = None
        self._test_timer = QTimer(self)
        self._test_timer.timeout.connect(self._update_test_level)
        self._test_countdown = 0

    def get_server_url(self) -> str:
        return self.url_input.text().strip() or SERVER_WS_URL

    def _open_speaker_mgmt(self) -> None:
        ws_url = self.get_server_url()
        host = ws_url.replace("ws://", "").replace("wss://", "").split(":")[0]
        url = f"http://{host}:8780/"
        dlg = SpeakerMgmtDialog(url, self)
        dlg.exec()

    def set_conn_result(self, msg: str, ok: bool) -> None:
        color = "#2E9C52" if ok else "#E53935"
        self.test_conn_result.setStyleSheet(f"color: {color};")
        self.test_conn_result.setText(msg)

    def _test_mic(self) -> None:
        if self._test_capture and self._test_capture.isRunning():
            return
        from capture import AudioCapture

        self._test_capture = AudioCapture(
            device_index=AudioCapture.preferred_device_index()
        )
        self._test_capture.start()
        self._test_countdown = 50  # 5 s × 10 ticks/s
        self._test_timer.start(100)
        self.test_level_label.setText("测试中…（5 秒）")
        self.test_mic_btn.setEnabled(False)

    def _update_test_level(self) -> None:
        if self._test_capture:
            self.test_level_meter.set_level(self._test_capture.get_level())
        self._test_countdown -= 1
        if self._test_countdown <= 0:
            self._test_timer.stop()
            if self._test_capture:
                self._test_capture.stop_capture()
                self._test_capture.wait(2000)
                self._test_capture = None
            self.test_level_meter.set_level(0)
            self.test_level_label.setText("测试完成")
            self.test_mic_btn.setEnabled(True)


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME}  v{APP_VERSION}")
        self.resize(900, 700)
        self.setMinimumSize(760, 560)

        # State
        self._recording = False
        self._paused = False
        self._start_ts: float = 0.0
        self._elapsed_secs = 0
        self._capture: Optional[AudioCapture] = None
        self._ws: Optional[WsClient] = None
        self._session_topic = ""
        self._session_transcript = ""

        # VAD state
        self._vad_monitoring = False       # VAD 监听模式（等待声音）
        self._vad_voice_start_ms = 0       # 连续有声开始时间
        self._vad_silence_start: float = 0 # 静音开始时间戳
        self._vad_capture: Optional[AudioCapture] = None  # VAD 监听用的采集

        self._build_ui()
        self._build_status_bar()
        self._connect_signals()

        # Level poll timer
        self._level_timer = QTimer(self)
        self._level_timer.setInterval(80)
        self._level_timer.timeout.connect(self._poll_level)

        # Clock timer
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._tick_clock)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Tab bar
        tab_bar_widget = QWidget()
        tab_bar_widget.setObjectName("tabBar")
        tab_bar_widget.setFixedHeight(48)
        tab_layout = QHBoxLayout(tab_bar_widget)
        tab_layout.setContentsMargins(16, 0, 16, 0)
        tab_layout.setSpacing(4)

        self._tab_buttons: list[QPushButton] = []
        tab_names = ["实时转写", "会议纪要", "历史记录", "设置"]
        for i, name in enumerate(tab_names):
            btn = QPushButton(name)
            btn.setObjectName("tabBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(36)
            btn.setMinimumWidth(90)
            btn.clicked.connect(lambda checked, idx=i: self._switch_tab(idx))
            self._tab_buttons.append(btn)
            tab_layout.addWidget(btn)
        tab_layout.addStretch()
        main_layout.addWidget(tab_bar_widget)

        # Stacked pages
        self._stack = QStackedWidget()
        self.transcribe_page = TranscribePage()
        self.minutes_page = MinutesPage()
        self.history_page = HistoryPage()
        self.settings_page = SettingsPage()
        self.history_page.set_server_url_fn(self.settings_page.get_server_url)
        self._stack.addWidget(self.transcribe_page)
        self._stack.addWidget(self.minutes_page)
        self._stack.addWidget(self.history_page)
        self._stack.addWidget(self.settings_page)
        main_layout.addWidget(self._stack, 1)

        self._switch_tab(0)

    def _build_status_bar(self):
        self._status_conn = QLabel("● 未连接")
        self._status_conn.setObjectName("statusDisconnected")
        self._status_duration = QLabel("时长：00:00:00")
        self._status_speakers = QLabel("说话人：—")

        sb: QStatusBar = self.statusBar()
        sb.addWidget(self._status_conn)
        sb.addPermanentWidget(self._status_speakers)
        sb.addPermanentWidget(self._status_duration)

    def _connect_signals(self):
        tp = self.transcribe_page
        tp.start_btn.clicked.connect(self._on_start_or_vad)
        tp.pause_btn.clicked.connect(self._on_pause)
        tp.stop_btn.clicked.connect(self._on_stop)
        tp.vad_checkbox.toggled.connect(self._on_vad_toggled)
        self.settings_page.test_conn_btn.clicked.connect(self._test_connection)

    # ------------------------------------------------------------------
    # Tab switching
    # ------------------------------------------------------------------

    def _switch_tab(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        for i, btn in enumerate(self._tab_buttons):
            btn.setChecked(i == index)
        if index == 2:
            self.history_page.refresh()

    # ------------------------------------------------------------------
    # Recording control
    # ------------------------------------------------------------------

    @pyqtSlot()
    def _on_start_or_vad(self) -> None:
        """Start button: if VAD is on, enter monitoring mode; otherwise start directly."""
        if self._recording:
            return
        if self._vad_monitoring:
            self._stop_vad_monitoring()
            return
        tp = self.transcribe_page
        if tp.vad_checkbox.isChecked():
            self._start_vad_monitoring()
        else:
            self._on_start()

    @pyqtSlot(bool)
    def _on_vad_toggled(self, checked: bool) -> None:
        if not checked and self._vad_monitoring:
            self._stop_vad_monitoring()

    @pyqtSlot()
    def _on_start(self) -> None:
        if self._recording:
            return

        tp = self.transcribe_page
        topic = tp.topic_input.text().strip()
        device_idx = tp.get_selected_device_index()

        # Validate device
        devices = AudioCapture.list_devices()
        if not devices:
            QMessageBox.warning(self, "无麦克风", "未检测到可用的麦克风设备，请检查连接后重试。")
            return

        tp.clear_transcript()
        self._session_topic = topic
        self._session_transcript = ""
        self._recording = True
        self._paused = False
        self._elapsed_secs = 0
        self._start_ts = time.time()

        # Update UI state
        tp.start_btn.setEnabled(False)
        tp.pause_btn.setEnabled(True)
        tp.stop_btn.setEnabled(True)
        tp.start_btn.start_blink()
        tp.start_btn.setText("录音中…")

        # Start audio capture
        self._capture = AudioCapture(device_index=device_idx)
        self._capture.audio_chunk_ready.connect(self._on_audio_chunk)
        self._capture.error_occurred.connect(self._on_capture_error)
        self._capture.start()

        # Start WebSocket
        self._ws = WsClient()
        self._ws.set_url(self.settings_page.get_server_url())
        self._ws.set_topic(topic)
        self._ws.text_partial.connect(self._on_partial)
        self._ws.text_final.connect(self._on_final)
        self._ws.processing.connect(self._on_processing)
        self._ws.done.connect(self._on_done)
        self._ws.error.connect(self._on_ws_error)
        self._ws.connected.connect(self._on_connected)
        self._ws.start()

        self._level_timer.start()
        self._clock_timer.start()

    @pyqtSlot()
    def _on_pause(self) -> None:
        if not self._recording:
            return
        self._paused = not self._paused
        tp = self.transcribe_page
        if self._paused:
            tp.pause_btn.setText("继续")
            tp.start_btn.stop_blink()
            tp.start_btn.setStyleSheet("background-color: #FFA726; color: white;")
            if self._capture:
                self._capture.set_paused(True)
        else:
            tp.pause_btn.setText("暂停")
            tp.start_btn.setStyleSheet("")
            tp.start_btn.start_blink()
            if self._capture:
                self._capture.set_paused(False)

    @pyqtSlot()
    def _on_stop(self) -> None:
        if not self._recording:
            return

        reply = QMessageBox.question(
            self,
            "停止录音",
            "确定停止录音？\n停止后服务器将生成会议纪要。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._stop_recording()

    def _stop_recording(self) -> None:
        self._recording = False
        self._paused = False
        self._level_timer.stop()
        self._clock_timer.stop()

        tp = self.transcribe_page
        tp.start_btn.stop_blink()
        tp.start_btn.setText("开始录音")
        tp.start_btn.setEnabled(True)
        tp.pause_btn.setEnabled(False)
        tp.pause_btn.setText("暂停")
        tp.stop_btn.setEnabled(False)
        tp.level_meter.set_level(0)

        if self._capture:
            self._capture.stop_capture()
            self._capture.wait(3000)
            self._capture = None

        if self._ws:
            self._ws.request_stop()
            # WsClient will emit done() when server responds, then stop

        self.minutes_page.set_hint("正在生成会议纪要，请稍候…")
        self._switch_tab(1)

        # VAD: auto re-enter monitoring after stop
        if self.transcribe_page.vad_checkbox.isChecked():
            QTimer.singleShot(3000, self._start_vad_monitoring)

    # ------------------------------------------------------------------
    # Audio / WS slots
    # ------------------------------------------------------------------

    _audio_log_count = 0

    @pyqtSlot(bytes)
    def _on_audio_chunk(self, data: bytes) -> None:
        if self._ws:
            self._audio_log_count += 1
            if self._audio_log_count <= 10 or self._audio_log_count % 50 == 0:
                import struct, math
                sc = len(data) // 2
                if sc > 0:
                    samples = struct.unpack(f"<{sc}h", data)
                    rms = math.sqrt(sum(s*s for s in samples) / sc)
                    peak = max(abs(s) for s in samples)
                    print(f"[AUDIO] chunk #{self._audio_log_count}, len={len(data)}, rms={rms:.0f}, peak={peak}", flush=True)
            self._ws.send_audio(data)

    @pyqtSlot(str)
    def _on_partial(self, text: str) -> None:
        self.transcribe_page.set_partial(text)

    @pyqtSlot(str)
    def _on_final(self, text: str) -> None:
        self.transcribe_page.append_final(text)
        self._session_transcript += text + "\n"

    @pyqtSlot(str)
    def _on_processing(self, msg: str) -> None:
        self.transcribe_page.set_processing(msg)
        self.minutes_page.set_hint(msg)

    @pyqtSlot(dict)
    def _on_done(self, data: dict) -> None:
        self.minutes_page.set_minutes(data)
        self._save_session(data)
        self._status_speakers.setText(
            f"说话人：{data.get('speaker_count', '—')}"
        )
        if self._ws:
            self._ws.disconnect_ws()
            self._ws = None
        self._switch_tab(1)

    @pyqtSlot(str)
    def _on_capture_error(self, msg: str) -> None:
        QMessageBox.critical(self, "麦克风错误", msg)
        if self._recording:
            self._stop_recording()

    @pyqtSlot(str)
    def _on_ws_error(self, msg: str) -> None:
        self.statusBar().showMessage(f"错误：{msg}", 5000)
        self._status_conn.setText("● 连接错误")
        self._status_conn.setObjectName("statusDisconnected")
        self._status_conn.style().unpolish(self._status_conn)
        self._status_conn.style().polish(self._status_conn)

    @pyqtSlot(bool)
    def _on_connected(self, state: bool) -> None:
        if state:
            self._status_conn.setText("● 已连接")
            self._status_conn.setObjectName("statusConnected")
        else:
            self._status_conn.setText("● 未连接")
            self._status_conn.setObjectName("statusDisconnected")
        self._status_conn.style().unpolish(self._status_conn)
        self._status_conn.style().polish(self._status_conn)

    # ------------------------------------------------------------------
    # Timers / level polling
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # VAD auto start/stop
    # ------------------------------------------------------------------

    def _start_vad_monitoring(self) -> None:
        """Start listening for voice to auto-start recording."""
        if self._vad_monitoring or self._recording:
            return

        tp = self.transcribe_page
        if not tp.vad_checkbox.isChecked():
            return

        device_idx = tp.get_selected_device_index()
        devices = AudioCapture.list_devices()
        if not devices:
            return

        self._vad_monitoring = True
        self._vad_voice_start_ms = 0
        tp.vad_status_label.setText("🎙 待命中，等待声音…")
        tp.start_btn.setText("待命中")

        # Start a capture just for level monitoring (no WS)
        self._vad_capture = AudioCapture(device_index=device_idx)
        self._vad_capture.start()
        self._level_timer.start()

    def _stop_vad_monitoring(self) -> None:
        self._vad_monitoring = False
        self.transcribe_page.vad_status_label.setText("")
        if self._vad_capture:
            self._vad_capture.stop_capture()
            self._vad_capture.wait(2000)
            self._vad_capture = None
        if not self._recording:
            self._level_timer.stop()
            self.transcribe_page.start_btn.setText("开始录音")

    def _vad_auto_start(self) -> None:
        """VAD detected voice → auto start recording."""
        self._stop_vad_monitoring()
        self.transcribe_page.vad_status_label.setText("🔴 自动启动录音")
        self._vad_silence_start = 0
        self._on_start()

    def _vad_auto_stop(self) -> None:
        """VAD detected prolonged silence → auto stop recording."""
        self.transcribe_page.vad_status_label.setText("⏹ 静音超时，自动停止")
        self._stop_recording()

    def _poll_level(self) -> None:
        # Get level from active capture source
        capture = self._capture or self._vad_capture
        if capture:
            lvl = capture.get_level()
            self.transcribe_page.level_meter.set_level(lvl)
        else:
            return

        tp = self.transcribe_page
        vad_on = tp.vad_checkbox.isChecked()

        # --- VAD monitoring mode: waiting for voice to start ---
        if self._vad_monitoring and not self._recording and vad_on:
            if lvl >= VAD_START_THRESHOLD:
                if self._vad_voice_start_ms == 0:
                    self._vad_voice_start_ms = time.time() * 1000
                elapsed = time.time() * 1000 - self._vad_voice_start_ms
                tp.vad_status_label.setText(f"🎙 检测到声音 {int(elapsed)}ms…")
                if elapsed >= VAD_START_CONFIRM_MS:
                    self._vad_auto_start()
            else:
                self._vad_voice_start_ms = 0

        # --- Recording mode: detect silence to auto stop ---
        elif self._recording and not self._paused and vad_on:
            if lvl <= VAD_STOP_THRESHOLD:
                if self._vad_silence_start == 0:
                    self._vad_silence_start = time.time()
                silence_dur = time.time() - self._vad_silence_start
                remaining = max(0, VAD_STOP_DELAY_SEC - int(silence_dur))
                tp.vad_status_label.setText(f"🔇 静音中… {remaining}s 后自动停止")
                if silence_dur >= VAD_STOP_DELAY_SEC:
                    self._vad_auto_stop()
            else:
                if self._vad_silence_start > 0:
                    tp.vad_status_label.setText("🔴 录音中")
                self._vad_silence_start = 0

    def _tick_clock(self) -> None:
        if self._paused:
            return
        self._elapsed_secs += 1
        h = self._elapsed_secs // 3600
        m = (self._elapsed_secs % 3600) // 60
        s = self._elapsed_secs % 60
        ts = f"{h:02d}:{m:02d}:{s:02d}"
        self.transcribe_page.timer_label.setText(ts)
        self._status_duration.setText(f"时长：{ts}")

    # ------------------------------------------------------------------
    # Settings – connection test
    # ------------------------------------------------------------------

    @pyqtSlot()
    def _test_connection(self) -> None:
        import asyncio

        url = self.settings_page.get_server_url()
        self.settings_page.set_conn_result("正在连接…", True)

        async def _probe():
            try:
                import websockets

                async with websockets.connect(url, open_timeout=5) as ws:
                    await ws.send(json.dumps({"action": "ping"}))
                return True, "连接成功"
            except Exception as exc:
                return False, f"连接失败：{exc}"

        def _run():
            loop = asyncio.new_event_loop()
            ok, msg = loop.run_until_complete(_probe())
            loop.close()
            self.settings_page.set_conn_result(msg, ok)

        from PyQt6.QtCore import QThreadPool, QRunnable

        class _Task(QRunnable):
            def __init__(self, fn):
                super().__init__()
                self._fn = fn

            def run(self):
                self._fn()

        QThreadPool.globalInstance().start(_Task(_run))

    # ------------------------------------------------------------------
    # Session persistence
    # ------------------------------------------------------------------

    def _save_session(self, server_data: dict) -> None:
        ts = datetime.now()
        h = self._elapsed_secs // 3600
        m = (self._elapsed_secs % 3600) // 60
        s = self._elapsed_secs % 60
        duration_str = f"{h:02d}:{m:02d}:{s:02d}"

        record = {
            "timestamp": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "topic": self._session_topic,
            "duration": duration_str,
            "transcript": self._session_transcript.strip(),
            "summary": server_data.get("summary", ""),
            "action_items": server_data.get("action_items", []),
            "speaker_count": server_data.get("speaker_count", ""),
        }

        fname = ts.strftime("%Y%m%d_%H%M%S") + ".json"
        fpath = DATA_DIR / fname
        try:
            fpath.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            self.statusBar().showMessage(f"保存记录失败：{exc}", 4000)

    # ------------------------------------------------------------------
    # Window close guard
    # ------------------------------------------------------------------

    def closeEvent(self, event):
        if self._recording:
            reply = QMessageBox.question(
                self,
                "退出确认",
                "录音正在进行中，确定要退出吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._recording = False
            if self._capture:
                self._capture.stop_capture()
                self._capture.wait(2000)
            if self._ws:
                self._ws.disconnect_ws()
                self._ws.wait(2000)
        event.accept()
