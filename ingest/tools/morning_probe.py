"""朝のチェックの観測部分。数字を集めて JSON と Markdown を出す（#149）。

**このスクリプトは判断しない。** 事実を集めて並べるだけで、「効果あり/なし」も
「異常だ」も言わない。読んで判断するのは人間（と、それを助ける Claude）。

分けた理由は 2 つ:

- **AWS を読むのに鍵を持ちたくない。** GitHub Actions なら OIDC で一時
  認証情報を取れる。claude.ai のルーチンから直接 AWS を読む案（#31）は、
  アクセスキーをルーチンへ渡す経路が無くて頓挫した
- **観測と解釈を分けたい。** 数字の収集は機械的にできる。解釈は文脈が要る

出力:

- `--json` で機械可読な観測結果（差分の計算に使う）
- 既定では Markdown（issue に貼る形）

読み取りしかしない。invoke も put もしない（そもそも権限が無い）。
"""
import argparse
import calendar
import collections
import datetime
import json
import os
import sys
from concurrent import futures

import boto3

REGION = "ap-northeast-1"
FUNCS = ["morning", "fetch", "archive", "read-api"]
NAME = "odds-resolver"

# 監視に使うスロット。**T-10 は使わない** — 単位時間あたりのレース密度で
# 33〜71% を正常に上下するため、閾値を置いても異常と区別できない（#145）。
# T-45 と T-15 はふだん 100% だが、**T-15 は 1 日 56R 以上の高密度日に
# 76〜93% まで下がった実測がある**（#183）。崩れたら下の内訳で密度の
# せいかを見分ける。
WATCH_SLOTS = ["T-45", "T-15"]

# T-15 の取り逃しの内訳（#184）。発走の前後この分数に発走する他レースを
# 「混み具合」として数える。T-15 の許容窓（fetch._SLOTS の 5 分）と同じ幅。
MISS_SLOT = "T-15"
CROWD_WINDOW_MIN = 5
MISS_LIST_MAX = 12

# 焼成したが較正に入らなかったレース（#186）。理由は archive._accumulate_calib
# が False を返す条件と同じ順に見る。入るかどうか自体は archive の関数で決める
# （ここで判定を書き写すと、archive を直したときに食い違う）。
EXCLUDED_LIST_MAX = 12
# 「オッズ全滅」のときだけスナップショットの内訳を添える（#189）
ODDS_EMPTY = "オッズ全滅"

# 「着順なし」のときだけ前日の DAY 器の回収状態を添える（#197）
NO_RESULT = "着順なし"

# 前日の着順の回収と焼成の突き合わせ（#199）。DynamoDB に着順があるのに
# S3 view に無いレースの例をこの件数まで並べる
UNBAKED_LIST_MAX = 5

# 組合せの点数の欠け（#191）。欠けたレースの例をこの件数まで並べる
SHORT_LIST_MAX = 5
# 欠けた組の単勝人気（#193）。「両馬とも下位半分」以外の組の例をこの件数まで
MISSING_OTHER_MAX = 3

# 組合せの歪み（#56 / #165）の前向きログを追う券種。
#
# **基準（n と的中数）は judge_exotic_edge から読む。** ここに書き写すと
# 片方を直したときに食い違い、「達したのに言わない／達していないのに言う」
# が起きる。
#
# 判定済みの券種は入れない。到達を言い続けると狼少年になり、本当に判定
# すべき時に気づけない（#167 の #148 がそうなっていた）。
WATCH_EXOTIC_KINDS = ["wide"]


def jst_today(ts=None):
    ts = ts if ts is not None else datetime.datetime.now(datetime.UTC).timestamp()
    return datetime.datetime.fromtimestamp(ts + 9 * 3600, datetime.UTC).strftime("%Y%m%d")


def _sess():
    return boto3.Session(region_name=REGION)


def lambda_metrics(sess, hours=24):
    """4 関数の Errors / Invocations。

    **データポイントが無い場合は None を返す。** 0 と混同しない。
    「エラーが 0」ではなく「一度も呼ばれていない」を意味し、両者は別の状態。
    """
    cw = sess.client("cloudwatch")
    now = datetime.datetime.now(datetime.UTC)
    out = {}
    for fn in FUNCS:
        row = {}
        for metric in ("Errors", "Invocations"):
            r = cw.get_metric_statistics(
                Namespace="AWS/Lambda", MetricName=metric,
                Dimensions=[{"Name": "FunctionName", "Value": f"{NAME}-{fn}"}],
                StartTime=now - datetime.timedelta(hours=hours), EndTime=now,
                Period=hours * 3600, Statistics=["Sum"])
            dp = r.get("Datapoints") or []
            row[metric.lower()] = dp[0]["Sum"] if dp else None
        out[fn] = row
    return out


def event_rules(sess):
    ev = sess.client("events")
    return {r["Name"]: r.get("State")
            for r in ev.list_rules().get("Rules", [])
            if r["Name"].startswith(NAME)}


def data_bucket(sess):
    """バケット名は Lambda の環境変数から引く。

    アカウント ID を含むうえ、このリポジトリは public なので直書きしない。
    """
    lam = sess.client("lambda")
    cfg = lam.get_function_configuration(FunctionName=f"{NAME}-archive")
    return cfg["Environment"]["Variables"]["DATA_BUCKET"]


