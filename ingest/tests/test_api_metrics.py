"""API の指標計算（ネットワーク非依存の純粋部分）。"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))


def test_metrics_shape(monkeypatch):
    # _latest_metrics は DynamoDB を叩くので、_query をスタブして計算部分だけ検証
    monkeypatch.setenv("TABLE_NAME", "dummy")
    import importlib
    from ingest import api
    importlib.reload(api)

    monkeypatch.setattr(api, "_query", lambda *a, **k: [
        {"odds": [2.0, 4.0, 8.0, 8.0]}  # 支持率 0.5/0.25/0.125/0.125
    ])
    top1, ent = api._latest_metrics("x")
    assert abs(top1 - 0.5) < 1e-6
    assert 0 < ent < 1  # 正規化エントロピー


def test_race_orders_snapshots_by_time_not_string(monkeypatch):
    # #195: TTL 内に残る旧形式 "TS#9:55" と新形式 "TS#09:55" のどちらでも、
    # 10:00 前の 1 枚が末尾に回らないこと（較正は snapshots[-1] を使う）
    monkeypatch.setenv("TABLE_NAME", "dummy")
    import importlib
    from ingest import api
    importlib.reload(api)

    horses = [{"num": 1, "name": "a"}, {"num": 2, "name": "b"}]

    def snap(sk, time, slot, odds):
        return {"pk": "RACE#r", "sk": sk, "time": time, "slot": slot,
                "horses": horses, "odds": odds}

    race_items = [
        snap("TS#10:30", "10:30", "T-10", [2.0, 3.0]),
        snap("TS#10:41", "10:41", "F", [2.1, 2.9]),
        snap("TS#9:55", "9:55", "T-45", [None, None]),     # 旧形式
        snap("TS#09:50", "9:50", "T-50", [None, None]),    # 新形式
        {"pk": "RACE#r", "sk": "RESULT", "finish": [{"pos": 1, "num": 1}]},
    ]
    day_items = [{"race_id": "20261226-mz-01", "name": "n", "venue": "v",
                  "race_no": 1, "post_time": "10:40"}]

    def fake_query(pk, *a, **k):
        return day_items if pk.startswith("DAY#") else race_items

    monkeypatch.setattr(api, "_query", fake_query)
    out = api._race("20261226-mz-01")
    assert [s["slot"] for s in out["snapshots"]] == ["T-50", "T-45", "T-10", "F"]
    assert out["snapshots"][-1]["odds"] == [2.1, 2.9]


def test_ts_order_numeric():
    from ingest import api
    keys = ["TS#10:41", "TS#9:55", "TS#09:50", "TS#0:05", "TS#23:59"]
    assert sorted(keys, key=api._ts_order) == [
        "TS#0:05", "TS#09:50", "TS#9:55", "TS#10:41", "TS#23:59"]
