import os
from pathlib import Path
from dotenv import load_dotenv

# Load local .env if present
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
TEMP_DIR = BASE_DIR / "temp"
OUTPUT_DIR = BASE_DIR / "output"

# Hugging Face Settings
HF_TOKEN = os.getenv("HF_TOKEN", "").strip()
SOURCE_DATASET = os.getenv("SOURCE_DATASET", "hub-google/audiobook-archive")
SOURCE_PREFIX = os.getenv("SOURCE_PREFIX", "有聲小說/大主宰")
TARGET_DATASET = os.getenv("TARGET_DATASET", "hub-google/audiobook-archive")
TARGET_FOLDER = os.getenv("TARGET_FOLDER", "LongVideo")

# Merge Targets Definition
# Key -> (start_part, end_part)
TARGETS = {
    "1-2": (1, 2),
    "1-4": (1, 4),
    "1-8": (1, 8),
    "1-12": (1, 12),
    "1-23": (1, 23),
}

def format_video_name(start_part: int, end_part: int, duration_seconds: float) -> str:
    """
    Format output video filename as: 第{start}-{end}部_{hours}小時.mp4
    Hours are rounded to the nearest integer.
    """
    hours = round(duration_seconds / 3600)
    return f"第{start_part}-{end_part}部_{hours}小時.mp4"
