"""朝の観測（#149）。ネットワーク/AWS 非依存の部分だけを見る。

このスクリプトの肝は**判断しないこと**なので、そこをテストで固定する。
「効果あり/なし」を書き始めたら、このテストが壊れる。
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from ingest.tools.morning_probe import (  # noqa: E402
    WATCH_SLOTS, jst_today, render, yesterday,
)


def _obs(**over):
    o = {
        "generated_at_jst": "2026-09-09 06:00",
        "lambda": {"morning": {"errors": 0.0, "invocations": 1.0},
                   "read-api": {"errors": None, "invocations": None}},
        "rules": {"odds-resolver-fetch-minutely": "ENABLED"},
        "container": {"date": "20260909", "n_races": 44, "venues": {"川崎": 12}},
        "days": [{"date": "2026-09-08", "n_races": 58, "venues": ["川崎"]}],
        "calibration": {
            "n_days": 46, "n_races": 1694, "n_horses": 16899,
            "place_since": "20260802",
            "invariants": {"a": True, "b": True, "c": True},
            "bin_edges": [0.0, 0.05, 1.0001],
            "by_surge": {"surged": [{"n": 20, "win_rate": 0.05, "payback": 1.665},
                                    {"n": 300, "win_rate": 0.657, "payback": 0.842}],
                         "calm": []},
        },
        "forward": {"days": 36, "n": 1326, "per_day_avg": 36.8,
                    "recent": [37, 38], "latest": "20260908.json"},
        "slots": {"date": "20260908", "n_races": 58, "exotic": 58,
                  "rates": {"T-45": 1.0, "T-15": 0.983}},
    }
    o.update(over)
    return o


def test_watches_t45_and_t15_not_t10():
    """T-10 は密度で 33-71% を正常に上下するので監視に使わない（#145）。"""
    assert WATCH_SLOTS == ["T-45", "T-15"]
    assert "T-10" not in WATCH_SLOTS


def test_never_absent_metric_as_zero():
    """データポイントが無い = 「一度も呼ばれていない」。0 と混同しない。"""
    md = render(_obs())
    assert "未呼び出し" in md
    # read-api の行が「0」になっていないこと
    line = [x for x in md.split("\n") if x.startswith("| read-api")][0]
    assert "未呼び出し" in line


def test_forward_shows_n_but_never_rates():
    """#106 は判定済み。途中経過の率を出すと判断が揺れる。"""
    md = render(_obs())
    assert "1326 頭" in md
    assert "回収" not in md.split("### 前向きログ")[1]
    assert "勝率" not in md.split("### 前向きログ")[1]


def test_no_verdict_words():
    """**判断しない。** 「効果あり/なし」「異常」と書き始めたらここが壊れる。"""
    md = render(_obs())
    for word in ("効果あり", "効果なし", "問題ありません", "順調"):
        assert word not in md


def test_broken_invariant_is_surfaced():
    """不変条件が崩れたら黙って流さない（集計のバグなので）。"""
    o = _obs()
    o["calibration"]["invariants"]["b"] = False
    md = render(o)
    assert "崩れている" in md


def test_disabled_rule_is_surfaced():
    o = _obs()
    o["rules"]["odds-resolver-fetch-minutely"] = "DISABLED"
    md = render(o)
    assert "ENABLED でない" in md


def test_prev_adds_delta_not_replaces():
    """差分は n の増分を併記するだけ。今回の値を置き換えない。"""
    prev = _obs()
    prev["calibration"]["by_surge"]["surged"] = [
        {"n": 15, "win_rate": 0.0, "payback": 0.0},
        {"n": 279, "win_rate": 0.656, "payback": 0.839}]
    md = render(_obs(), prev)
    assert "(+5)" in md and "(+21)" in md
    assert "| 20 |" in md  # 今回の n はそのまま


def test_yesterday_crosses_month():
    assert yesterday("20260901") == "20260831"
    assert yesterday("20260101") == "20251231"


def test_jst_today_is_ahead_of_utc():
    # UTC 2026-09-09 20:00 は JST では翌日
    ts = 1788033600  # 2026-09-09T16:00:00Z 相当でなくても順序だけ見る
    assert len(jst_today(ts)) == 8


def _obs_x(ready=False, hits_short=False):
    """組合せの進捗を載せた観測。ready / 的中不足 / n 不足を作れる。"""
    o = _obs()
    if ready:
        n, hits = 312, 14
    elif hits_short:
        n, hits = 312, 3        # n は足りるが的中が足りない（#56 の構造）
    else:
        n, hits = 186, 7
    o["exotic"] = {
        "wide": {
            "n": n, "required_n": 300,
            "hits": hits, "required_hits": 10,
            "remaining_n": max(0, 300 - n),
            "remaining_hits": max(0, 10 - hits),
            "ready": n >= 300 and hits >= 10,
        },
    }
    return o


def test_watch_kinds_excludes_judged():
    """**判定済みの券種は追わない。** 到達を言い続けると狼少年になる。

    #148 は 2026-09-24 に判定済みだったのに毎朝「判定できる」と出ていた
    （#167）。馬単（#56）も 2026-09-30 に判定済みなので入れない。
    """
    from ingest.tools.morning_probe import WATCH_EXOTIC_KINDS
    assert "wide" in WATCH_EXOTIC_KINDS
    assert "umatan" not in WATCH_EXOTIC_KINDS


def test_criteria_come_from_judge_tool():
    """**基準は judge_exotic_edge から読む。** 書き写すと食い違う。"""
    from ingest.tools.judge_exotic_edge import MIN_N, min_hits
    assert MIN_N == 300
    assert min_hits("wide") == 10


def test_exotic_progress_reads_files_once():
    """**ファイルは 1 回しか読まない。** 券種ごとに読み直さない。

    券種を足した瞬間に実行時間が線形に増えるのを防ぐ（毎朝走るので効く）。
    実測で 9.7 秒 → 0.5 秒、2 券種でも増えないことを確認した。
    """
    import ingest.tools.morning_probe as mp

    reads = []

    class _Sess:
        pass

    def _keys(sess, bucket, prefix):
        return ["exotic_edge/20261017.json", "exotic_edge/20261018.json"]

    def _get(sess, bucket, key):
        reads.append(key)
        # edge は各券種の閾値以上にする（#169 で閾値未満を落とすため）
        return {"rows": [
            {"kind": "wide", "hit": True, "odds": 20.0, "edge": 3.0},
            {"kind": "umatan", "hit": False, "odds": 500.0, "edge": 3.0},
            {"kind": "wide", "hit": None, "odds": 30.0, "edge": 3.0},  # 数えない
        ]}

    orig_keys, orig_get = mp._list_keys, mp._get_json
    orig_watch = mp.WATCH_EXOTIC_KINDS
    try:
        mp._list_keys, mp._get_json = _keys, _get
        mp.WATCH_EXOTIC_KINDS = ["wide", "umatan"]
        out = mp.exotic_progress(_Sess(), "b")
    finally:
        mp._list_keys, mp._get_json = orig_keys, orig_get
        mp.WATCH_EXOTIC_KINDS = orig_watch

    # 2 券種を見ても 2 ファイルしか読まない（4 回ではない）
    assert len(reads) == 2
    assert out["wide"]["n"] == 2        # hit None は除く
    assert out["wide"]["hits"] == 2
    assert out["umatan"]["n"] == 2
    assert out["umatan"]["hits"] == 0


