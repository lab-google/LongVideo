import os
import re
import json
import logging
from pathlib import Path
from typing import List, Dict, Tuple, Optional
from huggingface_hub import HfApi, hf_hub_download
from src.config import HF_TOKEN, SOURCE_DATASET, SOURCE_PREFIX, TEMP_DIR

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger("downloader")

class AudiobookDownloader:
    def __init__(self, token: Optional[str] = None):
        self.token = token or HF_TOKEN
        self.api = HfApi(token=self.token)
        self.part_cache: Dict[int, Dict] = {}

    def fetch_available_parts(self) -> Dict[int, Dict]:
        """
        Scan SOURCE_DATASET for all parts of 大主宰.
        Returns a dict mapping part_num -> {mp4_path, media_info_path, folder_name}.
        """
        if self.part_cache:
            return self.part_cache

        logger.info(f"Scanning dataset {SOURCE_DATASET} for prefix '{SOURCE_PREFIX}'...")
        files = self.api.list_repo_files(repo_id=SOURCE_DATASET, repo_type="dataset", token=self.token)
        
        parts: Dict[int, Dict] = {}
        # Pattern to match: 有聲小說/大主宰/有聲小說_大主宰_第(\d+)部...
        part_pattern = re.compile(r"第(\d+)部")

        for f in files:
            if not f.startswith(SOURCE_PREFIX):
                continue
            
            match = part_pattern.search(f)
            if not match:
                continue
            
            part_num = int(match.group(1))
            if part_num not in parts:
                parts[part_num] = {"part_num": part_num, "mp4": None, "media_info": None}
            
            if f.endswith(".mp4"):
                parts[part_num]["mp4"] = f
            elif f.endswith("media_info.json"):
                parts[part_num]["media_info"] = f

        self.part_cache = parts
        logger.info(f"Discovered {len(parts)} parts in source dataset.")
        return parts

    def get_part_duration(self, part_num: int) -> float:
        """
        Download or read media_info.json for a part to obtain duration_seconds.
        """
        parts = self.fetch_available_parts()
        if part_num not in parts or not parts[part_num]["media_info"]:
            logger.warning(f"No media_info.json found for Part {part_num}")
            return 0.0

        remote_path = parts[part_num]["media_info"]
        local_path = hf_hub_download(
            repo_id=SOURCE_DATASET,
            repo_type="dataset",
            filename=remote_path,
            token=self.token
        )
        with open(local_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            
        fmt = data.get("format", {})
        dur = float(fmt.get("duration", 0.0))
        return dur

    def download_range(self, start_part: int, end_part: int, target_dir: Optional[Path] = None) -> Tuple[List[Path], float]:
        """
        Download mp4 files for parts in range [start_part, end_part].
        Returns (list_of_local_mp4_paths, total_duration_seconds).
        """
        parts = self.fetch_available_parts()
        dest_dir = target_dir or (TEMP_DIR / f"parts_{start_part}_{end_part}")
        dest_dir.mkdir(parents=True, exist_ok=True)

        downloaded_mp4s: List[Path] = []
        total_duration = 0.0

        for p in range(start_part, end_part + 1):
            if p not in parts or not parts[p]["mp4"]:
                raise FileNotFoundError(f"Part {p} MP4 file not found in {SOURCE_DATASET}!")
            
            remote_mp4 = parts[p]["mp4"]
            logger.info(f"Downloading Part {p:02d}: {remote_mp4} ...")
            local_mp4 = hf_hub_download(
                repo_id=SOURCE_DATASET,
                repo_type="dataset",
                filename=remote_mp4,
                local_dir=dest_dir,
                token=self.token
            )
            downloaded_mp4s.append(Path(local_mp4))

            # Fetch duration
            dur = self.get_part_duration(p)
            total_duration += dur
            logger.info(f"Part {p:02d} downloaded ({dur/3600:.2f}h).")

        logger.info(f"Downloaded {len(downloaded_mp4s)} parts. Total duration: {total_duration/3600:.2f} hours.")
        return downloaded_mp4s, total_duration
