"""
youtube_two_phase_uploader.py — 兩階段 YouTube 極限測試斷點續傳引擎
Phase 1: 自 Hugging Face 串流上傳至 98% 主動中斷並序列化 Session State
Phase 2: 24 小時後（或隨時）讀取 Session State，向 YouTube 進行 308 斷點握手，接續完成最後 2% 上傳至 100%
"""

import os
import sys
import io
import json
import time
import hashlib
import logging
import argparse
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, Tuple
import requests

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request

from src.config import (
    HF_TOKEN,
    TARGET_DATASET,
    TARGET_FOLDER,
    YOUTUBE_SCOPES,
    YOUTUBE_DEFAULT_CHANNEL
)
from src.youtube_stream_uploader import (
    StreamingHttpIO,
    get_youtube_credentials,
    format_default_metadata
)

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger("two_phase_uploader")

CHUNK_SIZE = 32 * 1024 * 1024  # 32 MB (必須為 256KB 的整數倍，提升雲端吞吐量)


def make_session_id(upload_url: str) -> str:
    """產生可公開比對、但不洩漏 upload URL 的穩定 session 識別碼。"""
    if not upload_url:
        return ""
    return hashlib.sha256(upload_url.encode("utf-8")).hexdigest()[:20]


def init_resumable_session(
    creds: Credentials,
    total_size: int,
    title: str,
    description: str,
    privacy: str = "unlisted"
) -> str:
    """
    發送初始 POST 請求至 YouTube API 建立 Resumable Upload Session，取得 upload_url。
    """
    if not creds.valid:
        creds.refresh(Request())

    init_url = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
    headers = {
        "Authorization": f"Bearer {creds.token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4",
        "X-Upload-Content-Length": str(total_size)
    }
    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": ["完結小說", "有聲小說", "大主宰", "有聲書", "小說推薦", "極限測試"],
            "categoryId": "24"
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False
        }
    }

    logger.info("正在向 YouTube API 申請 Resumable Upload Session...")
    resp = requests.post(init_url, headers=headers, json=body, timeout=30)
    if resp.status_code != 200 or "Location" not in resp.headers:
        raise RuntimeError(f"無法建立 YouTube 上傳 Session (HTTP {resp.status_code}): {resp.text}")

    upload_url = resp.headers["Location"]
    logger.info(f"✅ 成功取得 YouTube Resumable Upload URL: {upload_url[:80]}...")
    return upload_url


def query_upload_status(creds: Credentials, upload_url: str, total_size: int) -> Tuple[int, Optional[str]]:
    """
    向 YouTube upload_url 查詢當前斷點接收進度。
    回傳 (next_byte_to_upload, video_id_if_already_completed)
    """
    if not creds.valid:
        creds.refresh(Request())

    headers = {
        "Authorization": f"Bearer {creds.token}",
        "Content-Range": f"bytes */{total_size}",
        "Content-Length": "0"
    }

    resp = requests.put(upload_url, headers=headers, timeout=30)
    
    # 308 Resume Incomplete -> 尚在進行中
    if resp.status_code == 308:
        range_header = resp.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            last_byte = int(range_header.split("-")[1])
            next_byte = last_byte + 1
            logger.info(f"YouTube 斷點狀態確認: 伺服器已收至 byte {last_byte:,}，接續位置: byte {next_byte:,}")
            return next_byte, None
        else:
            logger.info("YouTube 斷點狀態確認: 伺服器尚未接收任何位元組 (接續位置: 0)")
            return 0, None

    # 200 / 201 -> 已經上傳完成
    elif resp.status_code in (200, 201):
        data = resp.json()
        video_id = data.get("id")
        logger.info(f"🎉 影片先前已在伺服器端完成！Video ID: {video_id}")
        return total_size, video_id

    else:
        raise RuntimeError(f"查詢 YouTube 斷點狀態失敗 (HTTP {resp.status_code}): {resp.text}")


