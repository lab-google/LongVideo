import os
import sys
import json
import subprocess
import logging
from pathlib import Path
from typing import List, Tuple, Dict, Any, Optional
from src.config import OUTPUT_DIR, TEMP_DIR

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger("merger")

class VideoMerger:
    def __init__(self, output_dir: Optional[Path] = None):
        self.output_dir = output_dir or OUTPUT_DIR
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def merge_videos(self, input_files: List[Path], output_filename: str) -> Tuple[Path, Dict[str, Any]]:
        """
        Merge multiple MP4 files using FFmpeg concat demuxer (lossless stream copy).
        Returns (output_filepath, probe_metadata).
        """
        if not input_files:
            raise ValueError("No input files provided for merging.")

        concat_list_path = TEMP_DIR / f"concat_{output_filename}.txt"
        concat_list_path.parent.mkdir(parents=True, exist_ok=True)

        # Write concat list with forward slashes or escaped paths for ffmpeg
        with open(concat_list_path, "w", encoding="utf-8") as f:
            for p in input_files:
                # In ffmpeg concat file, forward slashes work across all platforms
                abs_p = str(p.resolve()).replace("\\", "/")
                f.write(f"file '{abs_p}'\n")

        output_path = self.output_dir / output_filename
        output_path.parent.mkdir(parents=True, exist_ok=True)

        cmd = [
            "ffmpeg",
            "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", str(concat_list_path),
            "-c", "copy",
            "-movflags", "+faststart",
            str(output_path)
        ]

        logger.info(f"Starting FFmpeg concat into {output_path} ({len(input_files)} source files)...")
        logger.info(f"Command: {' '.join(cmd)}")

        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0:
            logger.error(f"FFmpeg failed with exit code {result.returncode}:\n{result.stderr}")
            raise RuntimeError(f"FFmpeg concat failed: {result.stderr}")

        logger.info(f"FFmpeg concat completed successfully: {output_path}")

        # Clean up concat list
        try:
            concat_list_path.unlink(missing_ok=True)
        except Exception:
            pass

        # Probe merged output
        probe_info = self.probe_file(output_path)
        
        # Save media_info.json alongside
        media_info_path = output_path.with_suffix(".json")
        with open(media_info_path, "w", encoding="utf-8") as f:
            json.dump(probe_info, f, indent=2, ensure_ascii=False)

        return output_path, probe_info

    def probe_file(self, file_path: Path) -> Dict[str, Any]:
        """
        Run ffprobe to extract stream and format metadata.
        """
        cmd = [
            "ffprobe",
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            str(file_path)
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0:
            logger.warning(f"ffprobe failed: {result.stderr}")
            return {}

        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            logger.warning("Failed to parse ffprobe output as JSON")
            return {}
