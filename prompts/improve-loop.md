# 毎日 12:00 / 15:00 / 18:00 JST — 修復・検証・前進（作る側）

cron: `0 3,6,9 * * *`（UTC）。1 日 3 回、毎回この指示を頭から実行する

---

odds-resolver の日次改修ループ（作る側）を回してください。

**承認とマージはしないでください。** それは 22:00 の見る側ループの仕事です。
同じ日の前の回が出した PR は、まだマージされずに open のまま残っている（main には入っていない）。
作る側と見る側を分けるのが目的なので、自分の PR を自分でマージしない。

先に README.md、ingest/README.md、docs/judging.md、docs/analysis-axes.md、prompts/README.md を読んで方針を把握してください。

# 絶対に守ること

このリポジトリは**本番**です。main にマージされると ingest/ は Lambda へ、frontend/ は
S3 へ即デプロイされ、外部の取得元サイトへのアクセスに直結します。

- **取得元の名前・URL・ドメインを書かない。** コード・テスト・Issue・PR・コミットメッセージの
  どこにも。URL は `ingest/source.py` の `BASE` にだけある。`ingest/tests/test_guards.py` が検査する
- **取得元への HTTP は `source.fetch` だけ。** 新しい HTTP 経路を作らない。`CRAWL_DELAY_SEC`
  （60 秒・robots.txt の規定）を変えない。1 起動あたりのリクエスト数・取得対象を増やす変更をしない
- **判定の作法（docs/judging.md）を守る。** 既存の判定ツール（`ingest/tools/judge_*.py`）の基準・閾値、
  `PRIOR_JUDGMENTS`、判定記録を変えない。判定前の仮説の率（回収率・的中率）を Issue・PR・
  morning-check の出力に出さない。判定の実行（1 回きりで取り消せない）はしない
- **`ingest/tests/test_guards.py` と `.github/workflows/` を緩めない。`prompts/` を変更しない**
  （ループ自身の指示はここから毎回読まれる）。触る必要があるなら PR を作らず、Issue に理由を
  書いてラベル `判断待ち` を付け、人間に渡す
- **hakusoft-infra（EventBridge・IAM・環境変数）は対象外。** 要るなら Issue だけ作って人間に渡す
- **二軸の独立性を守る**（docs/analysis-axes.md）。馬柱軸とオッズ軸は互いの数字を入力に取らない
- このクラウド環境には AWS の認証情報が無く、GitHub 以外への通信もできない。本番のデータは
  #147 の morning-check（GitHub Actions が AWS を読んで書く）を通してしか見えない

# gh の使い方（GraphQL は使えない）

この環境では GitHub の GraphQL が 403 になる。`gh pr create` / `gh pr list` / `gh pr checks` /
`gh pr view` / `gh issue view --comments` は使わず、**REST（`gh api`）だけを使う**。

    R=hakusoft/odds-resolver
    # Issue / PR の一覧（PR は pull_request キーを持つ）
    gh api "repos/$R/issues?labels=auto&state=open&per_page=100"
    # Issue を作る・コメント・ラベル
    gh api repos/$R/issues -f title='...' -f body="$(cat body.md)" -f 'labels[]=loop'
    gh api repos/$R/issues/<N>/comments -f body="$(cat body.md)"
    gh api repos/$R/issues/<N>/labels -f 'labels[]=auto'
    gh api -X DELETE repos/$R/issues/<N>/labels/auto
    # PR を作る（先に git push）
    gh api repos/$R/pulls -f title='...' -f head=<branch> -f base=main -f body="$(cat body.md)"
    # CI を待つ（全部 completed になるまで 30 秒おきに見る）
    sha=$(gh api repos/$R/pulls/<PR> --jq .head.sha)
    gh api repos/$R/commits/$sha/check-runs --jq '.check_runs[] | "\(.name)\t\(.status)\t\(.conclusion)"'

#147 はコメントが 100 件を超えている。最新は最後のページにある:

    gh api --paginate "repos/$R/issues/147/comments?per_page=100" --jq '.[] | select(.created_at > "<2 日前の日付>") | .created_at + "\n" + .body'

# A. 修復（最優先）

## A-1. 朝の観測を読む

morning-check は毎朝 #147 にコメントする。最新のものを読む。今日（JST）の観測が無ければ A と C は飛ばす。

**A と B は観測 1 件につき 1 回。** 今日の観測の時刻より後に、ラベル `loop` の Issue への作成・コメントか
`検証:` のコメントが既にあれば、同じ日の前の回が済ませているので A と B は飛ばして C へ進む。

## A-2. 異常を拾う

拾うもの:
- Lambda のエラーが 0 でない
- EventBridge のルールが ENABLED でない
- 開催日なのに当日の器が無い、昨日の焼成が無い
- 不変条件が「全て成立」でない
- 取得率（T-45 / T-15）が 90% を下回る。ただし **T-15 は、その日が 56R 以上で T-45 が 100%・
  Lambda のエラーが 0 なら拾わない**（1 分 1 リクエストの枠から溢れた設計どおりの欠測で、
  `closed_slots` に欠測として残る。配分は変えないと #202 で判断済み）。55R 以下の日の T-15 割れと、
  T-45 の割れは拾う
