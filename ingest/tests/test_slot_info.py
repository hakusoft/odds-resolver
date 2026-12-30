"""スロット別の支持率の情報量（#203）。ネットワーク/AWS 非依存。"""
import math
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from ingest.tests.test_archive import _body, _setup  # noqa: E402

SLOTS = ("T-45", "T-15", "T-2", "F")


def _race(odds_by_slot, winner=1, venue="盛岡", race_id="20260726-mo-01"):
    """slot -> 単勝オッズ列 で組み立てる。馬番は 1 始まりの並び順。"""
    nh = len(next(iter(odds_by_slot.values())))
    return {
        "race_id": race_id, "venue": venue,
        "horses": [{"num": i + 1, "name": f"h{i + 1}"} for i in range(nh)],
        "snapshots": [{"time": "12:00", "slot": s, "odds": o}
                      for s, o in odds_by_slot.items()],
        "result": [{"pos": 1, "num": winner}],
    }


def _full(odds=(2.0, 2.0)):
    return {s: list(odds) for s in SLOTS}


def test_slot_set_is_fixed():
    from ingest import archive
    assert archive.SLOT_INFO_SLOTS == SLOTS


def test_logloss_per_slot_uses_normalized_winner_support():
    from ingest import archive
    # T-45: 2.0/2.0 → 勝ち馬 0.5 / F: 1.5/3.0 → 2/3
    r = _race({"T-45": [2.0, 2.0], "T-15": [2.0, 2.0],
               "T-2": [2.0, 2.0], "F": [1.5, 3.0]})
    ll = archive.slot_logloss(r)
    assert ll["T-45"] == pytest.approx(-math.log(0.5))
    assert ll["F"] == pytest.approx(-math.log(2 / 3))
    assert set(ll) == set(SLOTS)


def test_race_missing_a_slot_is_not_counted():
    """揃わないレースは数えない（時点ごとに母集団を変えない）。"""
    from ingest import archive
    odds = _full()
    del odds["T-15"]
    assert archive.slot_logloss(_race(odds)) is None
    acc = archive._empty_slot_info()
    assert archive._accumulate_slot_info(acc, _race(odds)) is False
    assert acc["n"] == 0


def test_winner_without_odds_at_any_slot_is_not_counted():
    """勝ち馬のオッズ欠け（支持率 0）の時点があれば無限大を積まない。"""
    from ingest import archive
    odds = _full()
    odds["T-2"] = [None, 2.0]
    assert archive.slot_logloss(_race(odds)) is None
    all_none = _full()
    all_none["F"] = [None, None]
    assert archive.slot_logloss(_race(all_none)) is None


def test_no_result_or_unknown_winner_is_not_counted():
    from ingest import archive
    r = _race(_full())
    r["result"] = []
    assert archive.slot_logloss(r) is None
    assert archive.slot_logloss(_race(_full(), winner=9)) is None


def test_later_snapshot_of_same_slot_wins():
    from ingest import archive
    r = _race(_full())
    r["snapshots"].append({"time": "12:59", "slot": "F", "odds": [4.0, 4.0 / 3]})
    assert archive.slot_logloss(r)["F"] == pytest.approx(-math.log(0.25))


def test_banei_is_excluded():
    from ingest import archive
    acc = archive._empty_slot_info()
    assert archive._accumulate_slot_info(acc, _race(_full(), venue="帯広ば")) is False
    assert acc["n"] == 0


def test_accumulate_sums_same_races_for_every_slot():
    from ingest import archive
    acc = archive._empty_slot_info()
    assert archive._accumulate_slot_info(acc, _race(_full((2.0, 2.0))))
    assert archive._accumulate_slot_info(acc, _race(_full((4.0, 4.0 / 3))))
    assert acc["n"] == 2
    for s in SLOTS:
        assert acc["sum_logloss"][s] == pytest.approx(-math.log(0.5) - math.log(0.25))


def _calib_doc(archive, by_date):
    return {"by_date": {d: {"races": 1, "sets": archive._empty_calib_set(), **e}
                        for d, e in by_date.items()}}


