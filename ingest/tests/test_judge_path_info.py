"""経路の情報の判定ツールのテスト（#207）。ネットワーク/AWS 非依存。

**基準を固定するのがこのテストの仕事。** 定数を書き換えたら落ちる。
判定日に緩めるのを防ぐため。
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from ingest.metrics import CALIB_BINS  # noqa: E402
from ingest.tools import judge_path_info as J  # noqa: E402

NBINS = len(CALIB_BINS) - 1


# --- 基準の固定 ---------------------------------------------------------------

def test_criteria_are_fixed():
    """#207 で n=0 のうちに決めた基準。緩めるなら検証をやり直す。"""
    assert J.START_DATE == "20270101"
    assert J.DRIFT_RATIO == 1.2
    assert J.MIN_N == 5000
    assert J.MIN_EXPECTED_WINS == 400.0
    assert J.MIN_BAND_N == 100
    assert J.Z_CRIT == 1.96
    assert (J.FROM_SLOT, J.TO_SLOT) == ("T-45", "F")


def test_start_date_is_after_registration():
    """材料は登録（2026-12-31）より後のレースだけ。"""
    assert J.START_DATE > "20261231"


def test_judgment_key_is_its_own():
    """他の判定（exotic_edge）の記録と混ざらない。"""
    assert J.JUDGMENT_KEY == "judgments/path_info/result.json"


def test_banei_venue_matches_archive():
    from ingest import archive
    assert J.BANEI_VENUE == archive._BANEI_VENUE


# --- 群の分け方 ---------------------------------------------------------------

def test_group_of_thresholds():
    assert J.group_of(0.10, 0.12) == "up"            # ちょうど 1.2 倍
    assert J.group_of(0.12, 0.10) == "down"          # ちょうど 1/1.2
    assert J.group_of(0.10, 0.11) is None            # 間は数えない
    assert J.group_of(0.10, 0.09) is None
    assert J.group_of(0.0, 0.10) is None             # 欠け
    assert J.group_of(0.10, 0.0) is None


def _race(t45, final, winner=1, venue="盛岡", race_id="20270105-mo-01",
          extra=None):
    snaps = [{"time": "12:00", "slot": "T-45", "odds": t45},
             {"time": "12:44", "slot": "F", "odds": final}]
    snaps += extra or []
    return {
        "race_id": race_id, "venue": venue,
        "horses": [{"num": i + 1} for i in range(len(t45))],
        "snapshots": snaps,
        "result": [{"pos": 1, "num": winner}],
    }


def test_horse_rows_splits_by_drift_and_uses_final_support():
    # T-45 支持率 0.5/0.5 → F は 1.5/3.0 で 2/3・1/3
    rows = J.horse_rows(_race([2.0, 2.0], [1.5, 3.0], winner=1))
    assert [r["group"] for r in rows] == ["up", "down"]
    assert rows[0]["p"] == pytest.approx(2 / 3)
    assert rows[0]["win"] is True and rows[1]["win"] is False


def test_horse_rows_skips_middle_group():
    rows = J.horse_rows(_race([2.0, 2.0, 4.0], [2.0, 2.0, 4.0]))
    assert rows == []


def test_horse_rows_before_start_date_is_not_counted():
    """登録前の材料は数えない（見たかもしれない数字を混ぜない）。"""
    r = _race([2.0, 2.0], [1.5, 3.0], race_id="20261231-mo-01")
    assert J.horse_rows(r) == []


def test_horse_rows_excludes_banei():
    assert J.horse_rows(_race([2.0, 2.0], [1.5, 3.0], venue="帯広ば")) == []


def test_horse_rows_needs_both_slots_and_result():
    r = _race([2.0, 2.0], [1.5, 3.0])
    r["snapshots"] = r["snapshots"][:1]               # F が無い
    assert J.horse_rows(r) == []
    r = _race([2.0, 2.0], [1.5, 3.0])
    r["result"] = []
    assert J.horse_rows(r) == []
    r = _race([2.0, 2.0], [1.5, 3.0])
    r["result"] = [{"pos": 2, "num": 1}]              # 1 着が無い
    assert J.horse_rows(r) == []


def test_horse_rows_skips_horse_with_missing_odds():
    # 3 頭目は F でオッズ欠け → 支持率 0 で群に入らない
    rows = J.horse_rows(_race([3.0, 3.0, 3.0], [2.0, 6.0, None]))
    assert len(rows) == 2


def test_horse_rows_uses_later_snapshot_of_same_slot():
    later_f = {"time": "12:46", "slot": "F", "odds": [3.0, 1.5]}
    rows = J.horse_rows(_race([2.0, 2.0], [1.5, 3.0], extra=[later_f]))
    assert [r["group"] for r in rows] == ["down", "up"]


# --- 到達判定は結果を含まない --------------------------------------------------

def _acc(cells):
    """cells: {(group, band): (n, resid, mean_p)} から acc を作る。"""
    acc = J._empty()
    for (g, b), (n, resid, mp) in cells.items():
        acc[g][b] = {"n": n, "wins": round(n * (mp + resid)),
                     "sum_p": n * mp, "sum_var": n * mp * (1 - mp)}
    return acc


