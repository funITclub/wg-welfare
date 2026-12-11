#!/usr/bin/env python3
"""起動の記録・実行記録・停止記録を records ブランチの作業場所に書く（.github/workflows/agents.yml から呼ぶ）

  python3 records.py start --records DIR --run-id ID --event NAME
      起動の始まりを wakes/〈日本時間の日付〉.jsonl に1行書く。上限の数えにも使う
  python3 records.py count --records DIR
      今日（日本時間）起こした回数を出す
  python3 records.py end --records DIR --run-id ID --event NAME --start EPOCH --exit CODE
                        --parent FILE --transcripts DIR --guard-diff FILE
      親セッションと各エージェントの実行記録を runs/ID/ に、止めた操作を guard/ID.jsonl に、
      起動の終わりを wakes/ に書く

公開リポジトリに残すので、残す前に確かめる（README「記録」）。
- トークンの値・トークンの形をした文字列が、どこかにあれば、実行記録は残さない
- エージェントが書いた文（発言と道具への入力）に個人情報らしき文字列があれば、実行記録は残さない
  （見分け方は guard.py と同じ。読んだファイルの中身は見ない）
どちらのときも、残さなかったことだけを wakes/ に書く。
エージェントの動き方は何も決めない。仕組みが記録を残すだけである。
"""
import argparse
import importlib.util
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
SECRET_ENVS = ("AGENTS_GH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
SECRET_SHAPES = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|sk-ant-[A-Za-z0-9_\-]{20,}")
# 実行記録のうち、残すもの（発言・道具への入力・道具の結果）。システムへの指示文や要求の写しは残さない
KEEP_TYPES = {"user", "assistant", "result"}
KEEP_SYSTEM = {"init", "task_started", "task_updated", "task_notification"}


def load_guard():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "..", "..", ".claude", "hooks", "guard.py")
    spec = importlib.util.spec_from_file_location("guard", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def today():
    return datetime.now(JST).strftime("%Y-%m-%d")


def wakes_file(records):
    d = os.path.join(records, "wakes")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, today() + ".jsonl")


def append(path, rec):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def count(records):
    path = wakes_file(records)
    if not os.path.exists(path):
        return 0
    n = 0
    for line in open(path, encoding="utf-8"):
        try:
            n += json.loads(line).get("phase") == "start"
        except json.JSONDecodeError:
            pass
    return n


def keep_line(d):
    """1行の記録を、残す形に絞る。残さないものは None。"""
    t = d.get("type")
    if t == "system":
        return d if d.get("subtype") in KEEP_SYSTEM else None
    if t not in KEEP_TYPES:
        return None
    msg = d.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), list):
        content = [c for c in msg["content"] if not (isinstance(c, dict) and c.get("type") in ("thinking", "redacted_thinking"))]
        if not content:
            return None
        d = dict(d, message=dict(msg, content=content))
    return d


def written_by_agent(d):
    """エージェントが書いた文（発言と道具への入力）。"""
    out = []
    msg = d.get("message")
    if d.get("type") != "assistant" or not isinstance(msg, dict):
        return out
    for c in msg.get("content") or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text":
            out.append(c.get("text", ""))
        elif c.get("type") == "tool_use":
            # ファイルのパスは個人情報ではないので見ない（一時フォルダの数字を取り違えないため）
            inp = {k: v for k, v in (c.get("input") or {}).items() if k not in ("file_path", "path", "notebook_path", "cwd")}
            out.append(json.dumps(inp, ensure_ascii=False))
    return out


def read_jsonl(path):
    rows = []
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return rows


def collect_errors(parent, stderr, secrets):
    """Claude Code が出したエラーの文（利用上限・認証の失敗など）を、重ならないように集める。
    親セッションの実行記録の、is_error の結果と、error の付いた発言（rate_limit など）と、標準エラーの最後を見る。
    トークンの値やトークンの形をした文字列を含むものは、中身を残さない。"""
    found = {}

    def add(kind, status, text):
        text = (text or "").strip().replace("\n", " ")[:300]
        if not text:
            return
        if any(s in text for s in secrets) or SECRET_SHAPES.search(text):
            text = "（トークンらしき文字列を含むので、中身は残さない）"
        key = (kind, status, text)
        found[key] = found.get(key, 0) + 1

    if parent and os.path.exists(parent):
        for d in read_jsonl(parent):
            if d.get("type") == "result" and d.get("is_error"):
                add("結果", d.get("api_error_status"), d.get("result"))
            elif d.get("type") == "assistant" and d.get("error"):
                texts = [c.get("text", "") for c in (d.get("message") or {}).get("content") or [] if isinstance(c, dict)]
                add(d.get("error"), None, " ".join(texts))
    if stderr and os.path.exists(stderr):
        lines = [l.strip() for l in open(stderr, encoding="utf-8", errors="replace") if l.strip()]
        if lines:
            add("標準エラー", None, " / ".join(lines[-5:]))
    return [{"kind": k, "status": st, "text": t, "count": n} for (k, st, t), n in found.items()]


