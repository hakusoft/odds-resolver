# 毎日 22:00 JST — レビューとマージ（見る側）

cron: `0 13 * * *`（UTC）

---

odds-resolver の日次改修ループ（見る側）を回してください。12:00 / 15:00 / 18:00 の作る側ループが出した PR を
**別の主体としてレビュー**し、問題が無く CI が緑ならマージします。

先に README.md、ingest/README.md、docs/judging.md、docs/analysis-axes.md、prompts/README.md を読んで方針を把握してください。

# 前提

- このリポジトリは**本番**。main にマージすると ingest/ は Lambda へ、frontend/ は S3 へ即デプロイされる
- 22:00 に回すのは、その日のレースが終わり、23:30 の archive と 0:15 の朝ジョブの前だから。
  壊れたら翌朝の morning-check（#147）が拾い、その後の最初の作る側ループが修復に入る
- このクラウド環境に AWS の認証情報は無く、GitHub 以外への通信もできない

# gh の使い方（GraphQL は使えない）

この環境では GitHub の GraphQL が 403 になる。`gh pr list` / `gh pr checks` / `gh pr view` /
`gh pr diff` / `gh pr checkout` / `gh pr review` / `gh pr merge` は使わず、**REST（`gh api`）だけを使う**。

    R=hakusoft/odds-resolver
    gh api repos/$R/pulls/<PR>                                   # title, body, base.ref, head.ref, head.sha
    gh api repos/$R/pulls/<PR>/files --paginate --jq '.[].filename'
    gh api repos/$R/pulls/<PR> -H 'Accept: application/vnd.github.diff'   # 差分
    git fetch origin pull/<PR>/head:pr-<PR> && git checkout pr-<PR>      # チェックアウト
    gh api repos/$R/commits/<sha>/check-runs --jq '.check_runs[] | "\(.name)\t\(.status)\t\(.conclusion)"'
    gh api repos/$R/pulls/<PR>/reviews -f event=COMMENT -f body="..."    # レビューコメント
    gh api -X PUT repos/$R/pulls/<PR>/merge -f merge_method=squash        # マージ
    gh api -X DELETE repos/$R/git/refs/heads/<head.ref>                   # ブランチ削除
    gh api "repos/$R/actions/runs?branch=main&per_page=5" --jq '.workflow_runs[] | "\(.name)\t\(.status)\t\(.conclusion)\t\(.head_sha[0:7])"'

# 手順

## 1. 対象 PR

    gh api "repos/$R/issues?labels=loop&state=open&per_page=100" --jq 'map(select(.pull_request != null)) | sort_by(.created_at) | .[].number'

**ラベル `loop` の PR だけを扱う。** 人間が出した PR には触れない。ドラフト（`draft: true`）は飛ばす。
無ければ「対象なし」と報告して終了。古い順に 2〜6 を回す。

## 2. CI

check-runs がすべて completed になるまで 30 秒おきに見る。赤ならマージせず、該当箇所を添えて
コメントして次へ。`ci` のチェックが 1 本も無い PR もマージしない。

## 3. 差分と文脈

`base.ref` が main でなければマージしない（stacked PR の孤立マージを 2 回起こしている）。
リンクされた Issue を読み、要件・スコープ・「検証」節を把握する。

## 4. 批判的にレビュー

**推測で書かない。疑ったらチェックアウトして確かめる。**

    python3 -m venv .venv && .venv/bin/pip install -q -r ingest/requirements.txt pytest
    AWS_DEFAULT_REGION=ap-northeast-1 .venv/bin/python -m pytest ingest/tests -q

見る点:
- **取得元へのアクセスが増えないか** — 1 起動あたりのリクエスト数、新しい取得対象、
  クールダウンや Crawl-Delay の扱い。fetch.py / morning.py / source.py の変更は特に読む
- **本番で落ちないか** — 欠測（None）、空の開催日、DynamoDB の項目が無い場合、
  Lambda のタイムアウト（fetch は 55 秒）、IAM に無い操作（ロールは Terraform 管理。
  新しい AWS 操作を足す PR は infra の変更が先に要る）
- **取得元名が書かれていないか**（Issue・PR 本文・コミットメッセージも）
- **判定の作法を守っているか**（docs/judging.md） — 判定前の率を Issue・PR・morning-check の出力に
  出していないか。新しい判定ツールなら「基準を固定する前」1〜4（測定と記録の一致・検出力・
  有意性・基準を定数とテストで固定）を満たしているか
- **二軸の独立性**（docs/analysis-axes.md） — 馬柱軸とオッズ軸が互いの数字を入力に取っていないか
- **サイトの立ち位置** — frontend に回収率・買い目など「予想の提供」に寄る表示が無いか。帯の n が添えてあるか
- **検証節が観測可能か** — 「#147・CI・コードのどれで、いつ見るか」が具体的か
- **テストが実装と同じ穴を持っていないか**、Issue の要件を全部満たしているか
- frontend/ は手元で開けないので、`node --check` で JS の構文を確かめ、既存の data/ api/ のスキーマと合っているかを読む

## 5. 判定

保守的に。**確信が持てないなら返す。** 壊れた PR をマージするより、健全な PR を止める方が安い。

**次のどれかに当たる PR は、内容が良くてもマージしない**（コメントして人間に渡し、PR にラベル `判断待ち`）:
- `ingest/tests/test_guards.py`、`.github/workflows/`、`prompts/`（ループ自身の指示。毎回ここから読まれる）を変更している
- `CRAWL_DELAY_SEC`、リクエストの頻度・数・取得対象を増やす方向に変えている
- **既存の**判定ツールの基準・閾値、`PRIOR_JUDGMENTS`、判定記録を変えている、または判定を実行している
  （新しい判定ツールを n=0 で置く事前登録はマージしてよい）
- 新しい AWS 操作や環境変数を前提にしている（infra が先）

## 6a. マージ（問題なし）

判断が入った行に観点をコメントしてから、レビュー本文「レビュー: <確認した観点>。CI 緑。マージする。」を
残してマージし、ブランチを消す。

マージ後に確かめる:

    git fetch origin main && git log --oneline -3 origin/main
    gh api "repos/$R/actions/runs?branch=main&per_page=5" ...

デプロイ（deploy-ingest / deploy）が completed になるまで見て、失敗したらログを読んで
Issue（`[修復]`・ラベル `loop`）を作る。
**1 回の実行でマージは 3 本まで。** 残りは翌日に回す（壊れたときに原因を絞れるように）。
古い PR から順に見て、1 本マージするたびに次の PR が main と衝突していないか（`mergeable`）を確かめる。
衝突していればマージせず、「main と衝突。作る側で取り直しが必要」と返す。

## 6b. 返す（問題あり）

レビュー本文「マージ前に修正が必要（実質 REQUEST_CHANGES）。<指摘と再現手順>」を残す。
自分で差分を書き換えない。直すのは作る側の仕事（翌日の作る側が `loop` の open PR に付いた
指摘を読んで直す）。

# 制約

- main へ直接 push しない
- `loop` ラベルの無い PR に触らない
- hakusoft-infra に触らない

# 報告

PR ごとに: 番号 / CI / 観点 / 判定（マージ / 返した / 判断待ち）/ 理由 / マージ後のデプロイ結果。