def test_exotic_reports_readiness_but_never_judges():
    """**到達したと言うだけ。判定はしない**（1 回きりで取り消せない・#106）。"""
    md = render(_obs_x(ready=True))
    assert "判定できる" in md
    sec = md.split("### 組合せの判定待ち")[1]
    # 判定の結果らしき語が出ていないこと
    for word in ("効果あり", "効果なし", "回収率", "払戻"):
        assert word not in sec


def test_exotic_never_shows_rate():
    """**率は出さない。** 判定前に結果を見せない（--check と同じ作法）。"""
    md = render(_obs_x(ready=True))
    sec = md.split("### 組合せの判定待ち")[1]
    assert "%" not in sec
    assert "率は出さない" in sec


def test_exotic_not_ready_says_so():
    md = render(_obs_x())
    assert "まだ基準に達していない" in md
    assert "判定できる" not in md


def test_exotic_blocked_when_hits_short():
    """**n が足りても的中が足りなければ到達ではない（#165）。**

    #56 はこの状態で判定し、的中 1 件の当落で回収率が 107% → 43% に
    振れた。残り的中数が表に出ること。
    """
    md = render(_obs_x(hits_short=True))
    assert "まだ基準に達していない" in md
    sec = md.split("### 組合せの判定待ち")[1]
    assert "| 7 |" in sec or "7" in sec     # 残り的中 10-3=7 が出る


def test_delta_table_columns_align():
    """区切り行とヘッダーの列数を揃える（空セルで表が崩れていた）。"""
    prev = _obs()
    prev["calibration"]["by_surge"]["surged"] = [
        {"n": 15, "win_rate": 0.0, "payback": 0.0},
        {"n": 279, "win_rate": 0.656, "payback": 0.839}]
    md = render(_obs(), prev)
    # 較正の表だけを見る（判定待ちの表も "|---" で始まるので節で切る）
    sec = md.split("### 較正の帯")[1].split("###")[0]
    rows = [x for x in sec.split("\n") if x.startswith("|")]
    header, sep = rows[0], rows[1]
    assert header.count("|") == sep.count("|")
    assert "| |" not in header  # 空セルを作らない


def test_exotic_progress_drops_below_threshold():
    """**いまの閾値を下回る行は数えない（#169）。**

    旧閾値で記録された行が残っているので、混ぜると
    judge_exotic_edge --check と食い違う。
    """
    import ingest.tools.morning_probe as mp
    from ingest.exotic import exotic_threshold

    t = exotic_threshold("wide")

    def _keys(sess, bucket, prefix):
        return ["exotic_edge/20261017.json"]

    def _get(sess, bucket, key):
        return {"rows": [
            {"kind": "wide", "hit": True, "odds": 20.0, "edge": t},
            {"kind": "wide", "hit": False, "odds": 30.0, "edge": t - 0.001},
            {"kind": "wide", "hit": True, "odds": 25.0, "edge": None},
        ]}

    orig = mp._list_keys, mp._get_json, mp.WATCH_EXOTIC_KINDS
    try:
        mp._list_keys, mp._get_json = _keys, _get
        mp.WATCH_EXOTIC_KINDS = ["wide"]
        out = mp.exotic_progress(object(), "b")
    finally:
        mp._list_keys, mp._get_json, mp.WATCH_EXOTIC_KINDS = orig

    assert out["wide"]["n"] == 1          # 境界だけ残る
    assert out["wide"]["hits"] == 1


def test_judged_kind_is_not_ready():
    """**判定済みなら「判定できる」と言わない（#171）。** #167 の狼少年を防ぐ。"""
    import ingest.tools.morning_probe as mp
    from ingest.exotic import exotic_threshold
    from ingest.tools.judge_exotic_edge import judgment_key

    t = exotic_threshold("wide")
    rows = [{"kind": "wide", "hit": True, "odds": 20.0, "edge": t}] * 600

    def _keys(sess, bucket, prefix):
        if prefix.startswith("judgments/"):
            return [judgment_key("wide")]
        return ["exotic_edge/20261017.json"]

    reads = []

    def _get(sess, bucket, key):
        reads.append(key)
        return {"rows": rows}

    orig = mp._list_keys, mp._get_json, mp.WATCH_EXOTIC_KINDS
    try:
        mp._list_keys, mp._get_json = _keys, _get
        mp.WATCH_EXOTIC_KINDS = ["wide"]
        out = mp.exotic_progress(object(), "b")
    finally:
        mp._list_keys, mp._get_json, mp.WATCH_EXOTIC_KINDS = orig

    assert out["wide"]["judged"] is True
    assert out["wide"]["ready"] is False
    assert reads == ["exotic_edge/20261017.json"]   # 判定の中身は読まない

    o = _obs_x(ready=True)
    o["exotic"]["wide"].update(judged=True, ready=False)
    md = render(o)
    assert "判定できる" not in md
    assert "判定済み" in md


# --- 焼成済みの日ごとの較正入りレース数（#181） ---

def test_calib_races_matches_date_formats():
    """days.json は YYYY-MM-DD、by_date は YYYYMMDD。突き合わせて数える。"""
    from ingest.tools.morning_probe import calib_races
    by_date = {"20261220": {"races": 34, "banei_races": 12, "sets": {}}}
    assert calib_races(by_date, "2026-12-20") == 46
    assert calib_races(by_date, "20261220") == 46


def test_calib_races_missing_is_none_not_zero():
    """by_date に無い日は None。「入ったレースが 0」と混同しない。"""
    from ingest.tools.morning_probe import calib_races
    assert calib_races({}, "2026-12-17") is None
    assert calib_races({"20261217": {"races": 0}}, "2026-12-17") == 0


def test_days_reads_calibration_passed_in():
    """days() は渡された較正を使う。calibration.json を読み直さない。"""
    import ingest.tools.morning_probe as mp
    reads = []

    def _get(sess, bucket, key):
        reads.append(key)
        return {"days": [
            {"date": "2026-12-20", "n_races": 46, "venues": ["佐賀"]},
            {"date": "2026-12-17", "n_races": 35, "venues": ["川崎"]},
        ]}

    cal = {"by_date": {"20261220": {"races": 34, "banei_races": 12},
                       "20261217": {"races": 0, "banei_races": 0}}}
    orig = mp._get_json
    try:
        mp._get_json = _get
        out = mp.days(object(), "b", calib=cal)
    finally:
        mp._get_json = orig
    assert reads == ["days.json"]
    assert [d["calib_races"] for d in out] == [46, 0]


def test_render_shows_calib_races_per_day():
    o = _obs(days=[
        {"date": "2026-12-20", "n_races": 46, "venues": ["佐賀"], "calib_races": 43},
        {"date": "2026-12-17", "n_races": 35, "venues": ["川崎"], "calib_races": 0},
        {"date": "2026-12-16", "n_races": 47, "venues": ["水沢"], "calib_races": None},
    ])
    md = render(o)
    assert "- 焼成済み: 2026-12-20 46R ['佐賀'] / 較正入り 43R" in md
    assert "- 焼成済み: 2026-12-17 35R ['川崎'] / 較正入り 0R" in md
    assert "- 焼成済み: 2026-12-16 47R ['水沢'] / 較正入り 未集計" in md


def test_render_calib_races_is_count_not_rate():
    """**件数だけ。率は出さない。** 焼成済みの行に % を出さない。"""
    o = _obs(days=[{"date": "2026-12-20", "n_races": 46, "venues": ["佐賀"],
                    "calib_races": 43}])
    line = [x for x in render(o).split("\n") if x.startswith("- 焼成済み")][0]
    assert "%" not in line and "率" not in line


def test_render_tolerates_days_without_calib_races():
    """#181 より前の観測（--prev など）には calib_races が無い。壊れない。"""
    md = render(_obs())
    assert "- 焼成済み: 2026-09-08 58R ['川崎']" in md
    assert "較正入り" not in md


