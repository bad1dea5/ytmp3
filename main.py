import sys
import os
import json
import subprocess
from datetime import datetime
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLineEdit, QPushButton, QLabel, QFileDialog, QProgressBar,
    QComboBox, QTableWidget, QTableWidgetItem, QHeaderView,
    QTabWidget, QFrame, QSizePolicy
)
from PyQt6.QtCore import QThread, pyqtSignal, Qt, QSize
from PyQt6.QtGui import QFont, QColor
import yt_dlp


HISTORY_FILE = os.path.expanduser("~/.yt_mp3_history.json")


def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE) as f:
                return json.load(f)
        except Exception:
            return []
    return []


def save_history(entries):
    try:
        with open(HISTORY_FILE, "w") as f:
            json.dump(entries, f, indent=2)
    except Exception:
        pass


class FetchInfoThread(QThread):
    info_ready = pyqtSignal(dict)   # {title, is_playlist, count}
    error = pyqtSignal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        ydl_opts = {"quiet": True, "no_warnings": True, "extract_flat": True}
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(self.url, download=False)
                is_playlist = info.get("_type") == "playlist"
                count = len(info.get("entries", [])) if is_playlist else 1
                title = info.get("title", "Unknown")
                self.info_ready.emit({"title": title, "is_playlist": is_playlist, "count": count})
        except Exception as e:
            self.error.emit(str(e))


class DownloadThread(QThread):
    progress = pyqtSignal(str, int)      # (message, queue_index)
    track_done = pyqtSignal(str, int)    # (title, queue_index)
    all_done = pyqtSignal()
    error = pyqtSignal(str, int)

    def __init__(self, queue, output_dir, bitrate):
        """
        queue: list of dicts {url, label}
        """
        super().__init__()
        self.queue = queue
        self.output_dir = output_dir
        self.bitrate = bitrate

    def run(self):
        for idx, item in enumerate(self.queue):
            url = item["url"]

            def hook(d, i=idx):
                if d["status"] == "downloading":
                    pct = d.get("_percent_str", "").strip()
                    self.progress.emit(f"Downloading… {pct}", i)
                elif d["status"] == "finished":
                    self.progress.emit("Converting to MP3…", i)

            ydl_opts = {
                "format": "bestaudio/best",
                "outtmpl": os.path.join(self.output_dir, "%(title)s.%(ext)s"),
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": str(self.bitrate),
                    },
                    {
                        "key": "EmbedThumbnail",
                    },
                    {
                        "key": "FFmpegMetadata",
                        "add_metadata": True,
                    },
                ],
                "writethumbnail": True,
                "progress_hooks": [hook],
                "quiet": True,
                "no_warnings": True,
            }

            # For playlists, expand into individual tracks
            try:
                with yt_dlp.YoutubeDL({**ydl_opts, "extract_flat": True, "quiet": True}) as ydl:
                    info = ydl.extract_info(url, download=False)

                is_playlist = info.get("_type") == "playlist"
                entries = info.get("entries", [info]) if is_playlist else [info]

                for entry_idx, entry in enumerate(entries):
                    entry_url = entry.get("url") or entry.get("webpage_url") or url
                    sub_opts = dict(ydl_opts)
                    sub_opts["progress_hooks"] = [lambda d, i=idx: hook(d, i)]

                    try:
                        with yt_dlp.YoutubeDL(sub_opts) as ydl2:
                            dl_info = ydl2.extract_info(entry_url, download=True)
                            title = dl_info.get("title", "Unknown")
                            self.track_done.emit(title, idx)
                    except Exception as e:
                        self.error.emit(str(e), idx)

            except Exception as e:
                self.error.emit(str(e), idx)

        self.all_done.emit()


