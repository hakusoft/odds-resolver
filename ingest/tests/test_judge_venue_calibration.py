"""会場別の較正の判定ツールのテスト（#219）。ネットワーク/AWS 非依存。

**基準を固定するのがこのテストの仕事。** 定数を書き換えたら落ちる。
判定日に緩めるのを防ぐため。
"""
import json
import pathlib
import random
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from ingest.metrics import CALIB_BINS, calibration_bins  # noqa: E402
from ingest.tools import judge_venue_calibration as J  # noqa: E402

NBINS = len(CALIB_BINS) - 1


# --- 基準の固定 ---------------------------------------------------------------

def test_criteria_are_fixed():
    """#219 で n=0 のうちに決めた基準。緩めるなら検証をやり直す。"""
    assert J.START_DATE == "20270103"
    assert J.MIN_CELL_N == 100
    assert J.MIN_CELL_EXPECTED == 10.0
    assert J.MIN_DF == 20
    assert J.MIN_EXPECTED_WINS == 3000.0
    assert J.P_CRIT == 0.05


def test_start_date_is_after_registration():
    """材料は登録（2027-01-02）より後のレースだけ。"""
    assert J.START_DATE > "20270102"


def test_judgment_key_is_its_own():
    """他の判定（exotic_edge / path_info）の記録と混ざらない。"""
    assert J.JUDGMENT_KEY == "judgments/venue_calibration/result.json"


def test_banei_venue_matches_archive():
    from ingest import archive
    assert J.BANEI_VENUE == archive._BANEI_VENUE


def test_bins_are_the_calibration_bins():
    """帯を作り直さない（既存の較正と比べられなくなる）。"""
    assert J.NBINS == len(CALIB_BINS) - 1


# --- 数え方 -------------------------------------------------------------------

def _race(final, winner=1, venue="盛岡", race_id="20270105-mo-01",
          earlier=None):
    snaps = [{"time": "12:00", "slot": "T-45", "odds": earlier or final},
             {"time": "12:44", "slot": "F", "odds": final}]
    return {
        "race_id": race_id, "venue": venue,
        "horses": [{"num": i + 1} for i in range(len(final))],
        "snapshots": snaps,
        "result": [{"pos": 1, "num": winner}],
    }


def test_rows_match_calibration_bins():
    """**較正（calibration_bins）と同じ頭数・支持率の和・勝ち数になる**
    （docs/judging.md の 1: 測定と記録が同じ入力・同じ計算）。"""
    race = _race([1.8, 3.5, 7.2, 15.0, None, 42.0, 120.0], winner=3,
                 earlier=[5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0])
    acc = {}
    J.accumulate(acc, J.horse_rows(race))
    ref = calibration_bins(race["snapshots"][-1]["odds"], 2)
    got = acc["盛岡"]
    for a, b in zip(got, ref):
        assert a["n"] == b["n"]
        assert a["sum_p"] == pytest.approx(b["sum_support"])
        assert a["wins"] == b["wins"]


def test_rows_use_last_snapshot():
    """較正と同じく最後のスナップショット（T-45 ではない）。"""
    rows = J.horse_rows(_race([1.5, 3.0], earlier=[3.0, 1.5]))
    assert rows[0]["p"] == pytest.approx(2 / 3)
    assert rows[0]["win"] is True and rows[1]["win"] is False


def test_before_start_date_is_not_counted():
    """登録前の材料は数えない（見たかもしれない数字を混ぜない）。"""
    assert J.horse_rows(_race([1.5, 3.0], race_id="20270102-mo-01")) == []
    assert J.horse_rows(_race([1.5, 3.0], race_id="20270103-mo-01")) != []


def test_banei_and_missing_venue_are_excluded():
    assert J.horse_rows(_race([1.5, 3.0], venue="帯広ば")) == []
    assert J.horse_rows(_race([1.5, 3.0], venue=None)) == []


def test_needs_result_and_odds():
    r = _race([1.5, 3.0])
    r["result"] = []
    assert J.horse_rows(r) == []
    r = _race([1.5, 3.0])
    r["result"] = [{"pos": 2, "num": 1}]              # 1 着が無い
    assert J.horse_rows(r) == []
    r = _race([1.5, 3.0])
    r["snapshots"] = []
    assert J.horse_rows(r) == []
    assert J.horse_rows(_race([None, None])) == []     # オッズ全滅


def test_accumulate_by_venue_and_band():
    acc = {}
    J.accumulate(acc, [{"venue": "大井", "p": 0.6, "win": True},
                       {"venue": "大井", "p": 0.04, "win": False},
                       {"venue": "園田", "p": 0.04, "win": True}])
    assert acc["大井"][NBINS - 1]["n"] == 1 and acc["大井"][NBINS - 1]["wins"] == 1
    assert acc["大井"][0]["sum_p2"] == pytest.approx(0.0016)
    assert acc["園田"][0]["wins"] == 1