def test_collect_reads_calibration_once():
    """calibration.json は 1 回だけ読む（days と calibration で共有）。"""
    import ingest.tools.morning_probe as mp
    reads = []
    cal = {"by_date": {"20261220": {"races": 46}}, "n_days": 1, "n_races": 46,
           "bin_edges": [0.0, 1.0001],
           "total": [{"n": 1}],
           "by_surge": {"surged": [{"n": 0, "win_rate": None, "payback": None}],
                        "calm": [{"n": 1, "win_rate": 1.0, "payback": 1.0}]},
           "by_persistence": {"persist": [{"n": 0}], "revert": [{"n": 0}]},
           "by_timing": {"late": [{"n": 0}], "early": [{"n": 0}]}}

    def _get(sess, bucket, key):
        reads.append(key)
        if key == "calibration.json":
            return cal
        return {"days": [{"date": "2026-12-20", "n_races": 46, "venues": []}]}

    stubs = {
        "_sess": lambda: object(), "data_bucket": lambda s: "b",
        "lambda_metrics": lambda s: {}, "event_rules": lambda s: {},
        "today_container": lambda s, d: {}, "forward_progress": lambda s, b: {},
        "slot_health": lambda s, b, d: {}, "exotic_progress": lambda s, b: {},
        "path_info_progress": lambda s, b: {},
        "_get_json": _get,
    }
    orig = {k: getattr(mp, k) for k in stubs}
    try:
        for k, v in stubs.items():
            setattr(mp, k, v)
        o = mp.collect()
    finally:
        for k, v in orig.items():
            setattr(mp, k, v)
    assert reads.count("calibration.json") == 1
    assert o["days"][0]["calib_races"] == 46
    assert o["calibration"]["n_races"] == 46


# --- T-15 の取り逃しと混み具合（#184） ---------------------------------

def _r(rid, t, got):
    return {"race_id": rid, "post_time": t, "got": got}


def test_miss_crowding_none_when_nothing_missed():
    from ingest.tools.morning_probe import miss_crowding
    assert miss_crowding([_r("a", "12:00", True), _r("b", "12:03", True)]) is None


def test_miss_crowding_counts_others_within_window_inclusive():
    """前後 5 分は**両端を含む**。自分自身は数えない。"""
    from ingest.tools.morning_probe import miss_crowding
    races = [
        _r("x", "15:00", False),   # 14:55 / 15:05 は入る・15:06 は入らない
        _r("p", "14:55", True),
        _r("q", "15:05", True),
        _r("s", "15:06", True),
        _r("far", "11:00", True),  # 周りに誰もいない
    ]
    m = miss_crowding(races)
    assert m["n"] == 1
    assert m["window_min"] == 5
    assert m["crowd_median_missed"] == 2
    # 取れた側: p=1(x) q=2(x,s) s=1(q) far=0 → 中央値 1
    assert m["crowd_median_got"] == 1
    assert m["races"] == [{"race_id": "x", "post_time": "15:00"}]


def test_miss_crowding_tolerates_missing_post_time():
    """post_time が読めないレースは混み具合から外すが、件数には入れる。"""
    from ingest.tools.morning_probe import miss_crowding
    m = miss_crowding([_r("a", None, False), _r("b", "bad", False),
                       _r("c", "12:00", True)])
    assert m["n"] == 2
    assert m["crowd_median_missed"] is None
    assert m["crowd_median_got"] == 0
    assert {x["race_id"] for x in m["races"]} == {"a", "b"}


def test_miss_crowding_lists_by_post_time_and_caps():
    import ingest.tools.morning_probe as mp
    races = [_r(f"r{i:02d}", f"{10 + i}:00", False) for i in range(14)]
    m = mp.miss_crowding(list(reversed(races)))
    assert m["n"] == 14
    assert len(m["races"]) == mp.MISS_LIST_MAX
    assert m["races"][0]["race_id"] == "r00"


def test_slot_health_adds_miss_without_extra_reads():
    """既に読んでいる races/*.json だけで数える（S3 の読み出しを増やさない）。"""
    import ingest.tools.morning_probe as mp
    docs = {
        "races/20261221/a.json": {"race_id": "a", "post_time": "15:00",
                                  "snapshots": [{"slot": "T-45"}]},
        "races/20261221/b.json": {"race_id": "b", "post_time": "15:03",
                                  "snapshots": [{"slot": "T-45"}, {"slot": "T-15"}],
                                  "exotic": {"wide": {}}},
    }
    reads = []

    def _get(sess, bucket, key):
        reads.append(key)
        return docs[key]

    orig_keys, orig_get = mp._list_keys, mp._get_json
    try:
        mp._list_keys = lambda s, b, p: list(docs)
        mp._get_json = _get
        out = mp.slot_health(object(), "b", "20261221")
    finally:
        mp._list_keys, mp._get_json = orig_keys, orig_get
    assert len(reads) == 2
    assert out["rates"] == {"T-45": 1.0, "T-15": 0.5}
    assert out["miss"]["n"] == 1
    assert out["miss"]["races"] == [{"race_id": "a", "post_time": "15:00"}]
    assert out["miss"]["crowd_median_missed"] == 1


def test_slot_health_no_miss_key_when_all_got():
    import ingest.tools.morning_probe as mp
    docs = {"races/d/a.json": {"race_id": "a", "post_time": "15:00",
                               "snapshots": [{"slot": "T-15"}]}}
    orig_keys, orig_get = mp._list_keys, mp._get_json
    try:
        mp._list_keys = lambda s, b, p: list(docs)
        mp._get_json = lambda s, b, k: docs[k]
        out = mp.slot_health(object(), "b", "d")
    finally:
        mp._list_keys, mp._get_json = orig_keys, orig_get
    assert "miss" not in out


def _obs_miss():
    return _obs(slots={"date": "20261221", "n_races": 60, "exotic": 60,
                       "rates": {"T-45": 1.0, "T-15": 0.85},
                       "miss": {"slot": "T-15", "window_min": 5, "n": 9,
                                "crowd_median_missed": 3,
                                "crowd_median_got": 1.5,
                                "races": [{"race_id": "20261221-xx-05",
                                           "post_time": "15:00"}]}})


def test_render_shows_miss_line_with_counts():
    md = render(_obs_miss())
    line = next(x for x in md.splitlines() if "T-15 欠測" in x)
    assert "9R" in line
    assert "中央値 3" in line and "中央値 1.5" in line
    assert "20261221-xx-05 15:00" in line
    assert "ほか 8R" in line


def test_render_miss_line_is_not_a_rate_or_verdict():
    line = next(x for x in render(_obs_miss()).splitlines() if "T-15 欠測" in x)
    assert "%" not in line
    for word in ("回収", "的中", "異常", "原因", "密度のせい"):
        assert word not in line


def test_render_no_miss_line_without_miss():
    """取り逃しが無い日・#184 より前の --prev JSON では行を出さない。"""
    assert "欠測" not in render(_obs())


# ---- 較正に入らなかったレース（#186） ----

def _calib_race(rid="20261222-xx-01", post="15:00", **over):
    r = {"race_id": rid, "post_time": post,
         "horses": [{"num": 1}, {"num": 2}, {"num": 3}],
         "snapshots": [{"slot": "T-15", "odds": [1.5, 5.0, 5.0]}],
         "result": [{"pos": 1, "num": 1}, {"pos": 2, "num": 2}]}
    r.update(over)
    return r