def today_container(sess, date=None):
    """当日の器。会場ごとの内訳も返す。"""
    date = date or jst_today()
    items = _day_items(sess, date)
    venues = collections.Counter(i["venue"]["S"] for i in items if "venue" in i)
    return {"date": date, "n_races": len(items), "venues": dict(venues)}


def _day_items(sess, date):
    """DAY 器の生の item（DynamoDB の型付き表現）。当日の器と、着順なしの
    レースの回収状態（#197）で共用する。"""
    ddb = sess.client("dynamodb")
    items, key = [], None
    while True:
        kw = {"TableName": f"{NAME}-hot",
              "KeyConditionExpression": "pk = :p",
              "ExpressionAttributeValues": {":p": {"S": f"DAY#{date}"}}}
        if key:
            kw["ExclusiveStartKey"] = key
        r = ddb.query(**kw)
        items.extend(r.get("Items", []))
        key = r.get("LastEvaluatedKey")
        if not key:
            break
    return items


def _get_json(sess, bucket, key):
    body = sess.client("s3").get_object(Bucket=bucket, Key=key)["Body"].read()
    return json.loads(body)


def calibration(sess, bucket, doc=None):
    """較正の要約と不変条件。**崩れていたら集計のバグ。**

    `doc` を渡せばそれを使う（`days()` と 1 回の読み出しを共有するため）。
    """
    c = doc if doc is not None else _get_json(sess, bucket, "calibration.json")
    tot = lambda k: sum(x["n"] for x in k)  # noqa: E731
    s = tot(c["by_surge"]["surged"])
    inv = {
        "persist_revert_eq_surged":
            tot(c["by_persistence"]["persist"]) + tot(c["by_persistence"]["revert"]) == s,
        "late_early_eq_surged":
            tot(c["by_timing"]["late"]) + tot(c["by_timing"]["early"]) == s,
        "surged_calm_eq_total":
            s + tot(c["by_surge"]["calm"]) == tot(c["total"]),
    }
    return {
        "n_days": c["n_days"], "n_races": c["n_races"],
        "n_horses": tot(c["total"]),
        "place_since": (c.get("place") or {}).get("since"),
        "invariants": inv,
        "bin_edges": c["bin_edges"],
        "by_surge": {k: [{"n": x["n"], "win_rate": x["win_rate"],
                          "payback": x["payback"]} for x in v]
                     for k, v in c["by_surge"].items()},
    }


def calib_races(by_date, date):
    """その日が較正に入ったレース数（平地 + ばんえい）。#181

    **件数だけ。率は出さない。** 着順の回収漏れ・焼成漏れを翌朝に直接
    見るための項目（#180 では 12-17 の 35R が較正に入らなかったことに、
    間接の手がかりでしか気づけなかった）。

    `days.json` の日付は `YYYY-MM-DD`、`by_date` のキーは `YYYYMMDD`。
    by_date に無い日は None を返す（0 = 「入ったレースが無い」と混同しない）。
    """
    e = (by_date or {}).get(date.replace("-", ""))
    if e is None:
        return None
    return int(e.get("races", 0)) + int(e.get("banei_races", 0))


def days(sess, bucket, limit=3, calib=None):
    d = _get_json(sess, bucket, "days.json")["days"][:limit]
    by_date = (calib or {}).get("by_date") or {}
    return [{"date": x["date"], "n_races": x["n_races"], "venues": x["venues"],
             "calib_races": calib_races(by_date, x["date"])}
            for x in d]


def _list_keys(sess, bucket, prefix):
    s3, keys, token = sess.client("s3"), [], None
    while True:
        kw = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        r = s3.list_objects_v2(**kw)
        keys += [o["Key"] for o in r.get("Contents", [])]
        if not r.get("IsTruncated"):
            return keys
        token = r.get("NextContinuationToken")


def forward_progress(sess, bucket):
    """前向きログ（#106）の**貯まり具合だけ**。

    **勝率も回収率も出さない。** #106 は 2026-08-17 に判定済み
    （n=426・回収 72.2%・効果なし）で、今のログは将来の別仮説のための記録。
    途中経過の率を毎朝眺めると判断が揺れる。
    """
    keys = sorted(k for k in _list_keys(sess, bucket, "forward/")
                  if k.endswith(".json"))
    per = []
    for k in keys:
        rows = _get_json(sess, bucket, k).get("rows", [])
        per.append(sum(1 for r in rows if r.get("pos") is not None))
    n = sum(per)
    return {"days": len(keys), "n": n,
            "per_day_avg": round(n / len(per), 1) if per else 0,
            "recent": per[-5:], "latest": keys[-1].split("/")[-1] if keys else None}