def test_readiness_does_not_expose_wins():
    acc = _acc({("up", 3): (6000, 0.0, 0.17), ("down", 3): (6000, 0.0, 0.17)})
    r = J.readiness(acc)
    assert r["ready"] is True
    text = json.dumps(r)
    assert "wins\"" not in text.replace("expected_wins", "")
    assert "resid" not in text and "rate" not in text


def test_readiness_needs_n_and_expected_wins():
    # 頭数は足りても期待勝利数（確定支持率の和）が足りない = 穴ばかり
    acc = _acc({("up", 0): (6000, 0.0, 0.03), ("down", 3): (6000, 0.0, 0.17)})
    r = J.readiness(acc)
    assert r["up"]["ready"] is False and r["down"]["ready"] is True
    assert r["ready"] is False
    acc = _acc({("up", 3): (4999, 0.0, 0.17), ("down", 3): (6000, 0.0, 0.17)})
    assert J.readiness(acc)["up"]["remaining_n"] == 1


def test_accumulate_bins_by_final_support():
    acc = J._empty()
    J.accumulate(acc, [{"group": "up", "p": 0.6, "win": True},
                       {"group": "down", "p": 0.04, "win": False}])
    assert acc["up"][NBINS - 1]["n"] == 1 and acc["up"][NBINS - 1]["wins"] == 1
    assert acc["down"][0]["n"] == 1
    assert acc["down"][0]["sum_var"] == pytest.approx(0.04 * 0.96)


# --- 層別した比較 ---------------------------------------------------------------

def test_band_bias_alone_does_not_make_a_difference():
    """**帯のずれ（favorite-longshot bias）が群の差に化けない。**

    上げ群は本命帯、下げ群は穴帯に偏らせ、帯ごとの残差は両群で同じにする。
    層別しなければ上げ群の方が残差が大きく見えるが、層別すれば差は 0。
    """
    cells = {
        ("up", 6): (4000, 0.03, 0.6), ("down", 6): (200, 0.03, 0.6),
        ("up", 1): (200, -0.02, 0.07), ("down", 1): (4000, -0.02, 0.07),
    }
    c = J.compare(_acc(cells))
    assert c["diff_points"] == pytest.approx(0.0, abs=0.01)
    assert "差は検出されない" in J.verdict(c["z"])


def test_up_group_winning_more_is_positive_z():
    cells = {("up", 3): (6000, 0.02, 0.17), ("down", 3): (6000, -0.02, 0.17)}
    c = J.compare(_acc(cells))
    assert c["z"] > J.Z_CRIT
    assert "織り込み不足" in J.verdict(c["z"])


def test_down_group_winning_more_is_negative_z():
    cells = {("up", 3): (6000, -0.02, 0.17), ("down", 3): (6000, 0.02, 0.17)}
    c = J.compare(_acc(cells))
    assert c["z"] < -J.Z_CRIT
    assert "過剰反応" in J.verdict(c["z"])


def test_thin_bands_are_not_compared():
    """両群が MIN_BAND_N に満たない帯は比べない（頭数だけで決まる）。"""
    cells = {("up", 3): (6000, 0.0, 0.17), ("down", 3): (6000, 0.0, 0.17),
             ("up", 0): (99, 0.5, 0.03), ("down", 0): (6000, 0.0, 0.03)}
    c = J.compare(_acc(cells))
    assert [b["band"] for b in c["bands"]] == [J.band_label(3)]


def test_no_comparable_band_is_not_judged():
    assert J.compare(J._empty())["z"] is None
    assert J.verdict(None).startswith("判定不可")


def test_verdict_boundary_is_inclusive():
    assert "織り込み不足" in J.verdict(1.96)
    assert "過剰反応" in J.verdict(-1.96)
    assert "差は検出されない" in J.verdict(1.9599)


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


def _ready_acc():
    return _acc({("up", 3): (6000, 0.0, 0.17), ("down", 3): (6000, 0.0, 0.17)})


def test_judge_writes_once_and_second_run_does_not_recompute(
        monkeypatch, capsys):
    s3 = _S3()
    monkeypatch.setattr(J, "_get_s3", lambda: s3)
    monkeypatch.setattr(J, "collect", lambda b: _ready_acc())
    assert J.main(["--bucket", "b"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert J.JUDGMENT_KEY in s3.store
    assert first["start_date"] == J.START_DATE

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
        {("up", 3): (100, 0.0, 0.17), ("down", 3): (100, 0.0, 0.17)}))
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
    assert "resid" not in out and "diff" not in out and "\"z\"" not in out
    assert s3.puts == 0


def test_collect_reads_only_keys_from_start_date(monkeypatch):
    """START_DATE 前のレース本体は読まない。"""
    race = _race([2.0, 2.0], [1.5, 3.0], race_id="20270105-mo-01")
    read = []

    class _List(_S3):
        def list_objects_v2(self, **kw):
            return {"Contents": [{"Key": "races/20261231-mo-01.json"},
                                 {"Key": "races/20270105-mo-01.json"}]}

        def get_object(self, Bucket, Key):
            read.append(Key)
            body = json.dumps(race).encode()
            return {"Body": type("B", (), {"read": staticmethod(lambda: body)})()}

    monkeypatch.setattr(J, "_get_s3", lambda: _List())
    acc = J.collect("b")
    assert read == ["races/20270105-mo-01.json"]
    assert sum(c["n"] for c in acc["up"]) == 1
    assert sum(c["n"] for c in acc["down"]) == 1