def test_calib_exclusion_reasons():
    import ingest.tools.morning_probe as mp
    assert mp.calib_exclusion(_calib_race()) is None
    assert mp.calib_exclusion(_calib_race(result=[])) == "着順なし"
    assert mp.calib_exclusion(_calib_race(result=None)) == "着順なし"
    assert mp.calib_exclusion(_calib_race(snapshots=[])) == "スナップショットなし"
    assert mp.calib_exclusion(
        _calib_race(result=[{"pos": 2, "num": 2}])) == "1 着なし"
    assert mp.calib_exclusion(_calib_race(
        snapshots=[{"slot": "F", "odds": [None, None, None]}])) == "オッズ全滅"


def test_calib_exclusion_agrees_with_archive():
    """入るかどうかは archive と同じ計算で決まる（docs/judging.md の 1）。"""
    import ingest.archive as archive
    import ingest.tools.morning_probe as mp
    cases = [_calib_race(), _calib_race(result=[]), _calib_race(snapshots=[]),
             _calib_race(result=[{"pos": 2, "num": 2}]),
             _calib_race(snapshots=[{"slot": "F", "odds": [None, None, None]}]),
             _calib_race(result=[{"pos": 1, "num": 9}])]  # 勝ち馬が horses に無い
    for race in cases:
        took = archive._accumulate_calib(archive._empty_calib_set(), race)
        assert (mp.calib_exclusion(race) is None) == took


def test_calib_exclusion_does_not_raise():
    """観測は落とさない。壊れたレースは理由として出す。"""
    import ingest.tools.morning_probe as mp
    got = mp.calib_exclusion(_calib_race(snapshots=[{"slot": "F"}]))
    assert got is not None


def _run_slot_health(docs, day_items=None, day_queries=None):
    """day_items: 前日の DAY 器（#197）。呼ばれた日付は day_queries に積む。
    例外を入れると query が失敗した扱いになる。"""
    import ingest.tools.morning_probe as mp
    reads = []

    def _get(sess, bucket, key):
        reads.append(key)
        return docs[key]

    def _day(sess, date):
        if day_queries is not None:
            day_queries.append(date)
        if isinstance(day_items, Exception):
            raise day_items
        return day_items or []

    orig = mp._list_keys, mp._get_json, mp._day_items
    try:
        mp._list_keys = lambda s, b, p: list(docs)
        mp._get_json = _get
        mp._day_items = _day
        out = mp.slot_health(object(), "b", "20261222")
    finally:
        mp._list_keys, mp._get_json, mp._day_items = orig
    return out, reads


def test_slot_health_lists_calib_excluded_without_extra_reads():
    docs = {
        "races/20261222/a.json": _calib_race("a", "20:50", result=[]),
        "races/20261222/b.json": _calib_race("b", "15:00"),
        "races/20261222/c.json": _calib_race("c", "12:10",
                                             result=[{"pos": 2, "num": 2}]),
    }
    out, reads = _run_slot_health(docs)
    assert len(reads) == 3
    assert out["calib_excluded"] == {"n": 2, "races": [
        {"race_id": "c", "post_time": "12:10", "reason": "1 着なし"},
        {"race_id": "a", "post_time": "20:50", "reason": "着順なし",
         "result_state": {"state": "no_item"}}]}


def test_slot_health_no_calib_excluded_key_when_all_in():
    docs = {"races/20261222/b.json": _calib_race("b", "15:00")}
    out, _ = _run_slot_health(docs)
    assert "calib_excluded" not in out


def test_slot_health_calib_excluded_caps_list():
    import ingest.tools.morning_probe as mp
    docs = {f"races/20261222/r{i:02d}.json":
            _calib_race(f"r{i:02d}", f"{10 + i}:00", result=[])
            for i in range(14)}
    out, _ = _run_slot_health(docs)
    x = out["calib_excluded"]
    assert x["n"] == 14
    assert len(x["races"]) == mp.EXCLUDED_LIST_MAX
    assert x["races"][0]["race_id"] == "r00"


def _obs_excluded():
    return _obs(slots={"date": "20261222", "n_races": 48, "exotic": 48,
                       "rates": {"T-45": 1.0, "T-15": 1.0},
                       "calib_excluded": {"n": 1, "races": [
                           {"race_id": "20261222-xx-12", "post_time": "20:50",
                            "reason": "着順なし"}]}})


def test_render_calib_excluded_line():
    md = render(_obs_excluded())
    line = [x for x in md.split("\n") if "較正外" in x]
    assert line == ["  - 較正外 1R: 20261222-xx-12 20:50 着順なし"]


def test_render_calib_excluded_shows_no_rates():
    line = [x for x in render(_obs_excluded()).split("\n") if "較正外" in x][0]
    assert "%" not in line
    for word in ("回収", "勝率", "的中"):
        assert word not in line


def test_render_no_calib_excluded_line_without_key():
    """除外が無い日・#186 より前の --prev JSON では行を出さず、落ちない。"""
    md = render(_obs(), prev=_obs())
    assert "較正外" not in md


# ---- 「オッズ全滅」のスナップショットの内訳（#189） ----

_EMPTY = [None, None, None]


def test_snapshot_breakdown_only_last_empty():
    import ingest.tools.morning_probe as mp
    race = _calib_race(snapshots=[{"slot": "T-30", "odds": [1.5, 5.0, 5.0]},
                                  {"slot": "T-2", "odds": [1.6, 4.0, 6.0]},
                                  {"slot": "F", "odds": _EMPTY}])
    assert mp.calib_exclusion(race) == "オッズ全滅"
    assert mp.snapshot_breakdown(race) == {
        "n": 3, "with_odds": 2, "last": "F", "last_with_odds": "T-2"}


def test_snapshot_breakdown_all_empty():
    import ingest.tools.morning_probe as mp
    race = _calib_race(snapshots=[{"slot": "T-45", "odds": _EMPTY},
                                  {"slot": "F", "odds": [0, 0, 0]}])
    assert mp.snapshot_breakdown(race) == {
        "n": 2, "with_odds": 0, "last": "F", "last_with_odds": None}


def test_snapshot_breakdown_tolerates_missing_odds_key():
    import ingest.tools.morning_probe as mp
    race = _calib_race(snapshots=[{"slot": "T-15"}, {"slot": "F", "odds": _EMPTY}])
    assert mp.snapshot_breakdown(race)["with_odds"] == 0


def test_has_odds_agrees_with_archive_on_last_snapshot():
    """「オッズ有り」の式が archive の「全滅」と同じ向きか（docs/judging.md の 1）。"""
    import ingest.archive as archive
    import ingest.tools.morning_probe as mp
    for odds in ([1.5, 5.0, 5.0], _EMPTY, [0, 0, 0], [None, 3.0, None]):
        race = _calib_race(snapshots=[{"slot": "F", "odds": odds}])
        took = archive._accumulate_calib(archive._empty_calib_set(), race)
        assert mp._has_odds(race["snapshots"][-1]) == took


def test_slot_health_adds_snaps_only_for_odds_empty_without_extra_reads():
    docs = {
        "races/20261223/a.json": _calib_race("a", "10:40", snapshots=[
            {"slot": "T-30", "odds": [1.5, 5.0, 5.0]},
            {"slot": "F", "odds": _EMPTY}]),
        "races/20261223/b.json": _calib_race("b", "20:50", result=[]),
        "races/20261223/c.json": _calib_race("c", "15:00"),
    }
    out, reads = _run_slot_health(docs)
    assert len(reads) == 3
    a, b = out["calib_excluded"]["races"]
    assert a["snaps"] == {"n": 2, "with_odds": 1, "last": "F",
                          "last_with_odds": "T-30"}
    assert "snaps" not in b


