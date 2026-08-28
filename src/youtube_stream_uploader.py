"""
youtube_stream_uploader.py — 支援 Hugging Face 直通 YouTube 記憶體分塊串流上傳 (Zero-Disk Stream)
適用於 GitHub Actions 雲端執行超大影片 (50GB+) 上傳，硬碟佔用 0 MB。
"""

import os
import sys
import io
import time
import logging
import argparse
import urllib.parse
from typing import Optional, Dict, Any, Tuple
import requests

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload, HttpError

from src.config import (
    HF_TOKEN,
    TARGET_DATASET,
    TARGET_FOLDER,
    YOUTUBE_SCOPES,
    YOUTUBE_DEFAULT_CHANNEL
)

# 強制無緩衝即時輸出
sys.stdout.reconfigure(line_buffering=True)

handler = logging.StreamHandler(sys.stdout)
handler.setLevel(logging.INFO)
formatter = logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s")
handler.setFormatter(formatter)

logging.basicConfig(level=logging.INFO, handlers=[handler])
logger = logging.getLogger("youtube_uploader")


class StreamingHttpIO(io.RawIOBase):
    """
    透過 HTTP Range 請求將遠端 Hugging Face 檔案封裝為 Python 流式可隨機存取之檔案物件 (file-like)。
    內建 32MB 記憶體預讀快取（Read-Ahead Buffer），徹底消除底層 8KB 碎讀帶來的十幾萬次高頻 HTTP 請求，
    並支援 CDN Pre-signed URL 自動逾期刷新與斷線重試，硬碟佔用 0 MB。
    """
    def __init__(self, url: str, token: Optional[str] = None, chunk_size: int = 32 * 1024 * 1024):
        self.resolve_url = url
        self.token = token
        self.chunk_size = chunk_size
        self.headers = {}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        
        self.session = requests.Session()
        self.direct_url = None
        self.total_size = 0
        self.position = 0
        self.buffer = b""
        self.buffer_start = 0

        self._refresh_direct_url(initial=True)

    def _refresh_direct_url(self, initial: bool = False):
        """解析 Hugging Face 重導向以取得最新的 CDN Pre-signed Direct URL"""
        if initial:
            logger.info(f"正在偵測遠端檔案: {self.resolve_url}...")
        else:
            logger.info(f"正在刷新 CDN 串流連結: {self.resolve_url}...")

        self.session = requests.Session()
        req_headers = dict(self.headers)

        resp = self.session.get(self.resolve_url, headers=req_headers, allow_redirects=True, stream=True, timeout=30)
        if resp.status_code in (200, 206, 302, 307):
            self.direct_url = resp.url
            if initial or self.total_size <= 0:
                if "Content-Range" in resp.headers:
                    self.total_size = int(resp.headers["Content-Range"].split("/")[-1])
                else:
                    self.total_size = int(resp.headers.get("Content-Length", 0))
            resp.close()
        else:
            resp_text = resp.text[:200]
            resp.close()
            raise ValueError(f"無法解析 Hugging Face 遠端檔案連結 (狀態碼 {resp.status_code}): {resp_text}")

        if self.total_size <= 0:
            head_resp = self.session.head(self.direct_url, timeout=30)
            self.total_size = int(head_resp.headers.get("Content-Length", 0))
            head_resp.close()

        if self.total_size <= 0:
            raise ValueError(f"無法取得遠端檔案大小，伺服器回應長度: {self.total_size}")

        self.buffer = b""
        self.buffer_start = 0

        if initial:
            logger.info(f"遠端檔案大小確認: {self.total_size / (1024*1024*1024):.2f} GB ({self.total_size:,} bytes)")
        else:
            logger.info(f"成功更新 CDN 串流 Direct URL，繼續傳輸...")

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def writable(self) -> bool:
        return False

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            self.position = offset
        elif whence == io.SEEK_CUR:
            self.position += offset
        elif whence == io.SEEK_END:
            self.position = self.total_size + offset
        else:
            raise ValueError(f"無效的 whence 參數: {whence}")
        
        self.position = max(0, min(self.position, self.total_size))
        return self.position

    def readinto(self, b) -> int:
        """讀取指定長度的資料至 buffer b (具備 32MB 記憶體預讀快取機制)"""
        if self.position >= self.total_size:
            return 0
        
        buf_offset = self.position - self.buffer_start
        if not (0 <= buf_offset < len(self.buffer)):
            fetch_size = max(self.chunk_size, len(b))
            end_pos = min(self.position + fetch_size - 1, self.total_size - 1)
            range_header = {"Range": f"bytes={self.position}-{end_pos}"}
            
            max_retries = 5
            success = False
            for attempt in range(1, max_retries + 1):
                try:
                    target_url = self.direct_url if self.direct_url else self.resolve_url
                    resp = self.session.get(target_url, headers=range_header, stream=True, timeout=60)
                    if resp.status_code in (200, 206):
                        self.buffer = resp.content
                        self.buffer_start = self.position
                        buf_offset = 0
                        success = True
                        break
                    elif resp.status_code in (400, 401, 403, 404, 410):
                        logger.warning(f"CDN 連結已逾期或無效 (HTTP {resp.status_code})，正在重新獲取新連結 (第 {attempt}/{max_retries} 次)...")
                        self._refresh_direct_url()
                        time.sleep(1)
                    else:
                        raise IOError(f"HTTP Range 回應異常 (狀態碼 {resp.status_code}): {resp.text[:200]}")
                except Exception as e:
                    logger.warning(f"串流讀取區塊失敗 (第 {attempt}/{max_retries} 次重試): {e}")
                    if attempt == max_retries:
                        raise
                    if attempt >= 2:
                        self._refresh_direct_url()
                    time.sleep(attempt * 2)
            
            if not success or not self.buffer:
                return 0

        available = len(self.buffer) - buf_offset
        to_copy = min(len(b), available)
        b[:to_copy] = self.buffer[buf_offset:buf_offset + to_copy]
        self.position += to_copy
        return to_copy

    def close(self):
        super().close()
        self.session.close()
        self.buffer = b""


