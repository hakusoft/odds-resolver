"""組合せ馬券の理論価格と歪み（#56）。

単勝の勝率推定（`form.race_probabilities`）から連系の理論確率を導出し、実際の
オッズとの乖離を測る。**単勝プールは比較的効率的でも、連系は組合せ空間が広く
1 点あたりの投票が薄いため大衆の価格発見が働きにくい**という仮説を検証する
（#56 本文 / Hausch–Ziemba の実証とも整合）。

## なぜ単勝と並行して測るか

#106 で単勝の急変シグナルは「効果なし」（回収 72.2%）と確定した。#117 では馬柱
軸を足して単勝の歪みを探しているが、kaz の見立てはこうだった:

> 単勝では歪みが小さすぎて検出できないが、組合せなら同じ推定精度でも歪みが
> 大きく出る

同じ `p_form`・同じ時点・同じ形の指標（対数比）で両方を測れば、**どちらに歪みが
大きいかが直接比較できる**。

## Harville 式

1 着が i である確率を p_i とすると、i が抜けた後の 2 着争いは残りの馬で
確率を再正規化したもの、と仮定する:

    P(i→j) = p_i * p_j / (1 - p_i)

強い馬が 1 着を外した後の「取りこぼし」を過小評価する既知の偏りがあるが、
**まず素朴な形で測る**。補正版（Henery 等）を先に入れると、どこまでが
モデルの効果でどこからが補正の効果か分からなくなる。
"""
import math
from itertools import permutations


def exacta_probabilities(probs: dict[int, float]) -> dict[tuple[int, int], float]:
    """馬単（1着→2着）の理論確率を Harville 式で返す。

    probs は {馬番: 勝率}。合計 1.0 を前提にする（`race_probabilities` の出力）。
    返り値の合計も 1.0 になる。
    """
    out = {}
    for i, pi in probs.items():
        rest = 1.0 - pi
        if rest <= 0:
            continue  # 1 頭が確率 1.0 を占める異常系
        for j, pj in probs.items():
            if i == j:
                continue
            out[(i, j)] = pi * pj / rest
    return out


def trio_probabilities(probs: dict[int, float]) -> dict[tuple[int, ...], float]:
    """三連複（順不同 3 頭）の理論確率。6 通りの順列を足し上げる。

    キーは昇順のタプル。三連単が要るときは `permutations` の各項を個別に
    使えばよいが、点数が跳ねるのでここでは順不同に畳んでいる。
    """
    out = {}
    nums = list(probs)
    for combo in _combinations(nums, 3):
        total = 0.0
        for i, j, k in permutations(combo):
            pi, pj, pk = probs[i], probs[j], probs[k]
            r1 = 1.0 - pi
            r2 = r1 - pj
            if r1 <= 0 or r2 <= 0:
                continue
            total += pi * (pj / r1) * (pk / r2)
        out[tuple(sorted(combo))] = total
    return out


def wide_probabilities(probs: dict[int, float]) -> dict[tuple[int, int], float]:
    """ワイド（2 頭がともに 3 着以内）の理論確率。

    **三連複を畳み込んで出す。** 「a と b がともに 3 着以内」は「a・b・c が
    1-3 着を占める」を c について足し上げたものに等しい:

        P(wide {a,b}) = Σ_{c ∉ {a,b}} P(trio {a,b,c})

    Harville の順列から直接計算した値と一致することを確認済み
    （誤差は浮動小数点の丸めのみ）。

    **合計は 1.0 ではなく 3.0 になる。** 3 着以内の 3 頭からペアが 3 組
    できるので、各レースで必ず 3 組が当たる。`exacta_probabilities` や
    `trio_probabilities`（どちらも合計 1.0）と**性質が違う**。

    この差は `edges` で市場（`market_from_odds` は合計 1.0 に正規化）と
    比べる際に log(3) ≒ 1.099 のゲタとして全組に乗る。閾値を分布から
    引き直せば平均には吸収されるが、**馬単の閾値をそのまま使うことは
    できない**（EXOTIC_EDGE_THRESHOLD は馬単の分布から引いたもの）。

    キーは昇順のタプル。
    """
    trio = trio_probabilities(probs)
    out: dict[tuple[int, int], float] = {}
    for combo, p in trio.items():
        for pair in _combinations(combo, 2):
            k = tuple(sorted(pair))
            out[k] = out.get(k, 0.0) + p
    return out