def start_phase_1_upload(
    video_filename: str,
    pause_pct: float = 98.0,
    delay_hours: float = 24.0,
    delay_minutes: float = 0.0,
    privacy: str = "unlisted",
    custom_title: Optional[str] = None,
    dataset: str = TARGET_DATASET,
    folder: str = TARGET_FOLDER,
    token: str = HF_TOKEN,
    state_file: str = "upload_session_state.json"
) -> Dict[str, Any]:
    """
    階段一：串流上傳至指定百分比（預設 98%）並主動暫停，保存 Session State。
    """
    logger.info("=" * 60)
    logger.info(f"🚀 啟動【階段一】：串流上傳至 {pause_pct}% 並暫停")
    logger.info(f"目標檔案: {video_filename}")
    logger.info("=" * 60)

    clean_folder = folder.strip("/")
    path_in_repo = f"{clean_folder}/{video_filename}" if clean_folder else video_filename
    encoded_path = urllib.parse.quote(path_in_repo)
    hf_resolve_url = f"https://huggingface.co/datasets/{dataset}/resolve/main/{encoded_path}"

    stream_io = StreamingHttpIO(url=hf_resolve_url, token=token, chunk_size=CHUNK_SIZE)
    total_size = stream_io.total_size

    # 計算 98% 停機門檻 (以 256KB 對齊)
    target_bytes = int(total_size * (pause_pct / 100.0))
    target_bytes = (target_bytes // (256 * 1024)) * (256 * 1024)
    logger.info(f"總容量: {total_size / (1024**3):.2f} GB ({total_size:,} bytes)")
    logger.info(f"98% 停機門檻: {target_bytes / (1024**3):.2f} GB ({target_bytes:,} bytes)")

    creds = get_youtube_credentials()
    default_title, default_desc = format_default_metadata(video_filename)
    title = custom_title if custom_title else default_title

    upload_url = init_resumable_session(
        creds=creds,
        total_size=total_size,
        title=title,
        description=default_desc,
        privacy=privacy
    )

    uploaded_bytes = 0
    start_time = time.time()
    last_logged_pct = -1

    while uploaded_bytes < target_bytes:
        chunk_len = min(CHUNK_SIZE, target_bytes - uploaded_bytes)
        chunk_data = bytearray(chunk_len)
        read_actual = stream_io.readinto(chunk_data)
        if read_actual == 0:
            break

        chunk_data = chunk_data[:read_actual]
        start_byte = uploaded_bytes
        end_byte = uploaded_bytes + read_actual - 1

        headers = {
            "Content-Length": str(read_actual),
            "Content-Range": f"bytes {start_byte}-{end_byte}/{total_size}"
        }

        max_retries = 5
        success = False
        for attempt in range(1, max_retries + 1):
            try:
                resp = requests.put(upload_url, headers=headers, data=chunk_data, timeout=60)
                if resp.status_code == 308:
                    uploaded_bytes += read_actual
                    success = True
                    break
                elif resp.status_code in (200, 201):
                    uploaded_bytes += read_actual
                    success = True
                    break
                elif resp.status_code in (500, 502, 503, 504):
                    logger.warning(f"YouTube 伺服器暫時忙碌 ({resp.status_code})，第 {attempt} 次重試...")
                    time.sleep(attempt * 3)
                else:
                    raise RuntimeError(f"上傳分塊失敗 (HTTP {resp.status_code}): {resp.text}")
            except Exception as e:
                logger.warning(f"分塊網路傳輸異常: {e}，第 {attempt} 次重試...")
                if attempt == max_retries:
                    raise
                time.sleep(attempt * 3)

        if not success:
            raise RuntimeError(f"無法在 byte {start_byte} 處成功上傳分塊")

        current_pct = (uploaded_bytes / total_size) * 100
        if int(current_pct) != last_logged_pct and int(current_pct) % 5 == 0:
            last_logged_pct = int(current_pct)
            elapsed = time.time() - start_time
            speed_mb = (uploaded_bytes / (1024 * 1024)) / max(elapsed, 1)
            logger.info(
                f"📊 階段一進度: {current_pct:.1f}% ({uploaded_bytes / (1024*1024):.1f} MB / {total_size / (1024*1024):.1f} MB) "
                f"| 速度: {speed_mb:.2f} MB/s | 已耗時: {elapsed:.0f}s"
            )

    stream_io.close()

    now = datetime.now(timezone.utc)
    resume_target = now + timedelta(hours=delay_hours, minutes=delay_minutes)

    tw_tz = timezone(timedelta(hours=8))
    tw_resume_time = resume_target.astimezone(tw_tz).strftime("%Y-%m-%d %H:%M:%S")

    session_state = {
        "session_id": make_session_id(upload_url),
        "status": "paused_at_98",
        "video_filename": video_filename,
        "upload_url": upload_url,
        "total_size": total_size,
        "uploaded_bytes": uploaded_bytes,
        "progress_pct": round((uploaded_bytes / total_size) * 100, 2),
        "paused_at": now.isoformat(),
        "target_resume_at": resume_target.isoformat(),
        "privacy": privacy,
        "custom_title": title,
        "dataset": dataset,
        "folder": folder
    }

    try:
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(session_state, f, ensure_ascii=False, indent=2)
        logger.info(f"💾 上傳狀態已持久化保存至: {state_file}")
    except Exception as e:
        logger.warning(f"寫入狀態檔失敗: {e}")

    logger.info("=" * 60)
    logger.info("⏸ 【階段一完成】已精準上傳至 98% 並主動暫停！")
    logger.info(f"已傳送: {uploaded_bytes / (1024**3):.2f} GB ({session_state['progress_pct']}%)")
    logger.info(f"預計續傳時間 (台灣時間): {tw_resume_time} (UTC: {session_state['target_resume_at']})")
    logger.info("=" * 60)

    print(f"SESSION_STATE_JSON={json.dumps(session_state, ensure_ascii=False)}")
    print(f"SESSION_ID={session_state['session_id']}")
    return session_state


def resume_phase_2_upload(
    upload_url: str,
    video_filename: str,
    dataset: str = TARGET_DATASET,
    folder: str = TARGET_FOLDER,
    token: str = HF_TOKEN,
    state_file: Optional[str] = "upload_session_state.json"
) -> str:
    """
    階段二：讀取 Session State，向 YouTube 進行 308 斷點握手，接續上傳剩餘 2% 直到 100% 完成發布。
    """
    logger.info("=" * 60)
    logger.info(f"🚀 啟動【階段二】：24小時後接續上傳剩餘 2% 至 100%")
    logger.info(f"目標檔案: {video_filename}")
    logger.info(f"Session ID: {make_session_id(upload_url)}")
    logger.info("=" * 60)

    clean_folder = folder.strip("/")
    path_in_repo = f"{clean_folder}/{video_filename}" if clean_folder else video_filename
    encoded_path = urllib.parse.quote(path_in_repo)
    hf_resolve_url = f"https://huggingface.co/datasets/{dataset}/resolve/main/{encoded_path}"

    stream_io = StreamingHttpIO(url=hf_resolve_url, token=token, chunk_size=CHUNK_SIZE)
    total_size = stream_io.total_size

    creds = get_youtube_credentials()
    next_byte, video_id = query_upload_status(creds=creds, upload_url=upload_url, total_size=total_size)

    if video_id:
        video_url = f"https://www.youtube.com/watch?v={video_id}"
        logger.info(f"🎉 影片先前已完成上傳: {video_url}")
        print(f"RESULT_YOUTUBE_URL={video_url}")
        stream_io.close()
        return video_url

    remaining_bytes = total_size - next_byte
    remaining_mb = remaining_bytes / (1024 * 1024)
    logger.info(f"定位串流至 byte {next_byte:,}，剩餘待上傳資料: {remaining_mb:.1f} MB (約 {(remaining_bytes/total_size)*100:.2f}%)")
    stream_io.seek(next_byte)

    uploaded_bytes = next_byte
    start_time = time.time()
    video_id = None

    while uploaded_bytes < total_size:
        chunk_len = min(CHUNK_SIZE, total_size - uploaded_bytes)
        chunk_data = bytearray(chunk_len)
        read_actual = stream_io.readinto(chunk_data)
        if read_actual == 0:
            break

        chunk_data = chunk_data[:read_actual]
        start_byte = uploaded_bytes
        end_byte = uploaded_bytes + read_actual - 1

        headers = {
            "Content-Length": str(read_actual),
            "Content-Range": f"bytes {start_byte}-{end_byte}/{total_size}"
        }

        max_retries = 5
        for attempt in range(1, max_retries + 1):
            try:
                resp = requests.put(upload_url, headers=headers, data=chunk_data, timeout=60)
                if resp.status_code == 308:
                    uploaded_bytes += read_actual
                    break
                elif resp.status_code in (200, 201):
                    uploaded_bytes += read_actual
                    resp_data = resp.json()
                    video_id = resp_data.get("id")
                    break
                elif resp.status_code in (500, 502, 503, 504):
                    logger.warning(f"YouTube 伺服器暫時忙碌 ({resp.status_code})，第 {attempt} 次重試...")
                    time.sleep(attempt * 3)
                else:
                    raise RuntimeError(f"上傳分塊失敗 (HTTP {resp.status_code}): {resp.text}")
            except Exception as e:
                logger.warning(f"續傳網路異常: {e}，第 {attempt} 次重試...")
                if attempt == max_retries:
                    raise
                time.sleep(attempt * 3)

        current_pct = (uploaded_bytes / total_size) * 100
        logger.info(f"📊 階段二續傳進度: {current_pct:.1f}% ({uploaded_bytes / (1024*1024):.1f} MB / {total_size / (1024*1024):.1f} MB)")

    stream_io.close()

    if not video_id:
        _, video_id = query_upload_status(creds=creds, upload_url=upload_url, total_size=total_size)

    if not video_id:
        raise RuntimeError("上傳已至 100%，但未能取得 YouTube Video ID。")

    video_url = f"https://www.youtube.com/watch?v={video_id}"
    total_elapsed = time.time() - start_time

    logger.info("=" * 60)
    logger.info(f"🎉 兩階段極限上傳全部完成！")
    logger.info(f"🔗 影片網址: {video_url}")
    logger.info(f"⏱ 階段二耗時: {total_elapsed:.1f} 秒")
    logger.info("=" * 60)

    print(f"RESULT_YOUTUBE_URL={video_url}")

    if state_file and os.path.exists(state_file):
        try:
            with open(state_file, "r+", encoding="utf-8") as f:
                data = json.load(f)
                data["status"] = "completed"
                data["video_url"] = video_url
                data["completed_at"] = datetime.now(timezone.utc).isoformat()
                f.seek(0)
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.truncate()
        except Exception:
            pass

    return video_url


def main():
    parser = argparse.ArgumentParser(description="YouTube Two-Phase Resumable Uploader (98% Pause + 24h Resume)")
    parser.add_argument("--action", choices=["pause", "resume"], required=True, help="執行階段 (pause: 上傳至 98%% 暫停, resume: 續傳最後 2%%)")
    parser.add_argument("--filename", required=True, help="Hugging Face Dataset 內的影片檔名")
    parser.add_argument("--upload-url", default="", help="[Phase 2 專用] YouTube Resumable Upload Session URL")
    parser.add_argument("--pause-pct", type=float, default=98.0, help="[Phase 1 專用] 暫停之百分比門檻 (預設 98)")
    parser.add_argument("--privacy", choices=["private", "unlisted", "public"], default="unlisted", help="發布隱私權限")
    parser.add_argument("--title", default="", help="自訂標題 (選填)")
    parser.add_argument("--delay-hours", type=float, default=24.0, help="目標續傳等待之小時數 (預設 24)")
    parser.add_argument("--delay-minutes", type=float, default=0.0, help="目標續傳等待之分鐘數 (預設 0)")
    parser.add_argument("--dataset", default=TARGET_DATASET, help="Hugging Face 資料集名稱")
    parser.add_argument("--folder", default=TARGET_FOLDER, help="資料集內資料夾路徑")
    parser.add_argument("--state-file", default="upload_session_state.json", help="Session 狀態儲存路徑")

    args = parser.parse_args()

    if args.action == "pause":
        start_phase_1_upload(
            video_filename=args.filename,
            pause_pct=args.pause_pct,
            delay_hours=args.delay_hours,
            delay_minutes=args.delay_minutes,
            privacy=args.privacy,
            custom_title=args.title if args.title else None,
            dataset=args.dataset,
            folder=args.folder,
            state_file=args.state_file
        )
    elif args.action == "resume":
        upload_url = args.upload_url.strip()
        if not upload_url and os.path.exists(args.state_file):
            try:
                with open(args.state_file, "r", encoding="utf-8") as f:
                    state_data = json.load(f)
                    upload_url = state_data.get("upload_url", "")
            except Exception as e:
                logger.error(f"讀取狀態檔失敗: {e}")

        if not upload_url:
            logger.error("Phase 2 續傳必須提供 --upload-url 或存在有效的 --state-file！")
            sys.exit(1)

        resume_phase_2_upload(
            upload_url=upload_url,
            video_filename=args.filename,
            dataset=args.dataset,
            folder=args.folder,
            state_file=args.state_file
        )


if __name__ == "__main__":
    main()