def end(a):
    guard = load_guard()
    secrets = [os.environ[k] for k in SECRET_ENVS if len(os.environ.get(k, "")) >= 8]
    errors = collect_errors(a.parent, a.stderr, secrets)

    # 集める：親セッション（stream-json）と、Claude Code が手元に残した実行記録（各エージェントを含む）
    sources = []
    if a.parent and os.path.exists(a.parent):
        sources.append(("parent.jsonl", a.parent))
    if a.transcripts and os.path.isdir(a.transcripts):
        for root, _, files in os.walk(a.transcripts):
            for fn in sorted(files):
                if fn.endswith(".jsonl"):
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, a.transcripts).replace(os.sep, "/")
                    sources.append(("transcripts/" + rel, full))

    kept, reason = {}, None
    for name, path in sources:
        raw = open(path, encoding="utf-8", errors="replace").read()
        if any(s in raw for s in secrets) or SECRET_SHAPES.search(raw):
            reason = "トークンの値かトークンの形をした文字列があった"
            break
        rows = [r for r in (keep_line(d) for d in read_jsonl(path)) if r is not None]
        for r in rows:
            for text in written_by_agent(r):
                try:
                    guard.check_personal_info(text)
                except guard.Stop as stop:
                    reason = "エージェントが書いた文に個人情報らしき文字列があった（" + stop.reason + "）"
                    break
            if reason:
                break
        if reason:
            break
        kept[name] = rows

    run_dir = os.path.join(a.records, "runs", a.run_id)
    if reason is None:
        for name, rows in kept.items():
            out = os.path.join(run_dir, name)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")

    # 止めた操作（guard.py が docs/records/guard-log.jsonl に追記した行）
    stops = []
    if a.guard_diff and os.path.exists(a.guard_diff):
        for line in open(a.guard_diff, encoding="utf-8"):
            line = line.strip()
            if line.startswith("{"):
                stops.append(line)
    if stops:
        gdir = os.path.join(a.records, "guard")
        os.makedirs(gdir, exist_ok=True)
        with open(os.path.join(gdir, a.run_id + ".jsonl"), "w", encoding="utf-8") as f:
            f.write("\n".join(stops) + "\n")

    now = datetime.now(JST)
    append(wakes_file(a.records), {
        "phase": "end",
        "time": now.isoformat(timespec="seconds"),
        "run_id": a.run_id,
        "event": a.event,
        "minutes": round((now.timestamp() - float(a.start)) / 60, 1) if a.start else None,
        "exit": a.exit,
        "transcripts": "残した" if reason is None else "残さなかった：" + reason,
        "guard_stops": len(stops),
        "errors": errors,
    })
    print(f"実行記録：{'残した' if reason is None else '残さなかった（' + reason + '）'}　止めた操作：{len(stops)}件")
    for e in errors:
        # GitHub Actions の画面にも出す
        print(f"::warning::Claude Code のエラー（{e['kind']}{'・' + str(e['status']) if e['status'] else ''}、{e['count']}回）：{e['text']}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=["start", "count", "end"])
    p.add_argument("--records", required=True)
    p.add_argument("--run-id", default="")
    p.add_argument("--event", default="")
    p.add_argument("--start", default="")
    p.add_argument("--exit", default="")
    p.add_argument("--parent", default="")
    p.add_argument("--transcripts", default="")
    p.add_argument("--guard-diff", default="")
    p.add_argument("--stderr", default="")
    a = p.parse_args()
    if a.phase == "count":
        print(count(a.records))
    elif a.phase == "start":
        append(wakes_file(a.records), {
            "phase": "start",
            "time": datetime.now(JST).isoformat(timespec="seconds"),
            "run_id": a.run_id,
            "event": a.event,
        })
    else:
        end(a)


if __name__ == "__main__":
    sys.exit(main())