def exotic_progress(sess, bucket):
    """組合せの前向きログ（#56 / #165）が判定基準に達したかを数える。

    **到達したかを言うだけで、判定はしない。** 判定は 1 回きりで取り消せず、
    やり直すと「後から的を描く」ことになる（#106 の作法）。人間が手元で行う。

    **率は出さない。** `judge_exotic_edge --check` と同じ作法で、判定前に
    回収率を見せない（率を見ると「まだ届いていないが数字は見た」状態になる）。

    基準は `judge_exotic_edge` の `min_n` / `min_hits` をそのまま読む。
    **券種ごとに違う**（ワイドは n>=500・#169）。
    ここで別に持つと食い違う。

    #165 で決めた基準（ワイド）:

        n>=300 かつ 的中>=10 件

    n=300 は行数の基準であって検出力の基準ではなかった（馬単は n=367 /
    的中 1 件で「効果あり 107%」が出たが、n=1788 / 的中 4 件で 43% に
    収束した）。そのため的中数も要件にしてある。
    """
    from ..exotic import exotic_threshold
    from .judge_exotic_edge import (JUDGMENT_PREFIX, PRIOR_JUDGMENTS,
                                    judgment_key, min_hits, min_n)

    watch = set(WATCH_EXOTIC_KINDS)
    # **いまの閾値で絞る（#169）。** 旧閾値で記録された行が残っているので、
    # 混ぜると judge_exotic_edge の --check と食い違う
    thr = {k: exotic_threshold(k) for k in watch}
    n = collections.Counter()
    hits = collections.Counter()

    def _one(key):
        try:
            return _get_json(sess, bucket, key)
        except Exception:
            return None

    keys = [k for k in _list_keys(sess, bucket, "exotic_edge/")
            if k.endswith(".json")]
    # **ファイルは 1 回しか読まない。** 券種ごとに読み直すと、券種を足した
    # 瞬間に実行時間が線形に増える（毎朝走るので効く）
    with futures.ThreadPoolExecutor(max_workers=16) as ex:
        for d in ex.map(_one, keys):
            if not d:
                continue
            for r in d.get("rows") or []:
                kind = r.get("kind")
                if kind not in watch:
                    continue
                # hit が None は着順が足りなかったレース（取消・中止）。
                # 外れではないので数えない（judge_exotic_edge と同じ）
                if r.get("hit") is None:
                    continue
                t = thr.get(kind)
                if t is not None:
                    e = r.get("edge")
                    if e is None or float(e) < t:
                        continue    # 旧閾値で記録された行
                n[kind] += 1
                if r.get("hit"):
                    hits[kind] += 1

    # **判定済みなら「判定できる」と言わない（#171）。** 言い続けると #167 と
    # 同じ狼少年になる。中身は読まない（結果の率をここに持ち込まない）
    judged_keys = set(_list_keys(sess, bucket, JUDGMENT_PREFIX))

    out = {}
    for kind in WATCH_EXOTIC_KINDS:
        need_n = min_n(kind)
        need_hits = min_hits(kind)
        got_n, got_hits = n[kind], hits[kind]
        judged = kind in PRIOR_JUDGMENTS or judgment_key(kind) in judged_keys
        out[kind] = {
            "n": got_n, "required_n": need_n,
            "hits": got_hits, "required_hits": need_hits,
            "remaining_n": max(0, need_n - got_n),
            "remaining_hits": max(0, need_hits - got_hits),
            "ready": (not judged and got_n >= need_n
                      and got_hits >= need_hits),
            "judged": judged,
        }
    return out


def path_info_progress(sess, bucket):
    """経路の情報（#207）の判定材料が基準に達したかを数える。

    **到達したかを言うだけで、判定はしない。** 判定は 1 回きりで取り消せない
    ので人間が手元で打つ（`python -m ingest.tools.judge_path_info`）。

    **勝利数も率も出さない。** 出すのは `judge_path_info.readiness` と同じ
    頭数と期待勝利数（確定支持率の和）だけで、どちらも結果を含まない。

    **数え方と基準は judge_path_info の関数をそのまま使う。** ここで書き
    写すと、片方を直したときに「達したのに言わない」が起きる（exotic と同じ）。
    読むのは START_DATE 以降のキーだけ（それより前の本体は読まない）。
    """
    from . import judge_path_info as J

    keys = [k for k in _list_keys(sess, bucket, "races/")
            if k.endswith(".json") and k[len("races/"):][:8] >= J.START_DATE]
    acc = J._empty()

    def _one(key):
        try:
            return _get_json(sess, bucket, key)
        except Exception:
            return None

    races = 0
    with futures.ThreadPoolExecutor(max_workers=16) as ex:
        for d in ex.map(_one, keys):
            if not d:
                continue
            rows = J.horse_rows(d)
            if rows:
                races += 1
            J.accumulate(acc, rows)

    out = J.readiness(acc)
    # **判定済みなら「判定できる」と言わない（#171）。** 中身は読まない
    judged = J.JUDGMENT_KEY in set(
        _list_keys(sess, bucket, J.JUDGMENT_KEY.rsplit("/", 1)[0] + "/"))
    out["judged"] = judged
    out["ready"] = bool(out["ready"]) and not judged
    out["start_date"] = J.START_DATE
    out["races"] = races
    return out


def _path_info_lines(p):
    """「経路の情報の判定待ち（#207）」の節。頭数と期待勝利数だけ。"""
    if not p:
        return []
    L = ["", "### 経路の情報の判定待ち（#207）", "",
         f"- 材料: {p['start_date']} 以降の {p.get('races', 0)}R",
         "", "| 群 | n | 必要 | 期待勝利数 | 必要 | 残り n |",
         "|---|---|---|---|---|---|"]
    for g, label in (("up", "上げ"), ("down", "下げ")):
        v = p.get(g) or {}
        L.append(f"| {label} | {v.get('n', 0)} | {v.get('required_n')} | "
                 f"{v.get('expected_wins', 0)} | {v.get('required_expected_wins')} | "
                 f"{v.get('remaining_n')} |")
    bands = p.get("comparable_bands") or []
    L += ["", "- 比べられる帯（両群とも基準の頭数以上）: "
          + (", ".join(bands) if bands else "まだ無い"), ""]
    # **到達したと言うだけ。判定はしない**（1 回きりで取り消せない）
    if p.get("judged"):
        L.append("*判定済み（`judgments/path_info/`）*")
    elif p.get("ready"):
        L.append("**基準に達した。判定できる。**"
                 "（`python -m ingest.tools.judge_path_info`）")
    else:
        L.append("*まだ基準に達していない*")
    L += ["", "*勝利数・率は出さない（判定前に結果を見せない・`--check` と同じ作法）*"]
    return L


