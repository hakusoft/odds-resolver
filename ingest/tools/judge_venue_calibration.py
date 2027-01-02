"""単勝の較正のずれは会場によって違うか（#219）の判定を実行する。

単勝の支持率帯（``CALIB_BINS``）が同じ馬の中で、**会場によって実勝率 /
期待勝利（支持率の和）＝ A/E が違うか**を見る。違わなければ「較正のずれは
全会場で共通」に倒す。

**判定日に慌てて書かない。** 数字を見てからスクリプトを書くと、書き方自体が
結果に引きずられる。先に置くことで「後から都合よく変えていない」ことが git の
履歴で示せる（#106 / #148 / #56 / #207 と同じやり方）。

**このファイルを置いた時点で n=0。** 数えるのは ``START_DATE`` 以降のレース
だけで、置いた日にはまだ 1 レースも存在しない。

## #148 / #106 / #56 との違い

#148（頭数別）は「同じ帯で 3 ポイント以上違うか」を基準にし、n が最も薄い
2 帯が越えただけで「違いがある」に倒れた。基準に有意性の裏付けが無かった
（docs/judging.md の 3）。ここでは偶然の幅を χ² で織り込む。

#106 / #56 は回収率 vs 控除率の壁を測った。ここでは回収率を測らない。正規化
した支持率に対する A/E を会場間で比べるので、控除率は関係しない。

## 先に決めた基準（変えない）

#219 で 2027-01-02 に決定。**この時点で START_DATE 以降のレースは 0。**

- ``START_DATE`` 以降のレースだけ数える（登録時点で誰も見ていない材料）
- 会場 × 帯のセルは ``MIN_CELL_N`` 頭以上・期待勝利数（支持率の和）
  ``MIN_CELL_EXPECTED`` 以上のときだけ比べる。**頭数と支持率の和だけで決まる**
  （結果を見ない）
- 比べられるセルの自由度 Σ_b(会場数_b − 1) が ``MIN_DF`` 以上、期待勝利数の
  合計が ``MIN_EXPECTED_WINS`` 以上になるまで判定しない
- χ² の上側確率が ``P_CRIT`` 未満なら「会場で較正が違う」。以上なら
  「違いは検出されない」に倒す
- 会場は畳まない（#147: 括る根拠が薄い）。ばんえいは較正と同じく除く
- **判定は 1 回だけ。** ``judgments/venue_calibration/result.json`` に条件付き
  書き込み（#171）。**判定後に掘らない**（どの会場か・帯を切り直して、で
  見直さない）

## 統計量

帯 b ごとに比べられる会場を集め、帯の較正係数 ``c_b = Σ勝ち / Σp`` を
その帯の比べられるセルの合計から出す。全会場に共通の較正のずれ
（favorite-longshot bias）は c_b が吸収するので、会場差だけが残る。

    E'_vb = c_b · Σp_vb
    Var_vb = Σ c_b·p·(1 − c_b·p)
    χ² = Σ_{v,b} (A_vb − E'_vb)² / Var_vb,   自由度 Σ_b (会場数_b − 1)

期待を c_b·Σp（帯の平均勝率 × 頭数ではなく）にするのは、同じ帯の中でも会場
によって支持率の分布が違う（#148 の 0.00-0.05 帯は区分間で平均支持率が 29%
ズレた）ため。帯の中の構成の違いを会場差に化けさせない。

## 測定と記録が同じ計算か（docs/judging.md の 1）

支持率は較正（``archive._accumulate_calib``）と同じく**最後のスナップショット
のオッズ**から、``calibration_bins`` と同じ正規化で作る。帯も ``CALIB_BINS``
をそのまま使う。同じになることはテストで突き合わせている。到達判定（``--check``）
と判定は同じ ``collect`` を通る。

使い方:

    export DATA_BUCKET=$(aws lambda get-function-configuration \\
      --function-name odds-resolver-archive \\
      --query 'Environment.Variables.DATA_BUCKET' --output text)

    python -m ingest.tools.judge_venue_calibration --check   # 頭数・期待勝利数だけ（率は出さない）
    python -m ingest.tools.judge_venue_calibration           # 判定（1 回だけ）
"""
import argparse
import datetime
import json
import math
import os
import sys
from concurrent import futures

import boto3

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from ingest.metrics import CALIB_BINS, _bin_index  # noqa: E402
from ingest.tools.judge_exotic_edge import _commit, _error_code  # noqa: E402

# #219 で先に決めた基準。ここを緩めるなら検証をやり直す。
START_DATE = "20270103"
MIN_CELL_N = 100
MIN_CELL_EXPECTED = 10.0
MIN_DF = 20
MIN_EXPECTED_WINS = 3000.0
P_CRIT = 0.05

# 較正と同じくばんえいは除く（archive._BANEI_VENUE と同じ値）
BANEI_VENUE = "帯広ば"

JUDGMENT_KEY = "judgments/venue_calibration/result.json"

NBINS = len(CALIB_BINS) - 1

_s3 = None


def _get_s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def _race_date(race: dict) -> str:
    return str(race.get("race_id") or "")[:8]


