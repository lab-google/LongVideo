import os
import logging
from pathlib import Path
from typing import Optional
from huggingface_hub import HfApi, create_repo
from src.config import HF_TOKEN, TARGET_DATASET, TARGET_FOLDER

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger("uploader")

class HuggingFaceUploader:
    def __init__(self, token: Optional[str] = None, target_dataset: Optional[str] = None, target_folder: Optional[str] = None):
        self.token = token or HF_TOKEN
        if not self.token:
            raise ValueError("HF_TOKEN is missing or empty!")
        self.target_dataset = target_dataset or TARGET_DATASET
        self.target_folder = target_folder or TARGET_FOLDER
        self.api = HfApi(token=self.token)

    def ensure_target_repo(self) -> None:
        """
        Ensure the target public dataset exists on Hugging Face.
        """
        try:
            logger.info(f"Checking if dataset '{self.target_dataset}' exists...")
            self.api.repo_info(repo_id=self.target_dataset, repo_type="dataset")
            logger.info(f"Dataset '{self.target_dataset}' is accessible.")
        except Exception as e:
            logger.info(f"Dataset '{self.target_dataset}' not found or error: {e}. Attempting to create new public dataset...")
            try:
                create_repo(
                    repo_id=self.target_dataset,
                    repo_type="dataset",
                    private=False,
                    token=self.token,
                    exist_ok=True
                )
                logger.info(f"Created public dataset '{self.target_dataset}' successfully.")
            except Exception as create_err:
                logger.warning(f"Could not create repo '{self.target_dataset}': {create_err}")

    def upload_merged_video(self, video_path: Path) -> str:
        """
        Upload merged MP4 video and its metadata JSON to Hugging Face dataset.
        Returns the Hugging Face URL.
        """
        self.ensure_target_repo()
        
        filename = video_path.name
        folder = self.target_folder.strip("/")
        path_in_repo = f"{folder}/{filename}" if folder else filename
        
        logger.info(f"Uploading {video_path} ({video_path.stat().st_size / (1024*1024):.1f} MB) to {self.target_dataset} -> {path_in_repo}...")
        
        self.api.upload_file(
            path_or_fileobj=str(video_path),
            path_in_repo=path_in_repo,
            repo_id=self.target_dataset,
            repo_type="dataset",
            commit_message=f"Upload merged video: {filename}"
        )
        
        # Upload json metadata if present
        json_path = video_path.with_suffix(".json")
        if json_path.exists():
            json_path_in_repo = f"{folder}/{json_path.name}" if folder else json_path.name
            logger.info(f"Uploading metadata {json_path.name}...")
            self.api.upload_file(
                path_or_fileobj=str(json_path),
                path_in_repo=json_path_in_repo,
                repo_id=self.target_dataset,
                repo_type="dataset",
                commit_message=f"Upload metadata: {json_path.name}"
            )

        hf_url = f"https://huggingface.co/datasets/{self.target_dataset}/tree/main/{folder}"
        logger.info(f"Upload complete: {hf_url}")
        return hf_url