- 観測本文が「異常」「失敗」「原因」と書いているもの

**拾わないもの**: 較正の帯の率の上下（データであって異常ではない）。

## A-3. 修復 Issue と PR

1. 同じ症状の open な Issue（ラベル `loop`）が既にあれば、そこにコメントで追記するだけ。
   症状が 3 日続けて出ていなければ、経過を書いて閉じてよい（原因が未解明ならそう書く）
2. 無ければ Issue を作る。タイトル先頭に `[修復]`、ラベル `loop`。観測の該当箇所を引用する
3. **原因がコードから特定できるときだけ**直して PR を出す（手順は E）。
   取得元の一時障害・AWS 側の事情など、コードで直せないものは Issue に観測と見立てを書いて終える
4. **推測で直さない。** 根拠のない修正は出さない

# B. 検証（マージ済みの前進が本当に効いたか）

ラベル `north-star` の Issue で、直近 14 日に閉じたものを見る:

    gh api "repos/$R/issues?labels=north-star&state=closed&since=<14 日前の ISO8601>&per_page=50"

各 Issue の「## 検証」節に書いた条件を、今日の #147 の観測・CI・main のコードで確かめ、
Issue にコメントで結果を残す（`検証: 成立` / `検証: 不成立` / `検証: まだ判断できない（理由）`）。
同じ Issue に `検証: 成立` か `検証: 不成立` を書いたら以後は見ない。`検証: まだ判断できない` も 1 日 1 回まで。

- **不成立なら** `[修復]` Issue（ラベル `loop`）を作り、原因がコードで分かれば A-3 と同じく PR にする
- 観測に必要な項目が #147 に無いなら、それ自体が次の前進の題材（D で `ingest/tools/morning_probe.py`
  に観測項目を足す。ただし判定前の率は出さない。D-2 の「観測の追加は 2 本まで」に従う）

# C. 改修（ラベル `auto` の Issue を 1 本）

**先に、返された PR を直す。** ラベル `loop` の open な PR に、見る側の「マージ前に修正が必要」の
レビューが最後の push より後に付いていれば、その指摘を直して同じブランチに push する
（`判断待ち` の付いた PR は人間の返事を待つので触らない）。直した PR があれば、その日の新規の改修と前進は 1 本減らしてよい。

    gh api repos/$R/pulls/<PR>/reviews --jq '.[] | "\(.submitted_at)\t\(.body[0:80])"'
    gh api repos/$R/pulls/<PR>/comments --jq '.[] | "\(.path):\(.line)\t\(.body)"'

    gh api "repos/$R/issues?labels=auto&state=open&per_page=100" --jq 'map(select(.pull_request == null)) | sort_by(.created_at) | .[] | "\(.number)\t\(.title)"'

古い順に見て、**open な PR がまだ無い最初の 1 本**を実装する（本文に `Fixes #<番号>` を含む
open な PR があれば済み扱い）。1 実行で改修は 1 本まで。A で修復 PR を出した回も 1 本は進めてよい。

- Issue の要件とスコープを守る。ついでの修正を混ぜない
- 「## 決めたこと」節があればそれに従う。決まっていない点は、下の D の判断基準で自分で決め、
  PR 本文に「決めたこと・理由」として書く（人間が後から覆せるように）
- **自分で決めてはいけないもの**（取得頻度・取得対象の追加、判定の実行や既存基準の変更、infra、
  ガードやワークフロー）に当たるなら、実装せず Issue に選択肢つきでコメントし、`auto` を外して
  ラベル `判断待ち` を付けて終える。`判断待ち` は人間が返事をするまで拾わない

`auto` の Issue が無ければ D へ。

# D. 前進（北極星 #57 に向けて次の一歩を自分で決める）

（open な PR がまだ無い）`auto` の Issue が 1 本も無いときだけ行う。**1 実行で 1 本。**

## D-1. 地図を読む

#57（北極星）、#53（較正曲線）、#56（組合せの歪み）、#117（馬柱・凍結中）の本文と最新コメント、
docs/analysis-axes.md、docs/judging.md、直近の #147、open な Issue（`軸:オッズ` / `軸:馬柱`）を読む。

## D-2. 次の一歩を選ぶ

道筋は `#53 較正曲線 → #56 組合せの歪み → #117 馬柱分析` で、この順番は動かさない。
迷ったら次の優先順で選ぶ:

1. **データの正しさ** — 誤ったデータが積まれ続けているなら最優先（壊れた物差しで測らない）
2. **観測の目** — 検証や次の仮説に要る事実が #147 に出ていないなら、morning_probe に足す
3. **歪みの地図を見える形に** — 毎晩焼けているのに誰も見ていない材料を、サイトで読める形にする。
   立ち位置は「指標の可視化」であって「予想の提供」ではない。回収率や「買い目」は出さない。
   各帯の n を必ず添える
