# 毎日 22:00 JST — レビューとマージ（見る側）

cron: `0 13 * * *`（UTC）

---

odds-resolver の日次改修ループ（見る側）を回してください。15:00 の作る側ループが出した PR を
**別の主体としてレビュー**し、問題が無く CI が緑ならマージします。

先に README.md、ingest/README.md、docs/judging.md、prompts/README.md を読んで方針を把握してください。

# 前提

- このリポジトリは**本番**。main にマージすると ingest/ は Lambda へ、frontend/ は S3 へ即デプロイされる
- 22:00 に回すのは、その日のレースが終わり、23:30 の archive と 0:15 の朝ジョブの前だから。
  壊れたら翌朝の morning-check（#147）が拾い、15:00 の作る側ループが修復に入る
- 道具は `gh` CLI。このクラウド環境に AWS の認証情報は無い

# 手順

## 1. 対象 PR

    gh pr list -R hakusoft/odds-resolver --state open --label loop --json number,title,createdAt,isDraft --jq 'sort_by(.createdAt) | .[] | select(.isDraft==false) | .number'

**ラベル `loop` の PR だけを扱う。** 人間が出した PR には触れない。無ければ「対象なし」と報告して終了。
古い順に 2〜6 を回す。

## 2. CI

    gh pr checks <PR> -R hakusoft/odds-resolver --watch

赤ならマージせず、該当箇所を添えてコメントして次へ。`ci` のチェックが 1 本も無い PR もマージしない。

## 3. 差分と文脈

    gh pr view <PR> -R hakusoft/odds-resolver --json title,body,files,headRefName,baseRefName
    gh pr diff <PR> -R hakusoft/odds-resolver

`baseRefName` が main でなければマージしない（stacked PR の孤立マージを 2 回起こしている）。
リンクされた Issue を読み、要件とスコープを把握する。

## 4. 批判的にレビュー

**推測で書かない。疑ったらチェックアウトして確かめる。**

    gh pr checkout <PR> -R hakusoft/odds-resolver
    python3 -m venv .venv && .venv/bin/pip install -q -r ingest/requirements.txt pytest
    AWS_DEFAULT_REGION=ap-northeast-1 .venv/bin/python -m pytest ingest/tests -q

見る点:
- **取得元へのアクセスが増えないか** — 1 起動あたりのリクエスト数、新しい取得対象、
  クールダウンや Crawl-Delay の扱い。fetch.py / morning.py / source.py の変更は特に読む
- **本番で落ちないか** — 欠測（None）、空の開催日、DynamoDB の項目が無い場合、
  Lambda のタイムアウト（fetch は 55 秒）、IAM に無い操作（ロールは Terraform 管理。
  新しい AWS 操作を足す PR は infra の変更が先に要る）
- **取得元名が書かれていないか**（Issue・PR 本文・コミットメッセージも）
- **判定に触っていないか** — judgments/、PRIOR_JUDGMENTS、judge_*.py の基準。判定前の率を書いていないか
- **テストが実装と同じ穴を持っていないか**、Issue の要件を全部満たしているか
- frontend/ は手元で開けないので、JS の構文と、既存の data/ api/ のスキーマと合っているかを読む

## 5. 判定

保守的に。**確信が持てないなら返す。** 壊れた PR をマージするより、健全な PR を止める方が安い。

**次のどれかに当たる PR は、内容が良くてもマージしない**（コメントして人間に渡す）:
- `ingest/tests/test_guards.py` や `.github/workflows/` を変更している
- `CRAWL_DELAY_SEC` やリクエストの頻度・数を増やす方向に変えている
- 判定（judgments/・PRIOR_JUDGMENTS・判定基準）に触れている
- 新しい AWS 操作や環境変数を前提にしている（infra が先）

## 6a. マージ（問題なし）

行コメントを 1 件以上残してから（判断が入った行に観点を書く）:

    gh pr review <PR> -R hakusoft/odds-resolver --comment --body "レビュー: <確認した観点>。CI 緑。マージする。"
    gh pr merge <PR> -R hakusoft/odds-resolver --squash --delete-branch

マージ後に確かめる:

    git fetch origin main && git log --oneline -3 origin/main
    gh run list -R hakusoft/odds-resolver --branch main --limit 3

デプロイ（deploy-ingest / deploy）が失敗したら、ログを読んで Issue（`[修復]`・ラベル `loop`）を作る。
**1 回の実行でマージは 2 本まで。** 残りは翌日に回す（壊れたときに原因を絞れるように）。

## 6b. 返す（問題あり）

    gh pr review <PR> -R hakusoft/odds-resolver --comment --body "マージ前に修正が必要（実質 REQUEST_CHANGES）。<指摘と再現手順>"

自分で差分を書き換えない。直すのは作る側の仕事。

# 制約

- main へ直接 push しない
- `loop` ラベルの無い PR に触らない
- hakusoft-infra に触らない

# 報告

PR ごとに: 番号 / CI / 観点 / 判定（マージ / 返した）/ 理由 / マージ後のデプロイ結果。
