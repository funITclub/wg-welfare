# GitHub から WG のチケット（Issue と Projects の項目）と PR を読む。書き込みはしない。
#
# 鍵は次の順に探す。
#   本番（homepage の中）… GitHub App（GITHUB_APP_ID / GITHUB_APP_PRIVATE_KEY）。
#                          トークンは、この WG のリポジトリの読み取りだけに絞って毎回取る
#   手元の開発          … 環境変数 GITHUB_TOKEN（GITHUB_TOKEN=$(gh auth token) で起動する）
# どちらも無ければ NotConfigured。活動ページは「GitHub に繋がっていません」と出して動く。
#
# PR は App に「Pull requests: Read-only」があるときだけ権限を求める。PR を読めなくても
# チケットは出す（pulls が None になり、PR の画面は「読めません」と出す）。

import json
import logging
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger(__name__)

API = 'https://api.github.com'
HEADERS = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}
TIMEOUT = 15
MAX_PAGES = 5  # 500 件まで読む

ISSUES_QUERY = '''
query($owner: String!, $name: String!, $cursor: String, $withProject: Boolean!) {
  repository(owner: $owner, name: $name) {
    issues(first: 100, after: $cursor, states: [OPEN, CLOSED],
           orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title url bodyHTML state stateReason createdAt updatedAt closedAt
        comments { totalCount }
        parent { number }
        labels(first: 20) { nodes { name } }
        projectItems(first: 10) @include(if: $withProject) {
          nodes {
            project { number }
            fieldValues(first: 20) {
              nodes {
                ... on ProjectV2ItemFieldSingleSelectValue {
                  optionId name field { ... on ProjectV2FieldCommon { name } }
                }
                ... on ProjectV2ItemFieldDateValue {
                  date field { ... on ProjectV2FieldCommon { name } }
                }
                ... on ProjectV2ItemFieldNumberValue {
                  number field { ... on ProjectV2FieldCommon { name } }
                }
              }
            }
          }
        }
      }
    }
  }
}
'''

# PR。書いた人・レビューした人・コメントの本文は読まない（公開のページに出さないため）
PULLS_QUERY = '''
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: 100, after: $cursor, states: [OPEN, CLOSED, MERGED],
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title url bodyHTML state isDraft reviewDecision
        createdAt updatedAt closedAt mergedAt
        changedFiles additions deletions
        comments { totalCount }
        closingIssuesReferences(first: 20) { nodes { number repository { name } } }
      }
    }
  }
}
'''

PROJECT_QUERY = '''
query($owner: String!, $number: Int!) {
  organization(login: $owner) {
    projectV2(number: $number) {
      title url
      fields(first: 30) {
        nodes { ... on ProjectV2SingleSelectField { name options { id name description } } }
      }
    }
  }
}
'''


class GitHubError(Exception):
    """GitHub から読めなかった（通信の失敗・権限が無い・想定外の応答）。"""


class NotConfigured(GitHubError):
    """鍵が無い（手元の開発で GITHUB_TOKEN を渡していない）。"""


def owner():
    return getattr(settings, 'GITHUB_ORG', '') or 'funITclub'