# --- 到達判定は結果を含まない --------------------------------------------------

def _cell(n, mean_p, ae=1.0):
    return {"n": n, "wins": round(n * mean_p * ae), "sum_p": n * mean_p,
            "sum_p2": n * mean_p * mean_p}


def _acc(cells):
    """cells: {(venue, band): (n, mean_p, ae)} から acc を作る。"""
    acc = {}
    for (v, b), spec in cells.items():
        acc.setdefault(v, J._empty_cells())[b] = _cell(*spec)
    return acc


def _ready_acc(ae_of=lambda v: 1.0):
    """14 会場 × 帯 3〜6 で、自由度 52・期待勝利数 3000 超。"""
    cells = {}
    for k in range(14):
        v = f"会場{k}"
        for b, mp in ((3, 0.17), (4, 0.25), (5, 0.40), (6, 0.65)):
            cells[(v, b)] = (400, mp, ae_of(v))
    return _acc(cells)


def test_readiness_does_not_expose_wins_or_rates():
    r = J.readiness(_ready_acc())
    assert r["ready"] is True
    assert r["df"] == 4 * 13
    text = json.dumps(r, ensure_ascii=False)
    assert "wins\"" not in text.replace("expected_wins", "")
    assert "chi2" not in text and "ae" not in text and "rate" not in text


def test_cell_needs_n_and_expected_wins():
    """頭数が足りても期待勝利数（支持率の和）が足りないセルは比べない = 穴帯。"""
    acc = _acc({("大井", 0): (300, 0.025, 1.0), ("園田", 0): (300, 0.025, 1.0),
                ("大井", 3): (99, 0.17, 1.0), ("園田", 3): (200, 0.17, 1.0)})
    r = J.readiness(acc)
    assert r["df"] == 0 and r["comparable_cells"] == 0
    acc = _acc({("大井", 0): (400, 0.025, 1.0), ("園田", 0): (400, 0.025, 1.0)})
    assert J.readiness(acc)["df"] == 1


def test_band_with_one_venue_is_not_compared():
    acc = _acc({("大井", 3): (400, 0.17, 1.0), ("園田", 4): (400, 0.25, 1.0)})
    r = J.readiness(acc)
    assert r["df"] == 0 and r["bands"] == {}


def test_readiness_needs_df_and_expected_wins():
    # 自由度は足りるが期待勝利数が足りない
    cells = {(f"会場{k}", 3): (100, 0.17, 1.0) for k in range(25)}
    r = J.readiness(_acc(cells))
    assert r["df"] == 24 and r["expected_wins"] < J.MIN_EXPECTED_WINS
    assert r["ready"] is False
    # 期待勝利数は足りるが自由度が足りない
    cells = {(f"会場{k}", 6): (3000, 0.65, 1.0) for k in range(3)}
    r = J.readiness(_acc(cells))
    assert r["expected_wins"] >= J.MIN_EXPECTED_WINS and r["df"] == 2
    assert r["ready"] is False


# --- χ² の上側確率 ---------------------------------------------------------------

@pytest.mark.parametrize("x, df", [(3.841, 1), (5.991, 2), (18.307, 10),
                                   (31.410, 20), (43.773, 30), (67.505, 50)])
def test_chi2_sf_matches_table(x, df):
    """χ² 表の 5% 点で上側確率 0.05。"""
    assert J.chi2_sf(x, df) == pytest.approx(0.05, abs=2e-4)


def test_chi2_sf_edges():
    assert J.chi2_sf(0.0, 5) == 1.0
    assert J.chi2_sf(2.0, 2) == pytest.approx(0.36788, abs=1e-5)   # exp(-1)
    assert J.chi2_sf(1e4, 20) < 1e-12
    assert J.chi2_sf(5.0, 0) == 1.0


# --- 層別した比較 ---------------------------------------------------------------

def test_common_band_bias_alone_does_not_make_a_difference():
    """**全会場に共通の較正のずれ（FLB）は会場差に化けない。**

    穴帯は A/E 0.7、本命帯は 1.2 と帯ごとに大きくずらすが、会場間では同じ。
    c_b が吸収するので χ² は 0。
    """
    def ae(b):
        return {3: 0.7, 4: 0.9, 5: 1.1, 6: 1.2}[b]
    cells = {}
    for k in range(14):
        for b, mp in ((3, 0.17), (4, 0.25), (5, 0.40), (6, 0.65)):
            cells[(f"会場{k}", b)] = (400, mp, ae(b))
    c = J.compare(_acc(cells))
    assert c["chi2"] == pytest.approx(0.0, abs=0.5)
    assert "違いは検出されない" in J.verdict(c["p_value"])


