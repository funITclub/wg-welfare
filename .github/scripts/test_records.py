#!/usr/bin/env python3
"""records.py の確認（records.py か guard.py の見分け方を変えたときに人間が流す）

  python3 .github/scripts/test_records.py

一時フォルダに偽の実行記録を作って records.py end を流し、
個人情報らしき文字列が伏せられて残ること、伏せる前の文字列が records のどこにも出ないこと、
トークンらしき文字列があれば残さないことを確かめる。本物の GitHub には触らない。
"""
import importlib.util, json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
R = os.path.join(HERE, "records.py")
spec = importlib.util.spec_from_file_location("records", R)
records = importlib.util.module_from_spec(spec)
spec.loader.exec_module(records)
guard = records.load_guard()

ok = ng = 0


def check(name, cond, detail=""):
    global ok, ng
    if cond:
        ok += 1
        print("OK  " + name)
    else:
        ng += 1
        print("NG  " + name + ("：" + detail if detail else ""))


# 架空の値（実在しない）。伏せる前の文字列として、records のどこにも出てはいけない
EMAIL = "taro.yamada@gmail.com"
PHONE = "03-1234-5678"
MOBILE = "09012345678"
MYNUMBER = "123456789012"
SECRET_VALUE = "dummy-secret-value-for-test"


def run(lines, extra_files=None, env_secret=False):
    tmp = tempfile.mkdtemp(prefix="recordstest-")
    rec = os.path.join(tmp, "records")
    tr = os.path.join(tmp, "projects", "p")
    os.makedirs(rec); os.makedirs(tr)
    parent = os.path.join(tmp, "parent.jsonl")
    with open(parent, "w", encoding="utf-8") as f:
        for d in lines:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
    for fn, rows in (extra_files or {}).items():
        with open(os.path.join(tr, fn), "w", encoding="utf-8") as f:
            for d in rows:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
    env = {k: v for k, v in os.environ.items() if k not in records.SECRET_ENVS}
    if env_secret:
        env["GH_TOKEN"] = SECRET_VALUE
    p = subprocess.run([sys.executable, R, "end", "--records", rec, "--run-id", "1", "--event", "test",
                        "--start", "0", "--exit", "0", "--parent", parent,
                        "--transcripts", os.path.join(tmp, "projects")],
                       capture_output=True, text=True, env=env)
    wakes = [json.loads(l) for f in os.listdir(os.path.join(rec, "wakes"))
             for l in open(os.path.join(rec, "wakes", f), encoding="utf-8")]
    everything = ""
    for root, _, files in os.walk(rec):
        for fn in files:
            everything += open(os.path.join(root, fn), encoding="utf-8").read()
    return p, wakes[-1], everything, rec


def assistant(*content):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(content)}}