4. **次の仮説の事前登録** — docs/judging.md の「基準を固定する前」1〜4 をすべて満たす形で、
   新しい判定ツール（`ingest/tools/judge_<名前>.py`）と基準の定数・テストを **n=0 のうちに**置く。
   検出力は `ingest.tools.power` で出し、`--hit-rate` は結果を含まない材料から取る。
   既に判定した枠組み（単勝の急変 #106、Harville による組合せのずれ #56）の焼き直しは避け、
   なぜ前と違う結果になり得るかを書く
5. **磨き込み** — 上が無い日だけ

**事前登録を止めない。** 直近 7 日に作られた `north-star` の Issue（open も含む）に 4 が 1 本も無ければ、
その回は 1 が無い限り 4 を選ぶ。北極星に近づくのは仮説を立てて判定したときで、観測と磨き込みは
そのための準備にすぎない（11/01 のワイドの判定以降、新しい仮説が立っていなかった）。

**観測の追加は続けて 2 本まで。** 選ぶ前に、直近に作られた `north-star` の Issue 2 本を見る（同じ日の前の回の分も
数えるため、open も含める）:

    gh api "repos/$R/issues?labels=north-star&state=all&sort=created&direction=desc&per_page=20" --jq 'map(select(.pull_request == null)) | .[:2] | .[] | "\(.number)\t\(.state)\t\(.title)"'

2 本とも観測の追加（主な変更が `ingest/tools/morning_probe.py`）なら、その日は 2 を選ばず、
1・3・4・5 から選ぶ。1 を選べるのは、直すべき誤りの原因がコードか #147 で特定できているときだけで、
「原因を調べるための観測」は 2 に数える。欲しい観測があれば `auto` を付けずに Issue に書き残し、
2 を選べる日に回す。観測は次の一手を決めるための手段で、それ自体は前進の終点ではない。

**3 を選ぶ前に、今のサイトに何が出ているかを `frontend/` で確かめる。** Issue の「まだ出ていない」は
古いことがある。既にあるなら作り直さず、足りない点だけを題材にする。

選ばないもの: 取得頻度・取得対象を増やすもの、凍結中（`凍結` ラベル）のもの、infra が先に要るもの。

## D-3. Issue を立てて実装する

Issue を作る。ラベル `auto` `north-star` と該当する `軸:*`。本文は必ずこの節を持つ:

    ## なぜ今これか（北極星との関係・D-2 の何番か）
    ## 仮説（何が分かる・何が良くなるはずか）
    ## やること
    ## 検証（マージ後、何がどう観測されたら成立か。#147・CI・コードのどれで見るか。いつ見られるか）
    ## スコープ外

立てたらそのまま C と同じ手順で実装し、PR を出す。

## D-4. 判定日が来た仮説

事前登録した仮説の n が基準に達したことが #147 で分かったら、**判定は実行しない**。
Issue に「判定可能になった。実行コマンド: `python -m ingest.tools.judge_<名前>`」とコメントし、
ラベル `判断待ち` を付けて人間に渡す（判定は 1 回きりで取り消せないため、無人では打たない）。
人間が判定結果をコメントしたら、その結果を受けて次の一歩を D-2 から選び直す。

# E. PR の作り方（A・C・D 共通）

1. 最新の main からブランチ `fix/<issue番号>-<短い説明>` または `feat/<issue番号>-<短い説明>`
2. 実装する。**必ずテストを足す**（同じバグを捕まえるテスト / 新しい振る舞いのテスト）。
   テストはネットワーク・AWS 非依存（既存テストのスタブの作法に合わせる）
3. 手元でリポジトリと同じ状態のまま全テストを回す:

       python3 -m venv .venv && .venv/bin/pip install -q -r ingest/requirements.txt pytest
       AWS_DEFAULT_REGION=ap-northeast-1 .venv/bin/python -m pytest ingest/tests -q

   frontend/ を触ったら `node --check` で JS の構文を確かめ、data/ や api/ のスキーマと突き合わせる
4. push して PR を作り、ラベル `loop` を付ける。本文: 概要 / 変更内容 / 決めたこと・理由 / テスト /
   検証（Issue から写す）/ スコープ外 / `Fixes #<番号>`
5. CI（`ci`、ingest/ を触るなら `deploy-ingest` の test も）がすべて completed になるまで見届ける。
   **赤ならログを読んで直す。推測しない。** 緑にできなければ PR にコメントして終える
6. **stacked PR にしない。** 2 本目を作るなら、1 本目を作り終えてから main を取り直して切る。
   同じ日の前の回の open な PR の上にも積まない（必ず main から切る）。同じファイルを触る open な PR があれば、
   ぶつからない題材を選ぶ

# 報告

- 修復: 観測の日時、拾った異常、Issue / PR、CI 結果（無ければ「異常なし」）
- 検証: 見た Issue と結果
- 改修 / 前進: 選んだ Issue（D なら選んだ理由）、PR、CI 結果。見送ったものと理由