def slot_health(sess, bucket, date):
    """勝負どころのスロット取得率（T-45 / T-15）と、較正に入らなかった
    レース（#186）。

    **T-10 は見ない**（#145）。密度で正常に上下するので警報に使えない。
    較正外のレースは同じ races/*.json から数える（S3 の読み出しを増やさない）。
    """
    keys = [k for k in _list_keys(sess, bucket, f"races/{date}")
            if k.endswith(".json")]
    if not keys:
        return {"date": date, "n_races": 0}
    have = collections.Counter()
    exotic = 0
    kinds = {}
    races = []
    excluded = []
    for k in keys:
        d = _get_json(sess, bucket, k)
        reason = calib_exclusion(d)
        if reason is not None:
            ex = {"race_id": d.get("race_id") or k.rsplit("/", 1)[-1][:-5],
                  "post_time": d.get("post_time"), "reason": reason}
            if reason == ODDS_EMPTY:
                ex["snaps"] = snapshot_breakdown(d)
            excluded.append(ex)
        slots = {s.get("slot") for s in (d.get("snapshots") or [])}
        for w in WATCH_SLOTS:
            if w in slots:
                have[w] += 1
        if d.get("exotic"):
            exotic += 1
        rid = d.get("race_id") or k.rsplit("/", 1)[-1][:-5]
        for kind, short in exotic_points(d).items():
            kc = kinds.setdefault(kind, {"n": 0, "short": []})
            kc["n"] += 1
            if short:
                kc["short"].append({"race_id": rid, **short})
                _add_missing(kc.setdefault("missing", _empty_missing()),
                             rid, missing_by_popularity(d, kind))
        races.append({"race_id": rid,
                      "post_time": d.get("post_time"),
                      "got": MISS_SLOT in slots,
                      "baked": bool(d.get("result"))})
    n = len(keys)
    out = {"date": date, "n_races": n, "exotic": exotic,
           "rates": {w: round(have[w] / n, 3) for w in WATCH_SLOTS}}
    if kinds:
        out["exotic_kinds"] = {
            kind: {"n": v["n"], "short": len(v["short"]),
                   "races": v["short"][:SHORT_LIST_MAX],
                   **({"missing": v["missing"]} if v.get("missing") else {})}
            for kind, v in sorted(kinds.items())}
    miss = miss_crowding(races)
    if miss:
        out["miss"] = miss
    out["result_sync"] = result_sync(sess, races)
    if any(x["reason"] == NO_RESULT for x in excluded):
        _add_result_states(sess, date, excluded)
    if excluded:
        excluded.sort(key=lambda r: (_minutes(r["post_time"]) is None,
                                     _minutes(r["post_time"]) or 0,
                                     r["race_id"] or ""))
        out["calib_excluded"] = {"n": len(excluded),
                                 "races": excluded[:EXCLUDED_LIST_MAX]}
    return out


def _result_fetched_at(sess, race_id):
    """RACE#{id} / RESULT の fetched_at（epoch 秒）。無ければ None（#199）。

    fetch._put_result が書く item。DAY 器と同じく Query で読む（読み取りだけ）。
    """
    ddb = sess.client("dynamodb")
    r = ddb.query(TableName=f"{NAME}-hot",
                  KeyConditionExpression="pk = :p AND sk = :s",
                  ExpressionAttributeValues={":p": {"S": f"RACE#{race_id}"},
                                             ":s": {"S": "RESULT"}},
                  ProjectionExpression="fetched_at")
    items = r.get("Items") or []
    if not items:
        return None
    v = (items[0].get("fetched_at") or {}).get("N")
    return float(v) if v is not None else None


def result_sync(sess, races):
    """前日の着順を DynamoDB（回収）と S3 view（焼成）で突き合わせる（#199）。

    races: slot_health が組んだ [{race_id, post_time, baked}]。baked は
    S3 view の result が空でないか。

    - baked: 焼成に入った
    - unbaked: DynamoDB に着順があるのに S3 view に無い（2:30 の再焼きより
      後に回収した・前々日として回収した、のどちらか）
    - missing: どちらにも無い

    件数と時刻だけ。DynamoDB を読めなければ readable=False で返す。
    """
    out = {"n": len(races), "baked": 0, "unbaked": 0, "missing": 0,
           "last": None, "readable": True, "unbaked_races": []}
    if not races:
        return out
    try:
        with futures.ThreadPoolExecutor(max_workers=8) as ex:
            fetched = list(ex.map(lambda r: _result_fetched_at(sess, r["race_id"]),
                                  races))
    except Exception:  # 観測は落とさない
        out["readable"] = False
        out["baked"] = sum(1 for r in races if r.get("baked"))
        return out
    last = None
    unbaked = []
    for r, ts in zip(races, fetched):
        if ts is not None:
            last = ts if last is None else max(last, ts)
        if r.get("baked"):
            out["baked"] += 1
        elif ts is not None:
            out["unbaked"] += 1
            unbaked.append({"race_id": r["race_id"], "post_time": r.get("post_time"),
                            "fetched": _jst_hhmm(ts)})
        else:
            out["missing"] += 1
    unbaked.sort(key=lambda x: x["race_id"] or "")
    out["unbaked_races"] = unbaked[:UNBAKED_LIST_MAX]
    out["last"] = _jst_hhmm(last) if last is not None else None
    return out


