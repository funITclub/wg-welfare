#!/usr/bin/env python3
"""ある時刻のあとに、Issue・PR・コメント・レビューが動いたか（.github/workflows/agents.yml から呼ぶ）

  python3 moved.py --repo OWNER/NAME --since 2026-12-16T06:53:26Z

動いたものの件数を出す（0 なら動いていない）。確かめられなかったときは 1 を出す（止まるより続ける）。

GitHub の issues?since= は、PRへのコメントで updated_at が変わっても絞り込みに出てこないことがある
（2026-12-16、#46 で確かめた）。そのため、次のものを別々に聞いて足す。
- 新しく立った・動いたIssueとPR（issues?since=）
- IssueとPRへのコメント（issues/comments?since=）
- PRの行へのコメント（pulls/comments?since=）
- 開いているPRのレビュー（pulls/N/reviews の submitted_at）
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime


def gh(path):
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return json.loads(out.stdout or "[]")


def when(text):
    try:
        return datetime.fromisoformat((text or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def moved(repo, since):
    start = when(since)
    if start is None:
        raise ValueError("since を読めない：" + since)
    n = 0
    n += len(gh(f"repos/{repo}/issues?state=all&since={since}&per_page=100"))
    n += len(gh(f"repos/{repo}/issues/comments?since={since}&per_page=100"))
    n += len(gh(f"repos/{repo}/pulls/comments?since={since}&per_page=100"))
    for pr in gh(f"repos/{repo}/pulls?state=open&per_page=100"):
        for r in gh(f"repos/{repo}/pulls/{pr['number']}/reviews?per_page=100"):
            t = when(r.get("submitted_at"))
            if t and t >= start:
                n += 1
    return n


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--repo", required=True)
    p.add_argument("--since", required=True)
    a = p.parse_args()
    try:
        print(moved(a.repo, a.since))
    except Exception as e:  # 確かめられないときは、動いたものとして扱う（往復を止めない）
        print(f"::warning::動いたかを確かめられなかった（{e}）。動いたものとして扱う", file=sys.stderr)
        print(1)


if __name__ == "__main__":
    main()