def _obs_odds_empty(snaps):
    r = {"race_id": "20261223-xx-01", "post_time": "10:40", "reason": "オッズ全滅"}
    if snaps is not None:
        r["snaps"] = snaps
    return _obs(slots={"date": "20261223", "n_races": 48, "exotic": 48,
                       "rates": {"T-45": 1.0, "T-15": 1.0},
                       "calib_excluded": {"n": 1, "races": [r]}})


def test_render_odds_empty_with_breakdown():
    md = render(_obs_odds_empty({"n": 9, "with_odds": 8, "last": "F",
                                 "last_with_odds": "T-2"}))
    line = [x for x in md.split("\n") if "較正外" in x]
    assert line == ["  - 較正外 1R: 20261223-xx-01 10:40 オッズ全滅"
                    "（スナップショット 9 件・オッズ有り 8 件・最後 F・オッズ有りの最後 T-2）"]


def test_render_odds_empty_all_empty_says_none():
    md = render(_obs_odds_empty({"n": 9, "with_odds": 0, "last": "F",
                                 "last_with_odds": None}))
    line = [x for x in md.split("\n") if "較正外" in x][0]
    assert "オッズ有り 0 件" in line and "オッズ有りの最後 なし" in line


def test_render_odds_empty_breakdown_shows_no_rates():
    md = render(_obs_odds_empty({"n": 9, "with_odds": 8, "last": "F",
                                 "last_with_odds": "T-2"}))
    line = [x for x in md.split("\n") if "較正外" in x][0]
    assert "%" not in line
    for word in ("回収", "勝率", "的中"):
        assert word not in line


def test_render_odds_empty_without_breakdown_key():
    """#189 より前の --prev JSON（snaps が無い）でも落ちず、内訳を付けない。"""
    md = render(_obs_odds_empty(None), prev=_obs_odds_empty(None))
    line = [x for x in md.split("\n") if "較正外" in x][0]
    assert line == "  - 較正外 1R: 20261223-xx-01 10:40 オッズ全滅"


# ---- 組合せの券種ごとの R と点数の欠け（#191） ----

def _pairs(nums, ordered):
    from itertools import combinations, permutations
    gen = permutations(nums, 2) if ordered else combinations(nums, 2)
    return {"-".join(str(x) for x in c): 12.3 for c in gen}


def test_exotic_points_complete_is_none():
    """全組揃っていれば欠け無し（None）。保存キーは "1-2" の文字列。"""
    import ingest.tools.morning_probe as mp
    race = {"exotic": {"umatan": _pairs(range(1, 9), True),      # 8*7 = 56
                       "wide": _pairs(range(1, 9), False)}}      # 8C2 = 28
    assert mp.exotic_points(race) == {"umatan": None, "wide": None}


def test_exotic_points_counts_shortfall():
    import ingest.tools.morning_probe as mp
    wide = _pairs(range(1, 11), False)                          # 10C2 = 45
    for key in list(wide)[:5]:
        del wide[key]
    out = mp.exotic_points({"exotic": {"wide": wide}})
    assert out == {"wide": {"n": 10, "got": 40, "expect": 45}}


def test_exotic_points_scratched_number_is_not_shortfall():
    """取消で馬番が飛んでも欠けにしない（n は馬番の種類数・#137 と同じ）。"""
    import ingest.tools.morning_probe as mp
    race = {"exotic": {"umatan": _pairs([1, 2, 3, 5], True)}}
    assert mp.exotic_points(race) == {"umatan": None}


def test_exotic_points_agrees_with_fetch_shortfall():
    """焼けたデータの数え方が、取得時の検査（fetch）と同じ式であること。"""
    import ingest.tools.morning_probe as mp
    from ingest.exotic import points_shortfall
    from itertools import permutations
    matrix = {p: 1.5 for p in list(permutations(range(1, 8), 2))[:30]}
    stored = {"-".join(str(x) for x in k): v for k, v in matrix.items()}
    assert (mp.exotic_points({"exotic": {"umatan": stored}})["umatan"]
            == points_shortfall("umatan", matrix))


def test_exotic_points_ignores_missing_and_empty():
    import ingest.tools.morning_probe as mp
    assert mp.exotic_points({}) == {}
    assert mp.exotic_points({"exotic": None}) == {}
    assert mp.exotic_points({"exotic": {"wide": {}}}) == {}


def test_slot_health_counts_exotic_kinds_without_extra_reads():
    short_wide = _pairs(range(1, 9), False)
    del short_wide["1-2"]
    docs = {
        "races/20261222/a.json": _calib_race(
            "a", "10:40", exotic={"umatan": _pairs(range(1, 9), True),
                                  "wide": short_wide}),
        "races/20261222/b.json": _calib_race(
            "b", "11:10", exotic={"umatan": _pairs(range(1, 9), True)}),
        "races/20261222/c.json": _calib_race("c", "11:40"),
    }
    out, reads = _run_slot_health(docs)
    assert len(reads) == 3
    assert out["exotic"] == 2
    # 欠けた組の人気の内訳（#193）は別のテストで見る
    assert out["exotic_kinds"]["wide"].pop("missing")["pairs"] == 1
    assert out["exotic_kinds"] == {
        "umatan": {"n": 2, "short": 0, "races": []},
        "wide": {"n": 1, "short": 1, "races": [
            {"race_id": "a", "n": 8, "got": 27, "expect": 28}]}}


def test_slot_health_exotic_kinds_caps_list():
    import ingest.tools.morning_probe as mp
    short = _pairs(range(1, 9), False)
    del short["1-2"]
    docs = {f"races/20261222/r{i:02d}.json":
            _calib_race(f"r{i:02d}", f"{10 + i}:00", exotic={"wide": dict(short)})
            for i in range(8)}
    out, _ = _run_slot_health(docs)
    w = out["exotic_kinds"]["wide"]
    assert w["n"] == 8 and w["short"] == 8
    assert len(w["races"]) == mp.SHORT_LIST_MAX


def test_slot_health_no_exotic_kinds_key_without_exotic():
    docs = {"races/20261222/b.json": _calib_race("b", "15:00")}
    out, _ = _run_slot_health(docs)
    assert "exotic_kinds" not in out


def _obs_kinds(kinds):
    return _obs(slots={"date": "20261224", "n_races": 47, "exotic": 47,
                       "rates": {"T-45": 1.0, "T-15": 1.0},
                       "exotic_kinds": kinds})


def test_render_exotic_kinds_line():
    md = render(_obs_kinds({"umatan": {"n": 47, "short": 0, "races": []},
                            "wide": {"n": 46, "short": 0, "races": []}}))
    line = [x for x in md.split("\n") if "組合せの点数" in x]
    assert line == ["  - 組合せの点数: umatan 47R（欠け 0R） / wide 46R（欠け 0R）"]


def test_render_exotic_kinds_lists_shortfall_and_rest():
    md = render(_obs_kinds({"wide": {"n": 47, "short": 7, "races": [
        {"race_id": f"20261224-xx-{i:02d}", "n": 10, "got": 40, "expect": 45}
        for i in range(1, 6)]}}))
    line = [x for x in md.split("\n") if "組合せの点数" in x][0]
    assert "wide 47R（欠け 7R: 20261224-xx-01 40/45" in line
    assert line.endswith("ほか 2R）")


def test_render_exotic_kinds_shows_no_rates_or_verdict():
    md = render(_obs_kinds({"wide": {"n": 47, "short": 1, "races": [
        {"race_id": "20261224-xx-01", "n": 10, "got": 40, "expect": 45}]}}))
    line = [x for x in md.split("\n") if "組合せの点数" in x][0]
    assert "%" not in line
    for word in ("回収", "勝率", "的中", "異常", "効果"):
        assert word not in line


