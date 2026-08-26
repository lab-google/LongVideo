import os
import sys
import shutil
import argparse
import logging
from pathlib import Path
from src.config import TARGETS, format_video_name, TEMP_DIR, OUTPUT_DIR
from src.downloader import AudiobookDownloader
from src.merger import VideoMerger
from src.uploader import HuggingFaceUploader

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger("main")

def run_merge_pipeline(start_part: int, end_part: int, upload: bool = True, cleanup: bool = True) -> str:
    """
    Execute full pipeline for a part range: Download -> Merge -> (Probe) -> Upload -> Cleanup.
    """
    logger.info("=" * 60)
    logger.info(f"Starting pipeline for Part {start_part} to Part {end_part}")
    logger.info("=" * 60)

    downloader = AudiobookDownloader()
    merger = VideoMerger()
    
    # 1. Download
    target_temp_dir = TEMP_DIR / f"run_part_{start_part}_{end_part}"
    target_temp_dir.mkdir(parents=True, exist_ok=True)
    
    mp4_files, duration_sec = downloader.download_range(start_part, end_part, target_dir=target_temp_dir)
    output_filename = format_video_name(start_part, end_part, duration_sec)
    
    logger.info(f"Calculated output filename: {output_filename} (Duration: {duration_sec/3600:.2f}h)")

    # 2. Merge
    output_mp4, probe_info = merger.merge_videos(mp4_files, output_filename)
    
    # Check probed duration if available
    probed_duration = float(probe_info.get("format", {}).get("duration", duration_sec))
    logger.info(f"Merged file ready: {output_mp4} ({output_mp4.stat().st_size / (1024*1024):.1f} MB, {probed_duration/3600:.2f}h)")

    # 3. Upload
    url = ""
    if upload:
        uploader = HuggingFaceUploader()
        url = uploader.upload_merged_video(output_mp4)
    else:
        logger.info("Skipping upload (--skip-upload specified).")

    # 4. Cleanup temp downloaded parts to save disk space
    if cleanup:
        logger.info(f"Cleaning up temp files in {target_temp_dir}...")
        try:
            shutil.rmtree(target_temp_dir, ignore_errors=True)
        except Exception as e:
            logger.warning(f"Failed to cleanup temp dir: {e}")

    logger.info(f"Finished pipeline for Part {start_part}-{end_part}. Result URL: {url or str(output_mp4)}")
    return url

def main():
    parser = argparse.ArgumentParser(description="LongVideo Merger & Uploader for YouTube Limit Testing")
    parser.add_argument("--target", choices=list(TARGETS.keys()) + ["all"], default="1-2",
                        help="Predefined merge target (e.g. 1-2, 1-4, 1-8, 1-12, 1-23, or all)")
    parser.add_argument("--start", type=int, help="Custom start part number")
    parser.add_argument("--end", type=int, help="Custom end part number")
    parser.add_argument("--skip-upload", action="store_true", help="Skip upload to Hugging Face")
    parser.add_argument("--no-cleanup", action="store_true", help="Do not delete downloaded part files")

    args = parser.parse_args()
    cleanup = not args.no_cleanup
    upload = not args.skip_upload

    if args.start is not None and args.end is not None:
        run_merge_pipeline(args.start, args.end, upload=upload, cleanup=cleanup)
        return

    if args.target == "all":
        results = {}
        for key, (s, e) in TARGETS.items():
            logger.info(f"Executing batch target '{key}' (Parts {s}-{e})...")
            url = run_merge_pipeline(s, e, upload=upload, cleanup=cleanup)
            results[key] = url
        
        logger.info("=" * 60)
        logger.info("ALL TARGETS COMPLETED:")
        for k, v in results.items():
            logger.info(f"Target {k}: {v}")
        logger.info("=" * 60)
    else:
        s, e = TARGETS[args.target]
        run_merge_pipeline(s, e, upload=upload, cleanup=cleanup)

if __name__ == "__main__":
    main()