def test_composition_inside_band_is_not_a_venue_difference():
    """同じ帯の中で支持率の分布が会場で違っても、A/E が同じなら差にしない
    （期待を帯の平均勝率 × 頭数ではなく c_b·Σp で取る理由）。"""
    acc = _acc({("大井", 4): (2000, 0.21, 1.0), ("園田", 4): (2000, 0.29, 1.0)})
    c = J.compare(acc)
    assert c["chi2"] == pytest.approx(0.0, abs=0.5)


def test_venue_difference_is_detected():
    """半分の会場が A/E +15%・残りが −15% なら違いが出る。"""
    acc = _ready_acc(lambda v: 1.15 if int(v[2:]) % 2 else 0.85)
    c = J.compare(acc)
    assert c["df"] == 52
    assert c["p_value"] < J.P_CRIT
    assert "会場で較正が違う" in J.verdict(c["p_value"])


def test_null_simulation_is_not_rejected():
    """勝ちを支持率どおりに引いた合成データでは違いが出ない（種固定）。"""
    rng = random.Random(219)
    acc = {}
    for k in range(14):
        v = f"会場{k}"
        for _ in range(3000):
            p = rng.choice((0.17, 0.25, 0.40, 0.65, 0.03))
            J.accumulate(acc, [{"venue": v, "p": p, "win": rng.random() < p}])
    c = J.compare(acc)
    assert c["df"] >= J.MIN_DF
    assert c["p_value"] >= J.P_CRIT


def test_no_comparable_cell_is_not_judged():
    assert J.compare({})["p_value"] is None
    assert J.verdict(None).startswith("判定不可")


def test_verdict_boundary():
    assert "会場で較正が違う" in J.verdict(0.0499)
    assert "違いは検出されない" in J.verdict(0.05)


# --- 判定は 1 回だけ（#171）-------------------------------------------------------

class _ClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _S3:
    def __init__(self, store=None):
        self.store = dict(store or {})
        self.puts = 0

    def get_object(self, Bucket, Key):
        if Key not in self.store:
            raise _ClientError("NoSuchKey")
        body = self.store[Key]
        return {"Body": type("B", (), {"read": staticmethod(lambda: body)})()}

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, **kw):
        self.puts += 1
        if IfNoneMatch == "*" and Key in self.store:
            raise _ClientError("PreconditionFailed")
        self.store[Key] = Body


def test_judge_writes_once_and_second_run_does_not_recompute(
        monkeypatch, capsys):
    s3 = _S3()
    monkeypatch.setattr(J, "_get_s3", lambda: s3)
    monkeypatch.setattr(J, "collect", lambda b: _ready_acc())
    assert J.main(["--bucket", "b"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert J.JUDGMENT_KEY in s3.store
    assert first["start_date"] == J.START_DATE
    assert first["df"] == 52

    def _must_not_read(b):
        raise AssertionError("判定済みなのに races を読んだ")

    monkeypatch.setattr(J, "collect", _must_not_read)
    assert J.main(["--bucket", "b"]) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert s3.puts == 1


def test_judge_refuses_before_ready(monkeypatch, capsys):
    s3 = _S3()
    monkeypatch.setattr(J, "_get_s3", lambda: s3)
    monkeypatch.setattr(J, "collect", lambda b: _acc(
        {("大井", 3): (400, 0.17, 1.0), ("園田", 3): (400, 0.17, 1.0)}))
    assert J.main(["--bucket", "b"]) == 1
    assert capsys.readouterr().out == ""
    assert s3.puts == 0


def test_check_prints_no_wins_or_rates(monkeypatch, capsys):
    s3 = _S3()
    monkeypatch.setattr(J, "_get_s3", lambda: s3)
    monkeypatch.setattr(J, "collect", lambda b: _ready_acc())
    assert J.main(["--check", "--bucket", "b"]) == 0
    out = capsys.readouterr().out
    doc = json.loads(out)
    assert doc["ready"] is True and doc["judged"] is False
    assert "chi2" not in out and "p_value" not in out and "ae_" not in out
    assert s3.puts == 0


def test_collect_reads_only_keys_from_start_date(monkeypatch):
    """START_DATE 前のレース本体は読まない。"""
    race = _race([1.5, 3.0], race_id="20270105-mo-01")
    read = []

    class _List(_S3):
        def list_objects_v2(self, **kw):
            return {"Contents": [{"Key": "races/20270102-mo-01.json"},
                                 {"Key": "races/20270105-mo-01.json"}]}

        def get_object(self, Bucket, Key):
            read.append(Key)
            body = json.dumps(race).encode()
            return {"Body": type("B", (), {"read": staticmethod(lambda: body)})()}

    monkeypatch.setattr(J, "_get_s3", lambda: _List())
    acc = J.collect("b")
    assert read == ["races/20270105-mo-01.json"]
    assert sum(c["n"] for c in acc["盛岡"]) == 2
