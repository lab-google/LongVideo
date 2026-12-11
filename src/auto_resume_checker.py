"""
auto_resume_checker.py — GitHub 雲端定時巡檢與 Phase 2 自動續傳排程引擎
用於 GitHub Actions 定時工作流（Cron）或本地背景排程：
1. 查詢最近的 upload_two_phase_youtube.yml 工作流執行紀錄
2. 解析處於 pause_at_98 且未完成的 Session
3. 比對目前時間是否已達 target_resume_at
4. 檢查是否已有正在進行 (in_progress/queued) 或已完成 (success) 的 Phase 2 續傳
5. 若尚未觸發且已到期，自動發送 workflow_dispatch 發動 Phase 2 續傳（保證一次且僅一次）
"""

import os
import sys
import re
import json
import time
import hashlib
import logging
import argparse
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor
import requests

from src.config import (
    GITHUB_REPO,
    GITHUB_BRANCH,
    GITHUB_TOKEN,
)

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger("auto_resume_checker")

TW_TZ = timezone(timedelta(hours=8))
DEFAULT_LOOKBACK_DAYS = int(os.getenv("AUTO_RESUME_LOOKBACK_DAYS", "14"))
DEFAULT_MAX_RETRIES = int(os.getenv("AUTO_RESUME_MAX_RETRIES", "3"))


def make_session_id(upload_url: str) -> str:
    """產生穩定且不洩漏 resumable upload URL 的識別碼。"""
    if not upload_url:
        return ""
    return hashlib.sha256(upload_url.encode("utf-8")).hexdigest()[:20]


def parse_iso_datetime(dt_str: Optional[str]) -> Optional[datetime]:
    """解析 ISO 8601 時間字串為 UTC datetime 物件"""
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


