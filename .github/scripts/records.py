#!/usr/bin/env python3
"""起動の記録・実行記録・停止記録を records ブランチの作業場所に書く（.github/workflows/agents.yml から呼ぶ）

  python3 records.py start --records DIR --run-id ID --event NAME
      起動の始まりを wakes/〈日本時間の日付〉.jsonl に1行書く。上限の数えにも使う
  python3 records.py count --records DIR
      今日（日本時間）起こした回数を出す
  python3 records.py last-round-start --records DIR
      前の起動の最後の往復が始まった時刻（UTC）を出す。なければ何も出さない
  python3 records.py end --records DIR --run-id ID --event NAME --start EPOCH --exit CODE
                        --parent FILE --transcripts DIR --guard-diff FILE
                        [--rounds N --last-round-start TIME]
      親セッションと各エージェントの実行記録を runs/ID/ に、止めた操作を guard/ID.jsonl に、
      起動の終わりを wakes/ に書く

公開リポジトリに残すので、残す前に確かめる（README「記録」）。
- トークンの値・トークンの形をした文字列が、どこかにあれば、実行記録は残さない。
  残さなかった理由と範囲（この起動の実行記録すべて、見つかった場所）だけを wakes/ に書く
- 個人情報らしき文字列は、伏せてから残す（Issue #31）。見分け方は guard.py と同じ（find_personal_info）。
  エージェントが書いた文だけでなく、読んだものや道具の結果も含め、残す行の文字列をすべて伏せる。
  伏せる前の文字列は、records ブランチにも Actions のログにも出さない。伏せた種類と件数を wakes/ に書く。
  伏せたあとに、まだ見つかるとき（伏せ方の誤り）は、その起動の実行記録は残さない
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


def last_round_start(records):
    """前の起動の最後の往復が始まった時刻。今日と昨日（日本時間）の wakes/ の、最後の終わりの行から読む。"""
    d = os.path.join(records, "wakes")
    days = [(datetime.now(JST) - timedelta(days=i)).strftime("%Y-%m-%d") for i in (0, 1)]
    for day in days:
        path = os.path.join(d, day + ".jsonl")
        if not os.path.exists(path):
            continue
        last = None
        for line in open(path, encoding="utf-8"):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("phase") == "end" and rec.get("last_round_start"):
                last = rec["last_round_start"]
        if last:
            return last
    return ""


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


MASK = "〔伏せた：{}〕"


def mask_text(text, guard, counts):
    """個人情報らしき文字列を〔伏せた：種類〕に置きかえる。counts に種類ごとの件数を足す。"""
    found = sorted(guard.find_personal_info(text))
    if not found:
        return text
    # 重なるもの（メールアドレスの中の12桁など）は、ひとつにまとめて先に見つかった種類で伏せる
    spans = []
    for start, stop, kind, _ in found:
        if spans and start < spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], stop)
            continue
        spans.append([start, stop, kind])
    out, pos = [], 0
    for start, stop, kind in spans:
        out.append(text[pos:start])
        out.append(MASK.format(kind))
        counts[kind] = counts.get(kind, 0) + 1
        pos = stop
    out.append(text[pos:])
    return "".join(out)


def mask_value(v, guard, counts):
    """行の中の文字列を、入れ子までたどってすべて伏せる（キーの名前は変えない）。"""
    if isinstance(v, str):
        return mask_text(v, guard, counts)
    if isinstance(v, list):
        return [mask_value(x, guard, counts) for x in v]
    if isinstance(v, dict):
        return {k: mask_value(x, guard, counts) for k, x in v.items()}
    return v


def leftover(rows, guard):
    """伏せたあとの行に、まだ個人情報らしき文字列があるか（あれば最初の種類）。"""
    for r in rows:
        for text in strings(r):
            found = guard.find_personal_info(text)
            if found:
                return found[0][2]
    return None


def strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            yield from strings(x)
    elif isinstance(v, dict):
        for x in v.values():
            yield from strings(x)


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


def collect_errors(parent, stderr, secrets, guard):
    """Claude Code が出したエラーの文（利用上限・認証の失敗など）を、重ならないように集める。
    親セッションの実行記録の、is_error の結果と、error の付いた発言（rate_limit など）と、標準エラーの最後を見る。
    トークンの値やトークンの形をした文字列を含むものは、中身を残さない。個人情報らしき文字列は伏せる。"""
    found = {}

    def add(kind, status, text):
        text = (text or "").strip().replace("\n", " ")[:300]
        if not text:
            return
        if any(s in text for s in secrets) or SECRET_SHAPES.search(text):
            text = "（トークンらしき文字列を含むので、中身は残さない）"
        text = mask_text(text, guard, {})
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
    errors = collect_errors(a.parent, a.stderr, secrets, guard)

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

    kept, reason, masked = {}, None, {}
    for name, path in sources:
        raw = open(path, encoding="utf-8", errors="replace").read()
        if any(s in raw for s in secrets) or SECRET_SHAPES.search(raw):
            reason = "トークンの値かトークンの形をした文字列があった（範囲：この起動の実行記録すべて。見つかった場所：" + name + "）"
            break
        counts = {}
        rows = [mask_value(r, guard, counts) for r in (keep_line(d) for d in read_jsonl(path)) if r is not None]
        left = leftover(rows, guard)
        if left:
            reason = "伏せたあとにも個人情報らしき文字列（" + left + "）が残った（範囲：この起動の実行記録すべて。見つかった場所：" + name + "）"
            break
        if counts:
            masked[name] = counts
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
        "rounds": int(getattr(a, "rounds", "")) if str(getattr(a, "rounds", "")).isdigit() else None,
        "last_round_start": getattr(a, "last_round_start", "") or None,
        "transcripts": "残した" if reason is None else "残さなかった：" + reason,
        # 伏せた箇所：{ファイル: {種類: 件数}}。伏せる前の文字列は書かない
        "masked": masked if reason is None else {},
        "guard_stops": len(stops),
        "errors": errors,
    })
    total = sum(n for c in masked.values() for n in c.values()) if reason is None else 0
    print(f"実行記録：{'残した' if reason is None else '残さなかった（' + reason + '）'}　伏せた箇所：{total}件　止めた操作：{len(stops)}件")
    for e in errors:
        # GitHub Actions の画面にも出す
        print(f"::warning::Claude Code のエラー（{e['kind']}{'・' + str(e['status']) if e['status'] else ''}、{e['count']}回）：{e['text']}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=["start", "count", "end", "last-round-start"])
    p.add_argument("--records", required=True)
    p.add_argument("--run-id", default="")
    p.add_argument("--event", default="")
    p.add_argument("--start", default="")
    p.add_argument("--exit", default="")
    p.add_argument("--parent", default="")
    p.add_argument("--transcripts", default="")
    p.add_argument("--guard-diff", default="")
    p.add_argument("--stderr", default="")
    p.add_argument("--rounds", default="")
    p.add_argument("--last-round-start", default="")
    a = p.parse_args()
    if a.phase == "count":
        print(count(a.records))
    elif a.phase == "last-round-start":
        print(last_round_start(a.records))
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
