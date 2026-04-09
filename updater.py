"""自动更新模块

启动时检查 GitHub Releases 最新版本，如果有新版本：
- EXE 模式：下载新 EXE，替换后重启
- 源码模式：下载 zip，解压覆盖后重启
"""
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Optional
from urllib.request import urlopen, Request
from urllib.error import URLError

from PyQt6.QtCore import QThread, pyqtSignal, Qt
from PyQt6.QtWidgets import (
    QDialog, QLabel, QPushButton, QProgressBar,
    QVBoxLayout, QHBoxLayout, QMessageBox,
)

from config import APP_VERSION, UPDATE_CHECK_URL, UPDATE_ENABLED, GITHUB_REPO

log = logging.getLogger("updater")


def _version_tuple(v: str) -> tuple:
    """'1.2.3' -> (1, 2, 3)"""
    return tuple(int(x) for x in v.strip().lstrip("v").split("."))


def is_frozen() -> bool:
    """是否是 PyInstaller 打包的 EXE"""
    return getattr(sys, "frozen", False)


def app_dir() -> Path:
    """应用所在目录"""
    if is_frozen():
        return Path(sys.executable).parent
    return Path(__file__).parent


class UpdateChecker(QThread):
    """后台检查更新"""
    update_available = pyqtSignal(str, str, str)  # (new_version, download_url, release_notes)
    no_update = pyqtSignal()
    check_failed = pyqtSignal(str)

    def run(self):
        if not UPDATE_ENABLED:
            self.no_update.emit()
            return
        try:
            req = Request(UPDATE_CHECK_URL, headers={"User-Agent": "MeetingRecorder"})
            with urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))

            latest_version = data.get("tag_name", "").lstrip("v")
            if not latest_version:
                self.no_update.emit()
                return

            if _version_tuple(latest_version) <= _version_tuple(APP_VERSION):
                log.info(f"Already up to date: v{APP_VERSION}")
                self.no_update.emit()
                return

            # 找到合适的下载资源
            download_url = ""
            assets = data.get("assets", [])
            if is_frozen():
                # EXE 模式：找 .exe 文件
                for a in assets:
                    if a["name"].endswith(".exe"):
                        download_url = a["browser_download_url"]
                        break
            if not download_url:
                # 源码模式或没找到 exe：用 zipball
                for a in assets:
                    if a["name"].endswith(".zip"):
                        download_url = a["browser_download_url"]
                        break
            if not download_url:
                download_url = data.get("zipball_url", "")

            release_notes = data.get("body", "") or "无更新说明"

            log.info(f"Update available: v{APP_VERSION} -> v{latest_version}")
            self.update_available.emit(latest_version, download_url, release_notes)

        except URLError as e:
            log.warning(f"Update check failed (network): {e}")
            self.no_update.emit()  # 网络不通不报错，静默跳过
        except Exception as e:
            log.warning(f"Update check failed: {e}")
            self.check_failed.emit(str(e))


class UpdateDownloader(QThread):
    """后台下载更新"""
    progress = pyqtSignal(int)  # 0-100
    finished = pyqtSignal(str)  # 下载完成，返回文件路径
    failed = pyqtSignal(str)

    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self._url = url

    def run(self):
        try:
            req = Request(self._url, headers={"User-Agent": "MeetingRecorder"})
            with urlopen(req, timeout=120) as resp:
                total = int(resp.headers.get("Content-Length", 0))
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".download")
                downloaded = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    tmp.write(chunk)
                    downloaded += len(chunk)
                    if total > 0:
                        self.progress.emit(int(downloaded / total * 100))
                tmp.close()
                self.finished.emit(tmp.name)
        except Exception as e:
            self.failed.emit(str(e))