def fetch_workflow_runs(
    repo: str,
    token: str,
    workflow_file: str = "upload_two_phase_youtube.yml",
    per_page: int = 100,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    max_pages: int = 10,
) -> List[Dict[str, Any]]:
    """分頁查詢回溯期內的 workflow runs，避免等待任務被前 30 筆擠掉。"""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    collected: List[Dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        url = (
            f"https://api.github.com/repos/{repo}/actions/workflows/{workflow_file}/runs"
            f"?per_page={per_page}&page={page}"
        )
        try:
            resp = requests.get(url, headers=headers, timeout=20)
            if resp.status_code != 200:
                logger.error(f"查詢 GitHub 工作流紀錄失敗 (HTTP {resp.status_code}): {resp.text}")
                break
            page_runs = resp.json().get("workflow_runs", [])
            if not page_runs:
                break
            collected.extend(page_runs)
            oldest = parse_iso_datetime(page_runs[-1].get("created_at"))
            if len(page_runs) < per_page or (oldest and oldest < cutoff):
                break
        except Exception as e:
            logger.error(f"連線 GitHub API 失敗: {e}")
            break

    return [
        run for run in collected
        if not parse_iso_datetime(run.get("created_at"))
        or parse_iso_datetime(run.get("created_at")) >= cutoff
    ]


def process_single_run(run: Dict[str, Any], repo: str, token: str) -> Optional[Dict[str, Any]]:
    """並行處理單一 Run：取得 Job 資訊、解析日誌內容以判定 Phase、Session 與結果"""
    run_id = run["id"]
    status = run.get("status")
    conclusion = run.get("conclusion")
    created_at = run.get("created_at")
    html_url = run.get("html_url")

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }

    try:
        jobs_url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/jobs"
        jobs_resp = requests.get(jobs_url, headers=headers, timeout=12)
        if jobs_resp.status_code != 200:
            return None

        jobs = jobs_resp.json().get("jobs", [])
        if not jobs:
            return None

        job = jobs[0]
        job_name = job.get("name", "")
        job_id = job.get("id")

        # 判斷 action 與 filename
        action = "unknown"
        filename = ""
        if "pause_at_98" in job_name or job_name.startswith("Phase 1:"):
            action = "pause_at_98"
        elif "resume_last_2pct" in job_name or job_name.startswith("Phase 2:"):
            action = "resume_last_2pct"

        match_mp4 = re.search(r"([\w\-–—_]+\.mp4)", job_name)
        if match_mp4:
            filename = match_mp4.group(1)

        # 取得 logs
        logs_url = f"https://api.github.com/repos/{repo}/actions/jobs/{job_id}/logs"
        log_resp = requests.get(logs_url, headers=headers, timeout=20)
        log_text = ""
        if log_resp.status_code == 200:
            log_text = log_resp.content.decode("utf-8", errors="replace")

        # 若 job_name 無法判定 action，由 log_text 補強判斷
        if action == "unknown":
            if "--action pause" in log_text or "ACTION=pause_at_98" in log_text:
                action = "pause_at_98"
            elif "--action resume" in log_text or "ACTION=resume_last_2pct" in log_text:
                action = "resume_last_2pct"

        if not filename:
            match_file_log = re.search(r"--filename\s+[\"']?([\w\-–—_]+\.mp4)[\"']?", log_text)
            if match_file_log:
                filename = match_file_log.group(1)

        session_data = None
        sess_matches = re.findall(r"SESSION_STATE_JSON=({.*})", log_text)
        if sess_matches:
            try:
                session_data = json.loads(sess_matches[-1])
            except Exception:
                pass

        session_id = ""
        match_session_id = re.search(r"\[session:([0-9a-f]{12,64})\]", job_name, re.IGNORECASE)
        if match_session_id:
            session_id = match_session_id.group(1).lower()
        if not session_id:
            log_session_ids = re.findall(r"(?:SESSION_ID=|Session ID:\s*)([0-9a-f]{12,64})", log_text, re.IGNORECASE)
            if log_session_ids:
                session_id = log_session_ids[-1].lower()

        yt_url = None
        yt_matches = re.findall(r"RESULT_YOUTUBE_URL=(https://www\.youtube\.com/watch\?v=[\w-]+)", log_text)
        if yt_matches:
            yt_url = yt_matches[-1]

        # 取得 Session URL (若為 Phase 2 且日誌中有包含)
        upload_url = ""
        if session_data:
            upload_url = session_data.get("upload_url", "")
            session_id = session_data.get("session_id") or session_id or make_session_id(upload_url)
            session_data["session_id"] = session_id
        else:
            match_url = re.search(r"--upload-url\s+[\"']?(https://[^\s\"']+)[\"']?", log_text)
            if match_url:
                upload_url = match_url.group(1)
            else:
                match_url2 = re.search(r"SESSION_URL:\s*(https://[^\s\"']+)", log_text)
                if match_url2:
                    upload_url = match_url2.group(1)

        return {
            "run_id": run_id,
            "action": action,
            "filename": filename,
            "status": status,
            "conclusion": conclusion,
            "created_at": created_at,
            "html_url": html_url,
            "session_data": session_data,
            "session_id": session_id,
            "job_name": job_name,
            "upload_url": upload_url,
            "yt_url": yt_url,
            "log_text": log_text
        }
    except Exception as e:
        logger.warning(f"處理 Run #{run_id} 異常: {e}")
        return None


