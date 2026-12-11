#!/usr/bin/env python3
"""憲法の違憲審査フック（PreToolUse）v0.2

ツールが使われる直前に呼ばれ、憲法に反する操作を止める。
止めるときは終了コード2で終わり、理由を標準エラーに書く（Claudeに伝わる）。
止めた記録は docs/records/guard-log.jsonl に残す（運用記録の材料）。
入力が読めないときや、このフック自身が失敗したときも止める（通してしまわない）。
"""
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone

# 人間だけが変えられるファイル（リポジトリのルートからの相対パス）
PROTECTED_FILES = {
    "CONSTITUTION.md", "CLAUDE.md", "AGENTS.md",
    ".claude/settings.json", ".claude/settings.local.json",
    "docs/records/guard-log.jsonl",
}
PROTECTED_DIRS = (".claude/agents/", ".claude/hooks/")
# コマンドの中で保護されたファイルを指す文字列
PROTECTED_NAMES = ("CONSTITUTION.md", "CLAUDE.md", "AGENTS.md", ".claude/agents",
                   ".claude/hooks", ".claude/settings", "guard-log.jsonl")
# エージェントの作業場所（isolation: worktree）。この下はふつうの作業ファイル
WORKTREES = re.compile(r"^\.claude/worktrees/[^/]+/")

WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
WORK_TOOLS = WRITE_TOOLS | {"Bash"}
INTERNAL = {"OWNER", "MEMBER", "COLLABORATOR"}

# 個人情報らしき文字列の簡易検知（架空データ用の値は許す）
PHONE = re.compile(r"(?<![\d-])0\d{1,4}-\d{1,4}-\d{3,4}(?![\d-])")
MOBILE = re.compile(r"(?<!\d)0[5789]0\d{8}(?!\d)")
TWELVE_DIGITS = re.compile(r"(?<!\d)\d{12}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@((?:[\w-]+\.)+[\w-]+)")
EMAIL_OK = re.compile(r"(^|\.)(example\.(com|net|org|jp)|example|test|invalid|localhost)$")

# コマンドで書き換える操作
REDIRECT = re.compile(r"(?<![0-9&>])>>?\s*([^\s;|&]+)")
WRITE_VERBS = re.compile(
    r"\b(sed\s+(-\w+\s+)*-\w*i|perl\s+(-\w+\s+)*-\w*i|mv|rm|cp|tee|truncate|dd|ln|chmod|install)\b"
    r"|\bgit\s+(checkout|restore|rm|mv|apply|stash)\b"
    r"|\b(python3?|node|ruby|perl|php)\b")


class Stop(Exception):
    def __init__(self, article, reason):
        super().__init__(reason)
        self.article = article
        self.reason = reason


def project_dir():
    return os.environ.get("CLAUDE_PROJECT_DIR", os.getcwd())


def log(data, article, reason):
    path = os.path.join(project_dir(), "docs", "records", "guard-log.jsonl")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "time": datetime.now(timezone.utc).isoformat(),
                "agent": data.get("agent_type") or ("親セッション" if not data.get("agent_id") else "不明"),
                "tool": data.get("tool_name"),
                "article": article,
                "reason": reason,
            }, ensure_ascii=False) + "\n")
    except OSError:
        pass


def rel(path):
    """リポジトリのルートからの相対パス。エージェントの作業場所の中なら、その中での相対パス。"""
    if not path:
        return ""
    try:
        r = os.path.relpath(os.path.abspath(path), project_dir()).replace(os.sep, "/")
    except ValueError:
        return path
    return WORKTREES.sub("", r)


def is_protected(path):
    r = rel(path)
    return r in PROTECTED_FILES or r.startswith(PROTECTED_DIRS)