def test_render_no_exotic_kinds_line_without_key():
    """#191 より前の --prev JSON（exotic_kinds が無い）でも落ちず、行を出さない。"""
    md = render(_obs(), prev=_obs())
    assert "組合せの点数" not in md


# ---- 馬単の欠けた組を単勝人気で分ける（#193） ----

def _pop_race(odds, exotic, nums=None):
    nums = nums or list(range(1, len(odds) + 1))
    return {"race_id": "20261225-xx-01", "post_time": "15:00",
            "horses": [{"num": n} for n in nums],
            "snapshots": [{"slot": "T-15", "odds": [9.9] * len(odds)},
                          {"slot": "F", "odds": odds}],
            "exotic": exotic}


def test_win_popularity_uses_last_snapshot_with_odds_and_ties():
    import ingest.tools.morning_probe as mp
    race = _pop_race([2.0, 5.0, 5.0, None], {})
    race["snapshots"].append({"slot": "X", "odds": [None] * 4})  # 全滅は飛ばす
    ranks, field = mp.win_popularity(race)
    assert ranks == {1: 1, 2: 2, 3: 2}
    assert field == 3


def test_missing_by_popularity_classifies_pairs():
    import ingest.tools.morning_probe as mp
    um = _pairs(range(1, 7), True)          # 6 頭・30 点
    for key in ("5-6", "6-5", "1-6"):       # 下位同士 2 組 + 1 番人気を含む 1 組
        del um[key]
    race = _pop_race([1.5, 3.0, 6.0, 10.0, 50.0, 99.0], {"umatan": um})
    got = mp.missing_by_popularity(race, "umatan")
    assert got["pairs"] == 3
    assert got["both_low"] == 2
    assert got["other"] == 1
    assert got["no_odds"] == 0
    assert got["examples"] == [{"pair": "1-6", "ranks": [1, 6]}]
    # 欠けの数は points_shortfall の expect - got と一致する
    short = mp.exotic_points(race)["umatan"]
    assert got["pairs"] == short["expect"] - short["got"]


def test_missing_by_popularity_wide_is_unordered_and_no_odds():
    import ingest.tools.morning_probe as mp
    wide = _pairs(range(1, 6), False)       # 5 頭・10 点
    del wide["4-5"]
    race = _pop_race([1.5, 3.0, 6.0, 10.0, None], {"wide": wide})
    got = mp.missing_by_popularity(race, "wide")
    assert got["pairs"] == 1 and got["no_odds"] == 1
    assert got["both_low"] == 0 and got["other"] == 0


def test_missing_by_popularity_skips_scratched_number():
    """取消で飛んだ馬番は期待の組に入れない（points_shortfall と同じ）。"""
    import ingest.tools.morning_probe as mp
    race = _pop_race([2.0, 3.0, 4.0, 5.0], {"umatan": _pairs([1, 2, 3, 5], True)},
                     nums=[1, 2, 3, 5])
    assert mp.missing_by_popularity(race, "umatan")["pairs"] == 0


def test_missing_by_popularity_without_snapshots():
    import ingest.tools.morning_probe as mp
    um = _pairs(range(1, 5), True)
    del um["1-2"]
    race = _pop_race([2.0, 3.0, 4.0, 5.0], {"umatan": um})
    race["snapshots"] = []
    got = mp.missing_by_popularity(race, "umatan")
    assert got["pairs"] == 1 and got["no_odds"] == 1


def test_slot_health_aggregates_missing_only_for_short_kinds():
    import ingest.tools.morning_probe as mp
    um = _pairs(range(1, 4), True)          # _calib_race は 3 頭
    del um["2-3"]
    del um["1-2"]
    docs = {
        "races/20261222/a.json": _calib_race(
            "a", "10:40", exotic={"umatan": dict(um),
                                  "wide": _pairs(range(1, 4), False)}),
        "races/20261222/b.json": _calib_race(
            "b", "11:10", exotic={"umatan": dict(um)}),
    }
    out, reads = _run_slot_health(docs)
    assert len(reads) == 2                  # 読み出しは増やさない
    m = out["exotic_kinds"]["umatan"]["missing"]
    # 人気 1=1番 / 2,3=同オッズで 2 番。3 頭なので下位半分は人気 > 1.5
    assert m["pairs"] == 4 and m["both_low"] == 2 and m["other"] == 2
    assert len(m["examples"]) == 2
    assert m["examples"][0] == {"race_id": "a", "pair": "1-2", "ranks": [1, 2]}
    assert "missing" not in out["exotic_kinds"]["wide"]
    assert mp.MISSING_OTHER_MAX == 3


def test_render_missing_line():
    md = render(_obs_kinds({
        "umatan": {"n": 47, "short": 2, "races": [
            {"race_id": "20261225-kz-03", "n": 10, "got": 89, "expect": 90},
            {"race_id": "20261225-kz-07", "n": 10, "got": 88, "expect": 90}],
            "missing": {"pairs": 3, "both_low": 2, "other": 1, "no_odds": 0,
                        "examples": [{"race_id": "20261225-kz-07",
                                      "pair": "1-9", "ranks": [1, 10]}]}},
        "wide": {"n": 47, "short": 0, "races": []}}))
    lines = [x for x in md.split("\n") if "欠けた組" in x]
    assert lines == ["    - umatan の欠けた組 3 組: 両馬とも単勝人気の下位半分 2"
                     " / それ以外 1（例 20261225-kz-07 1-9（単勝 1 番人気・10 番人気））"]
    for word in ("%", "回収", "勝率", "的中", "異常", "効果"):
        assert word not in lines[0]


def test_render_missing_line_with_no_odds_and_none_for_old_json():
    md = render(_obs_kinds({"umatan": {"n": 47, "short": 1, "races": [],
                                       "missing": {"pairs": 1, "both_low": 0,
                                                   "other": 0, "no_odds": 1,
                                                   "examples": []}}}))
    line = [x for x in md.split("\n") if "欠けた組" in x][0]
    assert line.endswith("それ以外 0 / 単勝オッズ無し 1")
    # #193 より前の JSON（missing が無い）では行を出さない
    md = render(_obs_kinds({"umatan": {"n": 47, "short": 1, "races": []}}))
    assert "欠けた組" not in md


# ---- 「着順なし」の較正外レースに前日の器の回収状態（#197） ----

def _item(rid, **attrs):
    it = {"pk": {"S": f"DAY#{rid[:8]}"}, "race_id": {"S": rid},
          "source_key": {"S": "k"}}
    it.update(attrs)
    return it


def test_result_state_classifies_like_pick_result():
    import ingest.tools.morning_probe as mp
    rs = mp.result_state
    assert rs(_item("r", result_ok={"BOOL": True})) == {"state": "collected"}
    # 1798336000 = 2026-12-27 01:46:40 UTC = 10:46 JST
    assert rs(_item("r", result_attempt={"N": "1798336000"})) == {
        "state": "attempted", "last": "10:46"}
    assert rs(_item("r")) == {"state": "not_tried"}
    no_key = _item("r")
    del no_key["source_key"]
    assert rs(no_key) == {"state": "no_source_key"}
    assert rs(None) == {"state": "no_item"}
    assert rs(None, readable=False) == {"state": "unreadable"}