def get_youtube_credentials() -> Credentials:
    """
    從環境變數載入 YouTube OAuth 憑證（支援多槽位 YOUTUBE_*_1 ~ 10 或標準單槽位）。
    """
    slots = ["_1", "_2", "_3", "_4", "_5", "_6", "_7", "_8", "_9", "_10", ""]
    
    for slot in slots:
        client_id = os.getenv(f"YOUTUBE_CLIENT_ID{slot}", "").strip()
        client_secret = os.getenv(f"YOUTUBE_CLIENT_SECRET{slot}", "").strip()
        refresh_token = os.getenv(f"YOUTUBE_REFRESH_TOKEN{slot}", "").strip()

        if client_id and client_secret and refresh_token:
            slot_name = f"Slot{slot}" if slot else "Default"
            logger.info(f"嘗試載入 YouTube 憑證槽位 ({slot_name})...")
            try:
                creds = Credentials(
                    token=None,
                    refresh_token=refresh_token,
                    token_uri="https://oauth2.googleapis.com/token",
                    client_id=client_id,
                    client_secret=client_secret,
                    scopes=YOUTUBE_SCOPES
                )
                creds.refresh(Request())
                logger.info(f"成功通過 YouTube 憑證驗證 ({slot_name})！")
                return creds
            except Exception as e:
                logger.warning(f"槽位 {slot_name} 憑證刷新失敗: {e}，嘗試下一個槽位...")

    raise ValueError("找不到有效的 YouTube 憑證！請確認 GitHub Secrets 或 .env 中已設置 YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN。")


def format_default_metadata(filename: str, novel_name: str = "大主宰") -> Tuple[str, str]:
    """
    依據影片檔名自動生成標準標題與說明文字。
    範例檔名：第1-23部_243小時.mp4
    """
    import re
    match = re.search(r"第?(\d+)[-_](\d+)部(?:_(\d+)小時)?", filename)
    if match:
        start_part, end_part, hours = match.groups()
        hours_str = f"{hours}小時" if hours else ""
        if start_part == "1" and end_part == "23":
            title = f"【完結小說】《{novel_name}》全集 完結篇（第1-{end_part}部 全{hours_str}）超長有聲書"
        else:
            title = f"【完結小說】《{novel_name}》第{start_part}-{end_part}部（{hours_str}精華合集）有聲書"
    else:
        clean_name = os.path.splitext(filename)[0]
        title = f"【完結小說】《{novel_name}》{clean_name} 有聲書"

    description = f"""🎬 本片為《{novel_name}》超長完整合集。
📚 頻道：{YOUTUBE_DEFAULT_CHANNEL}
🌟 精彩小說有聲書無中斷連續播放，歡迎訂閱、按讚、分享！

#完結小說 #有聲小說 #{novel_name} #長視頻 #小說推薦 #有聲書
"""
    return title, description


