"""
Unit test for auto_resume_checker logic
"""
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

from src.auto_resume_checker import (
    parse_iso_datetime,
    check_and_trigger_resumes
)


class TestAutoResumeChecker(unittest.TestCase):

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


if __name__ == "__main__":
    unittest.main()