def tool_result(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": text}]}}


# 1. 発言・道具への入力・道具の結果・入れ子のエージェントの実行記録に個人情報らしき文字列がある → 伏せて残す
lines = [
    {"type": "system", "subtype": "init"},
    assistant({"type": "text", "text": "連絡先は " + EMAIL + " と " + PHONE + " です"}),
    assistant({"type": "tool_use", "name": "Bash", "input": {"command": "echo " + MOBILE}}),
    tool_result("番号 " + MYNUMBER + " を読んだ"),
    assistant({"type": "text", "text": "Co-Authored-By: Claude <noreply@anthropic.com>、架空は hanako@example.com"}),
]
sub = [assistant({"type": "tool_use", "name": "Write", "input": {"file_path": "/w/a.md", "content": "宛先 " + EMAIL}})]
p, wake, everything, rec = run(lines, {"agent-x.jsonl": sub})
check("伏せて残す：終わりが 0", p.returncode == 0, p.stderr)
check("伏せて残す：実行記録を残した", wake["transcripts"] == "残した", wake["transcripts"])
check("伏せて残す：runs/ に親と各エージェントの記録がある",
      os.path.exists(os.path.join(rec, "runs", "1", "parent.jsonl"))
      and os.path.exists(os.path.join(rec, "runs", "1", "transcripts", "p", "agent-x.jsonl")))
for name, v in [("メール", EMAIL), ("電話", PHONE), ("携帯", MOBILE), ("12桁", MYNUMBER)]:
    check("伏せて残す：伏せる前の" + name + "が records のどこにもない", v not in everything)
    check("伏せて残す：伏せる前の" + name + "が Actions のログ（標準出力）にない", v not in p.stdout + p.stderr)
check("伏せて残す：〔伏せた：種類〕が入っている", "〔伏せた：メールアドレス〕" in everything and "〔伏せた：12桁の数字〕" in everything)
check("伏せて残す：noreply と example.com は伏せない", "noreply@anthropic.com" in everything and "hanako@example.com" in everything)
check("伏せて残す：wakes/ に種類と件数",
      wake["masked"].get("parent.jsonl") == {"メールアドレス": 1, "電話番号": 1, "携帯電話の番号": 1, "12桁の数字": 1}
      and wake["masked"].get("transcripts/p/agent-x.jsonl") == {"メールアドレス": 1}, json.dumps(wake["masked"], ensure_ascii=False))
check("伏せて残す：ログに伏せた件数", "伏せた箇所：5件" in p.stdout, p.stdout)

# 2. 何もないとき → そのまま残し、masked は空
p, wake, everything, _ = run([assistant({"type": "text", "text": "【jissou】作業を終えた"})])
check("何もない：残した", wake["transcripts"] == "残した" and wake["masked"] == {}, json.dumps(wake, ensure_ascii=False))
check("何もない：本文はそのまま", "【jissou】作業を終えた" in everything)

# 3. トークンの値がある → 残さない。理由と範囲を wakes/ に書き、値は出さない
p, wake, everything, rec = run([assistant({"type": "text", "text": "x " + SECRET_VALUE})], env_secret=True)
check("トークン：残さなかった", wake["transcripts"].startswith("残さなかった：トークン"), wake["transcripts"])
check("トークン：範囲と場所を書く", "範囲：この起動の実行記録すべて" in wake["transcripts"] and "parent.jsonl" in wake["transcripts"])
check("トークン：runs/ がない", not os.path.exists(os.path.join(rec, "runs")))
check("トークン：値がどこにもない", SECRET_VALUE not in everything and SECRET_VALUE not in p.stdout)

# 4. トークンの形をした文字列 → 残さない
p, wake, _, _ = run([tool_result("ghp_" + "a" * 36)])
check("トークンの形：残さなかった", wake["transcripts"].startswith("残さなかった：トークン"), wake["transcripts"])

# 5. mask_text の細かいところ
c = {}
check("重なり：メールの中の12桁はひとつにまとめる",
      records.mask_text("a" + MYNUMBER + "@gmail.com です", guard, c) == "〔伏せた：メールアドレス〕 です"
      and c == {"メールアドレス": 1}, json.dumps(c, ensure_ascii=False))
c = {}
out = records.mask_text(EMAIL + " / " + EMAIL, guard, c)
check("同じものが2つ：2件と数える", c == {"メールアドレス": 2} and EMAIL not in out, json.dumps(c, ensure_ascii=False))
check("伏せたあとは見つからない", guard.find_personal_info(out) == [])
check("架空の 000-0000-0000 は伏せない", records.mask_text("000-0000-0000", guard, {}) == "000-0000-0000")

# 6. 伏せたあとにも残るとき（伏せ方の誤り）→ 残さない
orig = records.mask_value
records.mask_value = lambda v, g, counts: v
try:
    tmp = tempfile.mkdtemp(prefix="recordstest-")
    parent = os.path.join(tmp, "parent.jsonl")
    with open(parent, "w", encoding="utf-8") as f:
        f.write(json.dumps(assistant({"type": "text", "text": EMAIL}), ensure_ascii=False) + "\n")
    a = type("A", (), dict(records=os.path.join(tmp, "rec"), run_id="1", event="t", start="0", exit="0",
                           parent=parent, transcripts="", guard_diff="", stderr=""))()
    import contextlib, io
    with contextlib.redirect_stdout(io.StringIO()):
        records.end(a)
    wake = [json.loads(l) for l in open(records.wakes_file(a.records), encoding="utf-8")][-1]
    check("伏せ方の誤り：残さなかった", wake["transcripts"].startswith("残さなかった：伏せたあとにも"), wake["transcripts"])
    check("伏せ方の誤り：runs/ がない", not os.path.exists(os.path.join(a.records, "runs")))
finally:
    records.mask_value = orig

# 7. 往復の記録と、前の起動の最後の往復の時刻（第6条5）
tmp = tempfile.mkdtemp(prefix="recordstest-")
rec = os.path.join(tmp, "rec")
os.makedirs(rec)
out = subprocess.run([sys.executable, R, "last-round-start", "--records", rec], capture_output=True, text=True)
check("往復：記録がないときは何も出さない", out.stdout.strip() == "", out.stdout)
parent = os.path.join(tmp, "parent.jsonl")
with open(parent, "w", encoding="utf-8") as f:
    f.write(json.dumps(assistant({"type": "text", "text": "【jissou】作業を終えた"}), ensure_ascii=False) + "\n")
for run_id, rounds, start in (("1", "2", "2026-12-16T06:10:00Z"), ("2", "3", "2026-12-16T07:20:00Z")):
    subprocess.run([sys.executable, R, "end", "--records", rec, "--run-id", run_id, "--event", "t", "--start", "0",
                    "--exit", "0", "--parent", parent, "--rounds", rounds, "--last-round-start", start],
                   capture_output=True, text=True, check=True)
wake = [json.loads(l) for l in open(records.wakes_file(rec), encoding="utf-8")][-1]
check("往復：wakes/ に往復の回数と最後の往復の時刻", wake["rounds"] == 3 and wake["last_round_start"] == "2026-12-16T07:20:00Z",
      json.dumps(wake, ensure_ascii=False))
out = subprocess.run([sys.executable, R, "last-round-start", "--records", rec], capture_output=True, text=True)
check("往復：最後の起動の、最後の往復の時刻を出す", out.stdout.strip() == "2026-12-16T07:20:00Z", out.stdout)

# 8. moved.py：Issue・PR・コメント・レビューのどれかが動いたか（偽の gh で）
M = os.path.join(HERE, "moved.py")
bindir = tempfile.mkdtemp(prefix="recordstest-gh-")
with open(os.path.join(bindir, "gh"), "w") as f:
    f.write("""#!/bin/bash
case "$2" in
  *"/issues?"*) echo "$ISSUES";;
  *"/issues/comments?"*) echo "$COMMENTS";;
  *"/pulls/comments?"*) echo '[]';;
  *"/pulls?state=open"*) echo '[{"number": 7}]';;
  *"/pulls/7/reviews"*) echo "$REVIEWS";;
  *) exit 1;;
esac
""")
os.chmod(os.path.join(bindir, "gh"), 0o755)


def moved(**kw):
    env = dict(os.environ, PATH=bindir + ":" + os.environ["PATH"], ISSUES="[]", COMMENTS="[]", REVIEWS="[]")
    env.update(kw)
    out = subprocess.run([sys.executable, M, "--repo", "o/r", "--since", "2026-12-16T06:53:26Z"],
                         capture_output=True, text=True, env=env)
    return out.stdout.strip()


check("moved：何も動いていなければ 0", moved() == "0")
check("moved：PRへのコメントだけでも数える（issues?since= が拾わない場合）", moved(COMMENTS='[{"id": 1}, {"id": 2}]') == "2")
check("moved：あとのレビューは数え、前のレビューは数えない",
      moved(REVIEWS='[{"submitted_at": "2026-12-16T06:53:40Z"}, {"submitted_at": "2026-12-16T06:50:00Z"}]') == "1")
check("moved：確かめられないときは 1（往復を止めない）", moved(ISSUES="not json") == "1")

print(f"{ok + ng}件中 {ok}件が想定どおり")
sys.exit(1 if ng else 0)
