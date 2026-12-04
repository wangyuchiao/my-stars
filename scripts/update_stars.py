"""抓取 GitHub 使用者按星的 repo，產生 README.md 清單。

環境變數：
  GH_USER   要抓星星的 GitHub 帳號（預設用 GITHUB_REPOSITORY_OWNER）
  GH_TOKEN  GitHub token（Actions 內建的 GITHUB_TOKEN 即可，只用來提高 API 次數上限）
  MOCK_FILE 測試用：給一個 JSON 檔，就不連網
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

USER = os.environ.get("GH_USER") or os.environ.get("GITHUB_REPOSITORY_OWNER", "")
TOKEN = os.environ.get("GH_TOKEN", "")
OUT = os.environ.get("OUT_FILE", "README.md")


def fetch_stars():
    if os.environ.get("MOCK_FILE"):
        with open(os.environ["MOCK_FILE"], encoding="utf-8") as f:
            return json.load(f)
    items, page = [], 1
    while True:
        url = f"https://api.github.com/users/{USER}/starred?per_page=100&page={page}"
        req = urllib.request.Request(url, headers={
            # star+json 會多給 starred_at（按星時間）
            "Accept": "application/vnd.github.star+json",
            "User-Agent": "my-stars-updater",
            **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}),
        })
        with urllib.request.urlopen(req) as r:
            batch = json.load(r)
        if not batch:
            break
        items.extend(batch)
        page += 1
    return items


def cell(text):
    """表格儲存格內不能有換行或直線符號。"""
    return " ".join(str(text).split()).replace("|", "\\|")


def describe(repo):
    desc = (repo.get("description") or "").strip()
    if desc:
        return cell(desc)
    topics = repo.get("topics") or []
    if topics:
        return "（未提供簡介）主題：" + "、".join(topics[:5])
    return "（作者未提供簡介）"


def build(items):
    taipei = timezone(timedelta(hours=8))
    now = datetime.now(taipei).strftime("%Y-%m-%d %H:%M")
    rows = []
    for i, it in enumerate(items, 1):
        repo = it.get("repo", it)  # star+json 格式包在 repo 裡
        starred = (it.get("starred_at") or "")[:10]
        rows.append(
            f"| {i} | [{cell(repo['full_name'])}]({repo['html_url']}) "
            f"| {describe(repo)} | {cell(repo.get('language') or '—')} "
            f"| {repo.get('stargazers_count', 0):,} | {starred} |"
        )
    return "\n".join([
        f"# ⭐ {USER} 按星的專案",
        "",
        f"共 **{len(items)}** 個，依按星時間由新到舊排列。"
        f"此清單由 GitHub Actions 每天自動更新，最後更新：{now}（台北時間）。",
        "",
        "| # | 名稱 | 簡述 | 語言 | 星數 | 按星日期 |",
        "|---:|---|---|---|---:|---|",
        *rows,
        "",
    ])


def main():
    if not USER and not os.environ.get("MOCK_FILE"):
        sys.exit("請設定 GH_USER")
    items = fetch_stars()
    items.sort(key=lambda x: x.get("starred_at") or "", reverse=True)
    content = build(items)
    old = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else ""
    # 只有清單內容改變時才寫檔（忽略更新時間那行），避免每天產生空 commit
    strip = lambda s: "\n".join(l for l in s.splitlines() if "最後更新" not in l)
    if strip(old) == strip(content):
        print("沒有變化")
        return
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"已更新：{len(items)} 個 repo")


if __name__ == "__main__":
    main()
