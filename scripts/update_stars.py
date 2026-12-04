"""抓取 GitHub 使用者按星的 repo，產生 README.md 清單。

環境變數：
  GH_USER   要抓星星的 GitHub 帳號（預設用 GITHUB_REPOSITORY_OWNER）
  GH_TOKEN  GitHub token（Actions 內建的 GITHUB_TOKEN 即可，只用來提高 API 次數上限）
  MOCK_FILE 測試用：給一個 JSON 檔，就不連網
"""
import json
import os
import sys
import urllib.error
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


CACHE_FILE = os.environ.get("CACHE_FILE", "descriptions_zh.json")
MODEL = os.environ.get("MODEL", "openai/gpt-4.1-mini")
BATCH = 25


def load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def source_text(repo):
    """拿來產生中文簡述的原始資料：作者簡介＋主題＋語言。"""
    parts = [(repo.get("description") or "").strip()]
    if repo.get("topics"):
        parts.append("topics: " + ", ".join(repo["topics"][:8]))
    if repo.get("language"):
        parts.append("language: " + repo["language"])
    return " | ".join(p for p in parts if p)


class _KeepPost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return urllib.request.Request(newurl, data=req.data, method=req.get_method(),
                                      headers=dict(req.header_items()))


_post_opener = urllib.request.build_opener(_KeepPost)


def ask_model(batch):
    """一次送一批給 GitHub Models，回傳 {full_name: 中文簡述}。"""
    payload = {
        "model": MODEL,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": (
                "你會收到多個 GitHub repo 的名稱與英文資訊。"
                "請為每個 repo 用繁體中文（台灣用語）寫一句 15 到 40 字的功能簡述，"
                "說明它是什麼、能做什麼。專有名詞與技術名稱可保留英文。"
                "資訊不足時依名稱合理推斷，但不要捏造具體數字或功能。"
                '只回傳 JSON 物件，格式：{"owner/repo": "簡述", ...}'
            )},
            {"role": "user", "content": json.dumps(batch, ensure_ascii=False)},
        ],
    }
    req = urllib.request.Request(
        "https://models.github.ai/inference/chat/completions",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {TOKEN}",
                 "Content-Type": "application/json",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "my-stars-updater"},
    )
    try:
        # 用不會自動轉址的 opener：Python 內建的轉址會把 POST 變成 GET、丟掉內容，
        # 結果只拿到一個 "OK"。遇到轉址就自己照原樣再 POST 一次。
        with _post_opener.open(req, timeout=120) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:500]}")
    try:
        content = json.loads(raw)["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError):
        raise RuntimeError(f"API 回應格式不對（status {r.status}, url {r.geturl()}）：{raw[:500]}")
    # 模型有時會用 ```json ... ``` 包起來，或在前後加文字：只取第一個 { 到最後一個 }
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end <= start:
        raise RuntimeError(f"模型沒回 JSON：{content[:500]}")
    return json.loads(content[start:end + 1])


def translate_all(repos, cache):
    """只處理快取裡沒有、或作者改過簡介的 repo。"""
    todo = {}
    for repo in repos:
        name, src = repo["full_name"], source_text(repo)
        hit = cache.get(name)
        if not hit or hit.get("src") != src:
            todo[name] = src or "(no description)"
    if not todo:
        return
    if not TOKEN:
        print("沒有 GH_TOKEN，略過中文簡述")
        return
    names = list(todo)
    for i in range(0, len(names), BATCH):
        chunk = {n: todo[n] for n in names[i:i + BATCH]}
        try:
            result = ask_model(chunk)
        except Exception as e:  # 失敗就先用英文，下次再試
            print(f"產生中文簡述失敗：{e}")
            continue
        for n, zh in result.items():
            if n in chunk and isinstance(zh, str) and zh.strip():
                cache[n] = {"src": chunk[n], "zh": zh.strip()}
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)


def describe(repo, cache):
    hit = cache.get(repo["full_name"])
    if hit and hit.get("src") == source_text(repo):
        return cell(hit["zh"])
    desc = (repo.get("description") or "").strip()
    if desc:
        return cell(desc)
    topics = repo.get("topics") or []
    if topics:
        return "（未提供簡介）主題：" + "、".join(topics[:5])
    return "（作者未提供簡介）"


def build(items, cache):
    taipei = timezone(timedelta(hours=8))
    now = datetime.now(taipei).strftime("%Y-%m-%d %H:%M")
    rows = []
    for i, it in enumerate(items, 1):
        repo = it.get("repo", it)  # star+json 格式包在 repo 裡
        starred = (it.get("starred_at") or "")[:10]
        rows.append(
            f"| {i} | [{cell(repo['full_name'])}]({repo['html_url']}) "
            f"| {describe(repo, cache)} | {cell(repo.get('language') or '—')} "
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
    cache = load_cache()
    translate_all([it.get("repo", it) for it in items], cache)
    content = build(items, cache)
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