def find_active_and_pending_sessions(
    repo: str,
    token: str,
    workflow_file: str = "upload_two_phase_youtube.yml",
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    並行掃描所有工作流執行紀錄，分類為：
    1. Phase 1 暫停 Sessions
    2. Phase 2 續傳 Runs
    """
    raw_runs = fetch_workflow_runs(
        repo, token, workflow_file, per_page=100, lookback_days=lookback_days
    )
    logger.info(f"獲取到 {len(raw_runs)} 筆工作流執行紀錄，正在非同步解析日誌與狀態...")

    parsed_runs: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(process_single_run, r, repo, token) for r in raw_runs]
        for f in futures:
            res = f.result()
            if res:
                parsed_runs.append(res)

    # 依時間排序（由舊到新）
    parsed_runs.sort(key=lambda x: x.get("created_at", ""))

    phase1_list = [r for r in parsed_runs if r["action"] == "pause_at_98" and r["session_data"]]
    phase2_list = [r for r in parsed_runs if r["action"] == "resume_last_2pct"]

    return phase1_list, phase2_list


def check_and_trigger_resumes(
    repo: str = GITHUB_REPO,
    token: str = GITHUB_TOKEN,
    branch: str = GITHUB_BRANCH,
    dry_run: bool = False,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> List[Dict[str, Any]]:
    """
    定時巡檢核心邏輯：
    1. 尋找所有 Phase 1 暫停的任務
    2. 檢查是否已存在對應的 Phase 2 Run (正在執行或已成功發布)
    3. 若時間已到達且無執行中的 Phase 2，自動透過 workflow_dispatch 觸發續傳！
    """
    if not token:
        logger.error("❌ 缺少 GITHUB_TOKEN，無法執行雲端巡檢！")
        return []

    logger.info("=" * 65)
    logger.info("🔍 開始執行 YouTube 兩階段續傳雲端自動巡檢")
    logger.info(f"目標儲存庫: {repo} (分支: {branch})")
    logger.info(f"當前檢查時間 (UTC): {datetime.now(timezone.utc).isoformat()}")
    logger.info(f"當前檢查時間 (台灣時間): {datetime.now(TW_TZ).strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("=" * 65)

    phase1_runs, phase2_runs = find_active_and_pending_sessions(
        repo, token, lookback_days=lookback_days
    )
    logger.info(f"解析完成：共找到 {len(phase1_runs)} 個 Phase 1 暫停紀錄，{len(phase2_runs)} 個 Phase 2 續傳紀錄。")

    triggered_results = []
    now_utc = datetime.now(timezone.utc)

    # 以 upload_url 或 (filename + pause_time) 去重，保留每個 Session 最新狀態
    latest_phase1_by_key: Dict[str, Dict[str, Any]] = {}
    for p1 in phase1_runs:
        sdata = p1["session_data"]
        uurl = sdata.get("upload_url", "")
        fname = sdata.get("video_filename", "")
        key = uurl if uurl else fname
        latest_phase1_by_key[key] = p1

    for key, p1 in latest_phase1_by_key.items():
        sess = p1["session_data"]
        filename = sess.get("video_filename", "未知影片")
        upload_url = sess.get("upload_url", "")
        session_id = sess.get("session_id") or make_session_id(upload_url)
        target_resume_str = sess.get("target_resume_at")
        target_resume_dt = parse_iso_datetime(target_resume_str)
        privacy = sess.get("privacy", "unlisted")
        p1_created_str = p1.get("created_at")
        p1_created_dt = parse_iso_datetime(p1_created_str)
        source_run_id = p1.get("run_id")

        tw_target_time = target_resume_dt.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M:%S") if target_resume_dt else "未知"

        logger.info("-" * 55)
        logger.info(f"📹 檢查目標任務: {filename}")
        logger.info(f"   來源 Run: #{source_run_id}")
        logger.info(f"   Session ID: {session_id or '未知'}")
        logger.info(f"   預計續傳時間 (台灣時間): {tw_target_time}")

        # ── 1. 檢查是否已有關聯的 Phase 2 續傳在運行或已完成 ──
        is_already_handled = False
        skip_reason = ""

        failed_attempts = 0
        for p2 in phase2_runs:
            p2_status = p2.get("status")
            p2_conclusion = p2.get("conclusion")
            p2_run_id = p2.get("run_id")
            p2_created_dt = parse_iso_datetime(p2.get("created_at"))
            p2_uurl = p2.get("upload_url", "")
            p2_fname = p2.get("filename", "")
            p2_log = p2.get("log_text", "")
            p2_session_id = p2.get("session_id", "")
            p2_job_name = p2.get("job_name", "")

            # 比對條件：upload_url 相同 或 (檔名相同 且 Phase 2 建立時間在 Phase 1 之後)
            is_match = False
            if session_id and p2_session_id == session_id:
                is_match = True
            elif upload_url and (upload_url in p2_uurl or upload_url in p2_log):
                is_match = True
            elif filename and p2_fname == filename and p2_created_dt and p1_created_dt and p2_created_dt >= p1_created_dt:
                is_match = True
            elif sess.get("custom_title") and sess.get("custom_title") in p2_job_name and p2_created_dt and p1_created_dt and p2_created_dt >= p1_created_dt:
                is_match = True

            if is_match:
                if p2_status in ("queued", "in_progress"):
                    is_already_handled = True
                    skip_reason = f"已有 Phase 2 Run #{p2_run_id} 正在雲端執行中 (狀態: {p2_status})"
                    break
                elif p2_status == "completed" and p2_conclusion == "success":
                    is_already_handled = True
                    yt_link = p2.get("yt_url", "已完成")
                    skip_reason = f"該任務先前已被 Phase 2 Run #{p2_run_id} 成功發布 (YouTube: {yt_link})"
                    break
                elif p2_status == "completed" and p2_conclusion in ("failure", "cancelled", "timed_out"):
                    failed_attempts += 1

        if is_already_handled:
            logger.info(f"   ⏭️ [略過] {skip_reason}。")
            continue

        if failed_attempts >= max_retries:
            logger.error(
                f"   🛑 [停止重試] Phase 2 已失敗 {failed_attempts} 次，達上限 {max_retries}；請人工檢查。"
            )
            continue

        # ── 2. 檢查預約時間是否到達 ──
        if not target_resume_dt:
            logger.warning(f"   ⚠️ 無法解析預約續傳時間 ({target_resume_str})，略過。")
            continue

        diff_seconds = (target_resume_dt - now_utc).total_seconds()
        if diff_seconds > 0:
            rem_h = int(diff_seconds // 3600)
            rem_m = int((diff_seconds % 3600) // 60)
            rem_s = int(diff_seconds % 60)
            logger.info(f"   ⏳ [等待中] 尚未到達預約時間 (倒數剩餘 {rem_h:02d}h {rem_m:02d}m {rem_s:02d}s)，暫不發動。")
            continue

        # ── 3. 時間到達且無任何 Phase 2 正在運行 ➔ 立即發動續傳！ ──
        overdue_mins = abs(diff_seconds) / 60
        logger.info(f"   ⏰ [條件滿足] 預約時間已到達 (已過期 {overdue_mins:.1f} 分鐘)，雲端準備發動 Phase 2 續傳！")

        if dry_run:
            logger.info(f"   🧪 [DRY RUN 模擬] 發動 Phase 2: {filename} (URL: {upload_url[:50]}...)")
            triggered_results.append({
                "filename": filename,
                "action": "dry_run_triggered",
                "upload_url": upload_url,
                "session_id": session_id,
            })
            continue

        # 發送 GitHub Actions workflow_dispatch
        dispatch_url = f"https://api.github.com/repos/{repo}/actions/workflows/upload_two_phase_youtube.yml/dispatches"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"
        }
        payload = {
            "ref": branch,
            "inputs": {
                "action": "resume_last_2pct",
                "video_filename": filename,
                "upload_session_url": upload_url,
                "session_id": session_id,
                "privacy": privacy,
                "custom_title": sess.get("custom_title", "")
            }
        }

        try:
            resp = requests.post(dispatch_url, headers=headers, json=payload, timeout=20)
            if resp.status_code in (200, 204):
                logger.info(f"   🚀 ✅ 成功發送 Phase 2 續傳指令至 GitHub Actions！")
                triggered_results.append({
                    "filename": filename,
                    "action": "dispatched",
                    "upload_url": upload_url,
                    "session_id": session_id,
                    "target_resume_tw": tw_target_time
                })
            else:
                logger.error(f"   ❌ 發送 Phase 2 續傳指令失敗 (HTTP {resp.status_code}): {resp.text}")
        except Exception as trigger_err:
            logger.error(f"   ❌ 呼叫 GitHub API 異常: {trigger_err}")

    logger.info("=" * 65)
    logger.info(f"🏁 巡檢結束！本次共觸發 {len(triggered_results)} 個 Phase 2 續傳工作流。")
    logger.info("=" * 65)

    return triggered_results


def main():
    parser = argparse.ArgumentParser(description="YouTube Two-Phase Auto Resume Checker")
    parser.add_argument("--repo", default=GITHUB_REPO, help="GitHub 儲存庫 (例如 lab-google/LongVideo)")
    parser.add_argument("--branch", default=GITHUB_BRANCH, help="目標分支 (預設 master)")
    parser.add_argument("--token", default=GITHUB_TOKEN, help="GitHub Token")
    parser.add_argument("--dry-run", action="store_true", help="僅檢查不發送觸發請求")

    args = parser.parse_args()

    token = args.token or os.getenv("GITHUB_TOKEN", "").strip() or os.getenv("GH_TOKEN", "").strip()
    if not token:
        logger.error("錯誤: 必須提供 GITHUB_TOKEN (或設定環境變數 GITHUB_TOKEN)！")
        sys.exit(1)

    results = check_and_trigger_resumes(
        repo=args.repo,
        token=token,
        branch=args.branch,
        dry_run=args.dry_run
    )

    if results:
        print(f"TRIGGERED_COUNT={len(results)}")
    else:
        print("TRIGGERED_COUNT=0")


if __name__ == "__main__":
    main()