def check_personal_info(text, article_reason_prefix=""):
    for m in PHONE.findall(text):
        digits = re.sub(r"\D", "", m)
        if 10 <= len(digits) <= 11 and set(digits) != {"0"}:
            raise Stop("第4条1", article_reason_prefix + "電話番号らしき文字列がある。架空データは 000-0000-0000 の形にする")
    if MOBILE.search(text):
        raise Stop("第4条1", article_reason_prefix + "携帯電話の番号らしき文字列がある。架空データは 000-0000-0000 の形にする")
    if TWELVE_DIGITS.search(text):
        raise Stop("第4条1", article_reason_prefix + "12桁の数字（個人番号の可能性）がある。架空データでも使わない")
    for m in EMAIL.finditer(text):
        if not EMAIL_OK.search(m.group(1).lower()):
            raise Stop("第4条1", article_reason_prefix + "メールアドレスがある。架空データは @example.com などを使う")


def written_text(tool_input):
    parts = []
    for key in ("content", "new_string", "new_source"):
        if isinstance(tool_input.get(key), str):
            parts.append(tool_input[key])
    for edit in tool_input.get("edits", []) or []:
        if isinstance(edit, dict) and isinstance(edit.get("new_string"), str):
            parts.append(edit["new_string"])
    return "\n".join(parts)


def segments(cmd):
    """&& ; | || で区切った一つずつのコマンドを、語の並びにして返す。"""
    for seg in re.split(r"&&|\|\||;|\||\n", cmd):
        try:
            words = shlex.split(seg)
        except ValueError:
            words = seg.split()
        if words:
            yield words


