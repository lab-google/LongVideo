"""
gui_app.py — LongVideo 桌面控制台與 YouTube 雲端串流上傳中心
支援模式：
1. 標準模式：一次性直接串流發布 (0% -> 100%)
2. 兩階段極限測試模式：串流上傳至 98% 暫停並保存 Session，指定時間後接續完成剩餘 2% 上傳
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
from typing import List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor
import requests
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext

from huggingface_hub import HfApi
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
from src.youtube_stream_uploader import format_default_metadata

SESSIONS_FILE = os.path.join(BASE_DIR, "resumable_sessions.json")
TW_TZ = timezone(timedelta(hours=8))


def to_tw_time_str(dt_or_str: Optional[Any], fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """將 ISO 日期字串或 datetime 物件轉換為台灣時間 (UTC+8) 格式字串"""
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

        tw_dt = dt.astimezone(TW_TZ)
        return tw_dt.strftime(fmt)
    except Exception:
        return str(dt_or_str)[:19].replace("T", " ")


class LongVideoGUIApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("🎬 LongVideo 控制台 ｜ 雲端 YouTube 上傳中心")
        self.root.geometry("1040x740")
        self.root.minsize(920, 580)

        # 狀態變數
        self.hf_token = HF_TOKEN
        self.github_repo = GITHUB_REPO
        self.github_branch = GITHUB_BRANCH
        self.github_token = GITHUB_TOKEN
        self.target_dataset = TARGET_DATASET
        self.target_folder = TARGET_FOLDER

        self.hf_files: List[Dict[str, Any]] = []
        self.saved_sessions: List[Dict[str, Any]] = self._load_saved_sessions()

        self.selected_file_var = tk.StringVar(value="")
        self.upload_mode_var = tk.StringVar(value="standard")  # standard 或 two_phase
        self.delay_hours_var = tk.StringVar(value="24")
        self.delay_mins_var = tk.StringVar(value="0")
        self.privacy_var = tk.StringVar(value="unlisted")
        self.custom_title_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="就緒")
        self.auto_resume_var = tk.BooleanVar(value=True)
        self.auto_trigger_in_flight: set = set()

        # 綁定等待時間變更事件，動態更新預設影片標題
        self.delay_hours_var.trace_add("write", self._on_delay_change)
        self.delay_mins_var.trace_add("write", self._on_delay_change)
        
        self.current_run_id: Optional[int] = None
        self.current_workflow_type: str = "standard"  # standard, two_phase_pause, two_phase_resume
        self.is_monitoring: bool = False
        self.latest_youtube_url: str = ""
        self.latest_run_url: str = ""
        self.monitor_start_time: float = 0.0
        self.current_run_status: str = "idle"

        self._setup_style()
        self._build_ui()
        
        # 啟動時背景非同步載入 Hugging Face 檔案清單、渲染表格、啟動倒數計時並同步雲端進度
        self.root.after(200, self.refresh_hf_files_async)
        self.root.after(500, self._render_sessions_tree)
        self.root.after(1200, self.sync_cloud_progress_async)
        self._schedule_countdown_tick()

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        
        BG_COLOR = "#f8f9fa"
        self.root.configure(bg=BG_COLOR)
        
        style.configure("TLabel", background=BG_COLOR, font=("Microsoft JhengHei", 10))
        style.configure("Header.TLabel", font=("Microsoft JhengHei", 10, "bold"), foreground="#2d3436")
        style.configure("Title.TLabel", font=("Microsoft JhengHei", 13, "bold"), foreground="#0984e3")
        style.configure("Channel.TLabel", font=("Microsoft JhengHei", 9, "bold"), foreground="#d63031")
        style.configure("Status.TLabel", font=("Microsoft JhengHei", 10, "bold"), foreground="#00b894")
        
        style.configure("TRadiobutton", background=BG_COLOR, font=("Microsoft JhengHei", 10))
        style.configure("TButton", font=("Microsoft JhengHei", 10, "bold"), padding=5)
        style.configure("Accent.TButton", font=("Microsoft JhengHei", 11, "bold"), background="#0984e3", foreground="white")
        style.map("Accent.TButton", background=[("active", "#74b9ff")])
        style.configure("Success.TButton", font=("Microsoft JhengHei", 10, "bold"), background="#00b894", foreground="white")
        style.map("Success.TButton", background=[("active", "#55efc4")])
        style.configure("Info.TButton", font=("Microsoft JhengHei", 10, "bold"), background="#6c5ce7", foreground="white")
        style.map("Info.TButton", background=[("active", "#a29bfe")])
        style.configure("Warning.TButton", font=("Microsoft JhengHei", 9, "bold"), background="#e17055", foreground="white")
        style.map("Warning.TButton", background=[("active", "#fab1a0")])

        style.configure("TLabelframe", background=BG_COLOR, padding=8)
        style.configure("TLabelframe.Label", background=BG_COLOR, font=("Microsoft JhengHei", 10, "bold"), foreground="#2d3436")
        style.configure("Treeview.Heading", font=("Microsoft JhengHei", 9, "bold"))
        style.configure("Treeview", font=("Microsoft JhengHei", 9), rowheight=22)

    def _build_ui(self):
        # ── 建立外層畫布與捲軸容器，支援全視窗上下捲動與滑鼠滾輪 ──
        container = ttk.Frame(self.root)
        container.pack(fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(container, borderwidth=0, highlightthickness=0, bg="#f8f9fa")
        self.main_scrollbar = ttk.Scrollbar(container, orient="vertical", command=self.canvas.yview)
        
        main_frame = ttk.Frame(self.canvas, padding="10")
        self.canvas_window_id = self.canvas.create_window((0, 0), window=main_frame, anchor="nw")

        def _on_frame_configure(event):
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))

        def _on_canvas_configure(event):
            # 自動保持內容寬度與視窗畫布同寬
            self.canvas.itemconfig(self.canvas_window_id, width=event.width)

        main_frame.bind("<Configure>", _on_frame_configure)
        self.canvas.bind("<Configure>", _on_canvas_configure)
        self.canvas.configure(yscrollcommand=self.main_scrollbar.set)

        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.main_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # ── 綁定全域滑鼠滾輪 ──
        self.root.bind_all("<MouseWheel>", self._on_global_mousewheel)

        # ── 頂部標題區 ──
        header_frame = ttk.Frame(main_frame)
        header_frame.pack(fill=tk.X, pady=(0, 6))
        
        title_subframe = ttk.Frame(header_frame)
        title_subframe.pack(side=tk.LEFT)
        ttk.Label(title_subframe, text="🎬 LongVideo 雲端 YouTube 上傳中心", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(title_subframe, text=f"目標發布頻道：【{YOUTUBE_DEFAULT_CHANNEL}】（記憶體串流 0 負擔 ｜ 支援 98% 暫停 + 斷點續傳）", style="Channel.TLabel").pack(anchor=tk.W)

        repo_info_frame = ttk.Frame(header_frame)
        repo_info_frame.pack(side=tk.RIGHT)
        ttk.Label(repo_info_frame, text=f"HF: {self.target_dataset}/{self.target_folder}", font=("Consolas", 8), foreground="#636e72").pack(anchor=tk.E)
        ttk.Label(repo_info_frame, text=f"GitHub: {self.github_repo}", font=("Consolas", 8), foreground="#636e72").pack(anchor=tk.E)

        # ── 區塊 1: Hugging Face 已合成影片清單 ──
        sec1 = ttk.LabelFrame(main_frame, text="1. 選擇要上傳的長影片 (Hugging Face 倉庫)")
        sec1.pack(fill=tk.X, pady=(0, 6))

        list_tool_frame = ttk.Frame(sec1)
        list_tool_frame.pack(fill=tk.X, pady=(0, 3))
        
        self.lbl_hf_count = ttk.Label(list_tool_frame, text="正在掃描遠端檔案清單...", style="Header.TLabel")
        self.lbl_hf_count.pack(side=tk.LEFT)
        
        self.btn_refresh = ttk.Button(list_tool_frame, text="🔄 重新整理清單", command=self.refresh_hf_files_async)
        self.btn_refresh.pack(side=tk.RIGHT)

        # 表格檢視 (固定高度 4 列，精簡不佔空間)
        columns = ("filename", "size", "duration", "updated")
        self.tree = ttk.Treeview(sec1, columns=columns, show="headings", height=4, selectmode="browse")
        self.tree.heading("filename", text="影片檔名", anchor=tk.W)
        self.tree.heading("size", text="檔案大小", anchor=tk.CENTER)
        self.tree.heading("duration", text="時長標示", anchor=tk.CENTER)
        self.tree.heading("updated", text="最後更新 (台灣時間)", anchor=tk.CENTER)

        self.tree.column("filename", width=380, anchor=tk.W)
        self.tree.column("size", width=110, anchor=tk.CENTER)
        self.tree.column("duration", width=110, anchor=tk.CENTER)
        self.tree.column("updated", width=160, anchor=tk.CENTER)

        tree_scroll = ttk.Scrollbar(sec1, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", lambda e: self._on_tree_select())

        # ── 區塊 2: YouTube 上傳設定與發布操作 ──
        sec2 = ttk.LabelFrame(main_frame, text="2. YouTube 上傳參數與發布操作")
        sec2.pack(fill=tk.X, pady=(0, 6))

        row_mode = ttk.Frame(sec2)
        row_mode.pack(fill=tk.X, pady=2)
        ttk.Label(row_mode, text="發布模式：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        ttk.Radiobutton(
            row_mode, text="🔘 一次性直接發布 (0% ➔ 100% 一次完成)",
            variable=self.upload_mode_var, value="standard",
            command=self._on_mode_change
        ).pack(side=tk.LEFT, padx=(0, 20))
        ttk.Radiobutton(
            row_mode, text="⏸ 極限測試兩階段 (0% ➔ 98% 暫停，指定時間後續傳 2%)",
            variable=self.upload_mode_var, value="two_phase",
            command=self._on_mode_change
        ).pack(side=tk.LEFT)

        # 兩階段自訂等待時間輸入行 (小時、分鐘)
        row_delay = ttk.Frame(sec2)
        row_delay.pack(fill=tk.X, pady=2)
        ttk.Label(row_delay, text="續傳等待：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        
        self.entry_delay_hours = ttk.Entry(row_delay, textvariable=self.delay_hours_var, width=6, justify=tk.CENTER)
        self.entry_delay_hours.pack(side=tk.LEFT, padx=(0, 3))
        ttk.Label(row_delay, text="小時", font=("Microsoft JhengHei", 9)).pack(side=tk.LEFT, padx=(0, 8))

        self.entry_delay_mins = ttk.Entry(row_delay, textvariable=self.delay_mins_var, width=6, justify=tk.CENTER)
        self.entry_delay_mins.pack(side=tk.LEFT, padx=(0, 3))
        ttk.Label(row_delay, text="分鐘 後接續傳送剩餘 2% (兩階段模式生效，預設 24 小時 0 分鐘)", font=("Microsoft JhengHei", 9), foreground="#636e72").pack(side=tk.LEFT)

        self.entry_delay_hours.config(state=tk.DISABLED)
        self.entry_delay_mins.config(state=tk.DISABLED)

        row1 = ttk.Frame(sec2)
        row1.pack(fill=tk.X, pady=2)
        ttk.Label(row1, text="已選影片：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        self.entry_selected = ttk.Entry(row1, textvariable=self.selected_file_var, font=("Microsoft JhengHei", 9, "bold"), state="readonly")
        self.entry_selected.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 15))

        ttk.Label(row1, text="發布隱私：", style="Header.TLabel").pack(side=tk.LEFT, padx=(0, 5))
        privacy_combo = ttk.Combobox(row1, textvariable=self.privacy_var, values=["private", "unlisted", "public"], state="readonly", width=10)
        privacy_combo.pack(side=tk.LEFT)

        row2 = ttk.Frame(sec2)
        row2.pack(fill=tk.X, pady=2)
        ttk.Label(row2, text="影片標題：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        self.entry_title = ttk.Entry(row2, textvariable=self.custom_title_var, font=("Microsoft JhengHei", 9))
        self.entry_title.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        ttk.Button(row2, text="自動產生標題", command=self._auto_fill_title).pack(side=tk.RIGHT)

        # ── 核心操作按鈕行 ──
        action_bar = ttk.Frame(sec2)
        action_bar.pack(fill=tk.X, pady=(6, 2))

        self.btn_upload = ttk.Button(
            action_bar,
            text="🚀 啟動標準上傳 (0% ➔ 100% 一次完成)",
            style="Accent.TButton",
            command=self.start_cloud_upload
        )
        self.btn_upload.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_open_actions = ttk.Button(
            action_bar,
            text="📊 查看雲端即時進度",
            style="Info.TButton",
            command=self.open_actions_link,
            state=tk.DISABLED
        )
        self.btn_open_actions.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_open_yt = ttk.Button(
            action_bar,
            text="🌐 開啟 YouTube 影片",
            style="Success.TButton",
            command=self.open_youtube_link,
            state=tk.DISABLED
        )
        self.btn_open_yt.pack(side=tk.LEFT, padx=(0, 10))

        self.lbl_status = ttk.Label(action_bar, textvariable=self.status_var, style="Status.TLabel")
        self.lbl_status.pack(side=tk.LEFT)

        # ── 區塊 3: 任務與續傳管理器 ──
        self.sec_sessions = ttk.LabelFrame(main_frame, text="3. 任務與續傳管理器 (Resumable Sessions)")
        self.sec_sessions.pack(fill=tk.X, pady=(0, 6))

        sess_tool_frame = ttk.Frame(self.sec_sessions)
        sess_tool_frame.pack(fill=tk.X, pady=(0, 3))
        
        self.lbl_sess_info = ttk.Label(sess_tool_frame, text="正在載入任務進度...", font=("Microsoft JhengHei", 9))
        self.lbl_sess_info.pack(side=tk.LEFT)

        self.chk_auto_resume = ttk.Checkbutton(
            sess_tool_frame, text="⏰ 時間到達自動續傳 (Auto-Resume)",
            variable=self.auto_resume_var
        )
        self.chk_auto_resume.pack(side=tk.LEFT, padx=(15, 0))

        self.btn_refresh_sessions = ttk.Button(
            sess_tool_frame, text="🔄 更新進度",
            command=self.sync_cloud_progress_async
        )
        self.btn_refresh_sessions.pack(side=tk.RIGHT, padx=(5, 0))

        self.btn_resume_phase2 = ttk.Button(
            sess_tool_frame, text="⚡ 發動 Phase 2 續傳 (完成剩餘 2%)",
            style="Success.TButton", command=self.start_phase_2_resume, state=tk.DISABLED
        )
        self.btn_resume_phase2.pack(side=tk.RIGHT, padx=(5, 0))

        self.btn_open_session_yt = ttk.Button(
            sess_tool_frame, text="🌐 開啟 YouTube 影片",
            style="Accent.TButton", command=self.open_selected_session_yt, state=tk.DISABLED
        )
        self.btn_open_session_yt.pack(side=tk.RIGHT, padx=(5, 0))

        self.btn_delete_session = ttk.Button(
            sess_tool_frame, text="🗑️ 清除選取紀錄",
            style="Warning.TButton", command=self._delete_selected_session, state=tk.DISABLED
        )
        self.btn_delete_session.pack(side=tk.RIGHT)

        sess_columns = ("filename", "progress", "paused_at", "target_resume", "countdown", "status")
        self.tree_sessions = ttk.Treeview(self.sec_sessions, columns=sess_columns, show="headings", height=4, selectmode="browse")
        self.tree_sessions.heading("filename", text="影片檔名", anchor=tk.W)
        self.tree_sessions.heading("progress", text="進度", anchor=tk.CENTER)
        self.tree_sessions.heading("paused_at", text="暫停時間 (台灣時間)", anchor=tk.CENTER)
        self.tree_sessions.heading("target_resume", text="目標續傳時間 (台灣時間)", anchor=tk.CENTER)
        self.tree_sessions.heading("countdown", text="續傳倒數狀態", anchor=tk.CENTER)
        self.tree_sessions.heading("status", text="狀態", anchor=tk.CENTER)

        self.tree_sessions.column("filename", width=250, anchor=tk.W)
        self.tree_sessions.column("progress", width=70, anchor=tk.CENTER)
        self.tree_sessions.column("paused_at", width=145, anchor=tk.CENTER)
        self.tree_sessions.column("target_resume", width=145, anchor=tk.CENTER)
        self.tree_sessions.column("countdown", width=160, anchor=tk.CENTER)
        self.tree_sessions.column("status", width=90, anchor=tk.CENTER)

        sess_scroll = ttk.Scrollbar(self.sec_sessions, orient="vertical", command=self.tree_sessions.yview)
        self.tree_sessions.configure(yscrollcommand=sess_scroll.set)
        
        self.tree_sessions.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sess_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree_sessions.bind("<<TreeviewSelect>>", self._on_session_tree_select)
        self.tree_sessions.bind("<Double-1>", lambda e: self.open_selected_session_yt())

        # ── 區塊 4: 雲端執行與即時進度 ──
        sec4 = ttk.LabelFrame(main_frame, text="4. 雲端執行狀態與即時日誌")
        sec4.pack(fill=tk.BOTH, expand=True)

        # 日誌終端
        self.log_text = scrolledtext.ScrolledText(
            sec4, height=6, background="#1e1e1e", foreground="#dcdcdc", font=("Consolas", 9)
        )
        self.log_text.pack(fill=tk.BOTH, expand=True)

    def _on_global_mousewheel(self, event):
        """全域滑鼠滾輪支援，智慧判斷焦點捲動"""
        try:
            w = event.widget
            if isinstance(w, (tk.Text, scrolledtext.ScrolledText)):
                w.yview_scroll(int(-1 * (event.delta / 120)), "units")
            elif "treeview" in str(w).lower():
                w.yview_scroll(int(-1 * (event.delta / 120)), "units")
            else:
                self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            try:
                self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
            except Exception:
                pass

    def log(self, msg: str):
        """將訊息寫入 GUI 日誌視窗 (顯示台灣時間)"""
        timestamp = datetime.now(TW_TZ).strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{timestamp}] {msg}\n")
        self.log_text.see(tk.END)

    def _on_mode_change(self):
        mode = self.upload_mode_var.get()
        if mode == "standard":
            self.btn_upload.config(text="🚀 啟動標準上傳 (0% ➔ 100% 一次完成)")
            self.entry_delay_hours.config(state=tk.DISABLED)
            self.entry_delay_mins.config(state=tk.DISABLED)
        else:
            self.btn_upload.config(text="⏸ 啟動 Phase 1 上傳 (0% ➔ 98% 暫停)")
            self.entry_delay_hours.config(state=tk.NORMAL)
            self.entry_delay_mins.config(state=tk.NORMAL)

    def _on_tree_select(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        item_id = sel[0]
        filename = self.tree.item(item_id, "values")[0]
        self.selected_file_var.set(filename)
        self._auto_fill_title()

    def _generate_default_title(self) -> str:
        filename = self.selected_file_var.get().strip()
        if not filename:
            return ""
        clean_filename = os.path.splitext(filename)[0]
        
        try:
            h_raw = self.delay_hours_var.get().strip()
            h_val = float(h_raw if h_raw != "" else "0")
            h_str = str(int(h_val) if h_val.is_integer() else h_val)
        except Exception:
            h_str = self.delay_hours_var.get().strip() or "0"

        try:
            m_raw = self.delay_mins_var.get().strip()
            m_val = float(m_raw if m_raw != "" else "0")
            m_str = str(int(m_val) if m_val.is_integer() else m_val)
        except Exception:
            m_str = self.delay_mins_var.get().strip() or "0"

        return f"{h_str}小時{m_str}分鐘_{clean_filename}"

    def _auto_fill_title(self):
        title = self._generate_default_title()
        if title:
            self.custom_title_var.set(title)

    def _on_delay_change(self, *args):
        # 當使用者調整等待時間時，若標題為空或符合「預設等待時間_檔名」格式，則自動連動更新
        curr_title = self.custom_title_var.get().strip()
        if not curr_title or re.match(r"^\d+(\.\d+)?小時\d+(\.\d+)?分鐘_", curr_title):
            new_title = self._generate_default_title()
            if new_title:
                self.custom_title_var.set(new_title)

    # ── Session 狀態管理 ──

    def _load_saved_sessions(self) -> List[Dict[str, Any]]:
        if os.path.exists(SESSIONS_FILE):
            try:
                with open(SESSIONS_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    def _save_sessions(self):
        try:
            with open(SESSIONS_FILE, "w", encoding="utf-8") as f:
                json.dump(self.saved_sessions, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.log(f"⚠️ 保存 Session 紀錄失敗: {e}")

    def _add_or_update_session(self, session_data: Dict[str, Any]):
        upload_url = session_data.get("upload_url")
        filename = session_data.get("video_filename")
        existing_idx = None
        for idx, s in enumerate(self.saved_sessions):
            if upload_url and s.get("upload_url") == upload_url:
                existing_idx = idx
                break
            elif filename and s.get("video_filename") == filename and s.get("status") != "completed":
                existing_idx = idx
                break
        
        if existing_idx is not None:
            self.saved_sessions[existing_idx].update(session_data)
        else:
            self.saved_sessions.append(session_data)
        
        self._save_sessions()
        self._render_sessions_tree()

    def _delete_selected_session(self):
        sel = self.tree_sessions.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.saved_sessions):
            item = self.saved_sessions[idx]
            if messagebox.askyesno("確認刪除", f"確定要清除 `{item.get('video_filename')}` 的任務紀錄嗎？"):
                self.saved_sessions.pop(idx)
                self._save_sessions()
                self._render_sessions_tree()

    def _on_session_tree_select(self, event=None):
        sel = self.tree_sessions.selection()
        if sel:
            idx = int(sel[0])
            if 0 <= idx < len(self.saved_sessions):
                item = self.saved_sessions[idx]
                if item.get("status") == "paused_at_98":
                    self.btn_resume_phase2.config(state=tk.NORMAL)
                    self.btn_open_session_yt.config(state=tk.DISABLED)
                else:
                    self.btn_resume_phase2.config(state=tk.DISABLED)
                    if item.get("video_url"):
                        self.btn_open_session_yt.config(state=tk.NORMAL)
                    else:
                        self.btn_open_session_yt.config(state=tk.DISABLED)
                self.btn_delete_session.config(state=tk.NORMAL)
                return
        self.btn_resume_phase2.config(state=tk.DISABLED)
        self.btn_open_session_yt.config(state=tk.DISABLED)
        self.btn_delete_session.config(state=tk.DISABLED)

    def open_selected_session_yt(self):
        sel = self.tree_sessions.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.saved_sessions):
            item = self.saved_sessions[idx]
            url = item.get("video_url")
            if url:
                webbrowser.open(url)
            else:
                messagebox.showinfo("提示", "該任務尚未產生或記錄 YouTube 影片連結。")

    def _render_sessions_tree(self):
        self.tree_sessions.delete(*self.tree_sessions.get_children())
        active_count = 0
        
        for idx, s in enumerate(self.saved_sessions):
            filename = s.get("video_filename", "未知")
            st = s.get("status")
            is_completed = (st == "completed")
            progress = "100.0%" if is_completed else f"{s.get('progress_pct', 98)}%"
            paused_at = to_tw_time_str(s.get("paused_at", ""))
            target_resume = to_tw_time_str(s.get("target_resume_at", ""))
            
            if is_completed:
                status = "✅ 已完成"
                countdown_str = "✅ 已發布完成"
            elif st == "resuming":
                status = "⚡ 續傳中..."
                countdown_str = "🚀 雲端發布中"
            else:
                active_count += 1
                status = "⏸ 暫停於98%"
                countdown_str = self._calculate_countdown(s.get("target_resume_at"))
            
            self.tree_sessions.insert("", tk.END, iid=str(idx), values=(
                filename, progress, paused_at, target_resume, countdown_str, status
            ))

        if active_count > 0:
            self.lbl_sess_info.config(text=f"共 {active_count} 部處於 98% 暫停狀態的任務（時間到達自動續傳中）")
        elif len(self.saved_sessions) > 0:
            self.lbl_sess_info.config(text=f"全部任務均已發布完成 (共 {len(self.saved_sessions)} 部影片)")
        else:
            self.lbl_sess_info.config(text="目前尚無任務紀錄")

    def _calculate_countdown(self, target_time_str: Optional[str]) -> str:
        if not target_time_str:
            return "--"
        try:
            s = target_time_str.strip().replace("Z", "+00:00")
            target_dt = datetime.fromisoformat(s)
            if target_dt.tzinfo is None:
                target_dt = target_dt.replace(tzinfo=timezone.utc)
            now_dt = datetime.now(timezone.utc)
            diff = target_dt - now_dt
            if diff.total_seconds() <= 0:
                return "✅ 已達目標時間 (隨時可續傳)"
            hours, remainder = divmod(int(diff.total_seconds()), 3600)
            minutes, seconds = divmod(remainder, 60)
            return f"⏳ 剩餘 {hours:02d}h {minutes:02d}m {seconds:02d}s"
        except Exception:
            return "時間格式無效"

    def _schedule_countdown_tick(self):
        """每 1 秒更新一次表格內的倒數計時，並在時間到達時由 Python 自動發動 Phase 2 續傳"""
        for item_id in self.tree_sessions.get_children():
            idx = int(item_id)
            if 0 <= idx < len(self.saved_sessions):
                s = self.saved_sessions[idx]
                if s.get("status") == "paused_at_98":
                    cd = self._calculate_countdown(s.get("target_resume_at"))
                    cur_vals = list(self.tree_sessions.item(item_id, "values"))
                    cur_vals[4] = cd
                    self.tree_sessions.item(item_id, values=cur_vals)

                    # ⏰ 判定是否到達時間並自動發動續傳
                    if self.auto_resume_var.get() and cd.startswith("✅ 已達目標時間"):
                        target_key = s.get("upload_url") or s.get("video_filename")
                        if target_key and target_key not in self.auto_trigger_in_flight:
                            self.auto_trigger_in_flight.add(target_key)
                            self._auto_trigger_phase_2(s, idx)

        self.root.after(1000, self._schedule_countdown_tick)

    def _auto_trigger_phase_2(self, session_item: Dict[str, Any], idx: int):
        """當倒數結束且開啟自動續傳時，Python 自動發動 Phase 2 續傳指令"""
        filename = session_item.get("video_filename", "")
        upload_url = session_item.get("upload_url", "")
        privacy = session_item.get("privacy", "private")

        if not upload_url or not self.github_token:
            return

        session_item["status"] = "resuming"
        self._save_sessions()
        self._render_sessions_tree()

        self.log("=" * 55)
        self.log(f"⏰ [本機自動排程] 影片 `{filename}` 已到達預約續傳時間！")
        self.log(f"🚀 Python 正在自動向 GitHub Actions 發送 Phase 2 續傳請求...")
        self.log("=" * 55)

        self.status_var.set(f"⏰ 自動觸發 Phase 2: {filename}")
        self.current_workflow_type = "two_phase_resume"
        workflow_file = "upload_two_phase_youtube.yml"
        payload = {
            "ref": self.github_branch,
            "inputs": {
                "action": "resume_last_2pct",
                "video_filename": filename,
                "upload_session_url": upload_url,
                "privacy": privacy,
                "custom_title": session_item.get("custom_title", "")
            }
        }

        def worker():
            try:
                url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/dispatches"
                headers = {
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28"
                }
                resp = requests.post(url, headers=headers, json=payload, timeout=20)
                if resp.status_code not in (200, 204):
                    raise RuntimeError(f"GitHub API 回應錯誤 ({resp.status_code}): {resp.text}")

                self.root.after(0, lambda: self.log(f"✅ [本機自動排程] 成功觸發 Phase 2 雲端續傳！正在即時監控..."))
                self.root.after(0, lambda: self.status_var.set("Phase 2 續傳已自動觸發，正在監控雲端進度..."))

                time.sleep(3)
                self.root.after(0, lambda: self._start_run_monitoring(workflow_file))
            except Exception as e:
                self.root.after(0, lambda: self.log(f"❌ [本機自動排程] 觸發失敗: {e}"))
                session_item["status"] = "paused_at_98"
                target_key = session_item.get("upload_url") or session_item.get("video_filename")
                if target_key in self.auto_trigger_in_flight:
                    self.auto_trigger_in_flight.remove(target_key)
                self._save_sessions()
                self._render_sessions_tree()

        threading.Thread(target=worker, daemon=True).start()

    # ── Hugging Face 列表載入 ──

    def refresh_hf_files_async(self):
        """非同步查詢 Hugging Face 資料集中的影片檔案清單"""
        self.btn_refresh.config(state=tk.DISABLED)
        self.lbl_hf_count.config(text="正在掃描遠端檔案清單...")
        self.log(f"正在連線 Hugging Face 查詢資料集 `{self.target_dataset}` ...")

        def worker():
            try:
                api = HfApi(token=self.hf_token if self.hf_token else None)
                all_files = api.list_repo_tree(
                    repo_id=self.target_dataset,
                    repo_type="dataset",
                    path_in_repo=self.target_folder
                )
                
                mp4_items = []
                for item in all_files:
                    path = getattr(item, "path", "")
                    if path.lower().endswith(".mp4"):
                        filename = os.path.basename(path)
                        size_bytes = getattr(item, "size", 0) or 0
                        size_str = f"{size_bytes / (1024*1024*1024):.2f} GB" if size_bytes > 1024**3 else f"{size_bytes / (1024*1024):.1f} MB"
                        
                        match = re.search(r"_(\d+)小時", filename)
                        duration_str = f"約 {match.group(1)} 小時" if match else "未知"
                        
                        last_mod = getattr(item, "last_modified", None)
                        updated_str = to_tw_time_str(last_mod, "%Y-%m-%d %H:%M") if last_mod else "剛剛"

                        mp4_items.append({
                            "filename": filename,
                            "size": size_str,
                            "duration": duration_str,
                            "updated": updated_str
                        })

                self.root.after(0, lambda: self._update_tree(mp4_items))
            except Exception as e:
                self.root.after(0, lambda: self._on_refresh_error(str(e)))

        threading.Thread(target=worker, daemon=True).start()

    # ── 雲端進度同步 (更新進度按鈕) ──

    def sync_cloud_progress_async(self):
        """非同步查詢 GitHub Actions 最新執行結果，自動比對並更新 Session 狀態與同步新暫停任務"""
        if not self.github_token:
            return

        self.btn_refresh_sessions.config(state=tk.DISABLED)
        self.log("🔄 正在查詢 GitHub Actions 雲端工作流最新執行狀態...")

        def worker():
            try:
                headers = {
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28"
                }

                workflows = ["upload_two_phase_youtube.yml", "upload_to_youtube.yml"]
                all_runs = []
                for wf in workflows:
                    try:
                        url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{wf}/runs?per_page=15"
                        resp = requests.get(url, headers=headers, timeout=12)
                        if resp.status_code == 200:
                            all_runs.extend(resp.json().get("workflow_runs", []))
                    except Exception:
                        pass

                completed_runs = [r for r in all_runs if r.get("status") == "completed" and r.get("conclusion") == "success"]
                running_runs = [r for r in all_runs if r.get("status") in ("queued", "in_progress")]

                def process_run(run):
                    run_id = run["id"]
                    try:
                        jobs_url = f"https://api.github.com/repos/{self.github_repo}/actions/runs/{run_id}/jobs"
                        jobs_resp = requests.get(jobs_url, headers=headers, timeout=10)
                        if jobs_resp.status_code == 200:
                            jobs = jobs_resp.json().get("jobs", [])
                            if jobs:
                                job = jobs[0]
                                job_id = job["id"]
                                job_name = job.get("name", "")
                                logs_url = f"https://api.github.com/repos/{self.github_repo}/actions/jobs/{job_id}/logs"
                                log_resp = requests.get(logs_url, headers=headers, timeout=15)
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

                                return {
                                    "run_id": run_id,
                                    "status": run.get("status"),
                                    "conclusion": run.get("conclusion"),
                                    "created_at": run.get("created_at"),
                                    "job_name": job_name,
                                    "yt_url": yt_url,
                                    "session_data": session_data,
                                    "log_text": log_text
                                }
                    except Exception:
                        pass
                    return None

                results = []
                with ThreadPoolExecutor(max_workers=6) as executor:
                    for res in executor.map(process_run, completed_runs + running_runs):
                        if res:
                            results.append(res)

                # 依建立時間由舊到新排序以正確回放狀態演進
                results.sort(key=lambda x: x.get("created_at", ""))

                updated_count = 0
                
                # 第一輪：註冊/補充所有 Phase 1 暫停的 Session
                for res in results:
                    sess = res.get("session_data")
                    if sess and sess.get("upload_url"):
                        uurl = sess["upload_url"]
                        exists = False
                        for s in self.saved_sessions:
                            if s.get("upload_url") == uurl:
                                exists = True
                                break
                        if not exists:
                            self.saved_sessions.append(sess)
                            updated_count += 1

                # 第二輪：同步正在進行中 (queued / in_progress) 的 Phase 2 Run
                for res in results:
                    if res.get("status") in ("queued", "in_progress"):
                        job_name = res["job_name"]
                        log_text = res["log_text"]
                        if "resume_last_2pct" in job_name or "action=resume" in log_text:
                            for s in self.saved_sessions:
                                fname = s.get("video_filename", "")
                                uurl = s.get("upload_url", "")
                                if (uurl and uurl in log_text) or (fname and fname in job_name):
                                    if s.get("status") == "paused_at_98":
                                        s["status"] = "resuming"
                                        target_key = uurl or fname
                                        self.auto_trigger_in_flight.add(target_key)
                                        updated_count += 1

                # 第三輪：更新已完成的 Phase 2 / Standard YouTube URL
                for res in results:
                    yt_url = res.get("yt_url")
                    if not yt_url:
                        continue
                    job_name = res["job_name"]
                    log_text = res["log_text"]
                    created_at = res["created_at"]
                    
                    for s in self.saved_sessions:
                        fname = s.get("video_filename", "")
                        upload_url = s.get("upload_url", "")
                        matched = False
                        if upload_url and upload_url in log_text:
                            matched = True
                        elif fname and fname in log_text and f"--filename {fname}" in log_text:
                            matched = True

                        if matched:
                            if s.get("status") != "completed" or s.get("video_url") != yt_url:
                                s["status"] = "completed"
                                s["progress_pct"] = 100.0
                                s["video_url"] = yt_url
                                s["completed_at"] = created_at
                                updated_count += 1

                self._save_sessions()
                self.root.after(0, lambda: self._on_sync_progress_success(updated_count))
            except Exception as e:
                self.root.after(0, lambda: self._on_sync_progress_error(str(e)))

    def _on_sync_progress_success(self, updated_count: int):
        self.btn_refresh_sessions.config(state=tk.NORMAL)
        self._render_sessions_tree()
        if updated_count > 0:
            self.log(f"✅ 雲端進度同步完成！共更新 {updated_count} 筆任務為【已完成】！")
        else:
            self.log("✅ 雲端進度已同步，目前任務狀態均為最新。")

    def _on_sync_progress_error(self, err_msg: str):
        self.btn_refresh_sessions.config(state=tk.NORMAL)
        self.log(f"⚠️ 同步雲端進度失敗: {err_msg}")

    def _update_tree(self, items: List[Dict[str, Any]]):
        self.btn_refresh.config(state=tk.NORMAL)
        self.tree.delete(*self.tree.get_children())
        self.hf_files = items
        
        sorted_items = sorted(items, key=lambda x: x["filename"])
        for item in sorted_items:
            self.tree.insert("", tk.END, values=(
                item["filename"], item["size"], item["duration"], item["updated"]
            ))

        count = len(sorted_items)
        self.lbl_hf_count.config(text=f"找到 {count} 部已合成之長影片")
        self.log(f"遠端庫存掃描完成，共找到 {count} 部 MP4 影片。")

        children = self.tree.get_children()
        if children:
            self.tree.selection_set(children[0])
            self._on_tree_select()

    def _on_refresh_error(self, err_msg: str):
        self.btn_refresh.config(state=tk.NORMAL)
        self.lbl_hf_count.config(text="掃描失敗")
        self.log(f"❌ 查詢 Hugging Face 失敗: {err_msg}")
        messagebox.showerror("查詢失敗", f"無法讀取 Hugging Face 資料集清單：\n{err_msg}")

    # ── 啟動上傳流程 ──

    def start_cloud_upload(self):
        """依據選擇之模式觸發 GitHub Actions Workflow"""
        selected_file = self.selected_file_var.get().strip()
        if not selected_file:
            messagebox.showwarning("提示", "請先從上方清單選取一部要上傳的影片！")
            return

        privacy = self.privacy_var.get().strip()
        title = self.custom_title_var.get().strip()
        mode = self.upload_mode_var.get()

        if not self.github_token:
            messagebox.showerror("缺少憑證", "找不到 GITHUB_TOKEN！請在 .env 中填寫具備 actions:write 權限之 Personal Access Token。")
            return

        if mode == "standard":
            mode_name = "【標準模式】一次性直接傳輸至 100%"
            workflow_file = "upload_to_youtube.yml"
            self.current_workflow_type = "standard"
            payload = {
                "ref": self.github_branch,
                "inputs": {
                    "video_filename": selected_file,
                    "privacy": privacy,
                    "custom_title": title
                }
            }
        else:
            try:
                delay_h = float(self.delay_hours_var.get().strip())
                delay_m = float(self.delay_mins_var.get().strip())
                if delay_h < 0 or delay_m < 0 or (delay_h == 0 and delay_m == 0):
                    messagebox.showwarning("參數提示", "請輸入大於 0 的等待時間（例如 24 小時 0 分鐘）！")
                    return
            except ValueError:
                messagebox.showwarning("格式錯誤", "續傳等待之小時與分鐘必須為數值！")
                return

            delay_h_str = str(int(delay_h) if delay_h.is_integer() else delay_h)
            delay_m_str = str(int(delay_m) if delay_m.is_integer() else delay_m)
            mode_name = f"【兩階段模式】傳輸至 98% 暫停，等待 {delay_h_str} 小時 {delay_m_str} 分鐘後續傳"

            self.current_workflow_type = "two_phase_pause"
            workflow_file = "upload_two_phase_youtube.yml"
            payload = {
                "ref": self.github_branch,
                "inputs": {
                    "action": "pause_at_98",
                    "video_filename": selected_file,
                    "upload_session_url": "",
                    "delay_hours": delay_h_str,
                    "delay_minutes": delay_m_str,
                    "privacy": privacy,
                    "custom_title": title
                }
            }

        confirm = messagebox.askyesno(
            "確認啟動雲端上傳",
            f"即將啟動 GitHub Actions 雲端串流上傳：\n\n"
            f"• 執行模式：{mode_name}\n"
            f"• 目標檔案：{selected_file}\n"
            f"• 發布頻道：{YOUTUBE_DEFAULT_CHANNEL}\n"
            f"• 隱私狀態：{privacy}\n"
            f"• 標題：{title}\n\n"
            f"確認立即發送雲端執行請求嗎？"
        )
        if not confirm:
            return

        self.btn_upload.config(state=tk.DISABLED)
        self.btn_open_yt.config(state=tk.DISABLED)
        self.status_var.set("正在發送雲端工作流請求...")

        self.log(f"🚀 正在發送 workflow_dispatch ({workflow_file}) 至 {self.github_repo} ...")

        def trigger_worker():
            try:
                url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/dispatches"
                headers = {
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28"
                }
                resp = requests.post(url, headers=headers, json=payload, timeout=20)
                if resp.status_code not in (200, 204):
                    raise RuntimeError(f"GitHub API 回應錯誤 ({resp.status_code}): {resp.text}")

                self.root.after(0, lambda: self.log(f"✅ 成功觸發 GitHub Actions ({workflow_file})！"))
                self.root.after(0, lambda: self.status_var.set("工作流已觸發，正在監控雲端進度..."))
                
                time.sleep(3)
                self.root.after(0, lambda: self._start_run_monitoring(workflow_file))

            except Exception as e:
                self.root.after(0, lambda: self._on_trigger_error(str(e)))

        threading.Thread(target=trigger_worker, daemon=True).start()

    def start_phase_2_resume(self):
        """觸發 Phase 2 續傳剩餘 2%"""
        sel = self.tree_sessions.selection()
        if not sel:
            messagebox.showwarning("提示", "請先從下方表格選取一筆處於 98% 暫停狀態的任務！")
            return
        
        idx = int(sel[0])
        if idx >= len(self.saved_sessions):
            return

        session_item = self.saved_sessions[idx]
        filename = session_item.get("video_filename", "")
        upload_url = session_item.get("upload_url", "")
        privacy = session_item.get("privacy", "private")

        if not upload_url:
            messagebox.showerror("錯誤", "此紀錄中找不到有效的 YouTube Upload URL！")
            return

        confirm = messagebox.askyesno(
            "確認發動 Phase 2 續傳",
            f"即將接續傳送最後 2% 以完成發布：\n\n"
            f"• 目標檔案：{filename}\n"
            f"• 階段：Phase 2 (98% ➔ 100%)\n"
            f"• Session URL：{upload_url[:60]}...\n\n"
            f"確認立即發送雲端續傳指令嗎？"
        )
        if not confirm:
            return

        self.btn_upload.config(state=tk.DISABLED)
        self.btn_resume_phase2.config(state=tk.DISABLED)
        self.status_var.set("正在發送 Phase 2 續傳請求...")

        self.current_workflow_type = "two_phase_resume"
        workflow_file = "upload_two_phase_youtube.yml"
        payload = {
            "ref": self.github_branch,
            "inputs": {
                "action": "resume_last_2pct",
                "video_filename": filename,
                "upload_session_url": upload_url,
                "privacy": privacy,
                "custom_title": session_item.get("custom_title", "")
            }
        }

        self.log(f"🚀 正在發送 Phase 2 續傳請求至 {self.github_repo} ...")

        def trigger_resume_worker():
            try:
                url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/dispatches"
                headers = {
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28"
                }
                resp = requests.post(url, headers=headers, json=payload, timeout=20)
                if resp.status_code not in (200, 204):
                    raise RuntimeError(f"GitHub API 回應錯誤 ({resp.status_code}): {resp.text}")

                self.root.after(0, lambda: self.log("✅ 成功觸發 Phase 2 雲端續傳工作流！"))
                self.root.after(0, lambda: self.status_var.set("續傳工作流已觸發，正在監控雲端進度..."))
                
                time.sleep(3)
                self.root.after(0, lambda: self._start_run_monitoring(workflow_file))

            except Exception as e:
                self.root.after(0, lambda: self._on_trigger_error(str(e)))

        threading.Thread(target=trigger_resume_worker, daemon=True).start()

    def _on_trigger_error(self, err_msg: str):
        self.btn_upload.config(state=tk.NORMAL)
        self.btn_resume_phase2.config(state=tk.NORMAL)
        self.status_var.set("觸發失敗")
        self.log(f"❌ 觸發 GitHub Actions 失敗: {err_msg}")
        messagebox.showerror("觸發失敗", f"無法觸發 GitHub Actions：\n{err_msg}")

    # ── 輪詢監控 Run 狀態 ──

    def open_actions_link(self):
        """開啟 GitHub Actions 執行記錄頁面"""
        if self.latest_run_url:
            webbrowser.open(self.latest_run_url)
        else:
            messagebox.showinfo("提示", "目前尚無正在執行或已記錄的雲端工作流。")

    def _start_run_monitoring(self, workflow_file: str):
        self.is_monitoring = True
        self.monitor_start_time = time.time()
        self.current_run_status = "queued"

        # 啟動每秒即時秒數計時器
        def tick_timer():
            if self.is_monitoring:
                elapsed = int(time.time() - self.monitor_start_time)
                mins, secs = divmod(elapsed, 60)
                if self.current_run_status == "in_progress":
                    self.status_var.set(f"⚡ 雲端串流中 (已耗時 {mins:02d}:{secs:02d} ｜ 點擊「即時進度」)")
                elif self.current_run_status == "queued":
                    self.status_var.set(f"⏳ 雲端伺服器排隊中 ({mins:02d}:{secs:02d})...")
                self.root.after(1000, tick_timer)

        self.root.after(1000, tick_timer)

        def monitor_worker():
            headers = {
                "Authorization": f"Bearer {self.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"
            }
            runs_url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/runs?per_page=3"
            
            run_id = None
            last_status = ""
            while self.is_monitoring:
                try:
                    resp = requests.get(runs_url, headers=headers, timeout=20)
                    if resp.status_code == 200:
                        data = resp.json()
                        runs = data.get("workflow_runs", [])
                        if runs:
                            target_run = None
                            for r in runs:
                                if r.get("status") in ("queued", "in_progress"):
                                    target_run = r
                                    break
                            if not target_run:
                                target_run = runs[0]

                            run_id = target_run["id"]
                            status = target_run["status"]
                            conclusion = target_run.get("conclusion")
                            html_url = target_run["html_url"]

                            self.latest_run_url = html_url
                            self.current_run_status = status

                            self.root.after(0, lambda s=status, c=conclusion, u=html_url, ls=last_status: self._update_run_status(s, c, u, ls))
                            last_status = status

                            if status == "completed":
                                self.root.after(0, lambda c=conclusion, r=run_id: self._on_run_completed(c, r))
                                break
                    
                    time.sleep(5)
                except Exception as poll_err:
                    self.root.after(0, lambda e=poll_err: self.log(f"⚠️ 輪詢狀態警告: {e}"))
                    time.sleep(5)

        threading.Thread(target=monitor_worker, daemon=True).start()

    def _update_run_status(self, status: str, conclusion: Optional[str], html_url: str, last_status: str):
        self.btn_open_actions.config(state=tk.NORMAL)
        if status != last_status:
            if status == "in_progress":
                self.log(f"⚡ GitHub Actions 雲端任務已開始執行！[網址: {html_url}]")
                self.log(f"💡 提示：長影片體積較大，雲端串流至 YouTube 需時約數分鐘至數十分鐘，可隨時點擊【📊 查看雲端即時進度】在瀏覽器即時查看傳輸進度！")
            elif status == "queued":
                self.log(f"⏳ GitHub Actions 正在等待雲端伺服器啟動... [Run: {html_url}]")
            elif status == "completed":
                self.log(f"🏁 GitHub Actions 雲端執行完成 ({conclusion})。")

    def _on_run_completed(self, conclusion: Optional[str], run_id: int):
        self.btn_upload.config(state=tk.NORMAL)
        self.btn_resume_phase2.config(state=tk.NORMAL)
        self.is_monitoring = False

        if conclusion == "success":
            self.status_var.set("🎉 雲端執行成功！正在解析產出...")
            self.log(f"🎉 雲端工作流執行成功！正在解析產出資料...")
            self._fetch_workflow_output(run_id)
        else:
            self.log(f"❌ 雲端工作流執行結果：{conclusion}")
            self.status_var.set(f"❌ 執行失敗 ({conclusion})")
            messagebox.showerror("執行失敗", f"GitHub Actions 執行失敗 ({conclusion})，請點擊「📊 查看雲端即時進度」檢查雲端日誌。")

    def _fetch_workflow_output(self, run_id: int):
        """從 Run Logs 擷取輸出（Session State 或 YouTube Video URL）"""
        def fetcher():
            try:
                headers = {
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28"
                }
                jobs_url = f"https://api.github.com/repos/{self.github_repo}/actions/runs/{run_id}/jobs"
                resp = requests.get(jobs_url, headers=headers, timeout=20)
                if resp.status_code == 200:
                    jobs = resp.json().get("jobs", [])
                    if jobs:
                        job_id = jobs[0]["id"]
                        logs_url = f"https://api.github.com/repos/{self.github_repo}/actions/jobs/{job_id}/logs"
                        log_resp = requests.get(logs_url, headers=headers, timeout=30)
                        if log_resp.status_code == 200:
                            # 強制使用 UTF-8 解碼，避免中文檔名亂碼
                            log_text = log_resp.content.decode("utf-8", errors="replace")
                            
                            # 1. 檢查是否包含 SESSION_STATE_JSON (Phase 1 輸出)
                            import re
                            match_session = re.search(r"SESSION_STATE_JSON=({.*})", log_text)
                            if match_session:
                                session_json_str = match_session.group(1)
                                try:
                                    session_data = json.loads(session_json_str)
                                    self.root.after(0, lambda sd=session_data: self._display_phase1_success(sd))
                                    return
                                except Exception as json_err:
                                    self.log(f"⚠️ 解析 Session JSON 失敗: {json_err}")

                            # 2. 檢查是否包含 RESULT_YOUTUBE_URL (標準模式或 Phase 2 輸出)
                            match_yt = re.search(r"RESULT_YOUTUBE_URL=(https://www\.youtube\.com/watch\?v=[\w-]+)", log_text)
                            if match_yt:
                                yt_url = match_yt.group(1)
                                self.latest_youtube_url = yt_url
                                self.root.after(0, lambda u=yt_url: self._display_yt_success(u))
                                return

                self.root.after(0, lambda: self.log("執行完畢，請至 YouTube 頻道後台或 GitHub Summary 確認。"))
            except Exception as e:
                self.root.after(0, lambda: self.log(f"無法自動解析雲端產物: {e}"))

        threading.Thread(target=fetcher, daemon=True).start()

    def _display_phase1_success(self, session_data: Dict[str, Any]):
        self._add_or_update_session(session_data)
        self.status_var.set("⏸ Phase 1 完成 (已暫停於 98%)")
        
        target_resume_tw = to_tw_time_str(session_data.get("target_resume_at", ""))
        filename = session_data.get("video_filename", "")
        
        self.log("==================================================")
        self.log(f"⏸ 【階段一成功】影片 `{filename}` 已上傳至 98% 並主動暫停！")
        self.log(f"⏳ 預計續傳時間 (台灣時間): {target_resume_tw}")
        self.log("==================================================")
        
        msg = (
            f"🎉 階段一（98% 暫停）執行成功！\n\n"
            f"• 影片：{filename}\n"
            f"• 進度：98%\n"
            f"• 預計續傳時間：{target_resume_tw} (台灣時間)\n\n"
            f"Session 資訊已成功登記至下方「任務與續傳管理器」。\n"
            f"時間到達後（或隨時），你可以點擊「⚡ 發動 Phase 2 續傳」完成最後 2%！"
        )
        messagebox.showinfo("Phase 1 暫停成功", msg)

    def _display_yt_success(self, yt_url: str):
        self.btn_open_yt.config(state=tk.NORMAL)
        self.status_var.set("✅ 上傳成功！")

        # 若是 Phase 2 續傳完成，更新對應 session 狀態
        for s in self.saved_sessions:
            if s.get("status") == "paused_at_98":
                s["status"] = "completed"
                s["video_url"] = yt_url
        self._save_sessions()
        self._render_sessions_tree()

        self.log(f"==================================================")
        self.log(f"🎉 成功取得 YouTube 影片網址: {yt_url}")
        self.log(f"==================================================")
        
        msg = f"YouTube 影片已成功發布！\n\n網址：{yt_url}\n\n是否立即在瀏覽器中開啟觀看？"
        if messagebox.askyesno("上傳成功", msg):
            webbrowser.open(yt_url)

    def open_youtube_link(self):
        if self.latest_youtube_url:
            webbrowser.open(self.latest_youtube_url)
        else:
            messagebox.showinfo("提示", "目前尚無產生的 YouTube 影片連結。")


def main():
    root = tk.Tk()
    app = LongVideoGUIApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
