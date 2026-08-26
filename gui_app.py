"""
gui_app.py — LongVideo 桌面控制台與 YouTube 雲端串流上傳中心
支援模式：
1. 標準模式：一次性直接串流發布 (0% -> 100%)
2. 兩階段極限測試模式：串流上傳至 98% 暫停並保存 Session，24 小時後接續完成剩餘 2% 上傳
"""

import os
import sys
import json
import time
import urllib.parse
import webbrowser
import threading
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional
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


class LongVideoGUIApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("🎬 LongVideo 控制台 ｜ 雲端 YouTube 上傳中心")
        self.root.geometry("1020x860")
        self.root.minsize(900, 750)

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
        self.privacy_var = tk.StringVar(value="public")
        self.custom_title_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="就緒")
        
        self.current_run_id: Optional[int] = None
        self.current_workflow_type: str = "standard"  # standard, two_phase_pause, two_phase_resume
        self.is_monitoring: bool = False
        self.latest_youtube_url: str = ""

        self._setup_style()
        self._build_ui()
        
        # 啟動時背景非同步載入 Hugging Face 檔案清單與啟動倒數定時器
        self.root.after(200, self.refresh_hf_files_async)
        self.root.after(500, self._render_sessions_tree)
        self._schedule_countdown_tick()

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        
        BG_COLOR = "#f8f9fa"
        self.root.configure(bg=BG_COLOR)
        
        style.configure("TLabel", background=BG_COLOR, font=("Microsoft JhengHei", 10))
        style.configure("Header.TLabel", font=("Microsoft JhengHei", 11, "bold"), foreground="#2d3436")
        style.configure("Title.TLabel", font=("Microsoft JhengHei", 14, "bold"), foreground="#0984e3")
        style.configure("Channel.TLabel", font=("Microsoft JhengHei", 10, "bold"), foreground="#d63031")
        style.configure("Status.TLabel", font=("Microsoft JhengHei", 10, "bold"), foreground="#00b894")
        
        style.configure("TRadiobutton", background=BG_COLOR, font=("Microsoft JhengHei", 10))
        style.configure("TButton", font=("Microsoft JhengHei", 10, "bold"), padding=6)
        style.configure("Accent.TButton", font=("Microsoft JhengHei", 11, "bold"), background="#0984e3", foreground="white")
        style.map("Accent.TButton", background=[("active", "#74b9ff")])
        style.configure("Success.TButton", font=("Microsoft JhengHei", 11, "bold"), background="#00b894", foreground="white")
        style.map("Success.TButton", background=[("active", "#55efc4")])
        style.configure("Warning.TButton", font=("Microsoft JhengHei", 10, "bold"), background="#e17055", foreground="white")
        style.map("Warning.TButton", background=[("active", "#fab1a0")])

        style.configure("TLabelframe", background=BG_COLOR, padding=10)
        style.configure("TLabelframe.Label", background=BG_COLOR, font=("Microsoft JhengHei", 10, "bold"), foreground="#2d3436")
        style.configure("Treeview.Heading", font=("Microsoft JhengHei", 10, "bold"))
        style.configure("Treeview", font=("Microsoft JhengHei", 9), rowheight=24)

    def _build_ui(self):
        main_frame = ttk.Frame(self.root, padding="12")
        main_frame.pack(fill=tk.BOTH, expand=True)

        # ── 頂部標題區 ──
        header_frame = ttk.Frame(main_frame)
        header_frame.pack(fill=tk.X, pady=(0, 8))
        
        title_subframe = ttk.Frame(header_frame)
        title_subframe.pack(side=tk.LEFT)
        ttk.Label(title_subframe, text="🎬 LongVideo 雲端 YouTube 上傳中心", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(title_subframe, text=f"目標發布頻道：【{YOUTUBE_DEFAULT_CHANNEL}】（記憶體串流 0 負擔 ｜ 支援 98% 暫停 + 24h 斷點續傳）", style="Channel.TLabel").pack(anchor=tk.W)

        repo_info_frame = ttk.Frame(header_frame)
        repo_info_frame.pack(side=tk.RIGHT)
        ttk.Label(repo_info_frame, text=f"HF: {self.target_dataset}/{self.target_folder}", font=("Consolas", 9), foreground="#636e72").pack(anchor=tk.E)
        ttk.Label(repo_info_frame, text=f"GitHub: {self.github_repo}", font=("Consolas", 9), foreground="#636e72").pack(anchor=tk.E)

        # ── 區塊 1: Hugging Face 已合成影片清單 ──
        sec1 = ttk.LabelFrame(main_frame, text="1. 選擇要上傳的長影片 (Hugging Face 倉庫)")
        sec1.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        list_tool_frame = ttk.Frame(sec1)
        list_tool_frame.pack(fill=tk.X, pady=(0, 4))
        
        self.lbl_hf_count = ttk.Label(list_tool_frame, text="正在掃描遠端檔案清單...", style="Header.TLabel")
        self.lbl_hf_count.pack(side=tk.LEFT)
        
        self.btn_refresh = ttk.Button(list_tool_frame, text="🔄 重新整理清單", command=self.refresh_hf_files_async)
        self.btn_refresh.pack(side=tk.RIGHT)

        # 表格檢視
        columns = ("filename", "size", "duration", "updated")
        self.tree = ttk.Treeview(sec1, columns=columns, show="headings", height=5, selectmode="browse")
        self.tree.heading("filename", text="影片檔名", anchor=tk.W)
        self.tree.heading("size", text="檔案大小", anchor=tk.CENTER)
        self.tree.heading("duration", text="時長標示", anchor=tk.CENTER)
        self.tree.heading("updated", text="最後更新時間", anchor=tk.CENTER)

        self.tree.column("filename", width=380, anchor=tk.W)
        self.tree.column("size", width=120, anchor=tk.CENTER)
        self.tree.column("duration", width=120, anchor=tk.CENTER)
        self.tree.column("updated", width=180, anchor=tk.CENTER)

        tree_scroll = ttk.Scrollbar(sec1, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", lambda e: self._on_tree_select())

        # ── 區塊 2: YouTube 上傳設定與模式選擇 ──
        sec2 = ttk.LabelFrame(main_frame, text="2. YouTube 上傳參數與發布模式")
        sec2.pack(fill=tk.X, pady=(0, 8))

        row_mode = ttk.Frame(sec2)
        row_mode.pack(fill=tk.X, pady=3)
        ttk.Label(row_mode, text="發布模式：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        ttk.Radiobutton(
            row_mode, text="🔘 一次性直接發布 (0% ➔ 100% 一次完成)",
            variable=self.upload_mode_var, value="standard",
            command=self._on_mode_change
        ).pack(side=tk.LEFT, padx=(0, 20))
        ttk.Radiobutton(
            row_mode, text="⏸ 極限測試兩階段 (0% ➔ 98% 暫停，24 小時後續傳 2%)",
            variable=self.upload_mode_var, value="two_phase",
            command=self._on_mode_change
        ).pack(side=tk.LEFT)

        row1 = ttk.Frame(sec2)
        row1.pack(fill=tk.X, pady=3)
        ttk.Label(row1, text="已選影片：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        self.entry_selected = ttk.Entry(row1, textvariable=self.selected_file_var, font=("Microsoft JhengHei", 9, "bold"), state="readonly")
        self.entry_selected.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 15))

        ttk.Label(row1, text="發布隱私：", style="Header.TLabel").pack(side=tk.LEFT, padx=(0, 5))
        privacy_combo = ttk.Combobox(row1, textvariable=self.privacy_var, values=["public", "unlisted", "private"], state="readonly", width=10)
        privacy_combo.pack(side=tk.LEFT)

        row2 = ttk.Frame(sec2)
        row2.pack(fill=tk.X, pady=3)
        ttk.Label(row2, text="影片標題：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        self.entry_title = ttk.Entry(row2, textvariable=self.custom_title_var, font=("Microsoft JhengHei", 9))
        self.entry_title.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        ttk.Button(row2, text="自動產生標題", command=self._auto_fill_title).pack(side=tk.RIGHT)

        # ── 區塊 3: 暫停中任務與 24 小時續傳管理面板 ──
        self.sec_sessions = ttk.LabelFrame(main_frame, text="3. 暫停中任務與 24 小時續傳管理器 (Pending Resumable Sessions)")
        self.sec_sessions.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        sess_tool_frame = ttk.Frame(self.sec_sessions)
        sess_tool_frame.pack(fill=tk.X, pady=(0, 4))
        
        self.lbl_sess_info = ttk.Label(sess_tool_frame, text="目前尚無處於 98% 暫停狀態的任務", font=("Microsoft JhengHei", 9))
        self.lbl_sess_info.pack(side=tk.LEFT)

        self.btn_resume_phase2 = ttk.Button(
            sess_tool_frame, text="⚡ 發動 Phase 2 續傳 (完成剩餘 2%)",
            style="Success.TButton", command=self.start_phase_2_resume, state=tk.DISABLED
        )
        self.btn_resume_phase2.pack(side=tk.RIGHT, padx=(5, 0))

        self.btn_delete_session = ttk.Button(
            sess_tool_frame, text="🗑️ 清除選取紀錄",
            style="Warning.TButton", command=self._delete_selected_session, state=tk.DISABLED
        )
        self.btn_delete_session.pack(side=tk.RIGHT)

        sess_columns = ("filename", "progress", "paused_at", "target_resume", "countdown", "status")
        self.tree_sessions = ttk.Treeview(self.sec_sessions, columns=sess_columns, show="headings", height=4, selectmode="browse")
        self.tree_sessions.heading("filename", text="影片檔名", anchor=tk.W)
        self.tree_sessions.heading("progress", text="進度", anchor=tk.CENTER)
        self.tree_sessions.heading("paused_at", text="暫停時間 (UTC)", anchor=tk.CENTER)
        self.tree_sessions.heading("target_resume", text="目標續傳時間", anchor=tk.CENTER)
        self.tree_sessions.heading("countdown", text="24小時倒數狀態", anchor=tk.CENTER)
        self.tree_sessions.heading("status", text="狀態", anchor=tk.CENTER)

        self.tree_sessions.column("filename", width=260, anchor=tk.W)
        self.tree_sessions.column("progress", width=80, anchor=tk.CENTER)
        self.tree_sessions.column("paused_at", width=140, anchor=tk.CENTER)
        self.tree_sessions.column("target_resume", width=140, anchor=tk.CENTER)
        self.tree_sessions.column("countdown", width=180, anchor=tk.CENTER)
        self.tree_sessions.column("status", width=90, anchor=tk.CENTER)

        sess_scroll = ttk.Scrollbar(self.sec_sessions, orient="vertical", command=self.tree_sessions.yview)
        self.tree_sessions.configure(yscrollcommand=sess_scroll.set)
        
        self.tree_sessions.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sess_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree_sessions.bind("<<TreeviewSelect>>", self._on_session_tree_select)

        # ── 區塊 4: 雲端執行與即時進度 ──
        sec4 = ttk.LabelFrame(main_frame, text="4. 雲端執行狀態與即時日誌")
        sec4.pack(fill=tk.BOTH, expand=True)

        action_bar = ttk.Frame(sec4)
        action_bar.pack(fill=tk.X, pady=(0, 6))

        self.btn_upload = ttk.Button(
            action_bar,
            text="🚀 啟動標準上傳 (0% ➔ 100% 一次完成)",
            style="Accent.TButton",
            command=self.start_cloud_upload
        )
        self.btn_upload.pack(side=tk.LEFT, padx=(0, 15))

        self.btn_open_yt = ttk.Button(
            action_bar,
            text="🌐 開啟 YouTube 影片",
            style="Success.TButton",
            command=self.open_youtube_link,
            state=tk.DISABLED
        )
        self.btn_open_yt.pack(side=tk.LEFT, padx=(0, 15))

        self.lbl_status = ttk.Label(action_bar, textvariable=self.status_var, style="Status.TLabel")
        self.lbl_status.pack(side=tk.LEFT)

        # 日誌終端
        self.log_text = scrolledtext.ScrolledText(
            sec4, height=7, background="#1e1e1e", foreground="#dcdcdc", font=("Consolas", 9)
        )
        self.log_text.pack(fill=tk.BOTH, expand=True)

    def log(self, msg: str):
        """將訊息寫入 GUI 日誌視窗"""
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{timestamp}] {msg}\n")
        self.log_text.see(tk.END)

    def _on_mode_change(self):
        mode = self.upload_mode_var.get()
        if mode == "standard":
            self.btn_upload.config(text="🚀 啟動標準上傳 (0% ➔ 100% 一次完成)")
        else:
            self.btn_upload.config(text="⏸ 啟動 Phase 1 上傳 (0% ➔ 98% 暫停)")

    def _on_tree_select(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        item_id = sel[0]
        filename = self.tree.item(item_id, "values")[0]
        self.selected_file_var.set(filename)
        self._auto_fill_title()

    def _auto_fill_title(self):
        filename = self.selected_file_var.get().strip()
        if filename:
            title, _ = format_default_metadata(filename)
            self.custom_title_var.set(title)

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
        existing_idx = None
        for idx, s in enumerate(self.saved_sessions):
            if s.get("upload_url") == upload_url or s.get("video_filename") == session_data.get("video_filename"):
                existing_idx = idx
                break
        
        if existing_idx is not None:
            self.saved_sessions[existing_idx] = session_data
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
            if messagebox.askyesno("確認刪除", f"確定要清除 `{item.get('video_filename')}` 的暫停紀錄嗎？"):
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
                else:
                    self.btn_resume_phase2.config(state=tk.DISABLED)
                self.btn_delete_session.config(state=tk.NORMAL)
                return
        self.btn_resume_phase2.config(state=tk.DISABLED)
        self.btn_delete_session.config(state=tk.DISABLED)

    def _render_sessions_tree(self):
        self.tree_sessions.delete(*self.tree_sessions.get_children())
        active_count = 0
        
        for idx, s in enumerate(self.saved_sessions):
            filename = s.get("video_filename", "未知")
            progress = f"{s.get('progress_pct', 98)}%"
            paused_at = s.get("paused_at", "")[:19].replace("T", " ")
            target_resume = s.get("target_resume_at", "")[:19].replace("T", " ")
            status = "⏸ 暫停於98%" if s.get("status") == "paused_at_98" else "✅ 已完成"
            
            countdown_str = self._calculate_countdown(s.get("target_resume_at"))
            
            if s.get("status") == "paused_at_98":
                active_count += 1

            self.tree_sessions.insert("", tk.END, iid=str(idx), values=(
                filename, progress, paused_at, target_resume, countdown_str, status
            ))

        if active_count > 0:
            self.lbl_sess_info.config(text=f"共 {active_count} 部處於 98% 暫停狀態的任務（可隨時手動或等倒數完畢續傳）")
        else:
            self.lbl_sess_info.config(text="目前尚無處於 98% 暫停狀態的任務")

    def _calculate_countdown(self, target_time_str: Optional[str]) -> str:
        if not target_time_str:
            return "--"
        try:
            target_dt = datetime.fromisoformat(target_time_str)
            now_dt = datetime.now(timezone.utc)
            diff = target_dt - now_dt
            if diff.total_seconds() <= 0:
                return "✅ 已達 24h (隨時可續傳)"
            hours, remainder = divmod(int(diff.total_seconds()), 3600)
            minutes, seconds = divmod(remainder, 60)
            return f"⏳ 剩餘 {hours:02d}h {minutes:02d}m {seconds:02d}s"
        except Exception:
            return "時間格式無效"

    def _schedule_countdown_tick(self):
        """每 1 秒更新一次表格內的 24 小時倒數計時"""
        for item_id in self.tree_sessions.get_children():
            idx = int(item_id)
            if 0 <= idx < len(self.saved_sessions):
                s = self.saved_sessions[idx]
                if s.get("status") == "paused_at_98":
                    cd = self._calculate_countdown(s.get("target_resume_at"))
                    cur_vals = list(self.tree_sessions.item(item_id, "values"))
                    cur_vals[4] = cd
                    self.tree_sessions.item(item_id, values=cur_vals)
        self.root.after(1000, self._schedule_countdown_tick)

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
                        
                        import re
                        match = re.search(r"_(\d+)小時", filename)
                        duration_str = f"約 {match.group(1)} 小時" if match else "未知"
                        
                        last_mod = getattr(item, "last_modified", None)
                        updated_str = last_mod.strftime("%Y-%m-%d %H:%M") if hasattr(last_mod, "strftime") else "剛剛"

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

        mode_name = "【標準模式】一次性傳輸至 100%" if mode == "standard" else "【兩階段模式】傳輸至 98% 暫停並儲存 Session"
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

        if mode == "standard":
            self.current_workflow_type = "standard"
            workflow_file = "upload_to_youtube.yml"
            payload = {
                "ref": self.github_branch,
                "inputs": {
                    "video_filename": selected_file,
                    "privacy": privacy,
                    "custom_title": title
                }
            }
        else:
            self.current_workflow_type = "two_phase_pause"
            workflow_file = "upload_two_phase_youtube.yml"
            payload = {
                "ref": self.github_branch,
                "inputs": {
                    "action": "pause_at_98",
                    "video_filename": selected_file,
                    "upload_session_url": "",
                    "privacy": privacy,
                    "custom_title": title
                }
            }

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
        privacy = session_item.get("privacy", "public")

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
                "custom_title": ""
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

    def _start_run_monitoring(self, workflow_file: str):
        self.is_monitoring = True

        def monitor_worker():
            headers = {
                "Authorization": f"Bearer {self.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"
            }
            runs_url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/{workflow_file}/runs?per_page=1"
            
            run_id = None
            while self.is_monitoring:
                try:
                    resp = requests.get(runs_url, headers=headers, timeout=20)
                    if resp.status_code == 200:
                        data = resp.json()
                        runs = data.get("workflow_runs", [])
                        if runs:
                            latest_run = runs[0]
                            run_id = latest_run["id"]
                            status = latest_run["status"]
                            conclusion = latest_run.get("conclusion")
                            html_url = latest_run["html_url"]

                            self.root.after(0, lambda s=status, c=conclusion, u=html_url: self._update_run_status(s, c, u))

                            if status == "completed":
                                self.root.after(0, lambda c=conclusion, r=run_id: self._on_run_completed(c, r))
                                break
                    
                    time.sleep(6)
                except Exception as poll_err:
                    self.root.after(0, lambda e=poll_err: self.log(f"⚠️ 輪詢狀態警告: {e}"))
                    time.sleep(6)

        threading.Thread(target=monitor_worker, daemon=True).start()

    def _update_run_status(self, status: str, conclusion: Optional[str], html_url: str):
        if status == "in_progress":
            self.status_var.set(f"雲端串流執行中 (In Progress)...")
            self.log(f"⚡ GitHub Actions 正在執行中... [Run: {html_url}]")
        elif status == "queued":
            self.status_var.set(f"雲端伺服器排隊中 (Queued)...")
        elif status == "completed":
            self.status_var.set(f"雲端執行完成 ({conclusion})")

    def _on_run_completed(self, conclusion: Optional[str], run_id: int):
        self.btn_upload.config(state=tk.NORMAL)
        self.btn_resume_phase2.config(state=tk.NORMAL)
        self.is_monitoring = False

        if conclusion == "success":
            self.log(f"🎉 雲端工作流執行成功！正在解析產出資料...")
            self._fetch_workflow_output(run_id)
        else:
            self.log(f"❌ 雲端工作流執行結果：{conclusion}")
            self.status_var.set(f"❌ 執行失敗 ({conclusion})")
            messagebox.showerror("執行失敗", f"GitHub Actions 執行失敗 ({conclusion})，請檢查雲端日誌。")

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
                            log_text = log_resp.text
                            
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
        
        target_resume = session_data.get("target_resume_at", "")[:19].replace("T", " ")
        filename = session_data.get("video_filename", "")
        
        self.log(f"==================================================")
        self.log(f"⏸ 【階段一成功】影片 `{filename}` 已上傳至 98% 並主動暫停！")
        self.log(f"⏳ 預計 24 小時後續傳時間 (UTC): {target_resume}")
        self.log(f"==================================================")
        
        msg = (
            f"🎉 階段一（98% 暫停）執行成功！\n\n"
            f"• 影片：{filename}\n"
            f"• 進度：98%\n"
            f"• 預計續傳時間：{target_resume} (UTC)\n\n"
            f"Session 資訊已成功登記至下方「24 小時續傳管理器」。\n"
            f"24 小時後（或隨時），你可以點擊「⚡ 發動 Phase 2 續傳」完成最後 2%！"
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
