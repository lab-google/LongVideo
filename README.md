# LongVideo - YouTube 超長時長影片極限測試

[![Merge & Upload Long Videos](https://github.com/lab-google/LongVideo/actions/workflows/merge_long_videos.yml/badge.svg)](https://github.com/lab-google/LongVideo/actions/workflows/merge_long_videos.yml)

本專案用於驗證 YouTube 能否上傳超過 12 小時的超長影片。以《大主宰》有聲小說（共 23 部、約 243.31 小時、14.59 GB）為素材，透過 GitHub Actions 雲端流水線無損合成 5 個不同時長階梯之影片，並自動發布至 Hugging Face 公開 Dataset。

---

## 🎯 測試階梯與產物列表

| 階梯 | 合併範圍 | 來源部數 | 實際時長 | 產出檔名 | 預估容量 | Hugging Face 下載 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | 第 1-2 部 | Part 01 ~ 02 | ~22 小時 | `第1-2部_22小時.mp4` | ~1.34 GB | [下載連結](https://huggingface.co/datasets/lab-google/LongVideo) |
| **2** | 第 1-4 部 | Part 01 ~ 04 | ~44 小時 | `第1-4部_44小時.mp4` | ~2.68 GB | [下載連結](https://huggingface.co/datasets/lab-google/LongVideo) |
| **3** | 第 1-8 部 | Part 01 ~ 08 | ~88 小時 | `第1-8部_88小時.mp4` | ~5.38 GB | [下載連結](https://huggingface.co/datasets/lab-google/LongVideo) |
| **4** | 第 1-12 部 | Part 01 ~ 12 | ~131 小時 | `第1-12部_131小時.mp4` | ~8.07 GB | [下載連結](https://huggingface.co/datasets/lab-google/LongVideo) |
| **5** | 第 1-最後一部 | Part 01 ~ 23 | ~243 小時 | `第1-23部_243小時.mp4` | ~14.59 GB | [下載連結](https://huggingface.co/datasets/lab-google/LongVideo) |

---

## 🚀 快速開始

### 1. 本地執行

```bash
# 安裝相依套件
pip install -r requirements.txt

# 設定 .env (參考 .env.example)
cp .env.example .env

# 合成指定階梯 (例如 1-2)
python -m src.main --target 1-2

# 僅本地合成不發布 (Dry Run)
python -m src.main --target 1-2 --skip-upload

# 批次合成全部 5 個階梯
python -m src.main --target all
```

### 2. GitHub Actions 雲端自動化執行

1. 前往 GitHub Actions 頁面：[Actions -> Merge & Upload Long Videos](https://github.com/lab-google/LongVideo/actions/workflows/merge_long_videos.yml)
2. 點選 **Run workflow**。
3. 選擇要合成的階梯目標（`1-2`、`1-4`、`1-8`、`1-12`、`1-23` 或 `all`）。
4. 點選綠色按鈕執行，完成後影片將自動上傳至 [lab-google/LongVideo](https://huggingface.co/datasets/lab-google/LongVideo)。

---

## 🛡️ 資安與隱私防護

- 本專案設置嚴格的 `.gitignore`，任何 API Key、Token、密碼及暫存媒體檔案均不會提交至 Git。
- 雲端流水線透過 GitHub Actions Repository Secrets (`HF_TOKEN`) 進行驗證。