class UpdateDialog(QDialog):
    """更新提示对话框"""

    def __init__(self, new_version: str, download_url: str, release_notes: str, parent=None):
        super().__init__(parent)
        self._download_url = download_url
        self._new_version = new_version
        self._downloader: Optional[UpdateDownloader] = None

        self.setWindowTitle("发现新版本")
        self.setFixedWidth(420)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        title = QLabel(f"<b>新版本 v{new_version} 可用</b>")
        title.setStyleSheet("font-size: 16px;")
        layout.addWidget(title)

        current = QLabel(f"当前版本: v{APP_VERSION}")
        current.setStyleSheet("color: #718096; font-size: 13px;")
        layout.addWidget(current)

        notes = QLabel(release_notes[:300])
        notes.setWordWrap(True)
        notes.setStyleSheet("color: #4A5568; font-size: 13px; padding: 8px; background: #F7FAFC; border-radius: 6px;")
        layout.addWidget(notes)

        self._progress = QProgressBar()
        self._progress.setVisible(False)
        layout.addWidget(self._progress)

        self._status_label = QLabel("")
        self._status_label.setStyleSheet("color: #718096; font-size: 12px;")
        self._status_label.setVisible(False)
        layout.addWidget(self._status_label)

        btn_row = QHBoxLayout()
        self._skip_btn = QPushButton("跳过")
        self._skip_btn.clicked.connect(self.reject)
        self._update_btn = QPushButton("立即更新")
        self._update_btn.setStyleSheet("background: #2B5EEC; color: white; padding: 8px 24px; border-radius: 6px; font-weight: 500;")
        self._update_btn.clicked.connect(self._start_download)
        btn_row.addWidget(self._skip_btn)
        btn_row.addStretch()
        btn_row.addWidget(self._update_btn)
        layout.addLayout(btn_row)

    def _start_download(self):
        self._update_btn.setEnabled(False)
        self._update_btn.setText("下载中...")
        self._progress.setVisible(True)
        self._status_label.setVisible(True)
        self._status_label.setText("正在下载更新...")

        self._downloader = UpdateDownloader(self._download_url)
        self._downloader.progress.connect(self._progress.setValue)
        self._downloader.finished.connect(self._on_downloaded)
        self._downloader.failed.connect(self._on_download_failed)
        self._downloader.start()

    def _on_downloaded(self, file_path: str):
        self._status_label.setText("下载完成，正在安装...")
        try:
            self._apply_update(file_path)
        except Exception as e:
            QMessageBox.warning(self, "更新失败", f"安装失败：{e}\n请手动下载更新。")
            self.reject()

    def _on_download_failed(self, error: str):
        self._status_label.setText(f"下载失败：{error}")
        self._update_btn.setEnabled(True)
        self._update_btn.setText("重试")

    def _apply_update(self, file_path: str):
        target_dir = app_dir()

        if is_frozen() and file_path.endswith(".download"):
            # EXE 模式：可能下载的是新 exe
            # 检查下载的文件是否是 exe（看 magic bytes）
            with open(file_path, "rb") as f:
                magic = f.read(2)
            if magic == b"MZ":
                # 是 EXE，替换自身
                current_exe = Path(sys.executable)
                backup = current_exe.with_suffix(".old")
                try:
                    if backup.exists():
                        backup.unlink()
                    current_exe.rename(backup)
                    shutil.move(file_path, str(current_exe))
                    QMessageBox.information(self, "更新完成", f"已更新到 v{self._new_version}，即将重启...")
                    subprocess.Popen([str(current_exe)])
                    sys.exit(0)
                except Exception as e:
                    # 回滚
                    if backup.exists() and not current_exe.exists():
                        backup.rename(current_exe)
                    raise
            else:
                # 是 ZIP，解压
                self._extract_zip(file_path, target_dir)
        else:
            # ZIP/源码模式
            self._extract_zip(file_path, target_dir)

    def _extract_zip(self, zip_path: str, target_dir: Path):
        """解压 ZIP 更新包，覆盖当前文件"""
        actual_path = zip_path
        if not zip_path.endswith(".zip"):
            actual_path = zip_path + ".zip"
            os.rename(zip_path, actual_path)

        try:
            with zipfile.ZipFile(actual_path, "r") as zf:
                # 找到根目录（GitHub zipball 有一层目录）
                names = zf.namelist()
                prefix = ""
                if names and "/" in names[0]:
                    prefix = names[0].split("/")[0] + "/"

                for name in names:
                    if name.endswith("/"):
                        continue
                    relative = name[len(prefix):] if prefix and name.startswith(prefix) else name
                    if not relative:
                        continue
                    dest = target_dir / relative
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(name) as src, open(dest, "wb") as dst:
                        dst.write(src.read())

            QMessageBox.information(self, "更新完成",
                f"已更新到 v{self._new_version}，请重新启动应用。")
            self.accept()
        except zipfile.BadZipFile:
            raise RuntimeError("下载的文件不是有效的压缩包")
        finally:
            try:
                os.unlink(actual_path)
            except Exception:
                pass
