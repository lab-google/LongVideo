"""
gui_app.py — LongVideo 桌面控制台與 YouTube 雲端串流上傳中心
透過 GUI 讀取 Hugging Face 已合成之超長影片清單，並一鍵觸發 GitHub Actions 串流發布至 YouTube 頻道「完結小說」。
"""

import os
import sys
import json
import time
import urllib.parse
import webbrowser
import threading
import requests
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
from datetime import datetime
from typing import List, Dict, Any, Optional

from huggingface_hub import HfApi
from src.config import (
    HF_TOKEN,
    TARGET_DATASET,
    TARGET_FOLDER,
    GITHUB_REPO,
    GITHUB_BRANCH,
    GITHUB_TOKEN,
    YOUTUBE_DEFAULT_CHANNEL
)
from src.youtube_stream_uploader import format_default_metadata


class LongVideoGUIApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("🎬 LongVideo 控制台 ｜ 雲端 YouTube 上傳中心")
        self.root.geometry("980x750")
        self.root.minsize(850, 650)

        # 狀態變數
        self.hf_token = HF_TOKEN
        self.github_repo = GITHUB_REPO
        self.github_branch = GITHUB_BRANCH
        self.github_token = GITHUB_TOKEN
        self.target_dataset = TARGET_DATASET
        self.target_folder = TARGET_FOLDER

        self.hf_files: List[Dict[str, Any]] = []
        self.selected_file_var = tk.StringVar(value="")
        self.privacy_var = tk.StringVar(value="public")
        self.custom_title_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="就緒")
        
        self.current_run_id: Optional[int] = None
        self.is_monitoring: bool = False
        self.latest_youtube_url: str = ""

        self._setup_style()
        self._build_ui()
        
        # 啟動時背景非同步載入 Hugging Face 檔案清單
        self.root.after(200, self.refresh_hf_files_async)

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
        
        style.configure("TButton", font=("Microsoft JhengHei", 10, "bold"), padding=6)
        style.configure("Accent.TButton", font=("Microsoft JhengHei", 11, "bold"), background="#0984e3", foreground="white")
        style.map("Accent.TButton", background=[("active", "#74b9ff")])
        style.configure("Success.TButton", font=("Microsoft JhengHei", 11, "bold"), background="#00b894", foreground="white")
        style.map("Success.TButton", background=[("active", "#55efc4")])

        style.configure("TLabelframe", background=BG_COLOR, padding=12)
        style.configure("TLabelframe.Label", background=BG_COLOR, font=("Microsoft JhengHei", 10, "bold"), foreground="#2d3436")
        style.configure("Treeview.Heading", font=("Microsoft JhengHei", 10, "bold"))
        style.configure("Treeview", font=("Microsoft JhengHei", 9), rowheight=26)

    def _build_ui(self):
        main_frame = ttk.Frame(self.root, padding="15")
        main_frame.pack(fill=tk.BOTH, expand=True)

        # ── 頂部標題區 ──
        header_frame = ttk.Frame(main_frame)
        header_frame.pack(fill=tk.X, pady=(0, 10))
        
        title_subframe = ttk.Frame(header_frame)
        title_subframe.pack(side=tk.LEFT)
        ttk.Label(title_subframe, text="🎬 LongVideo 雲端 YouTube 上傳中心", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(title_subframe, text=f"目標發布頻道：【{YOUTUBE_DEFAULT_CHANNEL}】（單部影片獨立發布・記憶體串流 0 負擔）", style="Channel.TLabel").pack(anchor=tk.W)

        repo_info_frame = ttk.Frame(header_frame)
        repo_info_frame.pack(side=tk.RIGHT)
        ttk.Label(repo_info_frame, text=f"HF 資料庫: {self.target_dataset}/{self.target_folder}", font=("Consolas", 9), foreground="#636e72").pack(anchor=tk.E)
        ttk.Label(repo_info_frame, text=f"GitHub: {self.github_repo}", font=("Consolas", 9), foreground="#636e72").pack(anchor=tk.E)

        # ── 區塊 1: Hugging Face 已合成影片清單 ──
        sec1 = ttk.LabelFrame(main_frame, text="1. 選擇要上傳的長影片 (Hugging Face 倉庫已合成檔案)")
        sec1.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        list_tool_frame = ttk.Frame(sec1)
        list_tool_frame.pack(fill=tk.X, pady=(0, 5))
        
        self.lbl_hf_count = ttk.Label(list_tool_frame, text="正在掃描遠端檔案清單...", style="Header.TLabel")
        self.lbl_hf_count.pack(side=tk.LEFT)
        
        self.btn_refresh = ttk.Button(list_tool_frame, text="🔄 重新整理清單", command=self.refresh_hf_files_async)
        self.btn_refresh.pack(side=tk.RIGHT)

        # 表格檢視
        columns = ("filename", "size", "duration", "updated")
        self.tree = ttk.Treeview(sec1, columns=columns, show="headings", height=6, selectmode="browse")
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

        # ── 區塊 2: YouTube 上傳設定 ──
        sec2 = ttk.LabelFrame(main_frame, text="2. YouTube 上傳參數設定")
        sec2.pack(fill=tk.X, pady=(0, 10))

        row1 = ttk.Frame(sec2)
        row1.pack(fill=tk.X, pady=4)
        ttk.Label(row1, text="已選影片：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        self.entry_selected = ttk.Entry(row1, textvariable=self.selected_file_var, font=("Microsoft JhengHei", 10, "bold"), state="readonly")
        self.entry_selected.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 15))

        ttk.Label(row1, text="發布隱私：", style="Header.TLabel").pack(side=tk.LEFT, padx=(0, 5))
        privacy_combo = ttk.Combobox(row1, textvariable=self.privacy_var, values=["public", "unlisted", "private"], state="readonly", width=10)
        privacy_combo.pack(side=tk.LEFT)

        row2 = ttk.Frame(sec2)
        row2.pack(fill=tk.X, pady=4)
        ttk.Label(row2, text="影片標題：", style="Header.TLabel", width=10).pack(side=tk.LEFT)
        self.entry_title = ttk.Entry(row2, textvariable=self.custom_title_var, font=("Microsoft JhengHei", 10))
        self.entry_title.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        ttk.Button(row2, text="自動產生標題", command=self._auto_fill_title).pack(side=tk.RIGHT)

        # ── 區塊 3: 雲端執行與即時進度 ──
        sec3 = ttk.LabelFrame(main_frame, text="3. 雲端執行狀態與即時日誌")
        sec3.pack(fill=tk.BOTH, expand=True)

        action_bar = ttk.Frame(sec3)
        action_bar.pack(fill=tk.X, pady=(0, 8))

        self.btn_upload = ttk.Button(
            action_bar,
            text="🚀 啟動 GitHub Actions 雲端上傳 (完結小說)",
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
            sec3, height=8, background="#1e1e1e", foreground="#dcdcdc", font=("Consolas", 9)
        )
        self.log_text.pack(fill=tk.BOTH, expand=True)

    def log(self, msg: str):
        """將訊息寫入 GUI 日誌視窗"""
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{timestamp}] {msg}\n")
        self.log_text.see(tk.END)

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
                        
                        # 嘗試提取小時數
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
        
        # 依照檔名排序
        sorted_items = sorted(items, key=lambda x: x["filename"])
        for item in sorted_items:
            self.tree.insert("", tk.END, values=(
                item["filename"], item["size"], item["duration"], item["updated"]
            ))

        count = len(sorted_items)
        self.lbl_hf_count.config(text=f"找到 {count} 部已合成之長影片")
        self.log(f"遠端庫存掃描完成，共找到 {count} 部 MP4 影片。")

        # 自動選取第一筆
        children = self.tree.get_children()
        if children:
            self.tree.selection_set(children[0])
            self._on_tree_select()

    def _on_refresh_error(self, err_msg: str):
        self.btn_refresh.config(state=tk.NORMAL)
        self.lbl_hf_count.config(text="掃描失敗")
        self.log(f"❌ 查詢 Hugging Face 失敗: {err_msg}")
        messagebox.showerror("查詢失敗", f"無法讀取 Hugging Face 資料集清單：\n{err_msg}")

    def start_cloud_upload(self):
        """觸發 GitHub Actions Workflow 執行雲端上傳"""
        selected_file = self.selected_file_var.get().strip()
        if not selected_file:
            messagebox.showwarning("提示", "請先從上方清單選取一部要上傳的影片！")
            return

        privacy = self.privacy_var.get().strip()
        title = self.custom_title_var.get().strip()

        if not self.github_token:
            messagebox.showerror("缺少憑證", "找不到 GITHUB_TOKEN！請在 .env 中填寫具備 actions:write 權限之 Personal Access Token。")
            return

        confirm = messagebox.askyesno(
            "確認發布",
            f"即將啟動 GitHub Actions 雲端串流上傳至 YouTube：\n\n"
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
        self.log(f"🚀 正在發送 workflow_dispatch 請求至 {self.github_repo} ...")

        def trigger_worker():
            try:
                url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/upload_to_youtube.yml/dispatches"
                headers = {
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28"
                }
                payload = {
                    "ref": self.github_branch,
                    "inputs": {
                        "video_filename": selected_file,
                        "privacy": privacy,
                        "custom_title": title
                    }
                }
                
                resp = requests.post(url, headers=headers, json=payload, timeout=20)
                if resp.status_code not in (200, 204):
                    raise RuntimeError(f"GitHub API 回應錯誤 ({resp.status_code}): {resp.text}")

                self.root.after(0, lambda: self.log("✅ 成功觸發 GitHub Actions 雲端上傳工作流！"))
                self.root.after(0, lambda: self.status_var.set("工作流已觸發，正在監控雲端進度..."))
                
                # 等待 3 秒後開始監控 Runs
                time.sleep(3)
                self.root.after(0, self._start_run_monitoring)

            except Exception as e:
                self.root.after(0, lambda: self._on_trigger_error(str(e)))

        threading.Thread(target=trigger_worker, daemon=True).start()

    def _on_trigger_error(self, err_msg: str):
        self.btn_upload.config(state=tk.NORMAL)
        self.status_var.set("觸發失敗")
        self.log(f"❌ 觸發 GitHub Actions 失敗: {err_msg}")
        messagebox.showerror("觸發失敗", f"無法觸發 GitHub Actions：\n{err_msg}")

    def _start_run_monitoring(self):
        """輪詢監控 GitHub Actions Run 狀態"""
        self.is_monitoring = True

        def monitor_worker():
            headers = {
                "Authorization": f"Bearer {self.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"
            }
            runs_url = f"https://api.github.com/repos/{self.github_repo}/actions/workflows/upload_to_youtube.yml/runs?per_page=1"
            
            run_id = None
            max_wait_start = 60
            start_time = time.time()

            while self.is_monitoring:
                try:
                    resp = requests.get(runs_url, headers=headers, timeout=20)
                    if resp.status_code == 200:
                        data = resp.json()
                        runs = data.get("workflow_runs", [])
                        if runs:
                            latest_run = runs[0]
                            run_id = latest_run["id"]
                            status = latest_run["status"]          # queued, in_progress, completed
                            conclusion = latest_run.get("conclusion") # success, failure, etc.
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
            self.status_var.set(f"雲端串流上傳中 (In Progress)...")
            self.log(f"⚡ GitHub Actions 正在執行中... [Run: {html_url}]")
        elif status == "queued":
            self.status_var.set(f"雲端伺服器排隊中 (Queued)...")
        elif status == "completed":
            self.status_var.set(f"雲端執行完成 ({conclusion})")

    def _on_run_completed(self, conclusion: Optional[str], run_id: int):
        self.btn_upload.config(state=tk.NORMAL)
        self.is_monitoring = False

        if conclusion == "success":
            self.log("🎉 雲端上傳工作流執行成功！正在擷取 YouTube 影片網址...")
            self.status_var.set("✅ 上傳成功！")
            self._fetch_workflow_output(run_id)
        else:
            self.log(f"❌ 雲端工作流執行結果：{conclusion}")
            self.status_var.set(f"❌ 上傳失敗 ({conclusion})")
            messagebox.showerror("上傳失敗", f"GitHub Actions 執行失敗 ({conclusion})，請檢查雲端日誌。")

    def _fetch_workflow_output(self, run_id: int):
        """嘗試從 Run Logs 擷取 YouTube URL"""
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
                            import re
                            match = re.search(r"RESULT_YOUTUBE_URL=(https://www\.youtube\.com/watch\?v=[\w-]+)", log_resp.text)
                            if match:
                                yt_url = match.group(1)
                                self.latest_youtube_url = yt_url
                                self.root.after(0, lambda u=yt_url: self._display_yt_success(u))
                                return
                self.root.after(0, lambda: self.log("已完成發布，請至 YouTube 頻道後台確認。"))
            except Exception as e:
                self.root.after(0, lambda: self.log(f"無法自動解析 YouTube 網址: {e}"))

        threading.Thread(target=fetcher, daemon=True).start()

    def _display_yt_success(self, yt_url: str):
        self.btn_open_yt.config(state=tk.NORMAL)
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