class QueueRow(QFrame):
    removed = pyqtSignal(int)

    def __init__(self, idx, label, url):
        super().__init__()
        self.idx = idx
        self.url = url
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet("""
            QFrame { background: #1e1e2e; border-radius: 6px; border: 1px solid #313244; }
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)

        self.status_dot = QLabel("●")
        self.status_dot.setFixedWidth(16)
        self.status_dot.setStyleSheet("color: #585b70; font-size: 10px;")

        self.title_label = QLabel(label)
        self.title_label.setStyleSheet("color: #cdd6f4; font-size: 12px; border: none;")
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self.status_label = QLabel("Queued")
        self.status_label.setStyleSheet("color: #585b70; font-size: 11px; border: none;")
        self.status_label.setFixedWidth(150)

        remove_btn = QPushButton("✕")
        remove_btn.setFixedSize(22, 22)
        remove_btn.setStyleSheet("""
            QPushButton { background: transparent; color: #585b70; border: none; font-size: 12px; }
            QPushButton:hover { color: #f38ba8; }
        """)
        remove_btn.clicked.connect(lambda: self.removed.emit(self.idx))

        layout.addWidget(self.status_dot)
        layout.addWidget(self.title_label)
        layout.addWidget(self.status_label)
        layout.addWidget(remove_btn)

    def set_status(self, text, color="#cba6f7"):
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color}; font-size: 11px; border: none;")
        self.status_dot.setStyleSheet(f"color: {color}; font-size: 10px;")

    def set_done(self):
        self.set_status("✓ Done", "#a6e3a1")

    def set_error(self):
        self.set_status("✗ Error", "#f38ba8")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("YouTube → MP3")
        self.setMinimumSize(640, 580)

        self.output_dir = os.path.expanduser("~/Music")
        os.makedirs(self.output_dir, exist_ok=True)

        self.queue_items = []
        self.queue_rows = []
        self.history = load_history()
        self.fetch_thread = None
        self.dl_thread = None

        self._build_ui()
        self._apply_styles()
        self._refresh_history_table()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header
        header = QWidget()
        header.setObjectName("header")
        header.setFixedHeight(60)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(20, 0, 20, 0)
        title = QLabel("YT → MP3")
        title.setObjectName("appTitle")
        hl.addWidget(title)
        hl.addStretch()
        root.addWidget(header)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_download_tab(), "  Download  ")
        self.tabs.addTab(self._build_history_tab(), "  History  ")
        root.addWidget(self.tabs)

    def _build_download_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        # URL row
        url_row = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Paste YouTube URL or playlist…")
        self.url_input.setObjectName("urlInput")
        self.url_input.returnPressed.connect(self._fetch_info)

        self.add_btn = QPushButton("Add to Queue")
        self.add_btn.setObjectName("addBtn")
        self.add_btn.clicked.connect(self._fetch_info)

        url_row.addWidget(self.url_input)
        url_row.addWidget(self.add_btn)
        layout.addLayout(url_row)

        # Preview label
        self.preview_label = QLabel("")
        self.preview_label.setObjectName("previewLabel")
        self.preview_label.setWordWrap(True)
        layout.addWidget(self.preview_label)

        # Settings row
        settings_row = QHBoxLayout()

        folder_btn = QPushButton("📁  " + self._short_path(self.output_dir))
        folder_btn.setObjectName("folderBtn")
        folder_btn.clicked.connect(self._choose_folder)
        self.folder_btn = folder_btn

        quality_label = QLabel("Quality:")
        quality_label.setObjectName("settingLabel")
        self.quality_combo = QComboBox()
        self.quality_combo.addItems(["320 kbps", "192 kbps", "128 kbps"])
        self.quality_combo.setObjectName("qualityCombo")
        self.quality_combo.setFixedWidth(110)

        settings_row.addWidget(folder_btn)
        settings_row.addStretch()
        settings_row.addWidget(quality_label)
        settings_row.addWidget(self.quality_combo)
        layout.addLayout(settings_row)

        # Divider
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setObjectName("divider")
        layout.addWidget(line)

        # Queue label
        queue_header = QHBoxLayout()
        ql = QLabel("Queue")
        ql.setObjectName("sectionLabel")
        self.clear_queue_btn = QPushButton("Clear")
        self.clear_queue_btn.setObjectName("clearBtn")
        self.clear_queue_btn.clicked.connect(self._clear_queue)
        queue_header.addWidget(ql)
        queue_header.addStretch()
        queue_header.addWidget(self.clear_queue_btn)
        layout.addLayout(queue_header)

        # Queue list container
        self.queue_container = QWidget()
        self.queue_layout = QVBoxLayout(self.queue_container)
        self.queue_layout.setContentsMargins(0, 0, 0, 0)
        self.queue_layout.setSpacing(6)
        self.queue_layout.addStretch()
        layout.addWidget(self.queue_container)

        self.empty_label = QLabel("No items in queue yet")
        self.empty_label.setObjectName("emptyLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_label)

        layout.addStretch()

        # Progress bar + status
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(False)
        self.progress_bar.setObjectName("progressBar")
        layout.addWidget(self.progress_bar)

        self.status_label = QLabel("")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        # Download + open folder buttons
        btn_row = QHBoxLayout()
        self.download_btn = QPushButton("⬇  Download All")
        self.download_btn.setObjectName("downloadBtn")
        self.download_btn.setFixedHeight(44)
        self.download_btn.clicked.connect(self._start_download)

        self.open_folder_btn = QPushButton("Open Folder")
        self.open_folder_btn.setObjectName("openFolderBtn")
        self.open_folder_btn.setFixedHeight(44)
        self.open_folder_btn.setVisible(False)
        self.open_folder_btn.clicked.connect(self._open_folder)

        btn_row.addWidget(self.download_btn)
        btn_row.addWidget(self.open_folder_btn)
        layout.addLayout(btn_row)

        return tab

    def _build_history_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        top_row = QHBoxLayout()
        hl = QLabel("Download History")
        hl.setObjectName("sectionLabel")
        clear_btn = QPushButton("Clear History")
        clear_btn.setObjectName("clearBtn")
        clear_btn.clicked.connect(self._clear_history)
        top_row.addWidget(hl)
        top_row.addStretch()
        top_row.addWidget(clear_btn)
        layout.addLayout(top_row)

        self.history_table = QTableWidget(0, 3)
        self.history_table.setHorizontalHeaderLabels(["Title", "Date", "Folder"])
        self.history_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.history_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.history_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.history_table.setObjectName("historyTable")
        self.history_table.verticalHeader().setVisible(False)
        layout.addWidget(self.history_table)

        return tab

    def _apply_styles(self):
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background-color: #181825;
                color: #cdd6f4;
                font-family: "JetBrains Mono", "Fira Code", "Consolas", monospace;
                font-size: 13px;
            }
            QWidget#header {
                background-color: #11111b;
                border-bottom: 1px solid #313244;
            }
            QLabel#appTitle {
                font-size: 20px;
                font-weight: bold;
                color: #cba6f7;
                letter-spacing: 2px;
            }
            QTabWidget::pane {
                border: none;
                background: #181825;
            }
            QTabBar::tab {
                background: #11111b;
                color: #585b70;
                padding: 10px 20px;
                border: none;
                font-size: 12px;
                letter-spacing: 1px;
            }
            QTabBar::tab:selected {
                color: #cba6f7;
                border-bottom: 2px solid #cba6f7;
            }
            QTabBar::tab:hover { color: #cdd6f4; }

            QLineEdit#urlInput {
                background: #1e1e2e;
                border: 1px solid #313244;
                border-radius: 6px;
                padding: 8px 12px;
                color: #cdd6f4;
                font-size: 13px;
            }
            QLineEdit#urlInput:focus { border: 1px solid #cba6f7; }

            QPushButton#addBtn {
                background: #313244;
                color: #cdd6f4;
                border: none;
                border-radius: 6px;
                padding: 8px 16px;
                font-size: 12px;
            }
            QPushButton#addBtn:hover { background: #45475a; }

            QPushButton#downloadBtn {
                background: #cba6f7;
                color: #181825;
                border: none;
                border-radius: 8px;
                font-size: 14px;
                font-weight: bold;
                letter-spacing: 1px;
            }
            QPushButton#downloadBtn:hover { background: #b4a0e5; }
            QPushButton#downloadBtn:disabled { background: #313244; color: #585b70; }

            QPushButton#openFolderBtn {
                background: #313244;
                color: #a6e3a1;
                border: none;
                border-radius: 8px;
                font-size: 13px;
                max-width: 130px;
            }
            QPushButton#openFolderBtn:hover { background: #45475a; }

            QPushButton#folderBtn {
                background: transparent;
                color: #89b4fa;
                border: 1px solid #313244;
                border-radius: 5px;
                padding: 5px 10px;
                font-size: 11px;
            }
            QPushButton#folderBtn:hover { border-color: #89b4fa; }

            QPushButton#clearBtn {
                background: transparent;
                color: #f38ba8;
                border: none;
                font-size: 11px;
                padding: 4px 8px;
            }
            QPushButton#clearBtn:hover { color: #eba0ac; }

            QComboBox#qualityCombo {
                background: #1e1e2e;
                border: 1px solid #313244;
                border-radius: 5px;
                padding: 5px 8px;
                color: #fab387;
            }
            QComboBox#qualityCombo::drop-down { border: none; }
            QComboBox QAbstractItemView {
                background: #1e1e2e;
                color: #cdd6f4;
                selection-background-color: #313244;
                border: 1px solid #313244;
            }

            QLabel#sectionLabel {
                font-size: 13px;
                font-weight: bold;
                color: #a6adc8;
                letter-spacing: 1px;
            }
            QLabel#settingLabel { color: #a6adc8; font-size: 12px; }
            QLabel#previewLabel { color: #89dceb; font-size: 12px; min-height: 16px; }
            QLabel#statusLabel  { color: #a6adc8; font-size: 12px; }
            QLabel#emptyLabel   { color: #45475a; font-size: 12px; padding: 10px; }

            QFrame#divider { color: #313244; }

            QProgressBar#progressBar {
                background: #1e1e2e;
                border: none;
                border-radius: 4px;
                height: 4px;
            }
            QProgressBar#progressBar::chunk { background: #cba6f7; border-radius: 4px; }

            QTableWidget#historyTable {
                background: #1e1e2e;
                border: 1px solid #313244;
                border-radius: 6px;
                gridline-color: #313244;
                color: #cdd6f4;
            }
            QHeaderView::section {
                background: #181825;
                color: #a6adc8;
                border: none;
                border-bottom: 1px solid #313244;
                padding: 6px;
                font-size: 11px;
                letter-spacing: 1px;
            }
            QTableWidget::item:selected { background: #313244; }
        """)

    def _short_path(self, path):
        home = os.path.expanduser("~")
        return path.replace(home, "~")

    def _choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Output Folder", self.output_dir)
        if folder:
            self.output_dir = folder
            self.folder_btn.setText("📁  " + self._short_path(folder))

    def _open_folder(self):
        if sys.platform == "win32":
            os.startfile(self.output_dir)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", self.output_dir])
        else:
            subprocess.Popen(["xdg-open", self.output_dir])

    def _fetch_info(self):
        url = self.url_input.text().strip()
        if not url:
            return
        self.preview_label.setText("⏳ Fetching info…")
        self.add_btn.setEnabled(False)

        self.fetch_thread = FetchInfoThread(url)
        self.fetch_thread.info_ready.connect(lambda info: self._on_info_ready(url, info))
        self.fetch_thread.error.connect(self._on_fetch_error)
        self.fetch_thread.start()

    def _on_info_ready(self, url, info):
        self.add_btn.setEnabled(True)
        is_playlist = info["is_playlist"]
        count = info["count"]
        title = info["title"]

        if is_playlist:
            label = f"🎵 Playlist: {title} ({count} tracks)"
        else:
            label = f"🎵 {title}"

        self.preview_label.setText(label)
        self._add_to_queue(url, label)
        self.url_input.clear()

    def _on_fetch_error(self, msg):
        self.add_btn.setEnabled(True)
        self.preview_label.setText(f"❌ {msg}")

    def _add_to_queue(self, url, label):
        idx = len(self.queue_items)
        self.queue_items.append({"url": url, "label": label})

        row = QueueRow(idx, label, url)
        row.removed.connect(self._remove_from_queue)
        self.queue_rows.append(row)
        self.queue_layout.insertWidget(self.queue_layout.count() - 1, row)
        self.empty_label.setVisible(False)

    def _remove_from_queue(self, idx):
        if idx < len(self.queue_rows):
            row = self.queue_rows[idx]
            self.queue_layout.removeWidget(row)
            row.deleteLater()
            self.queue_rows[idx] = None
            self.queue_items[idx] = None
        active = [r for r in self.queue_rows if r is not None]
        self.empty_label.setVisible(len(active) == 0)

    def _clear_queue(self):
        for row in self.queue_rows:
            if row:
                self.queue_layout.removeWidget(row)
                row.deleteLater()
        self.queue_rows.clear()
        self.queue_items.clear()
        self.empty_label.setVisible(True)
        self.preview_label.setText("")

    def _start_download(self):
        active = [(i, item) for i, item in enumerate(self.queue_items) if item is not None]
        if not active:
            self.status_label.setText("⚠️  Queue is empty.")
            return

        bitrate = int(self.quality_combo.currentText().split()[0])

        for i, _ in active:
            if self.queue_rows[i]:
                self.queue_rows[i].set_status("Waiting…", "#fab387")

        self.download_btn.setEnabled(False)
        self.open_folder_btn.setVisible(False)
        self.progress_bar.setVisible(True)
        self.status_label.setText("Starting downloads…")

        queue_list = [item for item in self.queue_items if item is not None]

        self.dl_thread = DownloadThread(queue_list, self.output_dir, bitrate)
        self.dl_thread.progress.connect(self._on_dl_progress)
        self.dl_thread.track_done.connect(self._on_track_done)
        self.dl_thread.error.connect(self._on_dl_error)
        self.dl_thread.all_done.connect(self._on_all_done)
        self.dl_thread.start()

    def _on_dl_progress(self, msg, idx):
        self.status_label.setText(msg)
        rows = [r for r in self.queue_rows if r is not None]
        if idx < len(rows) and rows[idx]:
            rows[idx].set_status(msg, "#cba6f7")

    def _on_track_done(self, title, idx):
        rows = [r for r in self.queue_rows if r is not None]
        if idx < len(rows) and rows[idx]:
            rows[idx].set_done()
        
        entry = {
            "title": title,
            "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "folder": self.output_dir,
        }
        self.history.insert(0, entry)
        save_history(self.history)
        self._refresh_history_table()

    def _on_dl_error(self, msg, idx):
        rows = [r for r in self.queue_rows if r is not None]
        if idx < len(rows) and rows[idx]:
            rows[idx].set_error()
        self.status_label.setText(f"❌ Error: {msg}")

    def _on_all_done(self):
        self.progress_bar.setVisible(False)
        self.download_btn.setEnabled(True)
        self.open_folder_btn.setVisible(True)
        self.status_label.setText(f"✅ All done!  Saved to {self._short_path(self.output_dir)}")

    def _refresh_history_table(self):
        self.history_table.setRowCount(0)
        for entry in self.history:
            row = self.history_table.rowCount()
            self.history_table.insertRow(row)
            self.history_table.setItem(row, 0, QTableWidgetItem(entry.get("title", "")))
            self.history_table.setItem(row, 1, QTableWidgetItem(entry.get("date", "")))
            self.history_table.setItem(row, 2, QTableWidgetItem(self._short_path(entry.get("folder", ""))))

    def _clear_history(self):
        self.history = []
        save_history(self.history)
        self._refresh_history_table()


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()