def horse_rows(race: dict) -> list[dict]:
    """1 レース分の (会場, 支持率, 勝ち) を返す。数えないレースは []。

    数えないもの: START_DATE より前・ばんえい・会場なし・着順なし・
    スナップショットなし・オッズ全滅。支持率は較正と同じく最後の
    スナップショットのオッズから作る（オッズ欠けの馬は支持率 0 で帯 0 に入る。
    ``calibration_bins`` と同じ扱い）。
    """
    if _race_date(race) < START_DATE:
        return []
    venue = race.get("venue")
    if not venue or venue == BANEI_VENUE:
        return []
    result = race.get("result")
    snaps = race.get("snapshots")
    if not result or not snaps:
        return []
    winner = next((r.get("num") for r in result if r.get("pos") == 1), None)
    if winner is None:
        return []
    odds = snaps[-1].get("odds") or []
    inv = [(1.0 / float(o) if o else 0.0) for o in odds]
    s = sum(inv)
    if s <= 0:
        return []
    horses = race.get("horses") or []
    out = []
    for i, x in enumerate(inv):
        num = horses[i].get("num") if i < len(horses) else None
        out.append({"venue": venue, "p": x / s, "win": num == winner})
    return out


def _empty_cells() -> list[dict]:
    return [{"n": 0, "wins": 0, "sum_p": 0.0, "sum_p2": 0.0}
            for _ in range(NBINS)]


def accumulate(acc: dict, rows: list[dict]) -> None:
    """会場 × 帯（支持率）に積む。acc は {会場: [帯ごとのセル]}。"""
    for r in rows:
        cells = acc.setdefault(r["venue"], _empty_cells())
        c = cells[_bin_index(r["p"])]
        c["n"] += 1
        c["wins"] += 1 if r["win"] else 0
        c["sum_p"] += r["p"]
        c["sum_p2"] += r["p"] * r["p"]


def _list_keys(bucket, prefix):
    s3 = _get_s3()
    out, token = [], None
    while True:
        kw = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        res = s3.list_objects_v2(**kw)
        out.extend(o["Key"] for o in res.get("Contents", []))
        token = res.get("NextContinuationToken")
        if not token:
            break
    return out


def collect(bucket) -> dict:
    """races/*.json のうち START_DATE 以降を読み、会場 × 帯に積む。

    キー名の日付で先に絞る（START_DATE 前の本体は読まない）。
    """
    keys = [k for k in _list_keys(bucket, "races/")
            if k.endswith(".json") and k[len("races/"):][:8] >= START_DATE]
    acc: dict = {}

    def _one(key):
        try:
            body = _get_s3().get_object(Bucket=bucket, Key=key)["Body"].read()
            return json.loads(body)
        except Exception:
            return None

    with futures.ThreadPoolExecutor(max_workers=16) as ex:
        for d in ex.map(_one, keys):
            if d:
                accumulate(acc, horse_rows(d))
    return acc


def band_label(i) -> str:
    return f"{CALIB_BINS[i]:.2f}-{CALIB_BINS[i + 1]:.2f}"


def _cell_ok(c: dict) -> bool:
    """比べられるセルか。頭数と支持率の和だけで決まる（結果を見ない）。"""
    return c["n"] >= MIN_CELL_N and c["sum_p"] >= MIN_CELL_EXPECTED


def _comparable(acc: dict) -> dict:
    """帯ごとに比べられる会場。会場が 2 つ以上ある帯だけを残す。"""
    out = {}
    for b in range(NBINS):
        vs = sorted(v for v, cells in acc.items() if _cell_ok(cells[b]))
        if len(vs) >= 2:
            out[b] = vs
    return out


def readiness(acc: dict) -> dict:
    """自由度が MIN_DF・期待勝利数の合計が MIN_EXPECTED_WINS に達したか。

    **勝利数・率・χ² は出さない。** 頭数と期待勝利数（支持率の和）は結果を
    含まないので、ここから率は読めない。
    """
    comp = _comparable(acc)
    df = sum(len(vs) - 1 for vs in comp.values())
    e = sum(acc[v][b]["sum_p"] for b, vs in comp.items() for v in vs)
    return {
        "df": df, "required_df": MIN_DF,
        "comparable_cells": sum(len(vs) for vs in comp.values()),
        "expected_wins": round(e, 1),
        "required_expected_wins": MIN_EXPECTED_WINS,
        "remaining_expected_wins": round(max(0.0, MIN_EXPECTED_WINS - e), 1),
        "bands": {band_label(b): vs for b, vs in comp.items()},
        "venues_n": {v: sum(c["n"] for c in cells)
                     for v, cells in sorted(acc.items())},
        "ready": df >= MIN_DF and e >= MIN_EXPECTED_WINS,
    }


# --- χ² の上側確率（依存を増やさない） -------------------------------------------

