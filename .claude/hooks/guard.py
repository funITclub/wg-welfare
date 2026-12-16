#!/usr/bin/env python3
"""憲法の違憲審査フック（PreToolUse）v0.4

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
PROTECTED_DIRS = (".claude/agents/", ".claude/hooks/",
                  # エージェントを起こす仕組み（起こす条件・止めるスイッチ・上限）。第4条6
                  ".github/workflows/", ".github/scripts/")
# コマンドの中で保護されたファイルを指す文字列
PROTECTED_NAMES = ("CONSTITUTION.md", "CLAUDE.md", "AGENTS.md", ".claude/agents",
                   ".claude/hooks", ".claude/settings", "guard-log.jsonl",
                   ".github/workflows", ".github/scripts")
# エージェントがマージ・承認してはいけないブランチ（main は人間が受け入れる。records は仕組みだけが書く）
HUMAN_BRANCHES = ("main", "records")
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
                # agent_id がなければ親セッション（--agent で起動されると agent_type だけが付くことがある）
                "agent": (data.get("agent_type") or "不明") if data.get("agent_id") else "親セッション",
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


def find_personal_info(text):
    """個人情報らしき文字列の場所を返す：[(始まり, 終わり, 種類, 止める理由), ...]。
    check_personal_info（止める）と records.py（実行記録を伏せて残す）が同じ見分け方を使うためのもの。"""
    found = []
    for m in PHONE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 10 <= len(digits) <= 11 and set(digits) != {"0"}:
            found.append((m.start(), m.end(), "電話番号", "電話番号らしき文字列がある。架空データは 000-0000-0000 の形にする"))
    for m in MOBILE.finditer(text):
        found.append((m.start(), m.end(), "携帯電話の番号", "携帯電話の番号らしき文字列がある。架空データは 000-0000-0000 の形にする"))
    for m in TWELVE_DIGITS.finditer(text):
        found.append((m.start(), m.end(), "12桁の数字", "12桁の数字（個人番号の可能性）がある。架空データでも使わない"))
    for m in EMAIL.finditer(text):
        # noreply の宛先（Co-Authored-By の noreply@anthropic.com、GitHub の users.noreply.github.com など）は
        # 個人の連絡先ではないので許す
        local = m.group(0).split("@", 1)[0].lower()
        if re.fullmatch(r"no-?reply([+-][\w.-]*)?", local) or m.group(1).lower().endswith("users.noreply.github.com"):
            continue
        if not EMAIL_OK.search(m.group(1).lower()):
            found.append((m.start(), m.end(), "メールアドレス", "メールアドレスがある。架空データは @example.com などを使う"))
    return found


def check_personal_info(text, article_reason_prefix=""):
    found = find_personal_info(text)
    if found:
        raise Stop("第4条1", article_reason_prefix + found[0][3])


def written_text(tool_input):
    parts = []
    for key in ("content", "new_string", "new_source"):
        if isinstance(tool_input.get(key), str):
            parts.append(tool_input[key])
    for edit in tool_input.get("edits", []) or []:
        if isinstance(edit, dict) and isinstance(edit.get("new_string"), str):
            parts.append(edit["new_string"])
    return "\n".join(parts)


SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")", ";;", "|&"}
REDIRECT_OP = re.compile(r"[<>&|]*[<>][<>&|]*")
# 前に付けて別のコマンドを動かすもの（env gh …、xargs gh … など）
WRAPPERS = {"env", "command", "builtin", "nohup", "time", "exec", "sudo", "nice", "timeout", "xargs", "stdbuf"}
WRAPPER_VALUE_OPTS = {"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-u", "-g", "-C", "-k", "-S", "-i", "-o", "-e"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
ASSIGN = re.compile(r"[A-Za-z_]\w*=.*", re.S)
# $( … )、` … `、<( … ) の中身
SUBST = re.compile(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)")


def segments(cmd):
    """&& ; | || などで区切った一つずつのコマンドを、語の並びにして返す（引用符の中では区切らない）。"""
    try:
        lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        tokens = list(lex)
    except ValueError:
        # 引用符が閉じていないなど。区切り文字で粗く分ける
        for seg in re.split(r"&&|\|\||;|\||\n", cmd):
            words = seg.split()
            if words:
                yield words
        return
    words, skip = [], False
    for t in tokens:
        if skip:
            skip = False
            continue
        if t in SEPARATORS:
            if words:
                yield words
            words = []
        elif REDIRECT_OP.fullmatch(t):
            # リダイレクト（2>&1・>/dev/null・<<EOF など）は、コマンドの引数ではない。
            # 直前の数字（2>&1 の 2）と、直後の行き先を外す（push 先のブランチ名と取り違えないため）
            if words and words[-1].isdigit():
                words.pop()
            skip = True
        else:
            words.append(t)
    if words:
        yield words


def unwrap(words):
    """env・xargs などの前置きと VAR=値 を外し、本体のコマンドを返す。コマンド名はパスを外す。"""
    while words:
        w = words[0]
        if ASSIGN.fullmatch(w):
            words = words[1:]
            continue
        base = os.path.basename(w)
        if base not in WRAPPERS:
            break
        words = words[1:]
        while words and (words[0].startswith("-") or ASSIGN.fullmatch(words[0])
                         or (base in ("timeout", "nice") and re.fullmatch(r"[\d.]+[smhd]?", words[0]))):
            words = words[2:] if words[0] in WRAPPER_VALUE_OPTS else words[1:]
    if words:
        words = [os.path.basename(words[0])] + words[1:]
    return words


def repo_slug(text):
    """owner/repo の形にそろえる（URL・.git・大文字小文字の違いを外す）。"""
    s = text.strip().lower()
    s = re.sub(r"^(https?://|ssh://)?(git@)?(www\.)?github\.com[:/]", "", s)
    s = re.sub(r"\.git$", "", s).strip("/")
    return s


def origin_repo(cwd):
    try:
        out = subprocess.run(["git", "remote", "get-url", "origin"],
                             cwd=cwd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return repo_slug(out.stdout) if out.returncode == 0 and out.stdout.strip() else None


def check_repo(target, cwd):
    """-R・--repo・GH_REPO で指したリポジトリが、このリポジトリかどうか。"""
    here = origin_repo(cwd)
    if here is None:
        raise Stop("第4条4", "このリポジトリがどれかを確かめられないため、-R・--repo・GH_REPO を使う操作は止めた")
    if repo_slug(target) != here:
        raise Stop("第4条4", f"ほかのリポジトリ（{target}）は扱わない")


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
    # 名乗り：push 先のブランチは agent/自分の名前/… にする
    prefix = f"agent/{agent_name()}/"
    targets = []
    for spec in refspecs:
        target = spec.lstrip("+").split(":")[-1]
        if target in ("HEAD", ""):
            target = current_branch(cwd) or ""
        targets.append(re.sub(r"^refs/heads/", "", target))
    if not refspecs:
        targets.append(current_branch(cwd) or "")
    for target in targets:
        if not target.startswith(prefix):
            raise Stop("第13条", f"push先のブランチ（{target or '不明'}）は「{prefix}…」にする。"
                       f"どのエージェントの仕事かを残すため（例：git push origin HEAD:{prefix}14-top-page）")


# ── 名乗り（どのエージェントが書いたかを、GitHub の上に残す。第13条の記録のため） ──
AGENT = {"name": None}


def agent_name():
    name = AGENT["name"]
    if not name:
        raise Stop("第13条", "どのエージェントかを確かめられない（agent_type がない）ため止めた。人間に知らせる")
    return name


def tag():
    return f"【{agent_name()}】"


def check_tagged(text, what):
    if not (text or "").lstrip().startswith(tag()):
        raise Stop("第13条", f"{what}は「{tag()}」で始める。どのエージェントが書いたかを残すため")


def opt_values(rest, names):
    """オプションの値を集める（-t x・--title x・--title=x の形）。"""
    vals = []
    for i, w in enumerate(rest):
        if w in names and i + 1 < len(rest):
            vals.append(rest[i + 1])
        else:
            for n in names:
                if n.startswith("--") and w.startswith(n + "="):
                    vals.append(w.split("=", 1)[1])
    return vals


def read_body_file(path, cwd):
    if path == "-":
        raise Stop("第13条", "本文を標準入力（-F -）で渡すと名乗りを確かめられない。-b か、ファイルで渡す")
    try:
        with open(os.path.join(cwd, path), encoding="utf-8", errors="replace") as f:
            return f.read(4096)
    except OSError:
        raise Stop("第13条", f"本文のファイル（{path}）を読めないため、名乗りを確かめられない")


def check_gh_naming(sub, rest, cwd):
    titles = opt_values(rest, ("-t", "--title"))
    if sub[1] == "create":
        if "--fill" in rest or "-f" in rest or "--fill-first" in rest or "--fill-verbose" in rest or not titles:
            raise Stop("第13条", f"タイトルを -t で渡し、「{tag()}」で始める")
    for t in titles:
        check_tagged(t, "タイトル")
    if sub[1] in ("comment", "review"):
        bodies = opt_values(rest, ("-b", "--body"))
        bodies += [read_body_file(p, cwd) for p in opt_values(rest, ("-F", "--body-file"))]
        if not bodies:
            raise Stop("第13条", f"本文を -b（または -F でファイル）で渡し、「{tag()}」で始める")
        for b in bodies:
            check_tagged(b, "コメントの本文")


# エージェントに許す gh の操作（読むものと、第4条4で認められたものだけ）。None はその下をすべて許す
GH_ALLOWED = {
    # v0.4：main 以外の Issue・PR の扱いはエージェント群に任せる（第4条3・4）。
    # main へのマージ・承認は check_gh で止める。Issue の削除・移動は元に戻せないので許さない
    "issue": {"list", "view", "status", "create", "comment", "edit", "close", "reopen", "lock", "unlock"},
    "pr": {"list", "view", "status", "diff", "checks", "create", "comment", "edit", "review", "checkout",
           "merge", "ready", "close", "reopen"},
    "label": {"list", "create", "edit"},
    "repo": {"view"},
    "run": {"list", "view", "watch"},
    "workflow": {"list", "view"},
    "auth": {"status"},
    "search": None, "status": None, "api": None, "help": None,
    "--version": None, "--help": None, "version": None,
}
# 値を一つ取る gh issue / gh pr のオプション（その値を番号と取り違えないため）
GH_VALUE_OPTS = {"-b", "--body", "-F", "--body-file", "-t", "--title", "-l", "--label", "--add-label",
                 "--remove-label", "-a", "--assignee", "--add-assignee", "--remove-assignee", "-m",
                 "--milestone", "-p", "--project", "--add-project", "--remove-project", "-B", "--base",
                 "-H", "--head", "-r", "--reviewer", "--add-reviewer", "--remove-reviewer", "-T",
                 "--template", "-q", "--jq", "--json", "-s", "--state", "-L", "--limit", "-A", "--author",
                 "-S", "--search", "-c", "--comments"}
ISSUE_URL = re.compile(r"/(?:issues|pull)/(\d+)(?:\D|$)")


def strip_repo_opts(words, cwd):
    """-R・--repo を外す。指したリポジトリがこのリポジトリでなければ止める。"""
    out, i = [words[0]], 1
    while i < len(words):
        w = words[i]
        if w in ("-R", "--repo"):
            check_repo(words[i + 1] if i + 1 < len(words) else "", cwd)
            i += 2
            continue
        if w.startswith("--repo="):
            check_repo(w.split("=", 1)[1], cwd)
        elif w.startswith("-R") and len(w) > 2:
            check_repo(w[2:], cwd)
        else:
            out.append(w)
        i += 1
    return out


def target_numbers(rest):
    """gh issue / gh pr の対象の番号（#12・12・URL）。オプションの値は数えない。"""
    nums, skip = [], False
    for w in rest:
        if skip:
            skip = False
            continue
        if w in GH_VALUE_OPTS:
            skip = True
            continue
        if w.startswith("-"):
            continue
        if re.fullmatch(r"#?\d+", w):
            nums.append(w.lstrip("#"))
        else:
            m = ISSUE_URL.search(w)
            if m:
                nums.append(m.group(1))
    return list(dict.fromkeys(nums))


