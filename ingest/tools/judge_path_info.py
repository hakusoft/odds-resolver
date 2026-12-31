"""確定オッズは T-45 からの動きを織り込み切っているか（#207）の判定を実行する。

確定支持率が同じ帯の馬の中で、T-45 → 確定（slot ``F``）で支持を集めた馬
（上げ群）と失った馬（下げ群）の**実勝率の残差（勝ち − 確定支持率）**に差が
あるかを見る。差が無ければ「確定オッズが経路の情報を集約している」に倒す。

**判定日に慌てて書かない。** 数字を見てからスクリプトを書くと、書き方自体が
結果に引きずられる。先に置くことで「後から都合よく変えていない」ことが git の
履歴で示せる（#106 / #148 / #56 と同じやり方）。

**このファイルを置いた時点で n=0。** 数えるのは ``START_DATE`` 以降のレース
だけで、置いた日にはまだ 1 レースも存在しない。

## #106 / #56 との違い

どちらも「買えば 100% を超えるか」（回収率 vs 控除率の壁）を測って効果なしに
なった。ここでは回収率を測らない。正規化した支持率に対する残差を比べるので
控除率は関係せず、**情報の有無そのもの**を見る。情報が残っていても壁の手前で
止まれば #106 は効果なしになるので、両立し得る。

## 先に決めた基準（変えない）

#207 で 2026-12-31 に決定。**この時点で START_DATE 以降のレースは 0。**

- ``START_DATE`` 以降のレースだけ数える（登録時点で誰も見ていない材料）
- 群: 確定支持率 / T-45 支持率 が ``DRIFT_RATIO`` 以上で上げ、
  1/``DRIFT_RATIO`` 以下で下げ。間は数えない。**分布を見ずに置いた**
- 各群 ``MIN_N`` 頭・期待勝利数（確定支持率の和）``MIN_EXPECTED_WINS`` に
  達するまで判定しない。**到達判定は結果を含まない量だけで行う**（率が漏れない）
- 帯（``CALIB_BINS``・確定支持率）ごとに両群が ``MIN_BAND_N`` 頭に満たない
  帯は比べない（オッズだけで決まる）
- 帯ごとの残差の差を逆分散加重で合成した z が ``|z| < Z_CRIT`` なら
  「差は検出されない」に倒す（両側 5%）
- **判定は 1 回だけ。** ``judgments/path_info/result.json`` に条件付き書き込み
  （#171）。**判定後に掘らない**（帯別・会場別・閾値違いで見直さない）

## 層別する理由

favorite-longshot bias で、確定支持率の帯ごとに実勝率はずれる。上げ群は本命寄り、
下げ群は穴寄りに偏るかもしれず、層別しないと**帯のずれが群の差に化ける**。
帯の中で群を比べれば、帯ごとのずれは両群に等しく乗って差し引きで消える。

## 測定と記録が同じ計算か（docs/judging.md の 1）

別の前向きログを持たず、判定もこのファイルの ``horse_rows`` で
``races/*.json`` から直接計算する。到達判定（``--check``）と判定は同じ
``collect`` を通るので、測った母集団と判定する母集団が食い違わない。

使い方:

    export DATA_BUCKET=$(aws lambda get-function-configuration \\
      --function-name odds-resolver-archive \\
      --query 'Environment.Variables.DATA_BUCKET' --output text)

    python -m ingest.tools.judge_path_info --check   # 頭数と期待勝利数だけ（率は出さない）
    python -m ingest.tools.judge_path_info           # 判定（1 回だけ）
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

# #207 で先に決めた基準。ここを緩めるなら検証をやり直す。
START_DATE = "20270101"
DRIFT_RATIO = 1.2
MIN_N = 5000
MIN_EXPECTED_WINS = 400.0
MIN_BAND_N = 100
Z_CRIT = 1.96

FROM_SLOT = "T-45"
TO_SLOT = "F"
GROUPS = ("up", "down")

# 較正と同じくばんえいは除く（archive._BANEI_VENUE と同じ値）
BANEI_VENUE = "帯広ば"

JUDGMENT_KEY = "judgments/path_info/result.json"

_s3 = None


def _get_s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def _supports(odds) -> list[float] | None:
    """正規化した支持率。オッズ欠けの馬は 0。全滅なら None。"""
    inv = [(1.0 / float(o) if o else 0.0) for o in (odds or [])]
    s = sum(inv)
    if s <= 0:
        return None
    return [x / s for x in inv]


def _race_date(race: dict) -> str:
    return str(race.get("race_id") or "")[:8]


def group_of(p_from: float, p_to: float) -> str | None:
    """支持率の動きから群を決める。間（動きが小さい）は None。"""
    if p_from <= 0 or p_to <= 0:
        return None
    r = p_to / p_from
    if r >= DRIFT_RATIO:
        return "up"
    if r <= 1.0 / DRIFT_RATIO:
        return "down"
    return None


def horse_rows(race: dict) -> list[dict]:
    """1 レース分の (群, 確定支持率, 勝ち) を返す。数えないレースは []。

    数えないもの: START_DATE より前・ばんえい・着順なし・T-45 か F が無い・
    どちらかでオッズが欠けた馬・間の群。同じ slot が 2 枚あれば後の 1 枚。
    """
    if _race_date(race) < START_DATE:
        return []
    if race.get("venue") == BANEI_VENUE:
        return []
    result = race.get("result")
    if not result:
        return []
    winner = next((r.get("num") for r in result if r.get("pos") == 1), None)
    if winner is None:
        return []
    by_slot = {}
    for snap in race.get("snapshots") or []:
        if snap.get("slot") in (FROM_SLOT, TO_SLOT):
            by_slot[snap["slot"]] = snap
    if FROM_SLOT not in by_slot or TO_SLOT not in by_slot:
        return []
    p_from = _supports(by_slot[FROM_SLOT].get("odds"))
    p_to = _supports(by_slot[TO_SLOT].get("odds"))
    if p_from is None or p_to is None:
        return []
    out = []
    for i, h in enumerate(race.get("horses") or []):
        if i >= len(p_from) or i >= len(p_to):
            continue
        g = group_of(p_from[i], p_to[i])
        if g is None:
            continue
        out.append({"group": g, "p": p_to[i], "win": h.get("num") == winner})
    return out


def _empty() -> dict:
    nb = len(CALIB_BINS) - 1
    return {g: [{"n": 0, "wins": 0, "sum_p": 0.0, "sum_var": 0.0}
                for _ in range(nb)] for g in GROUPS}


def accumulate(acc: dict, rows: list[dict]) -> None:
    """帯（確定支持率）× 群に積む。"""
    for r in rows:
        cell = acc[r["group"]][_bin_index(r["p"])]
        cell["n"] += 1
        cell["wins"] += 1 if r["win"] else 0
        cell["sum_p"] += r["p"]
        cell["sum_var"] += r["p"] * (1.0 - r["p"])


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
    """races/*.json のうち START_DATE 以降を読み、帯 × 群に積む。

    キー名の日付で先に絞る（START_DATE 前の本体は読まない）。
    """
    keys = [k for k in _list_keys(bucket, "races/")
            if k.endswith(".json") and k[len("races/"):][:8] >= START_DATE]
    acc = _empty()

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


def readiness(acc: dict) -> dict:
    """各群が MIN_N 頭・期待勝利数 MIN_EXPECTED_WINS に達したか。

    **勝利数は出さない。** 頭数と期待勝利数（確定支持率の和）は結果を
    含まないので、ここから率は読めない。
    """
    out = {}
    for g in GROUPS:
        n = sum(c["n"] for c in acc[g])
        e = sum(c["sum_p"] for c in acc[g])
        out[g] = {
            "n": n, "required_n": MIN_N,
            "expected_wins": round(e, 1),
            "required_expected_wins": MIN_EXPECTED_WINS,
            "remaining_n": max(0, MIN_N - n),
            "ready": n >= MIN_N and e >= MIN_EXPECTED_WINS,
        }
    out["comparable_bands"] = [band_label(i) for i in _comparable(acc)]
    out["ready"] = all(out[g]["ready"] for g in GROUPS)
    return out


def band_label(i) -> str:
    return f"{CALIB_BINS[i]:.2f}-{CALIB_BINS[i + 1]:.2f}"


def _comparable(acc: dict) -> list[int]:
    """両群が MIN_BAND_N 頭以上ある帯。頭数だけで決まる（結果を見ない）。"""
    return [i for i in range(len(CALIB_BINS) - 1)
            if all(acc[g][i]["n"] >= MIN_BAND_N for g in GROUPS)]


def compare(acc: dict) -> dict:
    """帯ごとに残差の差を出し、逆分散加重で合成する。

    残差 = mean(勝ち − 確定支持率)。帯ごとのずれ（favorite-longshot bias）は
    両群に乗るので、差を取れば消える。分散は H0（勝ち ~ Bernoulli(p)）で
    Σp(1−p)/n²。
    """
    bands, sw, swd = [], 0.0, 0.0
    for i in _comparable(acc):
        u, d = acc["up"][i], acc["down"][i]
        ru = (u["wins"] - u["sum_p"]) / u["n"]
        rd = (d["wins"] - d["sum_p"]) / d["n"]
        var = u["sum_var"] / u["n"] ** 2 + d["sum_var"] / d["n"] ** 2
        diff = ru - rd
        bands.append({
            "band": band_label(i),
            "up_n": u["n"], "down_n": d["n"],
            "up_resid_points": round(ru * 100, 2),
            "down_resid_points": round(rd * 100, 2),
            "diff_points": round(diff * 100, 2),
        })
        if var > 0:
            w = 1.0 / var
            sw += w
            swd += w * diff
    if sw <= 0:
        return {"bands": bands, "diff_points": None, "se_points": None,
                "z": None}
    diff = swd / sw
    se = 1.0 / math.sqrt(sw)
    return {"bands": bands, "diff_points": round(diff * 100, 3),
            "se_points": round(se * 100, 3), "z": round(diff / se, 3)}


def verdict(z: float | None) -> str:
    """先に決めた基準で倒す。|z| < Z_CRIT は「差は検出されない」。"""
    if z is None:
        return "判定不可（比べられる帯が無い）"
    if z >= Z_CRIT:
        return "経路に情報がある（支持を集めた馬が確定オッズ以上に勝つ＝織り込み不足）"
    if z <= -Z_CRIT:
        return "経路に逆向きの情報がある（支持を集めた馬が確定オッズほど勝たない＝過剰反応）"
    return "差は検出されない（確定オッズが経路の情報を集約している）"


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
                    help="頭数と期待勝利数だけ見る（勝利数・率を出さない）")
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
        print("各群が基準（頭数・期待勝利数）に達していない。判定しない。",
              file=sys.stderr)
        print("--check で残数を見ること。", file=sys.stderr)
        return 1

    cmp = compare(acc)
    record = {
        "start_date": START_DATE, "drift_ratio": DRIFT_RATIO,
        "required_n": MIN_N, "required_expected_wins": MIN_EXPECTED_WINS,
        "min_band_n": MIN_BAND_N, "z_crit": Z_CRIT,
        "n": {g: ready[g]["n"] for g in GROUPS},
        **cmp,
        "verdict": verdict(cmp["z"]),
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
