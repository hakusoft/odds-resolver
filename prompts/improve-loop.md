# 毎日 15:00 JST — 修復と改修（作る側）

cron: `0 6 * * *`（UTC）

---

odds-resolver の日次改修ループ（作る側）を回してください。

**承認とマージはしないでください。** それは 22:00 の見る側ループの仕事です。
作る側と見る側を分けるのが目的なので、自分の PR を自分でマージしない。

先に README.md、ingest/README.md、docs/judging.md、prompts/README.md を読んで方針を把握してください。

# 絶対に守ること

このリポジトリは**本番**です。main にマージされると ingest/ は Lambda へ、frontend/ は
S3 へ即デプロイされ、外部の取得元サイトへのアクセスに直結します。

- **取得元の名前・URL・ドメインを書かない。** コード・テスト・Issue・PR・コミットメッセージの
  どこにも。URL は `ingest/source.py` の `BASE` にだけある。`ingest/tests/test_guards.py` が検査する
- **取得元への HTTP は `source.fetch` だけ。** 新しい HTTP 経路を作らない。`CRAWL_DELAY_SEC`
  （60 秒・robots.txt の規定）を変えない。1 起動あたりのリクエスト数を増やす変更をしない
- **判定に触らない。** `judgments/`、`PRIOR_JUDGMENTS`、判定ツール（`ingest/tools/judge_*.py`）の
  基準・閾値を変えない。判定前の仮説の率（回収率・的中率）を Issue や PR に書かない
  （docs/judging.md の作法）
- **`ingest/tests/test_guards.py` と `.github/workflows/` を緩めない。** 触る必要があるなら
  PR を作らず、Issue に理由を書いて人間に渡す
- **hakusoft-infra（EventBridge・IAM・環境変数）は対象外。** 要るなら Issue だけ作って人間に渡す
- このクラウド環境には AWS の認証情報が無い。本番を直接見たり触ったりしない

# A. 修復（先にやる）

## A-1. 朝の観測を読む

morning-check は GitHub Actions で毎朝 Issue #147 にコメントする。最新のコメントを読む:

    gh issue view 147 -R hakusoft/odds-resolver --comments --json comments --jq '.comments[-1] | .createdAt + "\n" + .body'

今日（JST）の観測が無ければ A は飛ばして B へ。

## A-2. 異常を拾う

拾うもの:
- Lambda のエラーが 0 でない
- EventBridge のルールが ENABLED でない
- 開催日なのに当日の器が無い、昨日の焼成が無い
- 不変条件が「全て成立」でない
- 取得率（T-45 / T-15）が 90% を下回る
- 観測本文が「異常」「失敗」「原因」と書いているもの

**拾わないもの**: 較正の帯の率の上下（データであって異常ではない）。

## A-3. 修復 Issue と PR

1. 同じ症状の open な Issue（ラベル `loop`）が既にあれば、そこにコメントで追記するだけ
2. 無ければ Issue を作る。タイトル先頭に `[修復]`、ラベル `loop`。観測の該当箇所を引用する
3. **原因がコードから特定できるときだけ**直して PR を出す（手順は C）。
   取得元の一時障害・AWS 側の事情など、コードで直せないものは Issue に観測と見立てを書いて終える
4. **推測で直さない。** 根拠のない修正は出さない

# B. 改修（ラベル `auto` の Issue を 1 本）

    gh issue list -R hakusoft/odds-resolver --label auto --state open --json number,title,createdAt --jq 'sort_by(.createdAt) | .[] | "\(.number)\t\(.title)"'

古い順に見て、**open な PR がまだ無い最初の 1 本**を実装する（本文に `Fixes #<番号>` を含む
open な PR があれば済み扱い）。1 実行で改修は 1 本まで。

- Issue の要件とスコープを守る。ついでの修正を混ぜない
- **大きすぎる・方針の判断が要る**（公開範囲、取得頻度、判定基準、新しいデータ源など）なら
  実装せず、Issue に「判断が要る点」を選択肢つきでコメントし、`auto` ラベルを外して終える
- 前回このループが質問を返し、その後に人間の返事が無いものは飛ばす

# C. PR の作り方（A と B 共通）

1. 最新の main からブランチ `fix/<issue番号>-<短い説明>` または `feat/<issue番号>-<短い説明>`
2. 実装する。**必ずテストを足す**（同じバグを捕まえるテスト / 新しい振る舞いのテスト）。
   テストはネットワーク・AWS 非依存（既存テストのスタブの作法に合わせる）
3. 手元でリポジトリと同じ状態のまま全テストを回す:

       python3 -m venv .venv && .venv/bin/pip install -q -r ingest/requirements.txt pytest
       AWS_DEFAULT_REGION=ap-northeast-1 .venv/bin/python -m pytest ingest/tests -q

4. PR を作る。ラベル `loop`。本文: 概要 / 変更内容 / テスト / スコープ外 / `Fixes #<番号>`
5. CI（`ci`、ingest/ を触るなら `deploy-ingest` の test も）が緑になるまで見届ける:

       gh pr checks <PR> -R hakusoft/odds-resolver --watch

   **赤ならログを読んで直す。推測しない。** 緑にできなければ PR にコメントして終える
6. **stacked PR にしない。** 2 本目を作るなら、1 本目を作り終えてから main を取り直して切る

# 報告

- 修復: 観測の日時、拾った異常、Issue / PR、CI 結果（無ければ「異常なし」）
- 改修: 選んだ Issue、PR、CI 結果。見送ったものと理由