def quinella_probabilities(probs: dict[int, float]) -> dict[tuple[int, int], float]:
    """馬複（順不同で 1-2 着）の理論確率。馬単の両順を足す。

    合計は 1.0（`exacta_probabilities` を畳んだだけなので保たれる）。
    キーは昇順のタプル。
    """
    out: dict[tuple[int, int], float] = {}
    for (i, j), p in exacta_probabilities(probs).items():
        k = (i, j) if i < j else (j, i)
        out[k] = out.get(k, 0.0) + p
    return out


# 券種 → 理論確率を作る関数。**幅ではなく券種で選ぶ（#160）。**
#
# 2 頭キーの券種が 3 つあり、当たりの定義がそれぞれ違う:
#
#   umatan   1着→2着（順序あり）      合計 1.0
#   umafuku  1-2 着を順不同で占める   合計 1.0
#   wide     2 頭がともに 3 着以内     **合計 3.0**
#
# 幅（len(key)）で分岐すると wide と umafuku が馬単式で計算される。
# ワイドは実際の確率が 4〜8 倍あるので edge が系統的に負へ大きくずれる。
#
# **sanrentan は入れていない。** 順序ありの 3 頭なので trio では代用できず、
# 専用の理論式が無い（パーサも壊れている・#137）。
_THEORY = {
    "umatan": exacta_probabilities,
    "umafuku": quinella_probabilities,
    "wide": wide_probabilities,
    "sanrenfuku": trio_probabilities,
}

# 券種が成立する最少頭数。**3 着を争う券種は 4 頭以上を要する。**
#
# 3 頭立てのワイドは全組が確率 1.0 になる（3 頭しかいなければ全員 3 着以内）。
# 理論 1.0 に対し市場は控除率ぶん 1.0 未満なので edge が必ず正に出て、
# **歪みではなく頭数の少なさを拾う**。4 頭なら 0.5 に落ちるので問題ない。
#
# 三連複も 3 頭立てでは組が 1 つだけになり、市場との比較に意味が無い。
#
# 実データ（直近 800 レース）の最少は 4 頭が 4 レースで、3 頭は存在しない。
# ただし取消で減ることはあり得るので門を置く。
_MIN_HORSES = {
    "umatan": 2,
    "umafuku": 2,
    "wide": 4,
    "sanrenfuku": 4,
}


def theory_for(kind: str, probs: dict[int, float]) -> dict | None:
    """券種に応じた理論確率。知らない券種・理論式が無い券種は None。

    **頭数が足りなければ None。** 3 頭立てのワイドのように、券種が
    成立しない・退化して歪みを測れない場合は計算しない（`_MIN_HORSES`）。

    `fetch` と `tools.exotic_edges` の両方から使う。**片方だけ直すと
    「取得時の理論」と「分布測定の理論」が食い違う**ので、分岐はここに
    集める。
    """
    if len(probs) < _MIN_HORSES.get(kind, 99):
        return None
    fn = _THEORY.get(kind)
    return fn(probs) if fn else None


def _combinations(items, r):
    """itertools.combinations の薄いラッパ（import を 1 か所に集める）。"""
    from itertools import combinations
    return combinations(items, r)


def market_from_odds(odds: dict) -> dict:
    """オッズを支持率に直す。合計 1.0（控除率ぶんは正規化で消える）。

    単勝の `form.market_probabilities` と同じ考え方。値が無い組（未発売・
    取消）は落とす。**落とした組は分母にも入らない**ので、残った組の中での
    相対的な支持率になる。
    """
    inv = {k: 1.0 / v for k, v in odds.items() if v}
    s = sum(inv.values())
    if s <= 0:
        return {}
    return {k: x / s for k, x in inv.items()}


def edges(theory: dict, market: dict) -> dict:
    """理論確率と市場支持率の乖離を対数比で返す。

    **正なら理論が市場より高く見ている**（市場の過小評価 = 買い候補）。
    対数比という**形**は #117 の単勝 `form.edge` と同じだが、**入力が違う**:

        単勝の edge    p_form（馬柱）  対 市場
        組合せの edge  単勝オッズ      対 組合せオッズ

    分母が違うので **σ の大小をそのまま「どちらの歪みが大きいか」と読んでは
    いけない**（#56・2026-09-19 に独立性を守る方針で確定）。組合せ側に
    `p_form` を入れないのは `docs/analysis-axes.md` の独立性の制約による。

    両方に存在する組だけを返す。片方に無い組は比べようがない。
    """
    out = {}
    for k, pt in theory.items():
        pm = market.get(k)
        if not pt or not pm:
            continue
        out[k] = math.log(pt / pm)
    return out