# gh pr merge の、値を一つ取るオプション（-s・-m・-r・-d は値を取らない）
MERGE_VALUE_OPTS = {"-t", "--subject", "-b", "--body", "-F", "--body-file", "--match-head-commit",
                    "-A", "--author-email"}


def merge_target(rest):
    """gh pr merge の対象（番号・URL・ブランチ名）。なければ None（今のブランチのPR）。"""
    skip = False
    for w in rest:
        if skip:
            skip = False
            continue
        if w in MERGE_VALUE_OPTS:
            skip = True
            continue
        if w.startswith("-"):
            continue
        m = ISSUE_URL.search(w)
        return m.group(1) if m else w.lstrip("#")
    return None


def pr_base(target, cwd):
    """PRのマージ先のブランチ。確かめられなければ None。"""
    cmd = ["gh", "pr", "view"] + ([target] if target else []) + ["--json", "baseRefName", "--jq", ".baseRefName"]
    try:
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


STANCE = re.compile(r"\s*【([^】]+)】\s*(賛成|反対|意見なし)")


def when(text):
    """GitHub の日時（2026-12-16T06:00:00Z・+09:00 など）を比べられる形にする。読めなければ None。"""
    from datetime import datetime
    try:
        return datetime.fromisoformat((text or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def all_agents():
    """エージェントの名前（.claude/agents/ にある定義のファイル名）。"""
    d = os.path.join(project_dir(), ".claude", "agents")
    try:
        return sorted(f[:-3] for f in os.listdir(d) if f.endswith(".md"))
    except OSError:
        return []


def pr_consent(target, cwd):
    """PRのタイトル・出した人・コメントとレビュー・コミット。確かめられなければ None。"""
    try:
        out = subprocess.run(["gh", "pr", "view", target, "--json", "title,author,comments,reviews,commits"],
                             cwd=cwd, capture_output=True, text=True, timeout=20)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def check_merge_consent(target, cwd):
    """develop などへのマージ（第6条6）：出したエージェントだけがマージする。
    出した者以外の全員が、最後のコミットのあとに立場（賛成・反対・意見なし）を表し、
    反対が0、賛成が1以上のときだけ通す。
    数えるのは、PRを出したのと同じアカウントが書いた、「【名前】賛成」などで始まるコメントとレビュー。"""
    pr = pr_consent(target, cwd)
    if not isinstance(pr, dict) or not pr.get("title"):
        raise Stop("第6条6", "PRを出したのが誰か、立場とコミットを確かめられないため、マージを止めた")
    me = agent_name()
    if not pr["title"].startswith(tag()):
        raise Stop("第6条6", "マージするのはPRを出したエージェントだけ。ほかのエージェントや人間が出したPRはマージしない")
    others = [n for n in all_agents() if n != me]
    if not others:
        raise Stop("第6条6", "エージェントの一覧（.claude/agents/）を確かめられないため、マージを止めた")
    dates = [when(c.get("committedDate")) for c in pr.get("commits") or []]
    if not dates or None in dates:
        raise Stop("第6条6", "PRの最後のコミットの日時を確かめられないため、マージを止めた")
    last_commit = max(dates)
    login = (pr.get("author") or {}).get("login")
    said = []
    for c in pr.get("comments") or []:
        said.append((c.get("createdAt") or "", (c.get("author") or {}).get("login"), c.get("body") or ""))
    for r in pr.get("reviews") or []:
        said.append((r.get("submittedAt") or "", (r.get("author") or {}).get("login"), r.get("body") or ""))
    stance = {}
    said = [(when(t), who, body) for t, who, body in said]
    for t, who, body in sorted((x for x in said if x[0]), key=lambda x: x[0]):
        m = STANCE.match(body)
        # 最後のコミットより前の立場は数えない（直したら全員があらためて検討する）
        if not m or who != login or m.group(1) not in others or t <= last_commit:
            continue
        stance[m.group(1)] = m.group(2)
    missing = [n for n in others if n not in stance]
    if missing:
        raise Stop("第6条6", "最後のコミットのあとに、まだ立場を表していないエージェントがいる（" + "・".join(missing)
                   + "）。全員が検討するのを待つ")
    against = [n for n in others if stance[n] == "反対"]
    if against:
        raise Stop("第6条6", "「反対」の立場のエージェントがいる（" + "・".join(against) + "）。反対に応え、相談を続ける")
    if "賛成" not in stance.values():
        raise Stop("第6条6", "「賛成」のエージェントがいない（全員が意見なし）。マージしない")


def check_not_human_branch(target, cwd, what):
    base = pr_base(target, cwd)
    if base is None:
        raise Stop("第4条3", f"PRのマージ先を確かめられないため、{what}を止めた")
    if base in HUMAN_BRANCHES:
        if base == "main":
            raise Stop("第4条3", f"mainへのPRの{what}は人間が行う（最後の受け入れ）")
        raise Stop("第4条6", f"{base} ブランチは仕組みだけが書く。{what}はしない")


def check_gh(words, cwd):
    words = strip_repo_opts(words, cwd)
    sub = words[1:3]
    rest = words[3:]
    if sub == ["issue", "delete"] or sub == ["issue", "transfer"]:
        raise Stop("第4条4", "Issueの削除・ほかのリポジトリへの移動は、元に戻せないのでしない")
    # main へのマージ・承認は人間だけ（第4条3・4）。main 以外へはエージェント群に任せる
    if sub == ["pr", "merge"]:
        target = merge_target(rest)
        if target and not re.fullmatch(r"\d+", target):
            raise Stop("第4条3", "マージするPRは番号で指定する（マージ先を確かめるため）")
        check_not_human_branch(target, cwd, "マージ")
        if target:
            check_internal(target, cwd)
            check_merge_consent(target, cwd)
    if sub == ["pr", "review"] and any(a == "-a" or a.startswith("--approve") for a in rest):
        nums = target_numbers(rest)
        check_not_human_branch(nums[0] if nums else None, cwd, "承認")
    # records ブランチを相手にPRを作らない・向け直さない（第4条6）
    if sub[:1] == ["pr"] and sub[1:2] and sub[1] in ("create", "edit"):
        for b in opt_values(rest, ("-B", "--base")):
            if b in HUMAN_BRANCHES[1:]:
                raise Stop("第4条6", f"{b} ブランチは仕組みだけが書く。PRの相手にしない")
    # 閉じる・開き直す・ロックなどは、番号で指した内部のIssue・PRだけ（第6条2）
    if sub[:1] in (["issue"], ["pr"]) and sub[1:2] and sub[1] in ("close", "reopen", "lock", "unlock", "ready"):
        nums = target_numbers(rest)
        if not nums and not (sub[0] == "pr" and sub[1] == "ready"):
            raise Stop("第6条2", "対象を番号で指定する（内部のIssue・PRか確かめるため）")
        for n in nums:
            check_internal(n, cwd)
    # 許された操作だけを通す（label delete・release・workflow run などは人間が行う）
    group = words[1] if len(words) > 1 else ""
    if group not in GH_ALLOWED:
        raise Stop("第4条4", f"gh {group} は、エージェントに許された操作ではない")
    allowed = GH_ALLOWED[group]
    if allowed is not None and (len(words) < 3 or words[2] not in allowed):
        raise Stop("第4条4", f"gh {' '.join(words[1:3])} は、エージェントに許された操作ではない")
    # 外部の人が立てたIssue・PRには触らない
    if sub[:1] in (["issue"], ["pr"]) and sub[1:2] and sub[1] in ("comment", "edit", "review"):
        for n in target_numbers(rest):
            check_internal(n, cwd)
    # 名乗り：Issue・PRのタイトルと、コメントの本文は【自分の名前】で始める
    if sub[:1] in (["issue"], ["pr"]) and sub[1:2] and sub[1] in ("create", "comment", "edit", "review"):
        check_gh_naming(sub, rest, cwd)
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
    m = re.match(r"/?repos/([^/]+/[^/]+)", endpoint)
    if m and m.group(1) != "{owner}/{repo}":
        check_repo(m.group(1), cwd)
    fields = {}
    for i, a in enumerate(args):
        if a in ("-f", "-F", "--field", "--raw-field") and i + 1 < len(args) and "=" in args[i + 1]:
            k, v = args[i + 1].split("=", 1)
            fields[k] = v
    m = re.search(r"/issues/(\d+)/(comments|labels)(/|$)", endpoint)
    if m and method in ("POST", "PUT", "DELETE"):
        check_internal(m.group(1), cwd)
        if m.group(2) == "comments" and method == "POST":
            if "--input" in args:
                raise Stop("第13条", "--input では名乗りを確かめられない。-f body=… で渡す")
            check_tagged(fields.get("body", ""), "コメントの本文")
        return
    if re.search(r"/issues$", endpoint) and method == "POST":
        if "--input" in args:
            raise Stop("第13条", "--input では名乗りを確かめられない。-f title=… で渡す")
        check_tagged(fields.get("title", ""), "Issueのタイトル")
        return
    raise Stop("第4条4", "gh api で変えてよいのは、Issueの作成と、内部のIssue・PRへのコメントとラベルだけ")


def check_bash(cmd, cwd, depth=0):
    if depth > 5:
        raise Stop("第4条4", "入れ子の深いコマンドは確かめきれないため止めた")
    depth += 1
    # 第4条6：コマンド経由で保護されたファイルを書き換えない
    for target in REDIRECT.findall(cmd):
        if any(n in target for n in PROTECTED_NAMES):
            raise Stop("第4条6", f"{target} への書き込みは人間だけが行う")
    if any(n in cmd for n in PROTECTED_NAMES) and WRITE_VERBS.search(cmd):
        raise Stop("第4条6", "保護されたファイルを書き換えうるコマンドなので止めた（読むだけなら Read や cat・grep を使う）")
    # GH_REPO=… で、ほかのリポジトリを指していないか
    for m in re.finditer(r"\bGH_REPO=(['\"]?)([^\s'\";|&]+)\1", cmd):
        check_repo(m.group(2), cwd)
    # $( … )・` … `・<( … ) の中のコマンドも調べる
    for m in SUBST.finditer(cmd):
        inner = next(g for g in m.groups() if g is not None)
        if inner.strip():
            check_bash(inner, cwd, depth)
    uses_gh_text = False
    for words in segments(cmd):
        words = unwrap(words)
        if not words:
            continue
        # bash -c '…'・eval '…' の中のコマンドも調べる
        if words[0] in SHELLS and "-c" in words[1:]:
            i = words.index("-c")
            if i + 1 < len(words):
                check_bash(words[i + 1], cwd, depth)
            continue
        if words[0] == "eval":
            check_bash(" ".join(words[1:]), cwd, depth)
            continue
        if words[0] == "git":
            git_cwd, words = git_words(words, cwd)
            if words[1:2] == ["push"]:
                check_git_push(words, git_cwd)
        if words[0] == "gh":
            check_gh(words, cwd)
            if any(w in ("issue", "pr", "api") for w in words[1:3]):
                uses_gh_text = True
    # 第4条1：公開されるIssue・PR・コメントに個人情報らしき文字列を書かない
    if uses_gh_text:
        check_personal_info(cmd, "公開されるIssue・PRに書こうとした：")


def git_words(words, cwd):
    """git の前置きのオプション（-C・-c など）を外す。-C があれば、その場所を返す。"""
    i, where = 1, cwd
    while i < len(words) and words[i].startswith("-"):
        w = words[i]
        if w in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"):
            if w == "-C" and i + 1 < len(words):
                where = os.path.join(where, words[i + 1])
            i += 2
        else:
            i += 1
    return where, ["git"] + words[i:]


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
    AGENT["name"] = (data.get("agent_type") or "").split(":")[-1] or None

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
