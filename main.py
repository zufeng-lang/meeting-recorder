import sys
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt
from main_window import MainWindow
from config import APP_NAME, APP_VERSION

if __name__ == "__main__":
    # High-DPI support (Windows 10/11)
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("MeetingRecorder")

    # Load stylesheet
    import os
    qss_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "theme.qss")
    try:
        with open(qss_path, encoding="utf-8") as f:
            app.setStyleSheet(f.read())
    except FileNotFoundError:
        print("[警告] 未找到 theme.qss，将使用默认样式")

    window = MainWindow()
    window.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
    window.show()

    # 启动后台检查更新
    from updater import UpdateChecker, UpdateDialog

    def _on_update_available(new_ver, url, notes):
        dlg = UpdateDialog(new_ver, url, notes, parent=window)
        dlg.exec()

    checker = UpdateChecker()
    checker.update_available.connect(_on_update_available)
    checker.start()

    sys.exit(app.exec())