def upload_stream_to_youtube(
    video_filename: str,
    privacy: str = "unlisted",
    custom_title: Optional[str] = None,
    dataset: str = TARGET_DATASET,
    folder: str = TARGET_FOLDER,
    token: str = HF_TOKEN
) -> str:
    """
    將 Hugging Face 上的影片直接串流上傳至 YouTube。
    """
    clean_folder = folder.strip("/")
    path_in_repo = f"{clean_folder}/{video_filename}" if clean_folder else video_filename
    encoded_path = urllib.parse.quote(path_in_repo)
    hf_resolve_url = f"https://huggingface.co/datasets/{dataset}/resolve/main/{encoded_path}"
    
    logger.info(f"準備從 Hugging Face 串流上傳: {hf_resolve_url}")

    chunk_size = 32 * 1024 * 1024  # 32MB Chunk
    stream_io = StreamingHttpIO(url=hf_resolve_url, token=token, chunk_size=chunk_size)
    total_size = stream_io.total_size

    creds = get_youtube_credentials()
    youtube = build("youtube", "v3", credentials=creds)

    default_title, default_desc = format_default_metadata(video_filename)
    title = custom_title if custom_title else default_title
    
    body = {
        "snippet": {
            "title": title[:100],
            "description": default_desc,
            "tags": ["完結小說", "有聲小說", "大主宰", "有聲書", "小說推薦"],
            "categoryId": "24"
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False
        }
    }

    logger.info(f"上傳設定 -> 標題: '{title}', 隱私狀態: '{privacy}', 總大小: {total_size / (1024*1024*1024):.2f} GB")

    media = MediaIoBaseUpload(
        stream_io,
        mimetype="video/mp4",
        chunksize=chunk_size,
        resumable=True
    )

    insert_request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media
    )

    logger.info("=" * 60)
    logger.info("🚀 開始雲端記憶體串流上傳至 YouTube (Zero-Disk)...")
    logger.info("=" * 60)
    sys.stdout.flush()
    
    response = None
    start_time = time.time()
    last_logged_pct = -1
    last_log_time = time.time()
    consecutive_errors = 0
    max_consecutive_errors = 8

    while response is None:
        try:
            status, response = insert_request.next_chunk()
            consecutive_errors = 0
            if status:
                progress_pct = int(status.progress() * 100)
                current_time = time.time()
                elapsed = current_time - start_time
                uploaded_mb = status.resumable_progress / (1024 * 1024)
                total_mb = total_size / (1024 * 1024)
                speed_mb = uploaded_mb / max(elapsed, 1)
                remaining_bytes = max(0, total_size - status.resumable_progress)
                eta_seconds = remaining_bytes / max(speed_mb * 1024 * 1024, 1)
                eta_str = f"{int(eta_seconds // 60)}分 {int(eta_seconds % 60):02d}秒" if eta_seconds > 0 else "即將完成"

                # 每 5% 或每經過 30 秒印出一次進度
                if (progress_pct != last_logged_pct and progress_pct % 5 == 0) or (current_time - last_log_time >= 30):
                    last_logged_pct = progress_pct
                    last_log_time = current_time
                    logger.info(
                        f"📊 上傳進度: {progress_pct}% ({uploaded_mb:.1f} MB / {total_mb:.1f} MB) "
                        f"| 速度: {speed_mb:.2f} MB/s | 已耗時: {int(elapsed)}s | 預估剩餘: {eta_str}"
                    )
                    sys.stdout.flush()
        except HttpError as e:
            consecutive_errors += 1
            if e.resp.status in [500, 502, 503, 504] and consecutive_errors <= max_consecutive_errors:
                logger.warning(f"YouTube 伺服器臨時異常 ({e.resp.status})，5 秒後自動重試 (第 {consecutive_errors}/{max_consecutive_errors} 次)...")
                time.sleep(5)
            else:
                logger.error(f"YouTube API 回傳不可恢復之錯誤: {e}")
                raise
        except Exception as err:
            consecutive_errors += 1
            logger.warning(f"網路連線或串流讀取異常 (第 {consecutive_errors}/{max_consecutive_errors} 次): {err}")
            if consecutive_errors > max_consecutive_errors:
                logger.error("已達最大重試次數上限，上傳中止。")
                raise
            time.sleep(5)

    video_id = response.get("id")
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    total_elapsed = time.time() - start_time
    avg_speed = (total_size / (1024 * 1024)) / max(total_elapsed, 1)

    logger.info("=" * 60)
    logger.info(f"🎉 YouTube 影片上傳成功！")
    logger.info(f"🔗 影片網址: {video_url}")
    logger.info(f"⏱ 總耗時: {total_elapsed:.1f} 秒 (平均速度: {avg_speed:.2f} MB/s)")
    logger.info("=" * 60)

    stream_io.close()
    return video_url


def main():
    parser = argparse.ArgumentParser(description="YouTube Stream Uploader (Zero-Disk Stream from Hugging Face)")
    parser.add_argument("--filename", required=True, help="Hugging Face Dataset 內的影片檔名 (例如: 第1-2部_22小時.mp4)")
    parser.add_argument("--privacy", choices=["private", "unlisted", "public"], default="unlisted", help="影片發布隱私權限")
    parser.add_argument("--title", default="", help="自訂 YouTube 影片標題 (選填)")
    parser.add_argument("--dataset", default=TARGET_DATASET, help="Hugging Face 資料集名稱")
    parser.add_argument("--folder", default=TARGET_FOLDER, help="資料集內資料夾路徑")

    args = parser.parse_args()

    video_url = upload_stream_to_youtube(
        video_filename=args.filename,
        privacy=args.privacy,
        custom_title=args.title if args.title else None,
        dataset=args.dataset,
        folder=args.folder
    )

    default_title, _ = format_default_metadata(args.filename)
    final_title = args.title if args.title else default_title
    print(f"RESULT_YOUTUBE_TITLE={final_title}")
    print(f"RESULT_YOUTUBE_URL={video_url}")


if __name__ == "__main__":
    main()

