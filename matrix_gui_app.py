"""
matrix_gui_app.py — YouTube 超長時長與斷點間隔極限測試「動態可擴充實驗矩陣控制台」
具備高度可擴充性 (Extensible M x N Matrix)：
1. 支援隨時動態【➕ 新增/管理影片時長】（可自訂檔名、時長、或從 Hugging Face 資料集自動掃描）
2. 支援隨時動態【➕ 新增/管理間隔時間】（例如 30分鐘、6小時、48小時、72小時等任意間隔）
3. 支援雙向滾動畫布 (Scrollable Canvas Grid)，無論擴展多少列、多少欄都能流暢操作
4. 支援一鍵批次發布 (RUN ALL) 與單格個別測試 (RUN SINGLE)
5. 實時倒數計時器（自動追蹤斷點休眠剩餘時間）
6. YouTube 轉檔狀態與可播放性自動驗收：
   - 驗收成功：標記 🟢 O（可直接點擊開啟 YouTube 觀看頁）
   - 驗收失敗：標記 🔴 X（標註失敗原因，如時長超限 tooLong）
7. 狀態與維度設定完整持久化 (experiment_matrix_config.json & experiment_matrix_state.json)
"""

import os
import sys
import re
import json
import time
import urllib.parse
import webbrowser
import threading
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor
import requests
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, simpledialog

# 載入環境變數與設定
from src.config import (
    BASE_DIR,
    HF_TOKEN,
    TARGET_DATASET,
    TARGET_FOLDER,
    GITHUB_REPO,
    GITHUB_BRANCH,
    GITHUB_TOKEN,
    YOUTUBE_DEFAULT_CHANNEL
)

CONFIG_FILE = os.path.join(BASE_DIR, "experiment_matrix_config.json")
STATE_FILE = os.path.join(BASE_DIR, "experiment_matrix_state.json")
TW_TZ = timezone(timedelta(hours=8))

# ── 預設維度定義 ──────────────────────────────────────────────
DEFAULT_DURATIONS = [
    {
        "key": "22h",
        "label": "22 小時",
        "filename": "第1-2部_22小時.mp4",
        "hours_val": 22,
        "size_est": "~1.34 GB"
    },
    {
        "key": "44h",
        "label": "44 小時",
        "filename": "第1-4部_44小時.mp4",
        "hours_val": 44,
        "size_est": "~2.68 GB"
    },
    {
        "key": "131h",
        "label": "131 小時",
        "filename": "第1-12部_131小時.mp4",
        "hours_val": 131,
        "size_est": "~8.07 GB"
    },
    {
        "key": "243h",
        "label": "243 小時",
        "filename": "第1-23部_243小時.mp4",
        "hours_val": 243,
        "size_est": "~14.59 GB"
    }
]

DEFAULT_INTERVALS = [
    {
        "key": "1m",
        "label": "1 分鐘",
        "delay_hours": 0,
        "delay_minutes": 1
    },
    {
        "key": "12h",
        "label": "12 小時",
        "delay_hours": 12,
        "delay_minutes": 0
    },
    {
        "key": "24h",
        "label": "24 小時",
        "delay_hours": 24,
        "delay_minutes": 0
    }
]