def test_update_calibration_writes_slot_info_and_since(monkeypatch):
    archive, fake = _setup(monkeypatch)
    legacy = _calib_doc(archive, {"20261201": {}})   # この機能より前の日
    monkeypatch.setattr(archive, "_load_calibration", lambda: legacy)
    acc = archive._empty_slot_info()
    archive._accumulate_slot_info(acc, _race(_full((2.0, 2.0))))
    archive._update_calibration("20261230", archive._empty_calib_set(), 1, 0, acc)
    out = _body(fake, "data-bkt", "calibration.json")
    si = out["slot_info"]
    assert si["slots"] == list(SLOTS)
    assert si["n"] == 1
    assert si["since"] == "20261230"            # 旧形式の日は数えない
    assert si["mean_logloss"]["T-45"] == pytest.approx(round(-math.log(0.5), 4))
    # 率（回収・勝率）を持たない
    assert not {"payback", "win_rate", "wins"} & set(si)


def test_slot_info_absent_when_no_day_has_it(monkeypatch):
    archive, fake = _setup(monkeypatch)
    legacy = _calib_doc(archive, {"20261201": {}})
    monkeypatch.setattr(archive, "_load_calibration", lambda: legacy)
    archive._update_calibration("20261202", archive._empty_calib_set(), 1)
    out = _body(fake, "data-bkt", "calibration.json")
    assert "slot_info" not in out


def test_zero_n_gives_none_mean(monkeypatch):
    archive, fake = _setup(monkeypatch)
    monkeypatch.setattr(archive, "_load_calibration", lambda: {"by_date": {}})
    archive._update_calibration("20261230", archive._empty_calib_set(), 0, 0,
                                archive._empty_slot_info())
    si = _body(fake, "data-bkt", "calibration.json")["slot_info"]
    assert si["n"] == 0
    assert all(v is None for v in si["mean_logloss"].values())


def _patch_one_full_race(monkeypatch, archive):
    """run/recalc が読む 1 レースを、4 時点が揃った形に差し替える。"""
    from ingest import api
    race = _race(_full((2.0, 2.0)))
    race.update({"race_no": 1, "post_time": "12:25", "name": "t"})
    monkeypatch.setattr(archive, "_race", lambda rid: dict(race))
    monkeypatch.setattr(archive, "_index", lambda d: {
        "date": d, "races": [{"race_id": race["race_id"], "venue": "盛岡",
                              "race_no": 1, "post_time": "12:25"}]})
    return api


def test_run_bakes_slot_info_and_rebake_does_not_double_count(monkeypatch):
    archive, fake = _setup(monkeypatch)
    _patch_one_full_race(monkeypatch, archive)
    archive.run("20260726")
    doc = _body(fake, "data-bkt", "calibration.json")
    assert doc["by_date"]["20260726"]["slot_info"]["n"] == 1
    assert doc["slot_info"]["n"] == 1
    archive.run("20260726")                       # 同日の再焼き
    doc2 = _body(fake, "data-bkt", "calibration.json")
    assert doc2["slot_info"]["n"] == 1
    assert doc2["slot_info"]["n"] <= doc2["n_races"]


def test_recalc_rebuilds_slot_info_from_s3(monkeypatch):
    archive, fake = _setup(monkeypatch)
    _patch_one_full_race(monkeypatch, archive)
    archive.run("20260726")
    del fake.objects[("data-bkt", "calibration.json")]
    out = archive.recalc("20260726")
    assert out["source"] == "s3"
    doc = _body(fake, "data-bkt", "calibration.json")
    assert doc["slot_info"]["n"] == 1


def test_existing_fixture_without_slots_counts_zero(monkeypatch):
    """既存の焼き（slot の無いスナップショット）は 0 件。較正は従来どおり。"""
    archive, fake = _setup(monkeypatch)
    out = archive.run("20260726")
    assert out["calib_races"] == 1
    doc = _body(fake, "data-bkt", "calibration.json")
    assert doc["slot_info"]["n"] == 0
    assert doc["by_date"]["20260726"]["slot_info"]["n"] == 0
