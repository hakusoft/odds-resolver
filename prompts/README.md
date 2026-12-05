# prompts

日次改修ループ（#178）を動かすクラウドルーチンのプロンプト。

**これは記録であり、実行されるファイルではない。** ルーチンの実体は claude.ai 側にあり、
ここを編集しても自動では反映されない。変更したら API 経由でルーチンも更新すること。

| ファイル | 実行 | 役割 | ルーチン ID |
|---|---|---|---|
| [`improve-loop.md`](improve-loop.md) | 毎日 15:00 JST | #147 の異常を修復 → `auto` の Issue を 1 本実装 → PR | `trig_01KxFsk8t9mZymJ6ibvQHYEv` |
| [`review-loop.md`](review-loop.md) | 毎日 22:00 JST | `loop` の PR をレビュー → 問題なければマージ | `trig_016wM9JpNm1LkVJWzCYNCpuH` |

## 1 日の流れ（JST）

```
 6:00〜   morning-check（Actions）  → #147 に観測（Actions の遅延で昼過ぎになる日もある）
15:00     作る側                     → 修復 / 改修の PR（ラベル loop）
22:00     見る側                     → レビュー・マージ → 自動デプロイ
23:30     archive / 0:15 朝ジョブ     → 新しいコードで動く
翌朝     morning-check              → 壊れていれば翌 15:00 の作る側が修復
```

## 人間がやること

- ループに任せる Issue に **`auto` ラベル**を付ける（これが依頼）
- ループが判断を求めてきた Issue に答える
- hakusoft-infra の変更と apply

## 歯止め

- **作る側と見る側を分ける。** 同じセッションで自分の差分を見ても見落としは減らない
- **`ingest/tests/test_guards.py`**（全 PR で `ci` が走らせる）: 取得元名の漏洩、
  `source.fetch` 以外の HTTP、Crawl-Delay を機械的に止める
- 見る側は、ガード・ワークフロー・取得頻度・判定・infra 前提に触れる PR をマージしない