def _result_sync_line(rs):
    """「着順の回収」の 1 行（#199）。件数と時刻だけ。"""
    if not rs or not rs.get("n"):
        return None
    if not rs.get("readable", True):
        return (f"  - 着順の回収: 焼成に入った {rs['baked']}R"
                f" / DynamoDB を読めず（回収の状態は不明）")
    line = (f"  - 着順の回収: 焼成に入った {rs['baked']}R"
            f" / 回収済みだが焼成に無い {rs['unbaked']}R"
            f" / 未回収 {rs['missing']}R・最後の回収 {rs.get('last') or 'なし'}")
    ub = rs.get("unbaked_races") or []
    if ub:
        line += "（" + ", ".join(f"{x['race_id']} 回収 {x['fetched']}" for x in ub)
        more = rs["unbaked"] - len(ub)
        if more > 0:
            line += f" ほか {more}R"
        line += "）"
    return line


def exotic_points(race):
    """券種ごとの点数の欠け（#191）。{券種: None（欠け無し）| {n, got, expect}}。

    焼けたデータのキーは "1-2" のような文字列なので馬番の組に戻してから、
    取得時と同じ `exotic.points_shortfall` で数える（式を書き写さない）。

    **保存時にオッズ 0 の組は落としている**（fetch._run_exotic）ので、ここで
    出る欠けには「売れていない組」も含まれる。取得時の欠けとは一致しない
    ことがある。件数だけで、率は出さない。
    """
    from ..exotic import points_shortfall
    out = {}
    for kind, pts in (race.get("exotic") or {}).items():
        if not pts:
            continue
        matrix = {}
        for key, v in pts.items():
            try:
                matrix[tuple(int(x) for x in str(key).split("-"))] = v
            except ValueError:
                continue
        out[kind] = points_shortfall(kind, matrix)
    return out


def _empty_missing():
    return {"pairs": 0, "both_low": 0, "other": 0, "no_odds": 0, "examples": []}


def _add_missing(acc, rid, got):
    """1 レースぶんの `missing_by_popularity` を券種の集計に足す（#193）。"""
    for key in ("pairs", "both_low", "other", "no_odds"):
        acc[key] += got[key]
    for ex in got["examples"]:
        if len(acc["examples"]) < MISSING_OTHER_MAX:
            acc["examples"].append({"race_id": rid, **ex})


def win_popularity(race):
    """{馬番: 単勝人気（1 = 最も売れている）} と、オッズの付いた頭数（#193）。

    **最後のオッズ有りスナップショット**で数える。組合せは締切 10 分前後の 1 枚
    しか無いので時点はずれるが、人気の上下を分けるだけなら足りる。
    同じオッズは同じ人気にする（1 + 自分より低いオッズの頭数）。
    """
    snaps = [s for s in (race.get("snapshots") or []) if _has_odds(s)]
    if not snaps:
        return {}, 0
    odds = snaps[-1].get("odds") or []
    pairs = []
    for h, o in zip(race.get("horses") or [], odds):
        try:
            num, o = int(h["num"]), float(o)
        except (KeyError, TypeError, ValueError):
            continue
        if o > 0:
            pairs.append((num, o))
    ranks = {num: 1 + sum(1 for _, p in pairs if p < o) for num, o in pairs}
    return ranks, len(pairs)


def missing_by_popularity(race, kind):
    """欠けた組を、2 頭の単勝人気で分けて数える（#193）。

    期待の組は `exotic.points_shortfall` と同じく **キーに現れた馬番** から作る
    （取消で飛んだ番号を期待に入れない）。分類:

    - both_low: 両馬とも単勝人気が下位半分（人気 > 頭数 / 2）
    - other: 少なくとも一方が上位半分。例を MISSING_OTHER_MAX 件まで添える
    - no_odds: どちらかに単勝オッズが無い

    件数と人気の順位だけで、率は出さない。判断もしない（売れていない組か
    取りこぼしかは、読む側が both_low と other を見比べて決める）。
    """
    from itertools import combinations, permutations
    from ..exotic import TRIPLE_KINDS
    out = _empty_missing()
    pts = (race.get("exotic") or {}).get(kind) or {}
    if kind in TRIPLE_KINDS or not pts:
        return out  # 3 頭券種は今は取っていない。2 頭の人気では分けられない
    have = set()
    for key in pts:
        try:
            have.add(tuple(int(x) for x in str(key).split("-")))
        except ValueError:
            continue
    nums = sorted({x for k in have for x in k})
    ordered = kind not in ("umafuku", "wide")
    gen = permutations(nums, 2) if ordered else combinations(nums, 2)
    ranks, field = win_popularity(race)
    for pair in gen:
        if pair in have:
            continue
        out["pairs"] += 1
        rs = [ranks.get(x) for x in pair]
        if None in rs:
            out["no_odds"] += 1
        elif all(r > field / 2 for r in rs):
            out["both_low"] += 1
        else:
            out["other"] += 1
            if len(out["examples"]) < MISSING_OTHER_MAX:
                out["examples"].append({"pair": "-".join(map(str, pair)),
                                        "ranks": rs})
    return out