def _call(method, url, token_header, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, method=method, headers={
        **HEADERS, 'Authorization': token_header, 'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            status, raw = response.status, response.read()
    except HTTPError as e:
        status, raw = e.code, e.read()
    except (URLError, TimeoutError, OSError) as e:
        raise GitHubError(f'{method} api.github.com に接続できませんでした') from e
    try:
        return status, json.loads(raw or b'{}')
    except ValueError as e:
        raise GitHubError(f'{method} api.github.com の応答を読めませんでした（{status}）') from e


def _app_token(repo, with_project):
    """GitHub App のトークン。この WG のリポジトリの Issues（と PR・org の Projects）の読み取りだけに絞る。

    (トークン, PR の読み取りを求めたか) を返す。App に PR の権限が無ければ求めない
    （無い権限を求めるとトークンごと断られ、チケットも読めなくなるため）。
    """
    import jwt  # 本番（homepage）にだけある。手元では GITHUB_TOKEN を使うので要らない

    now = int(time.time())
    app_jwt = jwt.encode({'iat': now - 60, 'exp': now + 9 * 60, 'iss': settings.GITHUB_APP_ID},
                         settings.GITHUB_APP_PRIVATE_KEY, algorithm='RS256')
    header = f'Bearer {app_jwt}'
    status, body = _call('GET', f'{API}/orgs/{owner()}/installation', header)
    if status != 200:
        raise GitHubError(f'GitHub App が org に入っていません（{status}）')
    permissions = {'issues': 'read'}
    with_pulls = bool((body.get('permissions') or {}).get('pull_requests'))
    if with_pulls:
        permissions['pull_requests'] = 'read'
    if with_project:
        permissions['organization_projects'] = 'read'
    status, body = _call('POST', f'{API}/app/installations/{body["id"]}/access_tokens', header,
                         {'repositories': [repo], 'permissions': permissions})
    if status != 201:
        raise GitHubError(f'GitHub App のトークンを受け取れませんでした（{status}）')
    return body['token'], with_pulls


def _token(repo, with_project):
    """(トークン, PR の読み取りを求めたか)。手元の GITHUB_TOKEN は利用者の権限なので、PR も読める。"""
    if getattr(settings, 'GITHUB_APP_ID', '') and getattr(settings, 'GITHUB_APP_PRIVATE_KEY', ''):
        return _app_token(repo, with_project)
    if os.environ.get('GITHUB_TOKEN'):
        return os.environ['GITHUB_TOKEN'], True
    raise NotConfigured('GitHub の鍵がありません')


def _graphql(token, query, variables):
    status, body = _call('POST', f'{API}/graphql', f'Bearer {token}',
                         {'query': query, 'variables': variables})
    if status != 200 or body.get('errors'):
        errors = '; '.join(e.get('message', '') for e in body.get('errors', []))[:300]
        raise GitHubError(f'GitHub から読めませんでした（{status} {errors}）')
    return body['data']


def _pages(token, query, repo, key, variables=None):
    """リポジトリの issues / pullRequests を、新しく更新された順に MAX_PAGES ページまで読む。"""
    nodes, cursor = [], None
    for _ in range(MAX_PAGES):
        data = _graphql(token, query, {
            'owner': owner(), 'name': repo, 'cursor': cursor, **(variables or {})})
        if not data.get('repository'):
            raise GitHubError(f'リポジトリ {owner()}/{repo} が見えません')
        page = data['repository'][key]
        nodes.extend(page['nodes'])
        if not page['pageInfo']['hasNextPage']:
            break
        cursor = page['pageInfo']['endCursor']
    return nodes


def fetch(repo, project_number=None):
    """リポジトリの Issue（PR は含まない）・PR と、Project の項目の定義を読む。

    返すのは GitHub の応答をほぼそのまま並べたもの（tickets.build が読む）。
    キャッシュに入れるので、JSON にできる形だけにする。
    PR を読めなかったとき（App に権限が無い・PR だけ失敗した）は pulls を None にする。
    """
    with_project = project_number is not None
    token, with_pulls = _token(repo, with_project)
    issues = _pages(token, ISSUES_QUERY, repo, 'issues', {'withProject': with_project})

    pulls = None
    if with_pulls:
        try:
            pulls = _pages(token, PULLS_QUERY, repo, 'pullRequests')
        except GitHubError as e:
            logger.warning('活動ページの PR を GitHub から読めませんでした: %s', e)

    project = None
    if with_project:
        data = _graphql(token, PROJECT_QUERY, {'owner': owner(), 'number': project_number})
        project = (data.get('organization') or {}).get('projectV2')
        if not project:
            raise GitHubError(f'Project {project_number} が見えません')
    return {'issues': issues, 'pulls': pulls, 'project': project}