# 組合せの歪みの閾値（#56）。**回収率を見る前に固定した。**
#
# 2569 レース / 組合せを持つ 1201 レース / 112,262 点の分布:
#
#     平均 -0.560  σ 0.928  中央値 -0.439  正の割合 28.1%
#
# 単勝（#117）と同じく **平均 +2σ** を採る。絞り込みの程度で選んだ:
#
#   +1.0σ = +0.368  14178 点  11.81 点/レース（絞れていない）
#   +1.5σ = +0.832   3774 点   3.14 点/レース
#   +2.0σ = +1.295   1052 点   0.88 点/レース  ← これを採る
#   +2.5σ = +1.759    379 点   0.32 点/レース（n が貯まらない）
#   +3.0σ = +2.223    192 点   0.16 点/レース
#
# 1 レースあたり約 0.9 点。「これというレースを見つけて集中投資する」方針に
# 対し、ほぼ 1 レース 1 点は選び抜かれた数。単勝が 1 日 6 頭で +2σ を採った
# のと同じ判断。
#
# **上側だけを見る。** 負の側（市場が理論より高く見ている = 売り候補）は
# 点数が多い（-2σ で 3.57 点/レース）が、**買えないものを測っても仕方がない**。
# 馬券は買うことしかできないので、妙味は「市場が安く付けすぎている組」にしか
# 無い。下側を使うなら別の仮説として立てること。
#
# **分布が負に寄っているので、閾値の絶対値は正の側にある**（-0.560 + 2×0.928
# = +1.295）。つまり「理論が市場より高く見ている」組だけが候補になる。
#
# 検証期間中は動かさない。動かすなら分布から引き直して検証をやり直す。
EXOTIC_EDGE_MEAN, EXOTIC_EDGE_SD = -0.560, 0.928
EXOTIC_EDGE_THRESHOLD = EXOTIC_EDGE_MEAN + 2.0 * EXOTIC_EDGE_SD


def is_exotic_edge_pick(e: float | None) -> bool:
    """組合せの乖離が閾値を超えたか。妙味候補の判定（#56）。

    閾値は分布から決めた固定値。レースごとに再計算しないのは、その日の
    出走馬によって基準が動くと日をまたいだ比較ができなくなるため
    （`form.is_edge_pick` と同じ考え方）。

    **馬単専用。** 券種ごとに分布が違うので、他の券種は
    `is_exotic_edge_pick_for` を使う（この関数は馬単の閾値を直に見る）。
    """
    return e is not None and e >= EXOTIC_EDGE_THRESHOLD


