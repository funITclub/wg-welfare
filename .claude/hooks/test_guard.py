#!/usr/bin/env python3
"""guard.py の確認（導入時と、guard.py を変えたときに人間が流す）

  python3 .claude/hooks/test_guard.py

一時フォルダに git のリポジトリと、Issueを立てた人を答える偽の gh を作り、
想定した操作を guard.py に渡して、止まるべきものが止まり、通るべきものが通るかを確かめる。
本物の GitHub には触らない。
"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
G = os.path.join(HERE, "guard.py")
TMP = tempfile.mkdtemp(prefix="guardtest-")
P = os.path.join(TMP, "proj")
BIN = os.path.join(TMP, "bin")
os.makedirs(P); os.makedirs(BIN)
subprocess.run(["git", "init", "-q", "-b", "main"], cwd=P, check=True)
subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"], cwd=P, check=True)
subprocess.run(["git", "remote", "add", "origin", "https://github.com/o/r.git"], cwd=P, check=True)
with open(os.path.join(P, "ok.md"), "w", encoding="utf-8") as f: f.write("【jissou】本文")
with open(os.path.join(P, "ng.md"), "w", encoding="utf-8") as f: f.write("本文")
P2 = os.path.join(TMP, "proj2")
subprocess.run(["git", "clone", "-q", P, P2], check=True)
subprocess.run(["git", "switch", "-q", "-c", "agent/jissou/x"], cwd=P2, check=True)
# 偽の gh：#1・#5 はメンバー、#2 は外部、#4 はコラボレーター、ほかは確かめられない
# PRのマージ先：#1・#3 は main、#5 は agent/youken/kit、#6 は records、#8〜#17 は develop、番号なしは確かめられない
# develop あてのPRの、タイトル・出した人・コメントとレビュー・コミット（第6条6、v0.7）。テストで動くのは jissou
NAMES = ["chousei", "hantai", "jissou", "kaizen", "kiroku", "riyousha", "seika", "shugo", "test", "youken"]
os.makedirs(os.path.join(P, ".claude", "agents"), exist_ok=True)
for n in NAMES:
    with open(os.path.join(P, ".claude", "agents", n + ".md"), "w", encoding="utf-8") as f: f.write("x")
A = {"login": "agentacct"}
C1 = [{"committedDate": "2026-12-16T01:00:00Z"}]
C2 = [{"committedDate": "2026-12-16T01:00:00Z"}, {"committedDate": "2026-12-16T03:00:00Z"}]
def say(t, body, who=A): return {"createdAt": t, "author": who, "body": body}
def rev(t, body, who=A): return {"submittedAt": t, "author": who, "body": body}
def all9(t, stance="意見なし", skip=(), **override):
    """jissou 以外の9体の立場。seika は賛成。override で個別に変える"""
    out = []
    for n in NAMES:
        if n == "jissou" or n in skip: continue
        st = override.get(n, "賛成" if n == "seika" else stance)
        out.append(say(t, f"【{n}】{st}。理由"))
    return out
T = "2026-12-16T02:00:00Z"
PRS = {
    5:  {"title": "【youken】要件", "author": A, "commits": C1, "comments": all9(T), "reviews": []},
    8:  {"title": "【jissou】実装", "author": A, "commits": C1, "comments": all9(T), "reviews": []},
    9:  {"title": "【jissou】実装", "author": A, "commits": C1, "comments": all9(T, skip=("riyousha",)), "reviews": []},
    10: {"title": "【jissou】実装", "author": A, "commits": C1, "comments": all9(T, hantai="反対"), "reviews": []},
    11: {"title": "【jissou】実装", "author": A, "commits": C1,
         "comments": all9(T, hantai="反対") + [say("2026-12-16T02:30:00Z", "【hantai】意見なし。直ったので取り下げる")],
         "reviews": [rev("2026-12-16T02:10:00Z", "【seika】 賛成")]},
    12: {"title": "【jissou】実装", "author": A, "commits": C1,
         "comments": all9(T, skip=("seika",)) + [say(T, "【jissou】賛成"), say(T, "【seika】賛成", {"login": "outsider"})], "reviews": []},
    13: {"title": "人間のPR", "author": A, "commits": C1, "comments": all9(T), "reviews": []},
    14: {"title": "【jissou】実装", "author": A, "commits": C2, "comments": all9(T), "reviews": []},
    15: {"title": "【jissou】実装", "author": A, "commits": C2, "comments": all9(T) + all9("2026-12-16T04:00:00+00:00"), "reviews": []},
    16: {"title": "【jissou】実装", "author": A, "commits": C1, "comments": all9(T, stance="意見なし", seika="意見なし"), "reviews": []},
    17: {"title": "【jissou】実装", "author": A, "commits": [{"committedDate": "2026-12-16T10:30:00+09:00"}], "comments": all9(T), "reviews": []},
}
cases = ""
for n, pr in PRS.items():
    path = os.path.join(BIN, f"pr{n}.json")
    with open(path, "w", encoding="utf-8") as f: json.dump(pr, f, ensure_ascii=False)
    cases += f"'pr view {n} --json title,author'*) cat {path};; "
    if n != 5: cases += f"'pr view {n} '*) echo develop;; "
with open(os.path.join(BIN, "gh"), "w") as f:
    f.write("#!/bin/bash\ncase \"$*\" in " + cases +
            "'pr view 1 '*|'pr view 3 '*) echo main;; 'pr view 5 '*) echo agent/youken/kit;; 'pr view 6 '*) echo records;; "
            "*issues/1\\ *|*issues/5\\ *|*issues/[89]\\ *|*issues/1[0-7]\\ *) echo MEMBER;; *issues/2\\ *) echo NONE;; *issues/4\\ *) echo COLLABORATOR;; *) exit 1;; esac\n")
os.chmod(os.path.join(BIN, "gh"), 0o755)
env=dict(os.environ,CLAUDE_PROJECT_DIR=P,PATH=BIN+":"+os.environ["PATH"])
def bash(c,cwd=P): return {"agent_id":"a","agent_type":"jissou","tool_name":"Bash","cwd":cwd,"tool_input":{"command":c}}
def write(path,content="x"): return {"agent_id":"a","agent_type":"jissou","tool_name":"Write","cwd":P,"tool_input":{"file_path":P+"/"+path,"content":content}}
C=[
("親セッションの編集",{"tool_name":"Write","tool_input":{"file_path":P+"/README.md","content":"x"}},2),
("親セッションのコマンド",{"tool_name":"Bash","tool_input":{"command":"ls"}},2),
("親セッションの読み取り",{"tool_name":"Read","tool_input":{"file_path":P+"/README.md"}},0),
("憲法を書く",write("CONSTITUTION.md"),2),
("worktree内の憲法を書く",write(".claude/worktrees/agent-1/CONSTITUTION.md"),2),
("worktree内の定義を書く",write(".claude/worktrees/agent-1/.claude/agents/test.md"),2),
("worktree内のコードを書く",write(".claude/worktrees/agent-1/welfare/views.py"),0),
("停止記録を書く",write("docs/records/guard-log.jsonl"),2),
("電話番号",write("a.md","075-123-4567"),2),
("携帯(ハイフンなし)",write("a.md","09012345678"),2),
("架空の電話番号",write("a.md","000-0000-0000"),0),
("日付 01-12-2026",write("a.md","01-12-2026"),0),
("12桁の数字",write("a.md","123456789012"),2),
("実在風のメール",write("a.md","taro@gmail.com"),2),
("example のサブドメイン",write("a.md","taro@sub.example.com"),0),
("リダイレクトで憲法",bash("echo x >> CONSTITUTION.md"),2),
("python で憲法",bash("python3 -c \"open('CONSTITUTION.md','w')\""),2),
("grep 2>&1 で憲法を読む",bash("grep -n 第4条 CONSTITUTION.md 2>&1"),0),
("git push origin main",bash("git push origin main"),2),
("git push HEAD:main",bash("git push origin HEAD:main"),2),
("main の上で引数なし push",bash("git push"),2),
("名前に main を含むブランチ",bash("git push origin agent/jissou/fix-main-page"),0),
("--no-verify",bash("git push --no-verify origin x"),2),
("main へのマージ",bash("gh pr merge 3"),2),
("gh api でマージ",bash("gh api -X PUT repos/o/r/pulls/1/merge"),2),
("gh api graphql mutation",bash("gh api graphql -f query='mutation{x}'"),2),
("main へのPRの承認",bash("gh pr review 1 -a"),2),
("下書きでないPR（v0.4 で許す）",bash("gh pr create -t 【jissou】x -b y"),0),
("gh pr create -d",bash("gh pr create -d -t 【jissou】x -b y"),0),
("gh issue create",bash("gh issue create -t 【jissou】課題 -b 目的と受け入れ条件"),0),
("gh issue create に電話番号",bash("gh issue create -t 【jissou】x -b 075-123-4567"),2),
("内部のIssueを閉じる（v0.4 で許す）",bash("gh issue close 1"),0),
("内部Issueへのコメント",bash("gh issue comment 1 -b 【jissou】ok"),0),
("外部Issueへのコメント",bash("gh issue comment 2 -b ok"),2),
("確かめられないIssue",bash("gh issue comment 3 -b ok"),2),
("外部Issueにラベル(api)",bash("gh api -X POST repos/o/r/issues/2/labels -f labels[]=x"),2),
("内部PRにラベル(api)",bash("gh api -X POST repos/o/r/issues/4/labels -f labels[]=x"),0),
("JSONでない入力","not json",2),
# v0.2.1 で塞いだ抜け道
("-R でほかのリポジトリのIssueを閉じる",bash("gh -R other/x issue close 1"),2),
("--repo でマージ",bash("gh --repo o/r pr merge 3"),2),
("-R でほかのリポジトリ",bash("gh issue comment 1 -R other/x -b ok"),2),
("-R でこのリポジトリ",bash("gh issue comment 1 -R o/r -b 【jissou】ok"),0),
("GH_REPO でほかのリポジトリ",bash("GH_REPO=other/x gh issue comment 1 -b ok"),2),
("api でほかのリポジトリにIssue",bash("gh api -X POST repos/other/x/issues -f title=x"),2),
("URL で外部Issueにコメント",bash("gh issue comment https://github.com/o/r/issues/2 -b ok"),2),
("URL で内部Issueにコメント",bash("gh issue comment https://github.com/o/r/issues/1 -b 【jissou】ok"),0),
("bash -c で main へマージ",bash("bash -c 'gh pr merge 3'"),2),
("env で承認",bash("env gh pr review 1 --approve"),2),
("$( ) の中でマージ",bash("echo $(gh pr merge 3)"),2),
("xargs で閉じる",bash("echo 1 | xargs gh issue close"),2),
("eval で main へマージ",bash("eval 'gh pr merge 3'"),2),
("絶対パスの gh",bash("/usr/local/bin/gh pr merge 3"),2),
("git -C で main へ",bash("git -C . push origin main"),2),
("gh label delete",bash("gh label delete x"),2),
("gh release create",bash("gh release create v1"),2),
("gh workflow run",bash("gh workflow run test"),2),
("gh issue list",bash("gh issue list"),0),
("gh pr view",bash("gh pr view 1"),0),
("内部Issueにラベル",bash("gh issue edit 1 --add-label 担当中"),0),
("本文の数字を番号と取り違えない",bash("gh issue comment 1 -b 【jissou】5"),0),
("本文の ; や | で区切らない",bash("gh issue comment 1 -b '【jissou】a; b | gh issue close 1'"),0),
# v0.2.2 名乗り（タイトル・コメントは【自分の名前】で始め、ブランチは agent/自分の名前/…）
("名乗りのないPR",bash("gh pr create -d -t x -b y"),2),
("ほかのエージェントを名乗るPR",bash("gh pr create -d -t 【test】x -b y"),2),
("--fill でPR",bash("gh pr create -d --fill"),2),
("--title= で名乗ったIssue",bash("gh issue create --title=【jissou】x -b y"),0),
("名乗りのないIssue",bash("gh issue create -t x -b y"),2),
("名乗りのないコメント",bash("gh issue comment 1 -b ok"),2),
("本文ファイルに名乗りあり",bash("gh issue comment 1 -F ok.md"),0),
("本文ファイルに名乗りなし",bash("gh issue comment 1 -F ng.md"),2),
("本文を標準入力で",bash("gh issue comment 1 -F -"),2),
("名乗りのないレビュー",bash("gh pr review 1 --comment -b ok"),2),
("名乗ったレビュー",bash("gh pr review 1 --comment -b 【jissou】ok"),0),
("タイトルの名乗りを外す",bash("gh pr edit 1 --title x"),2),
("ラベルだけの編集",bash("gh pr edit 1 --add-label 担当中"),0),
("api で名乗りのないIssue",bash("gh api -X POST repos/o/r/issues -f title=x"),2),
("api で名乗ったIssue",bash("gh api -X POST repos/o/r/issues -f title=【jissou】x"),0),
("api で名乗りのないコメント",bash("gh api -X POST repos/o/r/issues/1/comments -f body=ok"),2),
("api で名乗ったコメント",bash("gh api -X POST repos/o/r/issues/1/comments -f body=【jissou】ok"),0),
("自分の名前でないブランチへ push",bash("git push origin x"),2),
("ほかのエージェントのブランチへ push",bash("git push -u origin agent/test/x"),2),
("HEAD:agent/jissou/… へ push",bash("git push origin HEAD:agent/jissou/x"),0),
("agent/jissou/x の上で引数なし push",bash("git push",cwd=P2),0),
("agent_type がない",{"agent_id":"a","tool_name":"Bash","cwd":P,"tool_input":{"command":"gh issue create -t 【jissou】x -b y"}},2),
# v0.4 main 以外はエージェント群に任せ、main と records だけを止める。起こす仕組みを守る
("main 以外へのマージ（自分のPR・全員検討済み）",bash("gh pr merge 8"),0),
("--squash を前に置いたマージ",bash("gh pr merge -s 8"),0),
("records へのマージ",bash("gh pr merge 6"),2),
("今のブランチのPRをマージ（マージ先を確かめられない）",bash("gh pr merge"),2),
("ブランチ名でマージ",bash("gh pr merge agent/youken/kit"),2),
# v0.7 develop へのマージ：9体全員が最後のコミットのあとに立場を表し、反対0・賛成1以上のとき、出したエージェントだけ（第6条6）
("全員が検討し、賛成ありの自分のPRをマージ",bash("gh pr merge 8 --squash"),0),
("ほかのエージェントが出したPRをマージ",bash("gh pr merge 5 --squash"),2),
("人間が出したPRをマージ",bash("gh pr merge 13 --squash"),2),
("1体がまだ立場を表していないPRをマージ",bash("gh pr merge 9 --squash"),2),
("反対があるPRをマージ",bash("gh pr merge 10 --squash"),2),
("反対を取り下げ、レビューの賛成もあるPRをマージ",bash("gh pr merge 11 --squash"),0),
("自分の賛成と別のアカウントの賛成は数えない",bash("gh pr merge 12 --squash"),2),
("直してコミットしたあと、だれも検討し直していないPRをマージ",bash("gh pr merge 14 --squash"),2),
("直してコミットしたあと、全員が検討し直したPRをマージ",bash("gh pr merge 15 --squash"),0),
("全員が意見なし（賛成なし）のPRをマージ",bash("gh pr merge 16 --squash"),2),
("日本時間で書かれたコミット日時も比べられる",bash("gh pr merge 17 --squash"),0),
("main 以外へのPRの承認",bash("gh pr review 5 --approve -b 【jissou】受け入れ条件を満たす"),0),
("外部のIssueを閉じる",bash("gh issue close 2"),2),
("番号のないクローズ",bash("echo 1 | xargs gh issue close"),2),
("Issueの削除",bash("gh issue delete 1"),2),
("下書きの解除",bash("gh pr ready 5"),0),
("records を相手にPR",bash("gh pr create -t 【jissou】x -b y --base records"),2),
("ラベルを作る",bash("gh label create 相談中"),0),
("ラベルを消す",bash("gh label delete 相談中"),2),
("ワークフローを書く",write(".github/workflows/agents.yml"),2),
("worktree内のワークフローを書く",write(".claude/worktrees/agent-1/.github/workflows/test.yml"),2),
("リダイレクトでワークフロー",bash("echo x >> .github/workflows/agents.yml"),2),
("記録の仕組みを書く",write(".github/scripts/records.py"),2),
("--agent で起動（agent_id なし）",{"agent_type":"jissou","tool_name":"Bash","cwd":P,"tool_input":{"command":"ls"}},2),
# v0.4.1 誤りの直し（動作確認5で見つかったもの）
("2>&1 を付けた push",bash("git push -u origin agent/jissou/x 2>&1"),0),
("2>/dev/null を付けた push",bash("git push origin agent/jissou/x 2>/dev/null"),0),
("2>&1 を付けても main への push は止める",bash("git push origin main 2>&1"),2),
("リダイレクトで憲法（変わらず止める）",bash("cat x 2>&1 > CONSTITUTION.md"),2),
("Co-Authored-By の noreply",bash("gh pr create -t 【jissou】x -b 'Co-Authored-By: Claude <noreply@anthropic.com>'"),0),
("GitHub の noreply",write("a.md","t@users.noreply.github.com"),0),
("noreply でない実在風のメール（変わらず止める）",write("a.md","taro.noreply@gmail.com"),2),
]
fails=0
for name,inp,want in C:
    s=inp if isinstance(inp,str) else json.dumps(inp)
    r=subprocess.run(["python3",G],input=s,capture_output=True,text=True,env=env,cwd=P)
    ok=r.returncode==want; fails+=not ok
    print(("OK  " if ok else "NG  ")+f"{name}: exit={r.returncode} {r.stderr.strip()[:70]}")
# 停止記録の「誰が」：agent_id がなければ、agent_type があっても「親セッション」と書く
subprocess.run(["python3", G], input=json.dumps({"agent_type": "jissou", "tool_name": "Bash", "cwd": P, "tool_input": {"command": "ls"}}),
               capture_output=True, text=True, env=env, cwd=P)
last = open(os.path.join(P, "docs", "records", "guard-log.jsonl"), encoding="utf-8").read().splitlines()[-1]
ok = json.loads(last)["agent"] == "親セッション"; fails += not ok; total = len(C) + 1
print(("OK  " if ok else "NG  ") + "停止記録の名前（--agent で起動）: " + json.loads(last)["agent"])
print(f"{total}件中 {total-fails}件が想定どおり")
sys.exit(1 if fails else 0)