def to_tw_str(dt_or_str: Optional[Any]) -> str:
    """轉換為台灣時間字串"""
    if not dt_or_str:
        return "--"
    try:
        if isinstance(dt_or_str, str):
            s = dt_or_str.strip().replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
        elif isinstance(dt_or_str, datetime):
            dt = dt_or_str
        else:
            return str(dt_or_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(dt_or_str)[:19].replace("T", " ")


def parse_utc_dt(dt_str: Optional[str]) -> Optional[datetime]:
    """解析 ISO 8601 時間為 UTC datetime"""
    if not dt_str:
        return None
    try:
        s = dt_str.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def make_clickable_link(label_widget: tk.Label, text: str, url: str, base_fg: str = "#2563eb", hover_fg: str = "#1d4ed8"):
    """綁定超連結樣式與點擊瀏覽器開啟事件"""
    label_widget.config(
        text=text,
        fg=base_fg,
        cursor="hand2",
        font=("Microsoft JhengHei UI", 8, "underline")
    )
    label_widget.bind("<Button-1>", lambda e, u=url: webbrowser.open_new_tab(u) if u else None)
    label_widget.bind("<Enter>", lambda e, h=hover_fg: label_widget.config(fg=h))
    label_widget.bind("<Leave>", lambda e, b=base_fg: label_widget.config(fg=b))


def make_unclickable_label(label_widget: tk.Label, text: str, fg: str = "#94a3b8"):
    """重置標籤為非點擊樣式"""
    label_widget.config(
        text=text,
        fg=fg,
        cursor="",
        font=("Microsoft JhengHei UI", 8)
    )
    label_widget.unbind("<Button-1>")
    label_widget.unbind("<Enter>")
    label_widget.unbind("<Leave>")


class DynamicMatrixDataManager:
    """動態多維度實驗矩陣狀態管理與持久化"""

    def __init__(self, config_path: str = CONFIG_FILE, state_path: str = STATE_FILE):
        self.config_path = config_path
        self.state_path = state_path
        self.durations: List[Dict[str, Any]] = []
        self.intervals: List[Dict[str, Any]] = []
        self.matrix: Dict[str, Dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.load_all()

    def get_cell_key(self, dur_key: str, int_key: str) -> str:
        return f"{dur_key}x{int_key}"

    def get_active_keys(self) -> set:
        """取得當前所有合法有效維度組合的 Key 集合"""
        return {
            self.get_cell_key(d["key"], i["key"])
            for d in self.durations
            for i in self.intervals
        }

    def load_all(self):
        with self.lock:
            # 1. 讀取或初始化維度設定 (Config)
            if os.path.exists(self.config_path):
                try:
                    with open(self.config_path, "r", encoding="utf-8") as f:
                        cfg = json.load(f)
                    self.durations = cfg.get("durations", DEFAULT_DURATIONS)
                    self.intervals = cfg.get("intervals", DEFAULT_INTERVALS)
                except Exception as e:
                    print(f"⚠️ 讀取配置檔失敗: {e}，載入預設值")
                    self.durations = list(DEFAULT_DURATIONS)
                    self.intervals = list(DEFAULT_INTERVALS)
            else:
                self.durations = list(DEFAULT_DURATIONS)
                self.intervals = list(DEFAULT_INTERVALS)
                self._save_config_unlocked()

            # 2. 建立動態交叉單元格 (所有狀態預設為 idle 尚未測試)
            initial_data = {}
            for dur in self.durations:
                for interval in self.intervals:
                    ckey = self.get_cell_key(dur["key"], interval["key"])
                    initial_data[ckey] = {
                        "cell_key": ckey,
                        "duration_key": dur["key"],
                        "duration_label": dur["label"],
                        "duration_hours": dur.get("hours_val", 0),
                        "filename": dur["filename"],
                        "interval_key": interval["key"],
                        "interval_label": interval["label"],
                        "delay_hours": interval.get("delay_hours", 0),
                        "delay_minutes": interval.get("delay_minutes", 0),
                        "status": "idle",
                        "symbol": "",
                        "video_url": "",
                        "error_reason": "",
                        "upload_url": "",
                        "phase1_run_id": None,
                        "phase2_run_id": None,
                        "paused_at": None,
                        "target_resume_at": None,
                        "completed_at": None,
                        "verified_at": None,
                        "note": ""
                    }

            # 3. 讀取現有實驗結果狀態 (State) - 嚴格只保留並更新在當前維度清單中的格子
            if os.path.exists(self.state_path):
                try:
                    with open(self.state_path, "r", encoding="utf-8") as f:
                        saved = json.load(f)
                    for k, v in saved.items():
                        if k in initial_data:
                            initial_data[k].update(v)
                except Exception as e:
                    print(f"⚠️ 讀取狀態檔失敗: {e}")

            self.matrix = initial_data
            self._save_state_unlocked()

    def _save_config_unlocked(self):
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump({
                    "durations": self.durations,
                    "intervals": self.intervals
                }, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"⚠️ 儲存配置失敗: {e}")

    def _save_state_unlocked(self):
        try:
            # 僅持久化目前有效維度內的資料
            active_keys = self.get_active_keys()
            filtered_matrix = {k: v for k, v in self.matrix.items() if k in active_keys}
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump(filtered_matrix, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"⚠️ 儲存狀態失敗: {e}")

    def add_duration(self, label: str, filename: str, hours_val: float, size_est: str = "") -> str:
        """動態擴充一個新的影片時長列"""
        with self.lock:
            key = f"{int(hours_val)}h" if hours_val > 0 else re.sub(r"[^\w]", "", label).lower()
            orig_key = key
            counter = 1
            while any(d["key"] == key for d in self.durations):
                key = f"{orig_key}_{counter}"
                counter += 1

            new_dur = {
                "key": key,
                "label": label,
                "filename": filename,
                "hours_val": hours_val,
                "size_est": size_est or f"~{hours_val*0.06:.2f} GB"
            }
            self.durations.append(new_dur)
            self._save_config_unlocked()

            # 為所有間隔生成新格子
            for interval in self.intervals:
                ckey = self.get_cell_key(key, interval["key"])
                if ckey not in self.matrix:
                    self.matrix[ckey] = {
                        "cell_key": ckey,
                        "duration_key": key,
                        "duration_label": label,
                        "duration_hours": hours_val,
                        "filename": filename,
                        "interval_key": interval["key"],
                        "interval_label": interval["label"],
                        "delay_hours": interval.get("delay_hours", 0),
                        "delay_minutes": interval.get("delay_minutes", 0),
                        "status": "idle",
                        "symbol": "",
                        "video_url": "",
                        "error_reason": "",
                        "upload_url": "",
                        "phase1_run_id": None,
                        "phase2_run_id": None,
                        "paused_at": None,
                        "target_resume_at": None,
                        "completed_at": None,
                        "verified_at": None,
                        "note": ""
                    }
            self._save_state_unlocked()
            return key

    def remove_duration(self, key: str):
        """移除指定影片時長列並同步清除對應格子"""
        with self.lock:
            self.durations = [d for d in self.durations if d["key"] != key]
            self.matrix = {k: v for k, v in self.matrix.items() if v.get("duration_key") != key}
            self._save_config_unlocked()
            self._save_state_unlocked()

    def add_interval(self, label: str, delay_hours: float, delay_minutes: float) -> str:
        """動態擴充一個新的間隔時間欄"""
        with self.lock:
            if delay_hours > 0:
                key = f"{int(delay_hours)}h" if delay_minutes == 0 else f"{int(delay_hours)}h{int(delay_minutes)}m"
            else:
                key = f"{int(delay_minutes)}m"

            orig_key = key
            counter = 1
            while any(i["key"] == key for i in self.intervals):
                key = f"{orig_key}_{counter}"
                counter += 1

            new_int = {
                "key": key,
                "label": label,
                "delay_hours": delay_hours,
                "delay_minutes": delay_minutes
            }
            self.intervals.append(new_int)
            self._save_config_unlocked()

            # 為所有時長生成新格子
            for dur in self.durations:
                ckey = self.get_cell_key(dur["key"], key)
                if ckey not in self.matrix:
                    self.matrix[ckey] = {
                        "cell_key": ckey,
                        "duration_key": dur["key"],
                        "duration_label": dur["label"],
                        "duration_hours": dur.get("hours_val", 0),
                        "filename": dur["filename"],
                        "interval_key": key,
                        "interval_label": label,
                        "delay_hours": delay_hours,
                        "delay_minutes": delay_minutes,
                        "status": "idle",
                        "symbol": "",
                        "video_url": "",
                        "error_reason": "",
                        "upload_url": "",
                        "phase1_run_id": None,
                        "phase2_run_id": None,
                        "paused_at": None,
                        "target_resume_at": None,
                        "completed_at": None,
                        "verified_at": None,
                        "note": ""
                    }
            self._save_state_unlocked()
            return key

    def remove_interval(self, key: str):
        """移除指定間隔時間欄並同步清除對應格子"""
        with self.lock:
            self.intervals = [i for i in self.intervals if i["key"] != key]
            self.matrix = {k: v for k, v in self.matrix.items() if v.get("interval_key") != key}
            self._save_config_unlocked()
            self._save_state_unlocked()

    def reset_all_to_idle(self):
        """重置當前所有有效維度格子為全新的 idle 狀態"""
        with self.lock:
            for dur in self.durations:
                for interval in self.intervals:
                    ckey = self.get_cell_key(dur["key"], interval["key"])
                    self.matrix[ckey] = {
                        "cell_key": ckey,
                        "duration_key": dur["key"],
                        "duration_label": dur["label"],
                        "duration_hours": dur.get("hours_val", 0),
                        "filename": dur["filename"],
                        "interval_key": interval["key"],
                        "interval_label": interval["label"],
                        "delay_hours": interval.get("delay_hours", 0),
                        "delay_minutes": interval.get("delay_minutes", 0),
                        "status": "idle",
                        "symbol": "",
                        "video_url": "",
                        "error_reason": "",
                        "upload_url": "",
                        "phase1_run_id": None,
                        "phase2_run_id": None,
                        "paused_at": None,
                        "target_resume_at": None,
                        "completed_at": None,
                        "verified_at": None,
                        "note": ""
                    }
            self._save_state_unlocked()

    def update_cell(self, cell_key: str, **kwargs):
        with self.lock:
            active_keys = self.get_active_keys()
            if cell_key in active_keys and cell_key in self.matrix:
                self.matrix[cell_key].update(kwargs)
                self._save_state_unlocked()

    def get_cell(self, cell_key: str) -> Dict[str, Any]:
        with self.lock:
            active_keys = self.get_active_keys()
            if cell_key in active_keys and cell_key in self.matrix:
                return dict(self.matrix[cell_key])
            return {}

    def get_all_cells(self) -> Dict[str, Dict[str, Any]]:
        """僅返回當前畫面有效維度的單元格狀態"""
        with self.lock:
            active_keys = self.get_active_keys()
            return {k: dict(v) for k, v in self.matrix.items() if k in active_keys}

    def get_dimensions(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        with self.lock:
            return list(self.durations), list(self.intervals)


class MatrixGUIApp:
    """YouTube 極限測試可擴展實驗矩陣桌面應用程式"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("YouTube 超長影片極限測試 — 可擴充實驗矩陣控制台")
        self.root.geometry("1240x850")
        self.root.minsize(1050, 720)

        self.data_mgr = DynamicMatrixDataManager()
        self.github_repo = GITHUB_REPO
        self.github_branch = GITHUB_BRANCH
        self.github_token = GITHUB_TOKEN

        self.auto_monitor_active = tk.BooleanVar(value=True)
        self.executor = ThreadPoolExecutor(max_workers=4)
        self.auto_trigger_in_flight: set = set()

        self.cell_widgets: Dict[str, Dict[str, Any]] = {}
        self._cell_render_cache: Dict[str, Any] = {}
        self._run_log_cache: Dict[int, Dict[str, Any]] = {}

        self._setup_style()
        self._build_ui()
        self.rebuild_matrix_grid()

        # 啟動計時器與自動巡檢，並於啟動時立即同步雲端歷史狀態
        self._start_ticker()
        self._start_auto_monitor_loop()
        self.root.after(600, self.manual_refresh_all)

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Title.TLabel", font=("Microsoft JhengHei UI", 16, "bold"), foreground="#1e293b")
        style.configure("TButton", font=("Microsoft JhengHei UI", 9))

    def _build_ui(self):
        # 頂部導覽控制列
        top_bar = tk.Frame(self.root, bg="#0f172a", padx=16, pady=10)
        top_bar.pack(fill=tk.X)

        title_box = tk.Frame(top_bar, bg="#0f172a")
        title_box.pack(side=tk.LEFT)

        lbl_title = tk.Label(
            title_box,
            text="🧪 YouTube 超長影片極限測試 — 實驗矩陣控制台",
            font=("Microsoft JhengHei UI", 14, "bold"),
            fg="#f8fafc",
            bg="#0f172a"
        )
        lbl_title.pack(anchor="w")

        lbl_sub = tk.Label(
            title_box,
            text="科學驗證：斷點續傳機制在不同【影片時長】與【休眠間隔】下之 YouTube 轉檔與播放極限",
            font=("Microsoft JhengHei UI", 9),
            fg="#94a3b8",
            bg="#0f172a"
        )
        lbl_sub.pack(anchor="w", pady=(2, 0))

        # 頂部操作按鈕
        top_actions = tk.Frame(top_bar, bg="#0f172a")
        top_actions.pack(side=tk.RIGHT, fill=tk.Y)

        self.btn_run_all = tk.Button(
            top_actions,
            text="⚡ 一鍵發布全部 (RUN ALL)",
            font=("Microsoft JhengHei UI", 9, "bold"),
            bg="#2563eb",
            fg="white",
            activebackground="#1d4ed8",
            activeforeground="white",
            relief=tk.FLAT,
            padx=12,
            pady=5,
            command=self.on_run_all_clicked
        )
        self.btn_run_all.pack(side=tk.LEFT, padx=4)

        # 維度擴充按鈕
        btn_add_dur = tk.Button(
            top_actions,
            text="➕ 新增時長",
            font=("Microsoft JhengHei UI", 9, "bold"),
            bg="#059669",
            fg="white",
            activebackground="#047857",
            activeforeground="white",
            relief=tk.FLAT,
            padx=8,
            pady=5,
            command=self.popup_add_duration
        )
        btn_add_dur.pack(side=tk.LEFT, padx=4)

        btn_add_int = tk.Button(
            top_actions,
            text="➕ 新增間隔",
            font=("Microsoft JhengHei UI", 9, "bold"),
            bg="#0d9488",
            fg="white",
            activebackground="#0f766e",
            activeforeground="white",
            relief=tk.FLAT,
            padx=8,
            pady=5,
            command=self.popup_add_interval
        )
        btn_add_int.pack(side=tk.LEFT, padx=4)

        btn_manage = tk.Button(
            top_actions,
            text="⚙️ 管理維度",
            font=("Microsoft JhengHei UI", 9),
            bg="#475569",
            fg="#f8fafc",
            relief=tk.FLAT,
            padx=8,
            pady=5,
            command=self.popup_manage_dimensions
        )
        btn_manage.pack(side=tk.LEFT, padx=4)

        self.btn_refresh = tk.Button(
            top_actions,
            text="🔄 刷新",
            font=("Microsoft JhengHei UI", 9),
            bg="#334155",
            fg="#f8fafc",
            relief=tk.FLAT,
            padx=8,
            pady=5,
            command=self.manual_refresh_all
        )
        self.btn_refresh.pack(side=tk.LEFT, padx=4)

        chk_auto = tk.Checkbutton(
            top_actions,
            text="背景巡檢",
            variable=self.auto_monitor_active,
            font=("Microsoft JhengHei UI", 9),
            fg="#cbd5e1",
            bg="#0f172a",
            selectcolor="#1e293b",
            activebackground="#0f172a",
            activeforeground="white"
        )
        chk_auto.pack(side=tk.LEFT, padx=4)

        self.btn_export = tk.Button(
            top_actions,
            text="📊 報告",
            font=("Microsoft JhengHei UI", 9),
            bg="#334155",
            fg="#f8fafc",
            relief=tk.FLAT,
            padx=8,
            pady=5,
            command=self.export_report
        )
        self.btn_export.pack(side=tk.LEFT, padx=4)

        btn_reset = tk.Button(
            top_actions,
            text="🧹 重置矩陣",
            font=("Microsoft JhengHei UI", 9),
            bg="#dc2626",
            fg="#f8fafc",
            activebackground="#b91c1c",
            activeforeground="white",
            relief=tk.FLAT,
            padx=8,
            pady=5,
            command=self.on_reset_matrix_clicked
        )
        btn_reset.pack(side=tk.LEFT, padx=4)

        # 主要內容分割區 (上: 滾動矩陣, 下: 即時日誌)
        main_paned = ttk.PanedWindow(self.root, orient=tk.VERTICAL)
        main_paned.pack(fill=tk.BOTH, expand=True, padx=12, pady=6)

        # ── 上半部：雙向滾動畫布容器 ──────────────────────────
        matrix_outer = tk.Frame(main_paned, bg="#f1f5f9")
        main_paned.add(matrix_outer, weight=3)

        self.canvas = tk.Canvas(matrix_outer, bg="#f1f5f9", highlightthickness=0)
        v_scrollbar = ttk.Scrollbar(matrix_outer, orient="vertical", command=self.canvas.yview)
        h_scrollbar = ttk.Scrollbar(matrix_outer, orient="horizontal", command=self.canvas.xview)

        self.matrix_scroll_content = tk.Frame(self.canvas, bg="#f1f5f9")
        self.matrix_scroll_content.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        )

        self.canvas.create_window((0, 0), window=self.matrix_scroll_content, anchor="nw")
        self.canvas.configure(xscrollcommand=h_scrollbar.set, yscrollcommand=v_scrollbar.set)

        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        v_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        h_scrollbar.pack(side=tk.BOTTOM, fill=tk.X)

        # 支援滑鼠滾輪
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

        # ── 下半部：日誌區 ──────────────────────────────────
        bottom_box = tk.Frame(main_paned, bg="#ffffff", padx=8, pady=6)
        main_paned.add(bottom_box, weight=1)

        bot_header = tk.Frame(bottom_box, bg="#ffffff")
        bot_header.pack(fill=tk.X, pady=(0, 4))

        lbl_log_title = tk.Label(
            bot_header,
            text="📜 雲端工作流與 YouTube 播放驗收即時日誌",
            font=("Microsoft JhengHei UI", 10, "bold"),
            bg="#ffffff",
            fg="#334155"
        )
        lbl_log_title.pack(side=tk.LEFT)

        self.lbl_status_indicator = tk.Label(
            bot_header,
            text="系統就緒",
            font=("Microsoft JhengHei UI", 9),
            bg="#ffffff",
            fg="#059669"
        )
        self.lbl_status_indicator.pack(side=tk.RIGHT)

        self.txt_log = scrolledtext.ScrolledText(
            bottom_box,
            wrap=tk.WORD,
            font=("Consolas", 9),
            bg="#0f172a",
            fg="#e2e8f0",
            insertbackground="white",
            height=6
        )
        self.txt_log.pack(fill=tk.BOTH, expand=True)

    def _on_mousewheel(self, event):
        if self.canvas.winfo_exists():
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def rebuild_matrix_grid(self):
        """動態重新建構 M x N 矩陣網格"""
        # 清除現有元件
        for widget in self.matrix_scroll_content.winfo_children():
            widget.destroy()
        self.cell_widgets.clear()

        durations, intervals = self.data_mgr.get_dimensions()
        num_intervals = len(intervals)

        if num_intervals == 0 or len(durations) == 0:
            lbl_empty = tk.Label(
                self.matrix_scroll_content,
                text="⚠️ 目前尚未設定任何影片時長或間隔時間，請點擊上方按鈕新增！",
                font=("Microsoft JhengHei UI", 12),
                fg="#64748b",
                bg="#f1f5f9",
                pady=40
            )
            lbl_empty.pack(anchor="center")
            return

        grid_frame = tk.Frame(self.matrix_scroll_content, bg="#cbd5e1")
        grid_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        # 欄位權重
        grid_frame.grid_columnconfigure(0, weight=1, minsize=140)
        for col_idx in range(1, num_intervals + 1):
            grid_frame.grid_columnconfigure(col_idx, weight=2, minsize=210)

        # 表頭第 0 列：大標題「間隔時間」跨所有間隔欄
        lbl_top_interval = tk.Label(
            grid_frame,
            text="間  隔  時  間  ( 斷 點 休 眠 窗 口 )",
            font=("Microsoft JhengHei UI", 11, "bold"),
            bg="#1e293b",
            fg="#f8fafc",
            pady=5
        )
        lbl_top_interval.grid(row=0, column=1, columnspan=num_intervals, sticky="nsew", padx=1, pady=(1, 0))

        # 表頭第 1 列：欄位標籤
        lbl_col_dur = tk.Label(
            grid_frame,
            text="影片時長",
            font=("Microsoft JhengHei UI", 11, "bold"),
            bg="#1e293b",
            fg="#f8fafc",
            pady=6
        )
        lbl_col_dur.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=1, pady=1)

        for col_idx, interval in enumerate(intervals, start=1):
            lbl_int_header = tk.Label(
                grid_frame,
                text=f"{interval['label']}",
                font=("Microsoft JhengHei UI", 10, "bold"),
                bg="#334155",
                fg="#f8fafc",
                pady=5
            )
            lbl_int_header.grid(row=1, column=col_idx, sticky="nsew", padx=1, pady=1)

        # 內容列：遍歷各時長
        for row_idx, dur in enumerate(durations, start=2):
            dur_card = tk.Frame(grid_frame, bg="#ffffff", padx=8, pady=8)
            dur_card.grid(row=row_idx, column=0, sticky="nsew", padx=1, pady=1)

            lbl_dur_big = tk.Label(
                dur_card,
                text=str(dur.get("hours_val", dur["label"])),
                font=("Microsoft JhengHei UI", 15, "bold"),
                fg="#0f172a",
                bg="#ffffff"
            )
            lbl_dur_big.pack(anchor="center")

            lbl_dur_sub = tk.Label(
                dur_card,
                text=f"{dur['label']}\n({dur.get('size_est', '')})",
                font=("Microsoft JhengHei UI", 8),
                fg="#64748b",
                bg="#ffffff",
                justify=tk.CENTER
            )
            lbl_dur_sub.pack(anchor="center", pady=(2, 0))

            # 各間隔格子
            for col_idx, interval in enumerate(intervals, start=1):
                ckey = self.data_mgr.get_cell_key(dur["key"], interval["key"])
                cell_card = self._create_matrix_cell_widget(grid_frame, dur, interval, row_idx, col_idx, ckey)
                self.cell_widgets[ckey] = cell_card

        self._refresh_matrix_ui()

    def _create_matrix_cell_widget(
        self,
        parent: tk.Frame,
        dur: Dict[str, Any],
        interval: Dict[str, Any],
        row: int,
        col: int,
        ckey: str
    ) -> Dict[str, Any]:
        """建立單一實驗卡片 UI"""
        card_frame = tk.Frame(parent, bg="#ffffff", padx=6, pady=5, relief=tk.FLAT)
        card_frame.grid(row=row, column=col, sticky="nsew", padx=1, pady=1)

        center_box = tk.Frame(card_frame, bg="#ffffff")
        center_box.pack(expand=True, fill=tk.BOTH)

        # 1. 狀態圖標 (Symbol)
        lbl_symbol = tk.Label(
            center_box,
            text="·",
            font=("Microsoft JhengHei UI", 22, "bold"),
            bg="#ffffff"
        )
        lbl_symbol.pack(anchor="center", pady=(1, 0))

        # 2. 狀態描述文字 (Desc)
        lbl_desc = tk.Label(
            center_box,
            text="尚未測試",
            font=("Microsoft JhengHei UI", 8),
            bg="#ffffff",
            fg="#475569",
            wraplength=190,
            justify=tk.CENTER
        )
        lbl_desc.pack(anchor="center", pady=(0, 2))

        # 3. GitHub Run ID 連結列
        frame_run_links = tk.Frame(center_box, bg="#ffffff")
        frame_run_links.pack(anchor="center", fill=tk.X, pady=(0, 1))

        lbl_run_link = tk.Label(
            frame_run_links,
            text="🐙 Run: --",
            font=("Microsoft JhengHei UI", 8),
            bg="#ffffff",
            fg="#94a3b8"
        )
        lbl_run_link.pack(anchor="center")

        # 4. YouTube 影片連結列
        frame_yt_links = tk.Frame(center_box, bg="#ffffff")
        frame_yt_links.pack(anchor="center", fill=tk.X, pady=(0, 3))

        lbl_yt_link = tk.Label(
            frame_yt_links,
            text="🎬 YT: --",
            font=("Microsoft JhengHei UI", 8),
            bg="#ffffff",
            fg="#94a3b8"
        )
        lbl_yt_link.pack(anchor="center")

        # 5. 操作按鈕列
        btn_box = tk.Frame(center_box, bg="#ffffff")
        btn_box.pack(anchor="center", fill=tk.X)

        btn_action = tk.Button(
            btn_box,
            text="▶ 開始測試",
            font=("Microsoft JhengHei UI", 8),
            bg="#f1f5f9",
            fg="#0f172a",
            relief=tk.GROOVE,
            padx=4,
            pady=2,
            command=lambda k=ckey: self.on_cell_action_clicked(k)
        )
        btn_action.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=1)

        btn_detail = tk.Button(
            btn_box,
            text="詳情",
            font=("Microsoft JhengHei UI", 8),
            bg="#f1f5f9",
            fg="#64748b",
            relief=tk.GROOVE,
            padx=3,
            pady=2,
            command=lambda k=ckey: self.show_cell_details(k)
        )
        btn_detail.pack(side=tk.RIGHT, padx=1)

        return {
            "card_frame": card_frame,
            "center_box": center_box,
            "frame_run_links": frame_run_links,
            "frame_yt_links": frame_yt_links,
            "btn_box": btn_box,
            "lbl_symbol": lbl_symbol,
            "lbl_desc": lbl_desc,
            "lbl_run_link": lbl_run_link,
            "lbl_yt_link": lbl_yt_link,
            "btn_action": btn_action,
            "btn_detail": btn_detail,
            "dur": dur,
            "interval": interval,
            "ckey": ckey
        }

    def _set_cell_bg(self, w: Dict[str, Any], bg_color: str):
        """統一更新格子背景顏色"""
        w["card_frame"].config(bg=bg_color)
        w["center_box"].config(bg=bg_color)
        w["frame_run_links"].config(bg=bg_color)
        w["frame_yt_links"].config(bg=bg_color)
        w["btn_box"].config(bg=bg_color)
        w["lbl_symbol"].config(bg=bg_color)
        w["lbl_desc"].config(bg=bg_color)
        w["lbl_run_link"].config(bg=bg_color)
        w["lbl_yt_link"].config(bg=bg_color)

    def on_reset_matrix_clicked(self):
        """重置矩陣所有狀態為待測試"""
        confirm = messagebox.askyesno(
            "確認重置矩陣狀態",
            "確定要將所有實驗單元格重置為全新的「尚未測試 (idle)」狀態嗎？\n\n"
            "• 將清除所有已完成(O)、已失敗(X)、休眠倒數中(⏳)等狀態與網址。\n"
            "• 目前設定的影片時長與間隔維度將完整保留。\n\n"
            "確認重置？"
        )
        if not confirm:
            return
        self.data_mgr.reset_all_to_idle()
        self._cell_render_cache.clear()
        self.auto_trigger_in_flight.clear()
        self._refresh_matrix_ui(force_all=True)
        self.log("🧹 [矩陣狀態重置] 所有實驗已重置為全新的 idle (尚未測試) 狀態！")

    def _refresh_matrix_ui(self, force_all: bool = False):
        """刷新所有格子視覺狀態 (高效增量渲染，零負擔不卡頓)"""
        cells = self.data_mgr.get_all_cells()
        now_utc = datetime.now(timezone.utc)

        for ckey, data in cells.items():
            if ckey not in self.cell_widgets:
                continue

            w = self.cell_widgets[ckey]
            status = data.get("status", "idle")
            symbol = data.get("symbol", "")
            video_url = data.get("video_url", "")
            p1_id = data.get("phase1_run_id")
            p2_id = data.get("phase2_run_id")
            target_resume_at = parse_utc_dt(data.get("target_resume_at"))
            error_reason = data.get("error_reason", "")

            # ── 1. 計算 GitHub Actions Run 連結 ──
            if p1_id and p2_id:
                p2_url = f"https://github.com/{self.github_repo}/actions/runs/{p2_id}"
                run_text = f"🐙 P1:#{p1_id} | P2:#{p2_id} ↗"
                run_url = p2_url
                run_fg = "#7c3aed"
            elif p1_id:
                p1_url = f"https://github.com/{self.github_repo}/actions/runs/{p1_id}"
                run_text = f"🐙 P1 Run: #{p1_id} ↗"
                run_url = p1_url
                run_fg = "#2563eb"
            elif p2_id:
                p2_url = f"https://github.com/{self.github_repo}/actions/runs/{p2_id}"
                run_text = f"🐙 P2 Run: #{p2_id} ↗"
                run_url = p2_url
                run_fg = "#7c3aed"
            else:
                run_text = "🐙 Run: --"
                run_url = None
                run_fg = "#94a3b8"

            # ── 2. 計算 YouTube 影片網址 ──
            if video_url and video_url.startswith("http"):
                vid_match = re.search(r"[?&]v=([^&]+)", video_url)
                vid_short = vid_match.group(1)[:10] if vid_match else "觀看影片"
                yt_text = f"🎬 YT: {vid_short} ↗"
                yt_url = video_url
                yt_fg = "#dc2626"
            else:
                yt_text = "🎬 YT: --"
                yt_url = None
                yt_fg = "#94a3b8"

            # ── 3. 計算狀態、圖標與外觀 ──
            if status == "success" or symbol == "O":
                bg_color = "#f0fdf4"
                sym_text = "O"
                sym_fg = "#16a34a"
                sym_font = ("Microsoft JhengHei UI", 24, "bold")
                desc_text = "🟢 驗收通過 (可在 YT 收看)"
                desc_fg = "#15803d"
                action_text = "🔁 重新測試"
                action_bg = "#dcfce7"
                action_fg = "#166534"
                action_state = tk.NORMAL
                is_yt_linkable = bool(video_url)

            elif status == "failed" or symbol == "X":
                bg_color = "#fef2f2"
                sym_text = "X"
                sym_fg = "#dc2626"
                sym_font = ("Microsoft JhengHei UI", 24, "bold")
                reason_short = (error_reason or "驗收失敗/超限拒絕")[:16]
                desc_text = f"🔴 {reason_short}"
                desc_fg = "#b91c1c"
                action_text = "🔁 重試"
                action_bg = "#fee2e2"
                action_fg = "#991b1b"
                action_state = tk.NORMAL
                is_yt_linkable = False

            elif status == "verifying":
                bg_color = "#ecfeff"
                sym_text = "🔄"
                sym_fg = "#0891b2"
                sym_font = ("Microsoft JhengHei UI", 20, "bold")
                desc_text = "YT 轉檔與播放驗收中..."
                desc_fg = "#0e7490"
                action_text = "驗收中..."
                action_bg = "#cffafe"
                action_fg = "#155e75"
                action_state = tk.DISABLED
                is_yt_linkable = False

            elif status == "paused_waiting":
                bg_color = "#fffbeb"
                sym_text = "⏳"
                sym_fg = "#d97706"
                sym_font = ("Microsoft JhengHei UI", 20, "bold")
                diff_sec = (target_resume_at - now_utc).total_seconds() if target_resume_at else 0
                if diff_sec > 0:
                    h = int(diff_sec // 3600)
                    m = int((diff_sec % 3600) // 60)
                    s = int(diff_sec % 60)
                    desc_text = f"休眠中 剩餘 {h:02d}:{m:02d}:{s:02d}"
                    action_text = "⚡ 提早續傳"
                    action_bg = "#fef3c7"
                    action_fg = "#92400e"
                else:
                    over_m = abs(int(diff_sec // 60))
                    desc_text = f"⏰ 到期待續傳 (+{over_m}m)"
                    action_text = "🚀 立即發動 Phase2"
                    action_bg = "#fde68a"
                    action_fg = "#78350f"
                desc_fg = "#b45309"
                action_state = tk.NORMAL
                is_yt_linkable = False

            elif status in ("phase1_queued", "phase1_running"):
                bg_color = "#eff6ff"
                sym_text = "🚀"
                sym_fg = "#2563eb"
                sym_font = ("Microsoft JhengHei UI", 20, "bold")
                desc_text = "Phase 1 串流上傳中..."
                desc_fg = "#1d4ed8"
                action_text = "雲端進行中..."
                action_bg = "#dbeafe"
                action_fg = "#1e40af"
                action_state = tk.DISABLED
                is_yt_linkable = False

            elif status in ("phase2_queued", "phase2_running"):
                bg_color = "#faf5ff"
                sym_text = "⚡"
                sym_fg = "#7c3aed"
                sym_font = ("Microsoft JhengHei UI", 20, "bold")
                desc_text = "Phase 2 續傳發布中..."
                desc_fg = "#6d28d9"
                action_text = "續傳發布中..."
                action_bg = "#ede9fe"
                action_fg = "#5b21b6"
                action_state = tk.DISABLED
                is_yt_linkable = False

            else:  # idle
                bg_color = "#ffffff"
                sym_text = "·"
                sym_fg = "#94a3b8"
                sym_font = ("Microsoft JhengHei UI", 24, "bold")
                desc_text = "尚未測試"
                desc_fg = "#94a3b8"
                action_text = "▶ 開始測試"
                action_bg = "#f1f5f9"
                action_fg = "#0f172a"
                action_state = tk.NORMAL
                is_yt_linkable = False

            # 快取指紋比對
            render_sig = (
                bg_color, sym_text, sym_fg, sym_font, desc_text, desc_fg,
                action_text, action_bg, action_fg, action_state,
                run_text, run_url, yt_text, yt_url, is_yt_linkable
            )

            if not force_all and self._cell_render_cache.get(ckey) == render_sig:
                continue

            self._cell_render_cache[ckey] = render_sig

            # 增量套用變更
            self._set_cell_bg(w, bg_color)
            w["lbl_symbol"].config(text=sym_text, fg=sym_fg, font=sym_font)
            w["lbl_desc"].config(text=desc_text, fg=desc_fg)
            w["btn_action"].config(text=action_text, bg=action_bg, fg=action_fg, state=action_state)

            if run_url:
                make_clickable_link(w["lbl_run_link"], run_text, run_url, base_fg=run_fg, hover_fg="#1d4ed8")
            else:
                make_unclickable_label(w["lbl_run_link"], run_text, fg=run_fg)

            if yt_url:
                make_clickable_link(w["lbl_yt_link"], yt_text, yt_url, base_fg=yt_fg, hover_fg="#991b1b")
            else:
                make_unclickable_label(w["lbl_yt_link"], yt_text, fg=yt_fg)

            if is_yt_linkable and video_url:
                w["lbl_symbol"].config(cursor="hand2")
                w["lbl_symbol"].bind("<Button-1>", lambda e, url=video_url: self.open_link(url))
                w["lbl_desc"].config(cursor="hand2")
                w["lbl_desc"].bind("<Button-1>", lambda e, url=video_url: self.open_link(url))
            else:
                w["lbl_symbol"].config(cursor="")
                w["lbl_symbol"].unbind("<Button-1>")
                w["lbl_desc"].config(cursor="")
                w["lbl_desc"].unbind("<Button-1>")

    def _start_ticker(self):
        def tick():
            self._refresh_matrix_ui()
            self.root.after(1000, tick)
        self.root.after(1000, tick)

    def log(self, msg: str):
        tw_time = datetime.now(TW_TZ).strftime("%H:%M:%S")
        self.txt_log.insert(tk.END, f"[{tw_time}] {msg}\n")
        self.txt_log.see(tk.END)

    def open_link(self, url: str):
        if url and url.startswith("http"):
            self.log(f"🌐 開啟 YouTube 驗收網址: {url}")
            webbrowser.open_new_tab(url)

    # ── 維度動態擴充彈窗 ────────────────────────────────────

    def popup_add_duration(self):
        """新增影片時長彈窗"""
        top = tk.Toplevel(self.root)
        top.title("➕ 新增影片時長維度")
        top.geometry("450x320")
        top.transient(self.root)

        pad = tk.Frame(top, padx=16, pady=16)
        pad.pack(fill=tk.BOTH, expand=True)

        tk.Label(pad, text="新增影片測試素材（新列）", font=("Microsoft JhengHei UI", 11, "bold")).pack(anchor="w", pady=(0, 10))

        tk.Label(pad, text="顯示標籤 (例如: 88 小時):").pack(anchor="w")
        ent_label = tk.Entry(pad, width=40)
        ent_label.pack(fill=tk.X, pady=(2, 8))
        ent_label.insert(0, "88 小時")

        tk.Label(pad, text="影片檔名 (例如: 第1-8部_88小時.mp4):").pack(anchor="w")
        ent_file = tk.Entry(pad, width=40)
        ent_file.pack(fill=tk.X, pady=(2, 8))
        ent_file.insert(0, "第1-8部_88小時.mp4")

        tk.Label(pad, text="時長數值 (小時數, 例如 88):").pack(anchor="w")
        ent_hours = tk.Entry(pad, width=40)
        ent_hours.pack(fill=tk.X, pady=(2, 12))
        ent_hours.insert(0, "88")

        def submit():
            lbl = ent_label.get().strip()
            fname = ent_file.get().strip()
            try:
                h_val = float(ent_hours.get().strip())
            except ValueError:
                h_val = 0.0

            if not lbl or not fname:
                messagebox.showerror("錯誤", "標籤與檔名不可為空！")
                return

            self.data_mgr.add_duration(label=lbl, filename=fname, hours_val=h_val)
            self.log(f"➕ 已擴充新影片時長維度：{lbl} ({fname})")
            top.destroy()
            self.rebuild_matrix_grid()

        btn_box = tk.Frame(pad)
        btn_box.pack(anchor="e", pady=8)
        tk.Button(btn_box, text="取消", command=top.destroy).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_box, text="確定新增", bg="#059669", fg="white", font=("Microsoft JhengHei UI", 9, "bold"), command=submit).pack(side=tk.LEFT, padx=4)

    def popup_add_interval(self):
        """新增間隔時間彈窗"""
        top = tk.Toplevel(self.root)
        top.title("➕ 新增斷點間隔時間維度")
        top.geometry("450x300")
        top.transient(self.root)

        pad = tk.Frame(top, padx=16, pady=16)
        pad.pack(fill=tk.BOTH, expand=True)

        tk.Label(pad, text="新增斷點休眠間隔（新欄）", font=("Microsoft JhengHei UI", 11, "bold")).pack(anchor="w", pady=(0, 10))

        tk.Label(pad, text="顯示標籤 (例如: 6 小時 / 30 分鐘 / 48 小時):").pack(anchor="w")
        ent_label = tk.Entry(pad, width=40)
        ent_label.pack(fill=tk.X, pady=(2, 8))
        ent_label.insert(0, "6 小時")

        tk.Label(pad, text="延遲小時數 (delay_hours, 例如 6):").pack(anchor="w")
        ent_hours = tk.Entry(pad, width=40)
        ent_hours.pack(fill=tk.X, pady=(2, 8))
        ent_hours.insert(0, "6")

        tk.Label(pad, text="延遲分鐘數 (delay_minutes, 例如 0):").pack(anchor="w")
        ent_mins = tk.Entry(pad, width=40)
        ent_mins.pack(fill=tk.X, pady=(2, 12))
        ent_mins.insert(0, "0")

        def submit():
            lbl = ent_label.get().strip()
            try:
                dh = float(ent_hours.get().strip())
                dm = float(ent_mins.get().strip())
            except ValueError:
                messagebox.showerror("錯誤", "小時與分鐘必須為數字！")
                return

            if not lbl:
                messagebox.showerror("錯誤", "標籤不可為空！")
                return

            self.data_mgr.add_interval(label=lbl, delay_hours=dh, delay_minutes=dm)
            self.log(f"➕ 已擴充新間隔時間維度：{lbl} (延遲 {dh}h {dm}m)")
            top.destroy()
            self.rebuild_matrix_grid()

        btn_box = tk.Frame(pad)
        btn_box.pack(anchor="e", pady=8)
        tk.Button(btn_box, text="取消", command=top.destroy).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_box, text="確定新增", bg="#0d9488", fg="white", font=("Microsoft JhengHei UI", 9, "bold"), command=submit).pack(side=tk.LEFT, padx=4)

    def popup_manage_dimensions(self):
        """管理現有維度清單（刪除或檢視）"""
        top = tk.Toplevel(self.root)
        top.title("⚙️ 維度管理與設定")
        top.geometry("600x480")
        top.transient(self.root)

        pad = tk.Frame(top, padx=16, pady=16)
        pad.pack(fill=tk.BOTH, expand=True)

        tk.Label(pad, text="已設定之維度清單", font=("Microsoft JhengHei UI", 12, "bold")).pack(anchor="w", pady=(0, 10))

        # 時長列表
        lbl_d = tk.Label(pad, text="【影片時長清單 (Rows)】", font=("Microsoft JhengHei UI", 10, "bold"), fg="#1e293b")
        lbl_d.pack(anchor="w")

        tree_dur = ttk.Treeview(pad, columns=("key", "label", "filename", "hours"), show="headings", height=4)
        tree_dur.heading("key", text="Key")
        tree_dur.heading("label", text="標籤")
        tree_dur.heading("filename", text="目標檔名")
        tree_dur.heading("hours", text="時長")
        tree_dur.column("key", width=60)
        tree_dur.column("label", width=90)
        tree_dur.column("filename", width=220)
        tree_dur.column("hours", width=60)
        tree_dur.pack(fill=tk.X, pady=(2, 6))

        for d in self.data_mgr.durations:
            tree_dur.insert("", tk.END, values=(d["key"], d["label"], d["filename"], d.get("hours_val", "")))

        # 間隔列表
        lbl_i = tk.Label(pad, text="【斷點間隔清單 (Columns)】", font=("Microsoft JhengHei UI", 10, "bold"), fg="#1e293b")
        lbl_i.pack(anchor="w", pady=(6, 0))

        tree_int = ttk.Treeview(pad, columns=("key", "label", "delay"), show="headings", height=4)
        tree_int.heading("key", text="Key")
        tree_int.heading("label", text="標籤")
        tree_int.heading("delay", text="延遲設定")
        tree_int.column("key", width=80)
        tree_int.column("label", width=120)
        tree_int.column("delay", width=180)
        tree_int.pack(fill=tk.X, pady=(2, 10))

        for i in self.data_mgr.intervals:
            delay_txt = f"{i.get('delay_hours',0)} 小時 {i.get('delay_minutes',0)} 分鐘"
            tree_int.insert("", tk.END, values=(i["key"], i["label"], delay_txt))

        def delete_dur():
            sel = tree_dur.selection()
            if not sel:
                return
            item = tree_dur.item(sel[0])["values"]
            key = item[0]
            if messagebox.askyesno("確認刪除", f"確定要刪除時長「{item[1]}」嗎？"):
                self.data_mgr.remove_duration(key)
                self.rebuild_matrix_grid()
                top.destroy()

        def delete_int():
            sel = tree_int.selection()
            if not sel:
                return
            item = tree_int.item(sel[0])["values"]
            key = item[0]
            if messagebox.askyesno("確認刪除", f"確定要刪除間隔「{item[1]}」嗎？"):
                self.data_mgr.remove_interval(key)
                self.rebuild_matrix_grid()
                top.destroy()

        btn_box = tk.Frame(pad)
        btn_box.pack(fill=tk.X, pady=8)

        tk.Button(btn_box, text="刪除選取時長", bg="#fee2e2", fg="#991b1b", command=delete_dur).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_box, text="刪除選取間隔", bg="#fee2e2", fg="#991b1b", command=delete_int).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_box, text="關閉", width=10, command=top.destroy).pack(side=tk.RIGHT, padx=4)

    # ── 任務執行調度 ────────────────────────────────────────

    def on_cell_action_clicked(self, ckey: str):
        cell = self.data_mgr.get_cell(ckey)
        if not cell:
            return
        status = cell.get("status", "idle")

        if status == "paused_waiting":
            confirm = messagebox.askyesno(
                "確認提早續傳",
                f"此任務「{cell['duration_label']} × {cell['interval_label']}」目前正在休眠中。\n\n"
                f"目標檔案: {cell['filename']}\n"
                f"是否立即發動 Phase 2 接續傳送最後 2%？"
            )
            if confirm:
                self.trigger_phase_2(ckey)
        else:
            confirm = messagebox.askyesno(
                "確認開始測試",
                f"即將啟動極限測試任務：\n\n"
                f"• 影片時長：{cell['duration_label']} ({cell['filename']})\n"
                f"• 斷點間隔：{cell['interval_label']} (休眠 {cell['delay_hours']}h {cell['delay_minutes']}m)\n"
                f"• 發布頻道：{YOUTUBE_DEFAULT_CHANNEL}\n\n"
                f"確認立即向 GitHub Actions 發送執行請求嗎？"
            )
            if confirm:
                self.trigger_phase_1(ckey)

    def trigger_phase_1(self, ckey: str):
        cell = self.data_mgr.get_cell(ckey)
        if not cell:
            self.log(f"⚠️ [Phase 1 略過] 任務 {ckey} 不在目前的有效維度中！")
            return
        if not self.github_token:
            messagebox.showerror("缺少憑證", "環境中未設定 GITHUB_TOKEN，無法發動雲端工作流！")
            return

        custom_title = cell.get("custom_title") or f"【極限測試_{cell['interval_label']}間隔】《大主宰》{cell['duration_label']}"

        self.data_mgr.update_cell(
            ckey,
            status="phase1_queued",
            symbol="",
            error_reason="",
            video_url="",
            custom_title=custom_title,
            completed_at=None,
            verified_at=None
        )
        self._refresh_matrix_ui()
        self.log(f"🚀 [Phase 1 發動] {cell['duration_label']} × {cell['interval_label']} ({cell['filename']}) - 隱私: unlisted")

        def worker():
            try:
                workflow_file = "upload_two_phase_youtube.yml"
                url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/dispatches"
                headers = {
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28"
                }
                payload = {
                    "ref": self.github_branch,
                    "inputs": {
                        "action": "pause_at_98",
                        "video_filename": cell["filename"],
                        "privacy": "unlisted",
                        "custom_title": custom_title,
                        "delay_hours": str(cell["delay_hours"]),
                        "delay_minutes": str(cell["delay_minutes"])
                    }
                }

                resp = requests.post(url, headers=headers, json=payload, timeout=20)
                if resp.status_code not in (200, 204):
                    raise RuntimeError(f"GitHub API 拒絕 ({resp.status_code}): {resp.text}")

                self.log(f"✅ [Phase 1 成功派發] 已送達 GitHub Actions ({cell['duration_label']} × {cell['interval_label']})")
                
                # 輪詢抓取剛建立的 Run ID
                time.sleep(3)
                runs_url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/runs?per_page=5"
                resp_runs = requests.get(runs_url, headers=headers, timeout=10)
                found_run_id = None
                if resp_runs.status_code == 200:
                    recent_runs = resp_runs.json().get("workflow_runs", [])
                    if recent_runs:
                        found_run_id = recent_runs[0]["id"]
                        self.log(f"🐙 [Phase 1 Run ID 捕獲] #{found_run_id} ({ckey})")

                self.data_mgr.update_cell(
                    ckey,
                    status="phase1_running",
                    phase1_run_id=found_run_id or cell.get("phase1_run_id")
                )
                self.root.after(0, self._refresh_matrix_ui)

            except Exception as e:
                self.log(f"❌ [Phase 1 派發失敗] {ckey}: {e}")
                self.data_mgr.update_cell(ckey, status="failed", symbol="X", error_reason=f"GitHub 派發失敗: {e}")
                self.root.after(0, self._refresh_matrix_ui)

        self.executor.submit(worker)

    def trigger_phase_2(self, ckey: str):
        cell = self.data_mgr.get_cell(ckey)
        if not cell:
            return
        upload_url = cell.get("upload_url")

        if not upload_url:
            self.log(f"⚠️ [Phase 2 無法觸發] {ckey} 尚未取得有效的 upload_url！")
            if ckey in self.auto_trigger_in_flight:
                self.auto_trigger_in_flight.remove(ckey)
            return

        custom_title = cell.get("custom_title") or f"【極限測試_{cell['interval_label']}間隔】《大主宰》{cell['duration_label']}"

        self.data_mgr.update_cell(ckey, status="phase2_queued")
        self._refresh_matrix_ui()
        self.log(f"⚡ [Phase 2 發動] 正在發送續傳指令: {cell['duration_label']} × {cell['interval_label']} (標題: {custom_title})")

        def worker():
            try:
                workflow_file = "upload_two_phase_youtube.yml"
                url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/dispatches"
                headers = {
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28"
                }
                payload = {
                    "ref": self.github_branch,
                    "inputs": {
                        "action": "resume_last_2pct",
                        "video_filename": cell["filename"],
                        "upload_session_url": upload_url,
                        "privacy": "unlisted",
                        "custom_title": custom_title
                    }
                }

                resp = requests.post(url, headers=headers, json=payload, timeout=20)
                if resp.status_code not in (200, 204):
                    raise RuntimeError(f"GitHub API 拒絕 ({resp.status_code}): {resp.text}")

                self.log(f"✅ [Phase 2 成功派發] 已發送續傳指令 ({cell['duration_label']} × {cell['interval_label']})")
                
                # 輪詢抓取剛建立的 Run ID
                time.sleep(3)
                runs_url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/runs?per_page=5"
                resp_runs = requests.get(runs_url, headers=headers, timeout=10)
                found_run_id = None
                if resp_runs.status_code == 200:
                    recent_runs = resp_runs.json().get("workflow_runs", [])
                    if recent_runs:
                        found_run_id = recent_runs[0]["id"]
                        self.log(f"🐙 [Phase 2 Run ID 捕獲] #{found_run_id} ({ckey})")

                self.data_mgr.update_cell(
                    ckey,
                    status="phase2_running",
                    phase2_run_id=found_run_id or cell.get("phase2_run_id")
                )
                self.root.after(0, self._refresh_matrix_ui)

            except Exception as e:
                self.log(f"❌ [Phase 2 派發失敗] {ckey}: {e}")
                self.data_mgr.update_cell(ckey, status="failed", symbol="X", error_reason=f"Phase 2 派發失敗: {e}")
                if ckey in self.auto_trigger_in_flight:
                    self.auto_trigger_in_flight.remove(ckey)
                self.root.after(0, self._refresh_matrix_ui)

        self.executor.submit(worker)

    def on_run_all_clicked(self):
        cells = self.data_mgr.get_all_cells()
        pending_keys = [k for k, v in cells.items() if v.get("status") in ("idle", "failed")]

        if not pending_keys:
            messagebox.showinfo("提示", "目前所有實驗均已在進行中或已完成！")
            return

        confirm = messagebox.askyesno(
            "確認批次執行 (RUN ALL)",
            f"檢測到共有 {len(pending_keys)} 組待測試實驗（當前畫面有效維度）。\n\n"
            f"系統將會以安全隊列方式依序啟動 Phase 1，並在各間隔時間到期後自動完成續傳。\n\n"
            f"發布隱私：unlisted (不公開)\n"
            f"確認立即全部排程啟動嗎？"
        )
        if not confirm:
            return

        self.log(f"⚡ [RUN ALL 啟動] 共排入 {len(pending_keys)} 組實驗...")

        def batch_launcher():
            for k in pending_keys:
                self.trigger_phase_1(k)
                time.sleep(5)

        self.executor.submit(batch_launcher)

    # ── 自動監控輪詢與 YouTube 驗收 ────────────────────────────

    def _start_auto_monitor_loop(self):
        def monitor_cycle():
            if self.auto_monitor_active.get():
                try:
                    self._check_github_and_youtube_states()
                except Exception as e:
                    self.log(f"⚠️ 背景監控輪詢異常: {e}")
            self.root.after(30000, monitor_cycle)

        self.root.after(5000, monitor_cycle)

    def manual_refresh_all(self):
        self.log("🔍 正在向 GitHub 查詢當前有效任務之最新進度...")
        self.lbl_status_indicator.config(text="正在巡檢中...", fg="#2563eb")
        self.executor.submit(self._check_github_and_youtube_states)

    def _check_github_and_youtube_states(self):
        """精準查詢與當前進行中任務相關之 GitHub Actions Runs 與日誌，絕不誤配歷史無關任務"""
        if not self.github_token:
            return

        cells = self.data_mgr.get_all_cells()
        if not cells:
            return

        # 檢查是否有正在進行或需要巡檢的格子 (非純 idle 狀態)
        has_active_tasks = any(
            c.get("status") in ("phase1_queued", "phase1_running", "phase2_queued", "phase2_running", "paused_waiting", "verifying")
            or c.get("phase1_run_id") is not None
            or c.get("upload_url")
            for c in cells.values()
        )

        if not has_active_tasks:
            # 所有格子皆為全新的 idle 狀態，無需浪費 CPU/頻寬去掃描歷史紀錄
            self.root.after(0, lambda: self.lbl_status_indicator.config(text="系統就緒 (無進行中任務)", fg="#059669"))
            return

        try:
            headers = {
                "Authorization": f"Bearer {self.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"
            }
            workflows = ["upload_two_phase_youtube.yml"]
            all_runs = []
            for wf in workflows:
                try:
                    url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{wf}/runs?per_page=30"
                    resp = requests.get(url, headers=headers, timeout=8)
                    if resp.status_code == 200:
                        all_runs.extend(resp.json().get("workflow_runs", []))
                except Exception:
                    pass

            if not all_runs:
                self.root.after(0, lambda: self.lbl_status_indicator.config(text="狀態已同步", fg="#64748b"))
                return

            def process_run(run):
                run_id = run["id"]
                if run_id in self._run_log_cache and run.get("status") == "completed":
                    return self._run_log_cache[run_id]

                try:
                    jobs_url = f"https://api.github.com/repos/{self.github_repo}/actions/runs/{run_id}/jobs"
                    jobs_resp = requests.get(jobs_url, headers=headers, timeout=8)
                    if jobs_resp.status_code != 200:
                        return None
                    jobs = jobs_resp.json().get("jobs", [])
                    if not jobs:
                        return None
                    job = jobs[0]
                    job_id = job["id"]
                    job_name = job.get("name", "")
                    
                    logs_url = f"https://api.github.com/repos/{self.github_repo}/actions/jobs/{job_id}/logs"
                    log_resp = requests.get(logs_url, headers=headers, timeout=10)
                    log_text = ""
                    if log_resp.status_code == 200:
                        log_text = log_resp.content.decode("utf-8", errors="replace")

                    session_data = None
                    sess_matches = re.findall(r"SESSION_STATE_JSON=({.*})", log_text)
                    if sess_matches:
                        try:
                            session_data = json.loads(sess_matches[-1])
                        except Exception:
                            pass

                    yt_url = None
                    yt_matches = re.findall(r"RESULT_YOUTUBE_URL=(https://www\.youtube\.com/watch\?v=[\w-]+)", log_text)
                    if yt_matches:
                        yt_url = yt_matches[-1]

                    item = {
                        "run_id": run_id,
                        "status": run.get("status"),
                        "conclusion": run.get("conclusion"),
                        "created_at": run.get("created_at"),
                        "job_name": job_name,
                        "yt_url": yt_url,
                        "session_data": session_data,
                        "log_text": log_text
                    }
                    if run.get("status") == "completed":
                        self._run_log_cache[run_id] = item
                    return item
                except Exception:
                    return None

            parsed_results = []
            with ThreadPoolExecutor(max_workers=6) as executor:
                for res in executor.map(process_run, all_runs[:30]):
                    if res:
                        parsed_results.append(res)

            parsed_results.sort(key=lambda x: x.get("created_at", ""))
            now_utc = datetime.now(timezone.utc)

            # ── 1. 比對 Phase 1 暫停任務 (嚴格比對：絕不可碰 idle 的格子) ──
            for res in parsed_results:
                sess = res.get("session_data")
                run_id = res["run_id"]
                if sess and sess.get("upload_url"):
                    uurl = sess["upload_url"]
                    fname = sess.get("video_filename", "")
                    t_resume = sess.get("target_resume_at")
                    p_at = sess.get("paused_at")

                    for ckey, cell in cells.items():
                        # 嚴格原則：只有自身持有相同 upload_url 或 run_id，或正處於 phase1 排隊中才比對
                        matched = False
                        if cell.get("upload_url") == uurl or cell.get("phase1_run_id") == run_id:
                            matched = True
                        elif cell.get("status") in ("phase1_queued", "phase1_running") and cell["filename"] == fname:
                            dh = cell.get("delay_hours", 0)
                            dm = cell.get("delay_minutes", 0)
                            title_hint = f"{dh}小時" if dh > 0 else f"{dm}分鐘"
                            if title_hint in res["job_name"] or title_hint in res["log_text"]:
                                matched = True

                        if matched and cell.get("status") not in ("success", "verifying"):
                            if cell.get("status") != "paused_waiting" or cell.get("upload_url") != uurl:
                                self.data_mgr.update_cell(
                                    ckey,
                                    status="paused_waiting",
                                    upload_url=uurl,
                                    phase1_run_id=run_id,
                                    paused_at=p_at,
                                    target_resume_at=t_resume
                                )
                                self.log(f"⏸ [Phase 1 完成 (Run #{run_id})] {ckey} 已就緒，目標續傳 (台灣時間: {to_tw_str(t_resume)})")

            # ── 2. 比對 Phase 2 運行中與完成任務 (嚴格比對：絕不可碰 idle 的格子) ──
            for res in parsed_results:
                run_id = res["run_id"]
                r_status = res["status"]
                r_conclusion = res["conclusion"]
                yt_url = res.get("yt_url")
                job_name = res["job_name"]
                log_text = res["log_text"]

                is_phase2 = "resume_last_2pct" in job_name or "action=resume" in log_text or "--action resume" in log_text

                if is_phase2:
                    for ckey, cell in cells.items():
                        # 嚴格原則：只比對屬於該 cell 的 phase2_run_id 或專屬 upload_url
                        matched = False
                        if cell.get("phase2_run_id") == run_id:
                            matched = True
                        elif cell.get("upload_url") and cell.get("upload_url") in log_text:
                            matched = True

                        if matched:
                            if r_status in ("queued", "in_progress"):
                                if cell.get("status") != "phase2_running":
                                    self.data_mgr.update_cell(ckey, status="phase2_running", phase2_run_id=run_id)
                                    self.auto_trigger_in_flight.add(ckey)
                            elif r_status == "completed" and r_conclusion == "success" and yt_url:
                                if cell.get("status") != "success" or cell.get("video_url") != yt_url:
                                    self.data_mgr.update_cell(
                                        ckey,
                                        status="verifying",
                                        video_url=yt_url,
                                        phase2_run_id=run_id
                                    )
                                    self.auto_trigger_in_flight.add(ckey)
                                    self._verify_youtube_playability(ckey, yt_url)
                            elif r_status == "completed" and r_conclusion == "failure" and cell.get("status") in ("phase2_queued", "phase2_running"):
                                self.data_mgr.update_cell(
                                    ckey,
                                    status="failed",
                                    symbol="X",
                                    error_reason=f"Phase 2 執行失敗 (Run #{run_id})"
                                )

            # ── 3. 檢查本機休眠到期並自動續傳 (附防重派發鎖與有效 upload_url 檢查) ──
            for ckey, cell in self.data_mgr.get_all_cells().items():
                if cell.get("status") == "paused_waiting" and cell.get("upload_url"):
                    target_dt = parse_utc_dt(cell.get("target_resume_at"))
                    if target_dt and now_utc >= target_dt:
                        if ckey not in self.auto_trigger_in_flight:
                            self.auto_trigger_in_flight.add(ckey)
                            self.log(f"⏰ [預約到期] {ckey} 倒數結束，本機定時器自動發動 Phase 2 續傳！")
                            self.trigger_phase_2(ckey)

            # ── 4. 針對 verifying 進行 YouTube 播放驗收 ──
            for ckey, cell in self.data_mgr.get_all_cells().items():
                if cell.get("status") == "verifying" and cell.get("video_url"):
                    self._verify_youtube_playability(ckey, cell["video_url"])

            self.root.after(0, lambda: self.lbl_status_indicator.config(text="狀態已同步 (最新)", fg="#059669"))
            self.root.after(0, self._refresh_matrix_ui)

        except Exception as e:
            self.log(f"⚠️ 雲端巡檢異常: {e}")

    def _verify_youtube_playability(self, ckey: str, video_url: str):
        """真實檢驗 YouTube 影片是否可正常觀看（嚴格攔截刪除、拒絕、超限與錯誤狀態）"""
        def verifier():
            try:
                # 1. 優先嘗試 oEmbed
                oembed_url = f"https://www.youtube.com/oembed?url={urllib.parse.quote(video_url)}&format=json"
                resp = requests.get(oembed_url, timeout=10)

                if resp.status_code == 200:
                    self.log(f"🟢 [YouTube 驗收通過] {ckey} 影片已可正常播放！網址: {video_url}")
                    self.data_mgr.update_cell(
                        ckey,
                        status="success",
                        symbol="O",
                        video_url=video_url,
                        error_reason="",
                        verified_at=datetime.now(timezone.utc).isoformat()
                    )
                    self.root.after(0, self._refresh_matrix_ui)
                    return

                # 2. oEmbed 非 200 時（可能是未公開轉檔中、私人影片或已被退件），深入檢驗網頁實際內容
                page_resp = requests.get(
                    video_url,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                        "Accept-Language": "en-US,en;q=0.9,zh-TW;q=0.8"
                    },
                    timeout=10
                )
                html = page_resp.text

                # 致命錯誤特徵字串（表示 YouTube 確定退件、刪除或超限）
                fatal_error_keywords = [
                    "這部影片已由上傳者移除",
                    "無法播放影片",
                    "Video unavailable",
                    "This video has been removed by the uploader",
                    "This video is unavailable",
                    "This video has been rejected",
                    "The video is too long",
                    "video-too-long",
                    "account associated with this video has been terminated",
                    "This video is no longer available"
                ]

                # 轉檔處理中特徵字串（表示伺服器尚在排程轉碼，不可誤判為失敗）
                processing_keywords = [
                    "processing",
                    "being processed",
                    "currently being processed",
                    "正在處理",
                    "處理中",
                    "Check back later",
                    "請稍後再試"
                ]

                # 解析 YouTube 核心 JSON playabilityStatus
                playability_status = ""
                error_reason_found = ""
                m = re.search(r'"playabilityStatus"\s*:\s*\{([^}]+)\}', html)
                if m:
                    status_block = m.group(1)
                    st_m = re.search(r'"status"\s*:\s*"([^"]+)"', status_block)
                    if st_m:
                        playability_status = st_m.group(1).upper()
                    reason_m = re.search(r'"reason"\s*:\s*"([^"]+)"', status_block)
                    if reason_m:
                        error_reason_found = reason_m.group(1)

                is_processing = any(kw.lower() in error_reason_found.lower() or kw in html for kw in processing_keywords)
                has_fatal_kw = any(kw in html for kw in fatal_error_keywords)

                if is_processing:
                    self.log(f"⏳ [YT 伺服器轉檔中] {ckey} YouTube 正在處理轉碼，背景巡檢將持續追蹤驗收...")
                    self.data_mgr.update_cell(ckey, status="verifying", video_url=video_url)
                elif has_fatal_kw or playability_status in ("ERROR", "REJECTED") or ("too long" in error_reason_found.lower()):
                    reason = error_reason_found or "影片已被 YouTube 拒絕/移除/超限"
                    self.log(f"🔴 [YouTube 驗收失敗] {ckey} 影片無法播放 ({reason}): {video_url}")
                    self.data_mgr.update_cell(
                        ckey,
                        status="failed",
                        symbol="X",
                        video_url=video_url,
                        error_reason=reason
                    )
                elif "Private video" in html or "私人影片" in html:
                    self.log(f"🟢 [YouTube 驗收通過 (私人)] {ckey} 影片已就緒: {video_url}")
                    self.data_mgr.update_cell(
                        ckey,
                        status="success",
                        symbol="O",
                        video_url=video_url,
                        error_reason="",
                        verified_at=datetime.now(timezone.utc).isoformat()
                    )
                else:
                    self.log(f"⏳ [YT 處理中] {ckey} 影片轉檔中，等待 YouTube oEmbed 就緒...")
                    self.data_mgr.update_cell(ckey, status="verifying", video_url=video_url)

                self.root.after(0, self._refresh_matrix_ui)

            except Exception as e:
                self.log(f"⚠️ 驗收連線異常 ({ckey}): {e}")

        self.executor.submit(verifier)

    # ── 詳情查看與報告匯出 ────────────────────────────────────

    def show_cell_details(self, ckey: str):
        cell = self.data_mgr.get_cell(ckey)
        top = tk.Toplevel(self.root)
        top.title(f"實驗詳情 — {cell.get('duration_label')} × {cell.get('interval_label')}")
        top.geometry("580x520")
        top.transient(self.root)

        pad_box = tk.Frame(top, padx=16, pady=16)
        pad_box.pack(fill=tk.BOTH, expand=True)

        lbl_head = tk.Label(
            pad_box,
            text=f"🔬 實驗單元：{cell.get('duration_label')} × {cell.get('interval_label')}",
            font=("Microsoft JhengHei UI", 12, "bold"),
            fg="#0f172a"
        )
        lbl_head.pack(anchor="w", pady=(0, 8))

        p1_id = cell.get("phase1_run_id")
        p2_id = cell.get("phase2_run_id")
        v_url = cell.get("video_url")

        items = [
            ("目標檔案名稱", cell.get("filename")),
            ("實驗當前狀態", cell.get("status")),
            ("矩陣驗收結果", f"【 {cell.get('symbol') or '無 (尚未完成驗證)'} 】"),
            ("YouTube 影片網址", v_url or "尚未產生"),
            ("失敗 / 異常原因", cell.get("error_reason") or "無"),
            ("Phase 1 暫停時間", to_tw_str(cell.get("paused_at"))),
            ("Phase 2 預約時間", to_tw_str(cell.get("target_resume_at"))),
            ("驗收完成時間", to_tw_str(cell.get("verified_at"))),
            ("Phase 1 Run ID", f"#{p1_id}" if p1_id else "--"),
            ("Phase 2 Run ID", f"#{p2_id}" if p2_id else "--"),
            ("Upload Session URL", (cell.get("upload_url") or "--")[:60] + "...")
        ]

        text_info = scrolledtext.ScrolledText(pad_box, wrap=tk.WORD, font=("Microsoft JhengHei UI", 9), height=12)
        text_info.pack(fill=tk.BOTH, expand=True, pady=6)

        for label, val in items:
            text_info.insert(tk.END, f"• {label}：{val}\n")
        text_info.config(state=tk.DISABLED)

        # 快速直連按鈕區
        action_bar = tk.Frame(pad_box)
        action_bar.pack(fill=tk.X, pady=(8, 0))

        if p1_id:
            btn_p1 = tk.Button(
                action_bar,
                text=f"🐙 開啟 P1 Run (#{p1_id}) ↗",
                font=("Microsoft JhengHei UI", 8, "bold"),
                bg="#eff6ff",
                fg="#2563eb",
                command=lambda: self.open_link(f"https://github.com/{self.github_repo}/actions/runs/{p1_id}")
            )
            btn_p1.pack(side=tk.LEFT, padx=3)

        if p2_id:
            btn_p2 = tk.Button(
                action_bar,
                text=f"🐙 開啟 P2 Run (#{p2_id}) ↗",
                font=("Microsoft JhengHei UI", 8, "bold"),
                bg="#faf5ff",
                fg="#7c3aed",
                command=lambda: self.open_link(f"https://github.com/{self.github_repo}/actions/runs/{p2_id}")
            )
            btn_p2.pack(side=tk.LEFT, padx=3)

        if v_url and v_url.startswith("http"):
            btn_yt = tk.Button(
                action_bar,
                text="🎬 前往 YouTube 觀看 ↗",
                font=("Microsoft JhengHei UI", 8, "bold"),
                bg="#fef2f2",
                fg="#dc2626",
                command=lambda: self.open_link(v_url)
            )
            btn_yt.pack(side=tk.LEFT, padx=3)

        btn_close = tk.Button(action_bar, text="關閉", width=8, command=top.destroy)
        btn_close.pack(side=tk.RIGHT, padx=3)

    def export_report(self):
        durations, intervals = self.data_mgr.get_dimensions()
        cells = self.data_mgr.get_all_cells()

        header_cols = [f"{i['label']} 間隔" for i in intervals]
        report_lines = [
            "# YouTube 超長時長極限測試 — 動態實驗矩陣報告",
            f"\n- 產生時間：{datetime.now(TW_TZ).strftime('%Y-%m-%d %H:%M:%S')} (台灣時間)",
            f"- 測試維度：{len(durations)} 種時長 × {len(intervals)} 種斷點間隔 (共 {len(durations)*len(intervals)} 組實驗)\n",
            f"| 影片時長 | {' | '.join(header_cols)} |",
            f"| :---: | {' | '.join([':---:'] * len(header_cols))} |"
        ]

        for dur in durations:
            row_cells = []
            for interval in intervals:
                ckey = self.data_mgr.get_cell_key(dur["key"], interval["key"])
                cell = cells.get(ckey, {})
                sym = cell.get("symbol", "")
                url = cell.get("video_url", "")
                p1_id = cell.get("phase1_run_id")
                p2_id = cell.get("phase2_run_id")
                st = cell.get("status", "idle")

                cell_parts = []
                if sym == "O" and url:
                    cell_parts.append(f"[🟢 **O (驗收通過)**]({url})")
                elif sym == "X":
                    reason = cell.get("error_reason", "失敗")
                    cell_parts.append(f"🔴 **X** ({reason})")
                else:
                    cell_parts.append(f"⏳ {st}")

                run_parts = []
                if p1_id:
                    p1_url = f"https://github.com/{self.github_repo}/actions/runs/{p1_id}"
                    run_parts.append(f"[P1:#{p1_id}]({p1_url})")
                if p2_id:
                    p2_url = f"https://github.com/{self.github_repo}/actions/runs/{p2_id}"
                    run_parts.append(f"[P2:#{p2_id}]({p2_url})")

                if run_parts:
                    cell_parts.append(f"<br/>{' | '.join(run_parts)}")

                row_cells.append("".join(cell_parts))

            report_lines.append(f"| **{dur['label']}** | {' | '.join(row_cells)} |")

        report_content = "\n".join(report_lines)
        report_path = os.path.join(BASE_DIR, "EXPERIMENT_MATRIX_REPORT.md")

        with open(report_path, "w", encoding="utf-8") as f:
            f.write(report_content)

        self.log(f"📄 實驗報告已成功匯出至: {report_path}")
        messagebox.showinfo("匯出成功", f"動態實驗矩陣 Markdown 報告已儲存至：\n{report_path}")


def main():
    root = tk.Tk()
    app = MatrixGUIApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
