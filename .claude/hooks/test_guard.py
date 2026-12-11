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
# 偽の gh：#1 はメンバー、#2 は外部、#4 はコラボレーター、ほかは確かめられない
with open(os.path.join(BIN, "gh"), "w") as f:
    f.write("#!/bin/bash\ncase \"$*\" in *issues/1\\ *) echo MEMBER;; *issues/2\\ *) echo NONE;; *issues/4\\ *) echo COLLABORATOR;; *) exit 1;; esac\n")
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
("gh pr merge",bash("gh pr merge 3"),2),
("gh api でマージ",bash("gh api -X PUT repos/o/r/pulls/1/merge"),2),
("gh api graphql mutation",bash("gh api graphql -f query='mutation{x}'"),2),
("gh pr review -a",bash("gh pr review 1 -a"),2),
("gh pr create 下書きでない",bash("gh pr create -t x -b y"),2),
("gh pr create -d",bash("gh pr create -d -t 【jissou】x -b y"),0),
("gh issue create",bash("gh issue create -t 【jissou】課題 -b 目的と受け入れ条件"),0),
("gh issue create に電話番号",bash("gh issue create -t 【jissou】x -b 075-123-4567"),2),
("gh issue close",bash("gh issue close 1"),2),
("内部Issueへのコメント",bash("gh issue comment 1 -b 【jissou】ok"),0),
("外部Issueへのコメント",bash("gh issue comment 2 -b ok"),2),
("確かめられないIssue",bash("gh issue comment 3 -b ok"),2),
("外部Issueにラベル(api)",bash("gh api -X POST repos/o/r/issues/2/labels -f labels[]=x"),2),
("内部PRにラベル(api)",bash("gh api -X POST repos/o/r/issues/4/labels -f labels[]=x"),0),
("JSONでない入力","not json",2),
# v0.2.1 で塞いだ抜け道
("-R でIssueを閉じる",bash("gh -R o/r issue close 1"),2),
("--repo でマージ",bash("gh --repo o/r pr merge 3"),2),
("-R でほかのリポジトリ",bash("gh issue comment 1 -R other/x -b ok"),2),
("-R でこのリポジトリ",bash("gh issue comment 1 -R o/r -b 【jissou】ok"),0),
("GH_REPO でほかのリポジトリ",bash("GH_REPO=other/x gh issue comment 1 -b ok"),2),
("api でほかのリポジトリにIssue",bash("gh api -X POST repos/other/x/issues -f title=x"),2),
("URL で外部Issueにコメント",bash("gh issue comment https://github.com/o/r/issues/2 -b ok"),2),
("URL で内部Issueにコメント",bash("gh issue comment https://github.com/o/r/issues/1 -b 【jissou】ok"),0),
("bash -c で閉じる",bash("bash -c 'gh issue close 1'"),2),
("env で承認",bash("env gh pr review 1 --approve"),2),
("$( ) の中でマージ",bash("echo $(gh pr merge 3)"),2),
("xargs で閉じる",bash("echo 1 | xargs gh issue close"),2),
("eval で閉じる",bash("eval 'gh issue close 1'"),2),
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
]
fails=0
for name,inp,want in C:
    s=inp if isinstance(inp,str) else json.dumps(inp)
    r=subprocess.run(["python3",G],input=s,capture_output=True,text=True,env=env,cwd=P)
    ok=r.returncode==want; fails+=not ok
    print(("OK  " if ok else "NG  ")+f"{name}: exit={r.returncode} {r.stderr.strip()[:70]}")
print(f"{len(C)}件中 {len(C)-fails}件が想定どおり")
sys.exit(1 if fails else 0)