def calib_exclusion(race):
    """較正に入らないレースなら理由、入るなら None（#186）。

    **入るかどうかは archive._accumulate_calib で決める。** 理由の分類は
    その関数が False を返す条件を同じ順に見るだけ。どれにも当たらないのに
    入らなかったら "その他"（archive 側の条件が増えたら、ここで気づける）。

    件数と理由だけで、率は出さない。
    """
    from .. import archive
    try:
        if archive._accumulate_calib(archive._empty_calib_set(), race):
            return None
    except Exception as e:  # 観測は落とさない。archive でも同じく落ちるはず
        return f"集計で例外（{type(e).__name__}）"
    if not race.get("result"):
        return NO_RESULT
    if not race.get("snapshots"):
        return "スナップショットなし"
    if not any(r.get("pos") == 1 for r in race["result"]):
        return "1 着なし"
    if not _has_odds(race["snapshots"][-1]):
        return ODDS_EMPTY
    return "その他"


def _add_result_states(sess, date, excluded):
    """着順なしの較正外レースに、前日の DAY 器の回収状態を付ける（#197）。

    DAY 器は 1 回だけ query する。読めなくても観測は落とさない。
    """
    try:
        items = {i["race_id"]["S"]: i for i in _day_items(sess, date)
                 if "race_id" in i}
    except Exception:  # 観測は落とさない
        items = None
    for x in excluded:
        if x["reason"] == NO_RESULT:
            x["result_state"] = result_state(
                None if items is None else items.get(x["race_id"]),
                readable=items is not None)


def _jst_hhmm(epoch):
    t = datetime.datetime.fromtimestamp(int(epoch) + 9 * 3600, datetime.UTC)
    return t.strftime("%H:%M")


def result_state(item, readable=True):
    """DAY 器の item（DynamoDB の型付き表現）から着順の回収状態を返す（#197）。

    fetch._pick_result が見る属性（result_ok / result_attempt / source_key）
    と同じものを見る。状態と最後の試行時刻（JST）だけ。
    """
    if not readable:
        return {"state": "unreadable"}
    if item is None:
        return {"state": "no_item"}
    if (item.get("result_ok") or {}).get("BOOL"):
        return {"state": "collected"}
    last = (item.get("result_attempt") or {}).get("N")
    if last is not None:
        try:
            return {"state": "attempted", "last": _jst_hhmm(float(last))}
        except (TypeError, ValueError, OverflowError):
            return {"state": "attempted", "last": None}
    if not (item.get("source_key") or {}).get("S"):
        return {"state": "no_source_key"}
    return {"state": "not_tried"}


_RESULT_STATE_LABEL = {
    "collected": "回収済み",
    "attempted": "回収を試みて取れず",
    "not_tried": "未試行",
    "no_source_key": "取得キーなし",
    "no_item": "器なし",
    "unreadable": "器を読めず",
}


def _result_state_note(st):
    """較正外の行に添える器の状態（#197）。状態と時刻だけ。"""
    if not st:
        return ""
    label = _RESULT_STATE_LABEL.get(st.get("state"), str(st.get("state")))
    if st.get("state") == "attempted":
        label += f"・最後 {st.get('last') or '?'}"
    return f"（器: {label}）"


def _has_odds(snap):
    """単勝オッズが 1 頭でも入っているか。archive の較正が「全滅」で落とす
    条件（metrics.calibration_bins の逆数和 0）と同じ向きに揃える。"""
    return any((snap or {}).get("odds") or [])


def snapshot_breakdown(race):
    """「オッズ全滅」のレースのスナップショットの内訳（#189）。

    最後の 1 枚だけが空なのか、最初から最後まで空なのかを見分ける。
    件数と slot のラベルだけで、率は出さない。
    """
    snaps = race.get("snapshots") or []
    with_odds = [s for s in snaps if _has_odds(s)]
    return {"n": len(snaps), "with_odds": len(with_odds),
            "last": (snaps[-1] or {}).get("slot") if snaps else None,
            "last_with_odds": with_odds[-1].get("slot") if with_odds else None}


def _minutes(hhmm):
    try:
        h, m = (int(x) for x in str(hhmm).split(":"))
    except (TypeError, ValueError):
        return None
    return h * 60 + m


def _median(xs):
    if not xs:
        return None
    xs = sorted(xs)
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2