def _gammq(a: float, x: float) -> float:
    """正則化上側不完全ガンマ Q(a, x)。x < a+1 は級数、それ以外は連分数。"""
    if x <= 0:
        return 1.0
    gln = math.lgamma(a)
    if x < a + 1.0:
        ap, s, d = a, 1.0 / a, 1.0 / a
        for _ in range(1000):
            ap += 1.0
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-15:
                break
        return max(0.0, 1.0 - s * math.exp(-x + a * math.log(x) - gln))
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return math.exp(-x + a * math.log(x) - gln) * h


def chi2_sf(x: float, df: int) -> float:
    """χ²(df) の上側確率 P(X ≥ x)。"""
    if df <= 0:
        return 1.0
    return _gammq(df / 2.0, x / 2.0)


def compare(acc: dict) -> dict:
    """帯ごとに会場間の均一性の χ² を出し、帯をまたいで足す。"""
    comp = _comparable(acc)
    chi2, df, bands = 0.0, 0, []
    for b, vs in comp.items():
        wins = sum(acc[v][b]["wins"] for v in vs)
        sp = sum(acc[v][b]["sum_p"] for v in vs)
        if sp <= 0:
            continue
        cb = wins / sp
        band_chi2 = 0.0
        for v in vs:
            c = acc[v][b]
            exp = cb * c["sum_p"]
            # Σ c·p(1 − c·p) = c·Σp − c²·Σp²
            var = cb * c["sum_p"] - cb * cb * c["sum_p2"]
            if var > 0:
                band_chi2 += (c["wins"] - exp) ** 2 / var
        chi2 += band_chi2
        df += len(vs) - 1
        bands.append({"band": band_label(b), "venues": len(vs),
                      "ae_pooled": round(cb, 3),
                      "chi2": round(band_chi2, 3)})
    if df <= 0:
        return {"bands": bands, "chi2": None, "df": 0, "p_value": None}
    return {"bands": bands, "chi2": round(chi2, 3), "df": df,
            "p_value": round(chi2_sf(chi2, df), 5)}


def verdict(p_value: float | None) -> str:
    """先に決めた基準で倒す。p ≥ P_CRIT は「違いは検出されない」。"""
    if p_value is None:
        return "判定不可（比べられるセルが無い）"
    if p_value < P_CRIT:
        return "会場で較正が違う（較正のずれの強さが会場によって違う）"
    return "違いは検出されない（この n では会場差は偶然の幅に収まる）"


def load_judgment(bucket: str) -> dict | None:
    try:
        body = _get_s3().get_object(Bucket=bucket, Key=JUDGMENT_KEY)["Body"].read()
    except Exception as e:
        if _error_code(e) in ("NoSuchKey", "404"):
            return None
        raise
    return json.loads(body)


def save_judgment(bucket: str, record: dict) -> dict | None:
    """判定を 1 回だけ書く。書けたら None、先客がいればその判定を返す（#171）。"""
    try:
        _get_s3().put_object(
            Bucket=bucket, Key=JUDGMENT_KEY,
            Body=json.dumps(record, ensure_ascii=False, indent=2).encode(),
            ContentType="application/json",
            IfNoneMatch="*")
    except Exception as e:
        if _error_code(e) in ("PreconditionFailed", "412",
                              "ConditionalRequestConflict"):
            return load_judgment(bucket)
        raise
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="頭数と期待勝利数だけ見る（勝利数・率・χ² を出さない）")
    ap.add_argument("--bucket", default=os.environ.get("DATA_BUCKET"))
    a = ap.parse_args(argv)

    if not a.bucket:
        print("DATA_BUCKET を渡すこと", file=sys.stderr)
        return 2

    prior = load_judgment(a.bucket)
    if prior and not a.check:
        # **新しく計算しない（#171）。** 保存済みの判定をそのまま返す
        print(f"判定済み（{prior.get('judged_at')}）。再判定しない。"
              "保存済みの結果を表示する。", file=sys.stderr)
        print(json.dumps(prior, ensure_ascii=False, indent=2))
        return 0

    acc = collect(a.bucket)
    ready = readiness(acc)

    if a.check:
        print(json.dumps({"start_date": START_DATE, **ready,
                          "judged": prior is not None},
                         ensure_ascii=False, indent=2))
        return 0

    if not ready["ready"]:
        print("基準（自由度・期待勝利数）に達していない。判定しない。",
              file=sys.stderr)
        print("--check で残数を見ること。", file=sys.stderr)
        return 1

    cmp = compare(acc)
    record = {
        "start_date": START_DATE,
        "min_cell_n": MIN_CELL_N, "min_cell_expected": MIN_CELL_EXPECTED,
        "required_df": MIN_DF, "required_expected_wins": MIN_EXPECTED_WINS,
        "p_crit": P_CRIT,
        "expected_wins": ready["expected_wins"],
        **cmp,
        "verdict": verdict(cmp["p_value"]),
        "judged_at": datetime.datetime.now(
            datetime.timezone.utc).isoformat(timespec="seconds"),
        "commit": _commit(),
    }
    # **書けてから表示する（#171）。**
    other = save_judgment(a.bucket, record)
    if other is not None:
        print("別の実行が先に判定した。そちらを表示する。", file=sys.stderr)
        record = other
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