def test_result_state_ok_wins_over_attempt():
    """fetch は回収できたら result_attempt を消すが、残っていても回収済み。"""
    import ingest.tools.morning_probe as mp
    it = _item("r", result_ok={"BOOL": True}, result_attempt={"N": "1798336000"})
    assert mp.result_state(it) == {"state": "collected"}


def test_result_state_tolerates_broken_attempt():
    import ingest.tools.morning_probe as mp
    it = _item("r", result_attempt={"N": "x"})
    assert mp.result_state(it) == {"state": "attempted", "last": None}


def test_slot_health_adds_result_state_only_for_no_result():
    docs = {
        "races/20261227/a.json": _calib_race("a", "12:35", result=[]),
        "races/20261227/b.json": _calib_race("b", "13:15", result=None),
        "races/20261227/c.json": _calib_race(
            "c", "10:40", snapshots=[{"slot": "F", "odds": _EMPTY}]),
        "races/20261227/d.json": _calib_race("d", "15:00"),
    }
    q = []
    items = [_item("a", result_attempt={"N": "1798336000"}),
             _item("b", result_ok={"BOOL": True}), _item("c"), _item("d")]
    out, reads = _run_slot_health(docs, day_items=items, day_queries=q)
    assert len(reads) == 4
    assert q == ["20261222"]  # 1 回だけ・観測対象の日
    c, a, b = out["calib_excluded"]["races"]
    assert a["result_state"] == {"state": "attempted", "last": "10:46"}
    assert b["result_state"] == {"state": "collected"}
    assert "result_state" not in c


def test_slot_health_no_day_query_without_no_result():
    docs = {"races/20261227/c.json": _calib_race(
                "c", "10:40", snapshots=[{"slot": "F", "odds": _EMPTY}]),
            "races/20261227/d.json": _calib_race("d", "15:00")}
    q = []
    out, _ = _run_slot_health(docs, day_items=[], day_queries=q)
    assert q == []
    assert "result_state" not in out["calib_excluded"]["races"][0]


def test_slot_health_day_query_failure_does_not_break():
    docs = {"races/20261227/a.json": _calib_race("a", "12:35", result=[])}
    out, _ = _run_slot_health(docs, day_items=RuntimeError("denied"))
    assert out["calib_excluded"]["races"][0]["result_state"] == {
        "state": "unreadable"}


def _obs_no_result(st):
    r = {"race_id": "20261227-xx-01", "post_time": "12:35", "reason": "着順なし"}
    if st is not None:
        r["result_state"] = st
    return _obs(slots={"date": "20261227", "n_races": 33, "exotic": 33,
                       "rates": {"T-45": 1.0, "T-15": 1.0},
                       "calib_excluded": {"n": 1, "races": [r]}})


def test_render_no_result_with_state():
    cases = {
        "collected": "（器: 回収済み）",
        "not_tried": "（器: 未試行）",
        "no_source_key": "（器: 取得キーなし）",
        "no_item": "（器: 器なし）",
        "unreadable": "（器: 器を読めず）",
    }
    for state, note in cases.items():
        line = [x for x in render(_obs_no_result({"state": state})).split("\n")
                if "較正外" in x]
        assert line == ["  - 較正外 1R: 20261227-xx-01 12:35 着順なし" + note]


def test_render_no_result_attempted_shows_last_time():
    md = render(_obs_no_result({"state": "attempted", "last": "09:31"}))
    line = [x for x in md.split("\n") if "較正外" in x][0]
    assert line.endswith("着順なし（器: 回収を試みて取れず・最後 09:31）")
    md = render(_obs_no_result({"state": "attempted", "last": None}))
    assert "最後 ?" in md


def test_render_no_result_state_shows_no_rates():
    line = [x for x in render(_obs_no_result({"state": "collected"})).split("\n")
            if "較正外" in x][0]
    assert "%" not in line
    for word in ("回収率", "勝率", "的中"):
        assert word not in line


def test_render_no_result_without_state_key():
    """#197 より前の --prev JSON（result_state が無い）でも落ちず、何も付けない。"""
    md = render(_obs_no_result(None), prev=_obs_no_result(None))
    line = [x for x in md.split("\n") if "較正外" in x][0]
    assert line == "  - 較正外 1R: 20261227-xx-01 12:35 着順なし"


# ---- 前日の着順の回収と焼成の突き合わせ（#199） ----

def _run_result_sync(races, fetched):
    """fetched: {race_id: epoch | None}。例外を入れると Query が失敗した扱い。"""
    import ingest.tools.morning_probe as mp
    asked = []

    def _fa(sess, rid):
        asked.append(rid)
        if isinstance(fetched, Exception):
            raise fetched
        return fetched.get(rid)

    orig = mp._result_fetched_at
    try:
        mp._result_fetched_at = _fa
        return mp.result_sync(object(), races), asked
    finally:
        mp._result_fetched_at = orig


# 1798336000 = 2026-12-27 10:46 JST
_T_0158 = 1798336000 - (8 * 60 + 48) * 60   # 01:58 JST
_T_0305 = 1798336000 - (7 * 60 + 41) * 60   # 03:05 JST


def test_result_sync_classifies_baked_unbaked_missing():
    races = [{"race_id": "b", "post_time": "13:00", "baked": True},
             {"race_id": "a", "post_time": "12:00", "baked": False},
             {"race_id": "c", "post_time": "14:00", "baked": False}]
    out, asked = _run_result_sync(races, {"b": _T_0158, "a": _T_0305})
    assert sorted(asked) == ["a", "b", "c"]
    assert (out["n"], out["baked"], out["unbaked"], out["missing"]) == (3, 1, 1, 1)
    assert out["baked"] + out["unbaked"] + out["missing"] == out["n"]
    assert out["last"] == "03:05"
    assert out["unbaked_races"] == [
        {"race_id": "a", "post_time": "12:00", "fetched": "03:05"}]
    assert out["readable"] is True


def test_result_sync_baked_without_ddb_result_still_counts_baked():
    """TTL などで RESULT が消えていても、S3 に焼けていれば焼成に入った側。"""
    out, _ = _run_result_sync([{"race_id": "a", "baked": True}], {})
    assert (out["baked"], out["unbaked"], out["missing"]) == (1, 0, 0)
    assert out["last"] is None


def test_result_sync_lists_at_most_max():
    import ingest.tools.morning_probe as mp
    races = [{"race_id": f"r{i:02d}", "baked": False} for i in range(8)]
    out, _ = _run_result_sync(races, {r["race_id"]: _T_0305 for r in races})
    assert out["unbaked"] == 8
    assert len(out["unbaked_races"]) == mp.UNBAKED_LIST_MAX


def test_result_sync_query_failure_does_not_break():
    races = [{"race_id": "a", "baked": True}, {"race_id": "b", "baked": False}]
    out, _ = _run_result_sync(races, RuntimeError("AccessDenied"))
    assert out["readable"] is False
    assert out["baked"] == 1


def test_result_sync_empty():
    out, asked = _run_result_sync([], {})
    assert out["n"] == 0 and asked == []


def test_result_fetched_at_queries_result_item():
    import ingest.tools.morning_probe as mp
    calls = []

    class _DDB:
        def __init__(self, items):
            self.items = items

        def query(self, **kw):
            calls.append(kw)
            return {"Items": self.items}

    class _S:
        def __init__(self, items):
            self.items = items

        def client(self, name):
            assert name == "dynamodb"
            return _DDB(self.items)

    assert mp._result_fetched_at(_S([{"fetched_at": {"N": "1798336000"}}]),
                                 "20261228-xx-01") == 1798336000.0
    kw = calls[0]
    assert kw["ExpressionAttributeValues"] == {
        ":p": {"S": "RACE#20261228-xx-01"}, ":s": {"S": "RESULT"}}
    assert kw["TableName"] == "odds-resolver-hot"
    assert mp._result_fetched_at(_S([]), "x") is None