def miss_crowding(races, window=CROWD_WINDOW_MIN):
    """T-15 を取り逃したレースと、その時間帯の混み具合（#184）。

    races: [{"race_id", "post_time": "HH:MM", "got": bool}]（同じ日のもの）。
    各レースについて「発走の前後 window 分に発走する**他の**レース数」を数え、
    取り逃した側と取れた側の中央値を並べる。取り逃しが無ければ None。

    **件数と時刻だけを返す。** 率は出さない。判断もしない（密度のせいかは
    読む側が中央値を見比べて決める）。post_time が読めないレースは混み具合の
    計算から外し、件数だけ数える。
    """
    missed = [r for r in races if not r.get("got")]
    if not missed:
        return None
    mins = [_minutes(r.get("post_time")) for r in races]

    def crowd(i):
        t = mins[i]
        if t is None:
            return None
        return sum(1 for j, u in enumerate(mins)
                   if j != i and u is not None and abs(u - t) <= window)

    c_miss, c_got = [], []
    for i, r in enumerate(races):
        c = crowd(i)
        if c is None:
            continue
        (c_got if r.get("got") else c_miss).append(c)
    listed = sorted(missed, key=lambda r: (_minutes(r.get("post_time")) is None,
                                           _minutes(r.get("post_time")) or 0,
                                           r.get("race_id") or ""))
    return {"slot": MISS_SLOT, "window_min": window, "n": len(missed),
            "crowd_median_missed": _median(c_miss),
            "crowd_median_got": _median(c_got),
            "races": [{"race_id": r.get("race_id"), "post_time": r.get("post_time")}
                      for r in listed[:MISS_LIST_MAX]]}


def yesterday(date_str):
    y, m, d = int(date_str[:4]), int(date_str[4:6]), int(date_str[6:8])
    t = calendar.timegm((y, m, d, 12, 0, 0, 0, 0, 0)) - 86400
    return datetime.datetime.fromtimestamp(t, datetime.UTC).strftime("%Y%m%d")


def collect():
    sess = _sess()
    bucket = data_bucket(sess)
    today = jst_today()
    prev = yesterday(today)
    now_jst = datetime.datetime.fromtimestamp(
        datetime.datetime.now(datetime.UTC).timestamp() + 9 * 3600, datetime.UTC)
    # 較正は days（日ごとの較正入り件数）と calibration（要約）の両方で使う。
    # S3 の読み出しは 1 回にまとめる
    cal_doc = _get_json(sess, bucket, "calibration.json")
    return {
        "generated_at_jst": now_jst.strftime("%Y-%m-%d %H:%M"),
        "lambda": lambda_metrics(sess),
        "rules": event_rules(sess),
        "container": today_container(sess, today),
        "days": days(sess, bucket, calib=cal_doc),
        "calibration": calibration(sess, bucket, cal_doc),
        "forward": forward_progress(sess, bucket),
        "slots": slot_health(sess, bucket, prev),
        "exotic": exotic_progress(sess, bucket),
        "path_info": path_info_progress(sess, bucket),
    }


def _snaps_note(b):
    """較正外の行に添える内訳（#189）。件数と slot だけ。"""
    if not b:
        return ""
    return (f"（スナップショット {b.get('n', 0)} 件・オッズ有り {b.get('with_odds', 0)} 件"
            f"・最後 {b.get('last') or '?'}"
            f"・オッズ有りの最後 {b.get('last_with_odds') or 'なし'}）")


def _kind_note(kind, v):
    """「組合せの点数」の 1 券種ぶん（#191）。件数と got/expect だけ。"""
    note = f"{kind} {v['n']}R（欠け {v['short']}R"
    if v["races"]:
        note += ": " + ", ".join(f"{r['race_id']} {r['got']}/{r['expect']}"
                                 for r in v["races"])
        more = v["short"] - len(v["races"])
        if more > 0:
            note += f" ほか {more}R"
    return note + "）"


def _missing_note(kind, m):
    """欠けた組の単勝人気の内訳（#193）。欠けが無い券種は None。件数だけ。"""
    if not m or not m.get("pairs"):
        return None
    note = (f"    - {kind} の欠けた組 {m['pairs']} 組: 両馬とも単勝人気の下位半分"
            f" {m['both_low']} / それ以外 {m['other']}")
    if m.get("no_odds"):
        note += f" / 単勝オッズ無し {m['no_odds']}"
    if m.get("examples"):
        note += "（例 " + ", ".join(
            f"{e['race_id']} {e['pair']}（単勝 "
            + "・".join(f"{r} 番人気" for r in e["ranks"]) + "）"
            for e in m["examples"]) + "）"
    return note