# 券種ごとの閾値。**分布を測ってから入れる。値が無い券種は記録しない。**
#
# 馬単の閾値（+1.295）を他の券種に流用してはいけない。edge は
# log(理論/市場) で、理論確率の合計が券種ごとに違うため:
#
#   umatan / umafuku / sanrenfuku   合計 1.0
#   wide                            **合計 3.0** → log(3) ≒ +1.099 のゲタ
#
# ワイドに馬単の閾値を当てると、ゲタのぶんだけで閾値に近づいてしまい
# 「歪みを見つけた」ではなく「正規化の違いを拾った」ことになる。
#
# **未測定の券種を None にしておくのが #56 の作法。** 閾値を決める前に
# 記録を始めると、後から回収率を見ながら閾値を選べてしまう。値が入るのは
# 分布を測った後（`tools.exotic_edges --kind <券種>`）。
# ワイドの分布（#165 → #169 で引き直した）。**回収率を見る前に固定した。**
#
# 2026-10-08〜21・589 レース・28,711 点:
#
#     平均 +0.766  σ 0.777  中央値 +0.846
#
# **#165 の値（平均 +0.423 / σ 0.955）は使えなかった。** 分布測定ツールが
# 記録側と違う単勝スナップショットを見ていたため（#169）:
#
#   記録    その瞬間の最新（T-10 前後。組合せを取得した時点）
#   ツール  締切前の最終（実測で 34/36 レースが T-2）
#
# 同じレースで選ばれる組が完全に食い違っていた（共通 0 点）。揃えた後は
# 完全一致 74 / 不一致 0。**測定と記録で入力が違えば、先に決めたことに
# ならない**（#169 の教訓）。
#
# **符号が馬単と逆なのは log(3) のゲタ**（理論確率の合計が 3.0）。
#
# **馬単と倍率を揃えていない。** 馬単は +2σ で 0.88 点/レース:
#
#   +1.0σ = +1.543  7.07 点/レース  オッズ中央値 27.6
#   +1.5σ = +1.932  2.35 点/レース  オッズ中央値 36.9  ← これを採る
#   +2.0σ = +2.320  0.61 点/レース  オッズ中央値 54.8
#   +2.5σ = +2.709  0.17 点/レース  オッズ中央値 92.5
#
# **揃えた後は的中数が n=300 では足りない。** T-10 前後の edge で選ぶと
# 高オッズ帯に寄るため、どの倍率でも「的中>=10 件」に届かない:
#
#   n=300  期待的中  6.1 件
#   n=500  期待的中 10.2 件  ← judge_exotic_edge の MIN_N を 500 にした
#
# 絞り込み（2.35 点/レース）を保ち、検出力は n で稼ぐ方を採った
# （kaz 判断・2026-10-21）。#56 の失敗は「n が足りても的中が足りない」
# ことだったので、n を増やして的中を満たすのが筋。
#
# 検証期間中は動かさない。動かすなら分布から引き直して検証をやり直す。
WIDE_EDGE_MEAN, WIDE_EDGE_SD = 0.766, 0.777
WIDE_EDGE_THRESHOLD = WIDE_EDGE_MEAN + 1.5 * WIDE_EDGE_SD

_EXOTIC_THRESHOLD = {
    "umatan": EXOTIC_EDGE_THRESHOLD,   # -0.560 + 2×0.928（112,262 点の分布）
    "wide": WIDE_EDGE_THRESHOLD,       # +0.766 + 1.5×0.777（28,711 点の分布）
}


def exotic_threshold(kind: str) -> float | None:
    """券種の閾値。未測定なら None（= まだ記録してはいけない）。"""
    return _EXOTIC_THRESHOLD.get(kind)


def is_exotic_edge_pick_for(kind: str, e: float | None) -> bool:
    """券種の閾値で妙味候補を判定する。**閾値が無い券種は常に False。**

    閾値未定の券種を「とりあえず記録する」ことはしない。記録してから
    閾値を決めると、分布ではなく結果を見て決められてしまう（#56 の
    「先に決めた基準を動かさない」が成立しなくなる）。

    オッズの取得自体は続くので、分布は後から計算できる。**記録を待つ
    ことで失うものは無い。**
    """
    t = exotic_threshold(kind)
    return t is not None and e is not None and e >= t


# 3 頭券種（#137）。fetch はこれでパーサを選び、点数の式もこれで分ける。
TRIPLE_KINDS = ("sanrenfuku", "sanrentan")


def points_shortfall(kind: str, matrix: dict | None) -> dict | None:
    """取れた点数を期待点数と突き合わせ、欠けていれば内訳を返す（#137）。

    **点数が合っているだけでは正しさの証明にならないが、合わなければ
    確実に何かが壊れている。** #137 の誤ラベル（3 頭券種を 2 頭パーサに
    通して 364 点中 53 点）は、この検査があれば取得の時点で出ていた。

    n は馬番の最大値ではなく **キーに現れた馬番の種類数** で数える。
    取消馬が居ると番号は飛ぶので、最大値では過大な期待になる。

    取得時（fetch）と、焼けたデータを数える朝の観測（morning_probe・#191）の
    両方がこれを使う。式を書き写すと片方だけ直したときに食い違う。
    """
    if not matrix:
        return None
    nums = {x for k in matrix for x in k}
    n = len(nums)
    if kind in TRIPLE_KINDS:
        if n < 3:
            return None
        expect = n * (n - 1) * (n - 2)
        if kind == "sanrenfuku":
            expect //= 6
    else:
        if n < 2:
            return None
        expect = n * (n - 1)
        if kind in ("umafuku", "wide"):
            expect //= 2
    got = len(matrix)
    if got >= expect:
        return None
    return {"n": n, "got": got, "expect": expect}
