"""
Unit test for auto_resume_checker logic
"""
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

from src.auto_resume_checker import (
    fetch_workflow_runs,
    make_session_id,
    parse_iso_datetime,
    process_single_run,
    check_and_trigger_resumes
)


class TestAutoResumeChecker(unittest.TestCase):

    def test_session_id_is_stable_and_non_secret(self):
        upload_url = "https://upload.example.com/secret-session"
        session_id = make_session_id(upload_url)
        self.assertEqual(session_id, make_session_id(upload_url))
        self.assertEqual(len(session_id), 20)
        self.assertNotIn("secret-session", session_id)

    @patch("src.auto_resume_checker.requests.get")
    def test_fetch_workflow_runs_paginates_past_first_page(self, mock_get):
        now = datetime.now(timezone.utc)

        def response(runs):
            result = MagicMock(status_code=200)
            result.json.return_value = {"workflow_runs": runs}
            return result

        page1 = [
            {"id": i, "created_at": (now - timedelta(minutes=i)).isoformat()}
            for i in range(100)
        ]
        page2 = [{"id": 999, "created_at": (now - timedelta(hours=2)).isoformat()}]
        mock_get.side_effect = [response(page1), response(page2)]

        runs = fetch_workflow_runs("test/repo", "token", per_page=100, lookback_days=7)
        self.assertEqual(len(runs), 101)
        self.assertEqual(mock_get.call_count, 2)
        self.assertIn("page=2", mock_get.call_args_list[1].args[0])

    @patch("src.auto_resume_checker.requests.get")
    def test_processes_real_phase_names_and_session_json(self, mock_get):
        upload_url = "https://upload.example.com/session-real"
        session_json = {
            "video_filename": "sample.mp4",
            "upload_url": upload_url,
            "target_resume_at": datetime.now(timezone.utc).isoformat(),
        }
        jobs_response = MagicMock(status_code=200)
        jobs_response.json.return_value = {
            "jobs": [{"id": 44, "name": "Phase 1: matrix cell"}]
        }
        logs_response = MagicMock(status_code=200)
        logs_response.content = (
            "SESSION_STATE_JSON=" + __import__("json").dumps(session_json)
        ).encode()
        mock_get.side_effect = [jobs_response, logs_response]

        parsed = process_single_run(
            {
                "id": 11,
                "status": "completed",
                "conclusion": "success",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "html_url": "https://example.test/run/11",
            },
            "test/repo",
            "token",
        )
        self.assertEqual(parsed["action"], "pause_at_98")
        self.assertEqual(parsed["session_id"], make_session_id(upload_url))
        self.assertEqual(parsed["filename"], "")

    def test_parse_iso_datetime(self):
        dt = parse_iso_datetime("2026-08-28T12:00:00Z")
        self.assertIsNotNone(dt)
        self.assertEqual(dt.year, 2026)
        self.assertEqual(dt.month, 8)
        self.assertEqual(dt.hour, 12)

        dt_none = parse_iso_datetime("")
        self.assertIsNone(dt_none)

    @patch("src.auto_resume_checker.find_active_and_pending_sessions")
    def test_skips_when_already_running_or_completed(self, mock_find):
        now = datetime.now(timezone.utc)
        past_target = (now - timedelta(hours=1)).isoformat()
        p1_created = (now - timedelta(hours=25)).isoformat()
        p2_created = (now - timedelta(hours=1)).isoformat()

        # Phase 1 session
        mock_p1 = [{
            "run_id": 101,
            "action": "pause_at_98",
            "filename": "第1-2部_22小時.mp4",
            "created_at": p1_created,
            "session_data": {
                "video_filename": "第1-2部_22小時.mp4",
                "upload_url": "https://upload.example.com/session123",
                "target_resume_at": past_target,
                "privacy": "public"
            }
        }]

        # Case 1: Phase 2 already in progress
        mock_p2_running = [{
            "run_id": 201,
            "action": "resume_last_2pct",
            "filename": "第1-2部_22小時.mp4",
            "status": "in_progress",
            "conclusion": None,
            "created_at": p2_created,
            "upload_url": "https://upload.example.com/session123",
            "log_text": "https://upload.example.com/session123"
        }]

        mock_find.return_value = (mock_p1, mock_p2_running)
        results = check_and_trigger_resumes(repo="test/repo", token="fake_token", dry_run=True)
        self.assertEqual(len(results), 0, "Should skip because Phase 2 is in_progress")

        # Case 2: Phase 2 already completed with success
        mock_p2_success = [{
            "run_id": 202,
            "action": "resume_last_2pct",
            "filename": "第1-2部_22小時.mp4",
            "status": "completed",
            "conclusion": "success",
            "created_at": p2_created,
            "upload_url": "https://upload.example.com/session123",
            "log_text": "https://upload.example.com/session123",
            "yt_url": "https://www.youtube.com/watch?v=abc12345"
        }]

        mock_find.return_value = (mock_p1, mock_p2_success)
        results = check_and_trigger_resumes(repo="test/repo", token="fake_token", dry_run=True)
        self.assertEqual(len(results), 0, "Should skip because Phase 2 is already success")

    @patch("src.auto_resume_checker.find_active_and_pending_sessions")
    def test_skips_when_countdown_not_reached(self, mock_find):
        now = datetime.now(timezone.utc)
        future_target = (now + timedelta(hours=5)).isoformat()
        p1_created = (now - timedelta(hours=19)).isoformat()

        mock_p1 = [{
            "run_id": 102,
            "action": "pause_at_98",
            "filename": "第1-4部_44小時.mp4",
            "created_at": p1_created,
            "session_data": {
                "video_filename": "第1-4部_44小時.mp4",
                "upload_url": "https://upload.example.com/session456",
                "target_resume_at": future_target,
                "privacy": "public"
            }
        }]

        mock_find.return_value = (mock_p1, [])
        results = check_and_trigger_resumes(repo="test/repo", token="fake_token", dry_run=True)
        self.assertEqual(len(results), 0, "Should skip because target time is in the future")

    @patch("src.auto_resume_checker.find_active_and_pending_sessions")
    def test_triggers_when_due_and_no_phase_2(self, mock_find):
        now = datetime.now(timezone.utc)
        past_target = (now - timedelta(minutes=10)).isoformat()
        p1_created = (now - timedelta(hours=24, minutes=10)).isoformat()

        mock_p1 = [{
            "run_id": 103,
            "action": "pause_at_98",
            "filename": "第1-8部_88小時.mp4",
            "created_at": p1_created,
            "session_data": {
                "video_filename": "第1-8部_88小時.mp4",
                "upload_url": "https://upload.example.com/session789",
                "target_resume_at": past_target,
                "privacy": "public"
            }
        }]

        mock_find.return_value = (mock_p1, [])
        results = check_and_trigger_resumes(repo="test/repo", token="fake_token", dry_run=True)
        self.assertEqual(len(results), 1, "Should trigger Phase 2 when due and no active Phase 2")
        self.assertEqual(results[0]["filename"], "第1-8部_88小時.mp4")

    @patch("src.auto_resume_checker.requests.post")
    @patch("src.auto_resume_checker.find_active_and_pending_sessions")
    def test_dispatches_session_id_and_catches_up_after_delay(self, mock_find, mock_post):
        now = datetime.now(timezone.utc)
        upload_url = "https://upload.example.com/session-catchup"
        session_id = make_session_id(upload_url)
        mock_find.return_value = ([{
            "run_id": 301,
            "action": "pause_at_98",
            "created_at": (now - timedelta(days=2)).isoformat(),
            "session_data": {
                "video_filename": "catchup.mp4",
                "upload_url": upload_url,
                "session_id": session_id,
                "target_resume_at": (now - timedelta(hours=12)).isoformat(),
                "privacy": "unlisted",
            },
        }], [])
        mock_post.return_value = MagicMock(status_code=204)

        results = check_and_trigger_resumes(repo="test/repo", token="token")
        self.assertEqual(results[0]["action"], "dispatched")
        payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(payload["inputs"]["session_id"], session_id)

    @patch("src.auto_resume_checker.find_active_and_pending_sessions")
    def test_stops_retrying_after_failure_limit(self, mock_find):
        now = datetime.now(timezone.utc)
        upload_url = "https://upload.example.com/session-failed"
        session_id = make_session_id(upload_url)
        phase1 = {
            "run_id": 401,
            "created_at": (now - timedelta(days=1)).isoformat(),
            "session_data": {
                "video_filename": "failed.mp4",
                "upload_url": upload_url,
                "session_id": session_id,
                "target_resume_at": (now - timedelta(hours=1)).isoformat(),
            },
        }
        failures = [{
            "run_id": 500 + i,
            "status": "completed",
            "conclusion": "failure",
            "created_at": (now - timedelta(minutes=30 - i)).isoformat(),
            "session_id": session_id,
            "job_name": f"Phase 2: failed [session:{session_id}]",
        } for i in range(3)]
        mock_find.return_value = ([phase1], failures)

        results = check_and_trigger_resumes(
            repo="test/repo", token="token", dry_run=True, max_retries=3
        )
        self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
