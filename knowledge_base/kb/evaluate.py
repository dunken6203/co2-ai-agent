"""標準問答測試：讀 CSV，算出「找對文件」與「答對」的比例。

CSV 欄位：question、expected_title（應引用的文件名稱）、expected_keywords（答案必須出現的字，用 | 分隔）
資料裡本來就沒有答案的題目，expected_title 填「無」，答「找不到」才算對。
關鍵字比對只是初步評分，正式過關前仍要人工看過答案。
"""

import csv
from pathlib import Path

from .answer import ask
from .config import Settings

REQUIRED = {"question", "expected_title", "expected_keywords"}


def normalize(text: str) -> str:
    return "".join(text.lower().split()).replace(",", "")


def grade(row: dict, result: dict) -> tuple[bool, bool]:
    """回傳 (找對文件, 答對)。"""
    title = row["expected_title"].strip()
    if title == "無":
        correct = result["status"] == "not_found"
        return correct, correct
    found = any(s["title"] == title for s in result["sources"])
    keywords = [k for k in row["expected_keywords"].split("|") if k.strip()]
    text = normalize(result["answer"])
    return found, result["status"] == "ok" and found and all(normalize(k) in text for k in keywords)


def evaluate(settings: Settings, user, questions: Path, engine: str, output: Path) -> dict:
    with questions.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows or not REQUIRED <= rows[0].keys():
        raise ValueError(f"CSV 需要這些欄位：{'、'.join(sorted(REQUIRED))}")
    if engine == "search":   # 只搜尋不會判斷「沒有答案」，這類題目不計分
        rows = [r for r in rows if r["expected_title"].strip() != "無"]
        if not rows:
            raise ValueError("沒有可以用「只搜尋」評分的題目")
    found_count = correct_count = 0
    with output.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["question", "found", "correct", "status", "answer", "sources", "notice"])
        for row in rows:
            result = ask(settings, user, row["question"], engine)
            found, correct = grade(row, result)
            found_count += found
            correct_count += correct
            sources = "；".join(f"{s['title']} {s['locator']}" for s in result["sources"])
            writer.writerow([row["question"], int(found), int(correct), result["status"], result["answer"],
                             sources, result["notice"]])
    return {"total": len(rows), "found": found_count, "correct": correct_count}