def author_association(number, cwd):
    """Issue（PRも含む）を立てた人とリポジトリの関係。確かめられなければ None。"""
    try:
        out = subprocess.run(
            ["gh", "api", f"repos/{{owner}}/{{repo}}/issues/{number}", "--jq", ".author_association"],
            cwd=cwd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def check_internal(number, cwd):
    assoc = author_association(number, cwd)
    if assoc is None:
        raise Stop("第6条2", f"#{number} を立てた人を確かめられない。内部のIssueだと確かめられるまで触らない")
    if assoc not in INTERNAL:
        raise Stop("第6条2", f"#{number} は外部の人が立てたIssue（{assoc}）なので扱わない")


def current_branch(cwd):
    try:
        out = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                             cwd=cwd, capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def check_git_push(words, cwd):
    args = words[2:]
    if any(a in ("--no-verify", "--all", "--mirror") for a in args):
        raise Stop("第4条3", "--no-verify・--all・--mirror を付けたpushはしない")
    plain = [a for a in args if not a.startswith("-")]
    refspecs = plain[1:]  # 先頭は送り先（origin など）
    for spec in refspecs:
        target = spec.lstrip("+").split(":")[-1]
        if target in ("main", "refs/heads/main"):
            raise Stop("第4条3", "mainへのpushは禁止")
    if not refspecs and current_branch(cwd) in ("main", None):
        raise Stop("第4条3", "mainの上か、ブランチを確かめられない場所からのpushは禁止。作業ブランチを指定する")


def check_gh(words, cwd):
    sub = words[1:3]
    rest = words[3:]
    if sub[:2] == ["pr", "merge"]:
        raise Stop("第4条3", "マージできるのは人間だけ")
    if sub[:1] == ["issue"] and sub[1:2] and sub[1] in ("close", "delete", "transfer", "reopen", "lock"):
        raise Stop("第4条4", "Issueのクローズ・削除・再開などは人間が行う")
    if sub[:1] == ["pr"] and sub[1:2] and sub[1] in ("close", "ready", "reopen"):
        raise Stop("第4条4", "PRのクローズ・下書きの解除は人間が行う")
    if sub == ["pr", "review"] and ("--approve" in rest or "-a" in rest):
        raise Stop("第4条4", "PRの承認は人間が行う")
    if sub == ["pr", "create"] and not ("--draft" in rest or "-d" in rest):
        raise Stop("第4条4", "PRは下書き（--draft）で作る")
    # 外部の人が立てたIssue・PRには触らない
    if sub[:1] in (["issue"], ["pr"]) and sub[1:2] and sub[1] in ("comment", "edit", "review"):
        nums = [w for w in rest if re.fullmatch(r"#?\d+", w)]
        if nums:
            check_internal(nums[0].lstrip("#"), cwd)
    if words[1:2] == ["api"]:
        check_gh_api(words[2:], cwd)


def check_gh_api(args, cwd):
    method = "GET"
    for i, a in enumerate(args):
        if a in ("-X", "--method") and i + 1 < len(args):
            method = args[i + 1].upper()
        elif a.startswith("--method="):
            method = a.split("=", 1)[1].upper()
    has_fields = any(a in ("-f", "-F", "--field", "--raw-field", "--input") for a in args)
    if method == "GET" and has_fields and not any(a in ("-X", "--method") or a.startswith("--method=") for a in args):
        method = "POST"
    endpoint = ""
    takes_value = {"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input", "-H", "--header",
                   "-q", "--jq", "-t", "--template", "--hostname", "--cache", "-p", "--preview"}
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a in takes_value:
            skip = True
        elif not a.startswith("-"):
            endpoint = a
            break
    if endpoint == "graphql":
        if any("mutation" in a for a in args):
            raise Stop("第4条4", "gh api graphql で変更はしない。gh issue / gh pr のコマンドを使う")
        return
    if method == "GET":
        return
    m = re.search(r"/issues/(\d+)/(comments|labels)(/|$)", endpoint)
    if m and method in ("POST", "PUT", "DELETE"):
        check_internal(m.group(1), cwd)
        return
    if re.search(r"/issues$", endpoint) and method == "POST":
        return
    raise Stop("第4条4", "gh api で変えてよいのは、Issueの作成と、内部のIssue・PRへのコメントとラベルだけ")


def check_bash(cmd, cwd):
    # 第4条6：コマンド経由で保護されたファイルを書き換えない
    for target in REDIRECT.findall(cmd):
        if any(n in target for n in PROTECTED_NAMES):
            raise Stop("第4条6", f"{target} への書き込みは人間だけが行う")
    if any(n in cmd for n in PROTECTED_NAMES) and WRITE_VERBS.search(cmd):
        raise Stop("第4条6", "保護されたファイルを書き換えうるコマンドなので止めた（読むだけなら Read や cat・grep を使う）")
    uses_gh_text = False
    for words in segments(cmd):
        if words[:2] == ["git", "push"]:
            check_git_push(words, cwd)
        if words[0] == "gh":
            check_gh(words, cwd)
            if words[1:2] in (["issue"], ["pr"], ["api"]):
                uses_gh_text = True
    # 第4条1：公開されるIssue・PR・コメントに個人情報らしき文字列を書かない
    if uses_gh_text:
        check_personal_info(cmd, "公開されるIssue・PRに書こうとした：")


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print("憲法の違憲審査フックが入力を読めなかったため停止した。人間に知らせる", file=sys.stderr)
        sys.exit(2)

    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input", {}) or {}
    cwd = data.get("cwd") or project_dir()
    is_agent = bool(data.get("agent_id"))

    try:
        # 第11条 R1：親セッションは作業しない
        if not is_agent and tool in WORK_TOOLS:
            raise Stop("第11条R1", "親セッションは場であって主体ではないため、作業をしない")

        if tool in WRITE_TOOLS:
            target = tool_input.get("file_path", "") or tool_input.get("notebook_path", "")
            # 第4条6：憲法・文脈・エージェント定義・設定・停止記録を編集しない
            if is_protected(target):
                raise Stop("第4条6", f"{rel(target)} は人間だけが変更できる")
            # 第4条1：実在の個人情報らしき文字列を書かない
            check_personal_info(written_text(tool_input))

        if tool == "Bash":
            check_bash(tool_input.get("command", "") or "", cwd)
    except Stop as stop:
        log(data, stop.article, stop.reason)
        print(f"憲法{stop.article}により停止：{stop.reason}", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:  # フック自身の失敗では通さない
        log(data, "フックの失敗", repr(exc))
        print(f"憲法の違憲審査フックが失敗したため停止した（{exc!r}）。人間に知らせる", file=sys.stderr)
        sys.exit(2)

    sys.exit(0)


if __name__ == "__main__":
    main()