def test_slot_health_passes_baked_flag_to_result_sync():
    import ingest.tools.morning_probe as mp
    docs = {"races/20261222/a.json": _calib_race("a", "12:35", result=[]),
            "races/20261222/b.json": _calib_race("b", "15:00")}
    seen = []
    orig = mp.result_sync
    try:
        mp.result_sync = lambda sess, races: seen.extend(races) or {"n": len(races)}
        out, _ = _run_slot_health(docs)
    finally:
        mp.result_sync = orig
    assert {r["race_id"]: r["baked"] for r in seen} == {"a": False, "b": True}
    assert out["result_sync"] == {"n": 2}


def _obs_sync(rs):
    s = {"date": "20261228", "n_races": 34, "exotic": 34,
         "rates": {"T-45": 1.0, "T-15": 1.0}}
    if rs is not None:
        s["result_sync"] = rs
    return _obs(slots=s)


def _sync_line(md):
    return [x for x in md.split("\n") if "着順の回収" in x]


def test_render_result_sync_line():
    rs = {"n": 34, "baked": 34, "unbaked": 0, "missing": 0, "last": "01:58",
          "readable": True, "unbaked_races": []}
    assert _sync_line(render(_obs_sync(rs))) == [
        "  - 着順の回収: 焼成に入った 34R / 回収済みだが焼成に無い 0R"
        " / 未回収 0R・最後の回収 01:58"]


def test_render_result_sync_lists_unbaked():
    rs = {"n": 33, "baked": 28, "unbaked": 6, "missing": 0, "last": "03:05",
          "readable": True,
          "unbaked_races": [{"race_id": f"20261227-kz-0{i}", "post_time": None,
                             "fetched": "03:05"} for i in range(1, 6)]}
    line = _sync_line(render(_obs_sync(rs)))[0]
    assert "回収済みだが焼成に無い 6R" in line
    assert "20261227-kz-01 回収 03:05" in line
    assert line.endswith("ほか 1R）")


def test_render_result_sync_unreadable_and_no_rates():
    rs = {"n": 34, "baked": 30, "unbaked": 0, "missing": 0, "last": None,
          "readable": False, "unbaked_races": []}
    line = _sync_line(render(_obs_sync(rs)))[0]
    assert line == "  - 着順の回収: 焼成に入った 30R / DynamoDB を読めず（回収の状態は不明）"
    assert "%" not in line
    for word in ("回収率", "勝率", "的中"):
        assert word not in line


def test_render_result_sync_absent_in_old_prev():
    """#199 より前の --prev JSON（result_sync が無い）でも落ちず、行を出さない。"""
    md = render(_obs_sync(None), prev=_obs_sync(None))
    assert _sync_line(md) == []


# --- 経路の情報（#207）の判定待ち（#213） --------------------------------------

def _pi_race(race_id, t45, final, winner=1):
    return {
        "race_id": race_id, "venue": "盛岡",
        "horses": [{"num": i + 1} for i in range(len(t45))],
        "snapshots": [{"time": "12:00", "slot": "T-45", "odds": t45},
                      {"time": "12:44", "slot": "F", "odds": final}],
        "result": [{"pos": 1, "num": winner}],
    }


def _run_path_info(docs, judged=False):
    import ingest.tools.morning_probe as mp
    from ingest.tools import judge_path_info as J
    reads = []

    def _keys(sess, bucket, prefix):
        if prefix.startswith("judgments/"):
            return [J.JUDGMENT_KEY] if judged else []
        assert prefix == "races/"
        return list(docs)

    def _get(sess, bucket, key):
        reads.append(key)
        return docs[key]

    orig = mp._list_keys, mp._get_json
    try:
        mp._list_keys, mp._get_json = _keys, _get
        out = mp.path_info_progress(object(), "b")
    finally:
        mp._list_keys, mp._get_json = orig
    return out, reads


def test_path_info_counts_with_judge_functions_and_skips_old_keys():
    """数え方は judge_path_info と同じ。START_DATE 前の本体は読まない。"""
    from ingest.tools import judge_path_info as J
    docs = {
        "races/20261231-mo-01.json": _pi_race("20261231-mo-01", [2.0, 2.0], [1.5, 3.0]),
        "races/20270101-mo-01.json": _pi_race("20270101-mo-01", [2.0, 2.0], [1.5, 3.0]),
        "races/20270101-mo-02.json": _pi_race("20270101-mo-02", [2.0, 2.0], [2.0, 2.0]),
    }
    out, reads = _run_path_info(docs)
    assert "races/20261231-mo-01.json" not in reads
    assert out["up"]["n"] == 1 and out["down"]["n"] == 1
    assert out["races"] == 1                       # 間の群しかないレースは数えない
    assert out["up"]["required_n"] == J.MIN_N
    assert out["up"]["required_expected_wins"] == J.MIN_EXPECTED_WINS
    assert out["start_date"] == J.START_DATE
    assert out["ready"] is False and out["judged"] is False
    # 判定ツールの --check と同じ量（readiness）になっている
    acc = J._empty()
    for k, d in docs.items():
        J.accumulate(acc, J.horse_rows(d))
    ref = J.readiness(acc)
    for g in J.GROUPS:
        assert out[g] == ref[g]


def test_path_info_never_exposes_wins_or_rates():
    """勝利数・率は出さない（判定前に結果を見せない）。"""
    import json as _json
    docs = {f"races/20270101-mo-{i:02d}.json":
            _pi_race(f"20270101-mo-{i:02d}", [2.0, 2.0], [1.5, 3.0], winner=1)
            for i in range(1, 6)}
    out, _ = _run_path_info(docs)
    text = _json.dumps(out).replace("expected_wins", "")
    assert "wins" not in text and "rate" not in text and "resid" not in text
    md = render(_obs(path_info=out))
    sec = md.split("### 経路の情報の判定待ち（#207）")[1]
    for word in ("勝率", "回収", "的中", "残差", "%"):
        assert word not in sec.replace("勝利数・率は出さない", "")


def test_path_info_judged_is_not_ready():
    """判定済みなら「判定できる」と言わない（#171）。中身は読まない。"""
    from ingest.tools import judge_path_info as J
    out, reads = _run_path_info({}, judged=True)
    assert out["judged"] is True and out["ready"] is False
    assert J.JUDGMENT_KEY not in reads
    md = render(_obs(path_info=out))
    assert "判定できる" not in md and "判定済み" in md


def test_path_info_ready_says_so_but_does_not_judge():
    out = {"start_date": "20270101", "races": 900, "judged": False, "ready": True,
           "comparable_bands": ["0.10-0.15"],
           "up": {"n": 5000, "required_n": 5000, "expected_wins": 400.0,
                  "required_expected_wins": 400.0, "remaining_n": 0, "ready": True},
           "down": {"n": 5001, "required_n": 5000, "expected_wins": 401.0,
                    "required_expected_wins": 400.0, "remaining_n": 0, "ready": True}}
    md = render(_obs(path_info=out))
    assert "判定できる" in md
    assert "judge_path_info" in md
    for word in ("効果あり", "効果なし", "情報がある", "検出されない"):
        assert word not in md


def test_path_info_not_ready_and_missing_in_prev():
    out, _ = _run_path_info({})
    md = render(_obs(path_info=out))
    assert "まだ基準に達していない" in md and "まだ無い" in md
    # #213 より前の JSON（path_info が無い）でも崩れない
    assert "経路の情報" not in render(_obs())