def render(o, prev=None):
    """Markdown。**事実だけを並べ、判断は書かない。**"""
    L = [f"## 観測 {o['generated_at_jst']} JST", "", "### 稼働", "",
         "| 関数 | エラー | 呼び出し |", "|---|---|---|"]
    for fn, m in o["lambda"].items():
        f = lambda v: "未呼び出し" if v is None else f"{v:.0f}"  # noqa: E731
        L.append(f"| {fn} | {f(m['errors'])} | {f(m['invocations'])} |")
    bad = [k for k, v in o["rules"].items() if v != "ENABLED"]
    L += ["", f"- EventBridge: {len(o['rules'])} 本"
              + ("（全て ENABLED）" if not bad else f" — **{bad} が ENABLED でない**")]
    c = o["container"]
    L.append(f"- 当日の器: {c['n_races']}R {c['venues']}")
    for d in o["days"]:
        line = f"- 焼成済み: {d['date']} {d['n_races']}R {d['venues']}"
        if "calib_races" in d:  # #181 より前の --prev JSON には無い
            c = d["calib_races"]
            line += f" / 較正入り {'未集計' if c is None else f'{c}R'}"
        L.append(line)
    cal = o["calibration"]
    ok = all(cal["invariants"].values())
    L += ["", f"- 較正: {cal['n_days']} 日 {cal['n_races']}R 延べ {cal['n_horses']}",
          f"- 不変条件: {'全て成立' if ok else '**崩れている: ' + str(cal['invariants']) + '**'}",
          f"- place.since: {cal['place_since']}"]
    s = o["slots"]
    if s.get("n_races"):
        r = " / ".join(f"{k} {v:.0%}" for k, v in s["rates"].items())
        L.append(f"- 取得（{s['date']} {s['n_races']}R）: {r} / 組合せ {s['exotic']}")
        m = s.get("miss")  # #184 より前の --prev JSON には無い
        if m:
            f = lambda v: "-" if v is None else f"{v:g}"  # noqa: E731
            ids = ", ".join(f"{x['race_id']} {x['post_time'] or '?'}"
                            for x in m["races"])
            more = m["n"] - len(m["races"])
            L.append(f"  - {m['slot']} 欠測 {m['n']}R（前後 {m['window_min']} 分の"
                     f"他レース 中央値 {f(m['crowd_median_missed'])} / 取れたレース"
                     f" 中央値 {f(m['crowd_median_got'])}）: {ids}"
                     + (f" ほか {more}R" if more > 0 else ""))
        rsl = _result_sync_line(s.get("result_sync"))  # #199 より前の --prev JSON には無い
        if rsl:
            L.append(rsl)
        ek = s.get("exotic_kinds")  # #191 より前の --prev JSON には無い
        if ek:
            L.append("  - 組合せの点数: "
                     + " / ".join(_kind_note(k, v) for k, v in ek.items()))
            for k, v in ek.items():
                note = _missing_note(k, v.get("missing"))  # #193 より前には無い
                if note:
                    L.append(note)
        x = s.get("calib_excluded")  # #186 より前の --prev JSON には無い
        if x:
            ids = ", ".join(f"{r['race_id']} {r['post_time'] or '?'} {r['reason']}"
                            + _snaps_note(r.get("snaps"))  # #189 より前には無い
                            + _result_state_note(r.get("result_state"))  # #197 より前には無い
                            for r in x["races"])
            more = x["n"] - len(x["races"])
            L.append(f"  - 較正外 {x['n']}R: {ids}"
                     + (f" ほか {more}R" if more > 0 else ""))
    L += ["", "### 較正の帯（急変あり）", "",
          # 区切り行の列数をヘッダーに合わせる。前回 " | 前回 n |" と
          # 先頭に空白を入れて空セルを作り、表が崩れていた。
          "| 帯 | n | 勝率 | 回収 |" + (" 前回 n |" if prev else ""),
          "|---|---|---|---|" + ("---|" if prev else "")]
    E, cur = cal["bin_edges"], cal["by_surge"]["surged"]
    old = (prev or {}).get("calibration", {}).get("by_surge", {}).get("surged")
    for i, x in enumerate(cur):
        if not x["n"]:
            continue
        row = (f"| {E[i]:.2f}-{E[i+1]:.2f} | {x['n']} | "
               f"{x['win_rate']:.1%} | {x['payback']:.1%} |")
        if prev and old:
            d = x["n"] - old[i]["n"]
            row += f" {old[i]['n']} ({d:+d}) |"
        L.append(row)
    fw = o["forward"]
    L += ["", "### 前向きログ（#106）", "",
          f"- {fw['days']} 日 / {fw['n']} 頭 / 1日平均 {fw['per_day_avg']}",
          f"- 直近5日 {fw['recent']} / 最新 {fw['latest']}",
          "", "*率は出さない（#106 は判定済み。今は将来の別仮説のための記録）*"]
    ex = o.get("exotic")
    if ex:
        L += ["", "### 組合せの判定待ち（#56 / #165）", "",
              "| 券種 | n | 必要 | 的中 | 必要 | 残り n | 残り的中 |",
              "|---|---|---|---|---|---|---|"]
        ready, judged = [], []
        for kind, v in ex.items():
            L.append(f"| {kind} | {v['n']} | {v['required_n']} | "
                     f"{v['hits']} | {v['required_hits']} | "
                     f"{v['remaining_n']} | {v['remaining_hits']} |")
            if v.get("judged"):
                judged.append(kind)
            elif v["ready"]:
                ready.append(kind)
        # **到達したと言うだけ。判定はしない**（1 回きりで取り消せない）。
        L.append("")
        if judged:
            L.append(f"*{', '.join(judged)} は判定済み（`judgments/`）*")
        L.append(f"**{', '.join(ready)} が基準に達した。判定できる。**"
                 if ready else "*まだ基準に達していない*"
                 if len(judged) < len(ex) else "*判定待ちは無い*")
        L += ["", "*率は出さない（判定前に結果を見せない・`--check` と同じ作法）*"]
    L += _path_info_lines(o.get("path_info"))  # #213 より前の --prev JSON には無い
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="機械可読な観測結果")
    ap.add_argument("--prev", help="前回の JSON（差分の n を併記する）")
    a = ap.parse_args(argv)
    o = collect()
    if a.json:
        print(json.dumps(o, ensure_ascii=False, indent=2))
        return 0
    prev = None
    if a.prev and os.path.exists(a.prev):
        with open(a.prev) as f:
            prev = json.load(f)
    print(render(o, prev))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
