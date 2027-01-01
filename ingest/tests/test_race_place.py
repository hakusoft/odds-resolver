"""レースページ（frontend/race.html）の単勝と複勝の並びを node で動かす（#217）。

- `placeCompare`（`<script id="place-lib">` の純粋な計算）を単独で動かし、
  races/{id}.json の `snapshots[].place` から同じ時点の単勝・複勝を正しく組むかを見る
- ページのスクリプト全体を最小の DOM スタブの上で動かし、節が出る・隠れる・
  単勝のヒートマップとワイドの節を巻き込んで壊れないことを見る

ネットワーク・AWS・ブラウザ非依存。node が無い環境では skip する。
"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend" / "race.html"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node が無い")


def _scripts():
    html = PAGE.read_text(encoding="utf-8")
    return re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S)


def _lib():
    libs = [body for attrs, body in _scripts() if 'id="place-lib"' in attrs]
    assert len(libs) == 1, "place-lib のスクリプトが 1 つだけあること"
    return libs[0]


def _node(code: str, env: dict | None = None) -> dict:
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True,
                         timeout=30, env={**(env or {}), "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _compare(race):
    code = _lib() + f"\nprocess.stdout.write(JSON.stringify(placeCompare({json.dumps(race)})));"
    return _node(code)


def _horses(n):
    return [{"num": i, "name": f"馬{i}"} for i in range(1, n + 1)]


def _p(lo, hi):
    return {"lo": lo, "hi": hi}


# --- placeCompare -------------------------------------------------------------

def test_uses_last_snapshot_with_place_and_its_own_win_odds():
    """複勝を持つ最後のスナップショットを選び、単勝も同じスナップショットから取る。"""
    race = {"horses": _horses(3), "snapshots": [
        {"time": "15:00", "slot": "T-45", "odds": [9.0, 9.0, 9.0],
         "place": [_p(9.0, 9.9), _p(9.0, 9.9), _p(9.0, 9.9)]},
        {"time": "15:30", "slot": "T-15", "odds": [2.0, 4.0, 4.0],
         "place": [_p(1.0, 1.2), _p(2.0, 2.5), _p(2.0, 3.0)]},
        {"time": "15:44", "slot": "F", "odds": [1.5, 6.0, 6.0]},   # 複勝なし
    ]}
    c = _compare(race)
    assert c["time"] == "15:30" and c["slot"] == "T-15"
    assert c["nPlace"] == 3 and c["nHorses"] == 3
    r1, r2, r3 = c["rows"]
    # 単勝 1/2 : 1/4 : 1/4 → 0.5 : 0.25 : 0.25（F の 1.5 倍は使わない）
    assert r1["winOdds"] == 2.0
    assert r1["winShare"] == pytest.approx(0.5)
    assert r2["winShare"] == pytest.approx(0.25)
    # 複勝 1/1 : 1/2 : 1/2 → 0.5 : 0.25 : 0.25（下限で計算・上限は表示用）
    assert r1["placeShare"] == pytest.approx(0.5)
    assert r3["placeShare"] == pytest.approx(0.25)
    assert (r3["placeLo"], r3["placeHi"]) == (2.0, 3.0)
    assert sum(r["placeShare"] for r in c["rows"]) == pytest.approx(1.0)
    assert c["maxShare"] == pytest.approx(0.5)
    assert [r["num"] for r in c["rows"]] == [1, 2, 3]


def test_missing_place_stays_out_of_denominator():
    """複勝が取れていない馬（取消・未発売）は分母に入らず、頭数にも数えない。"""
    race = {"horses": _horses(3), "snapshots": [
        {"time": "15:30", "odds": [2.0, None, 4.0],
         "place": [_p(1.5, 2.0), None, _p(1.5, 2.0)]},
    ]}
    c = _compare(race)
    assert c["nPlace"] == 2 and c["nHorses"] == 3
    assert c["slot"] is None
    r1, r2, r3 = c["rows"]
    assert r1["placeShare"] == pytest.approx(0.5)
    assert r2["placeShare"] is None and r2["placeLo"] is None
    assert r2["winShare"] is None and r2["winOdds"] is None
    assert r1["winShare"] == pytest.approx(2 / 3)


def test_bad_place_entries_are_dropped():
    race = {"horses": _horses(4), "snapshots": [
        {"time": "15:30", "odds": [2.0, 3.0, 4.0, 5.0],
         "place": [_p(2.0, 3.0), _p(0, 0), {"lo": None, "hi": 2.0}, _p("x", 2)]},
    ]}
    c = _compare(race)
    assert c["nPlace"] == 1
    assert c["rows"][0]["placeShare"] == pytest.approx(1.0)
    assert all(r["placeShare"] is None for r in c["rows"][1:])


def test_snapshot_with_only_empty_place_is_skipped():
    """place があっても全部空のスナップショットは選ばない（前の有効な方を使う）。"""
    race = {"horses": _horses(2), "snapshots": [
        {"time": "15:20", "odds": [2.0, 2.0], "place": [_p(1.1, 1.3), _p(1.2, 1.5)]},
        {"time": "15:30", "odds": [3.0, 1.5], "place": [None, None]},
    ]}
    c = _compare(race)
    assert c["time"] == "15:20"
    assert c["rows"][0]["winShare"] == pytest.approx(0.5)


@pytest.mark.parametrize("race", [
    {"horses": _horses(3), "snapshots": []},
    {"horses": _horses(3), "snapshots": [{"time": "15:30", "odds": [2.0, 3.0, 4.0]}]},
    {"horses": _horses(2), "snapshots": [{"time": "15:30", "odds": [2.0, 3.0],
                                          "place": [None, None]}]},
    {"horses": [], "snapshots": [{"time": "15:30", "odds": [],
                                  "place": [_p(1.1, 1.2)]}]},
    {"horses": _horses(2)},
])
def test_no_place_returns_null(race):
    assert _compare(race) is None


# --- ページ全体 -----------------------------------------------------------------

HARNESS = r"""
const RACE = JSON.parse(process.env.RACE);
class El {
  constructor(tag) {
    this.tag = tag; this.children = []; this.attrs = {}; this.style = {};
    this.hidden = false; this.className = ""; this._text = "";
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join("|"); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(c) { this.children.push(c); return c; }
  append(...cs) { this.children.push(...cs); }
  replaceChildren() { this.children = []; }
  addEventListener() {}
  getBoundingClientRect() { return { x: 0, y: 0 }; }
  all(tag) {
    const out = [];
    for (const c of this.children) {
      if (c.tag === tag) out.push(c);
      out.push(...c.all(tag));
    }
    return out;
  }
}
const byId = {};
const HIDDEN_AT_START = new Set(["place-section", "wide-section", "surge-legend"]);
const q = {};
globalThis.document = {
  documentElement: { dataset: {} },
  title: "",
  getElementById(id) {
    if (!byId[id]) { byId[id] = new El("div"); byId[id].hidden = HIDDEN_AT_START.has(id); }
    return byId[id];
  },
  querySelector(sel) { return q[sel] || (q[sel] = new El("div")); },
  createElement: tag => new El(tag),
  createElementNS: (_, tag) => new El(tag),
};
if (process.env.BREAK_PLACE) {
  // 描画の途中で落ちる複勝の節（壊れたときに他の節を巻き込まないかを見る）
  byId["place-chart"] = new El("div");
  byId["place-chart"].appendChild = () => { throw new Error("boom"); };
}
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.matchMedia = () => ({ matches: false });
globalThis.innerWidth = 1000;
globalThis.location = { search: "?id=" + RACE.race_id + "&now=2099-01-01T00:00:00" };
globalThis.fetch = async () => ({
  ok: true,
  headers: { get: () => "application/json" },
  json: async () => RACE,
});
"""

REPORT = r"""
setTimeout(() => {
  const chart = document.getElementById("place-chart");
  const rects = chart.all("rect");
  process.stdout.write(JSON.stringify({
    meta: document.getElementById("race-meta").textContent,
    heat_rects: document.getElementById("chart").all("rect").length,
    place_hidden: document.getElementById("place-section").hidden,
    place_rects: rects.length,
    place_fills: [...new Set(rects.map(r => r.attrs.fill))].length,
    place_texts: chart.all("text").map(t => t._text),
    place_sub: document.getElementById("place-sub").textContent,
    wide_hidden: document.getElementById("wide-section").hidden,
  }));
}, 50);
"""


def _page(race, **env):
    code = HARNESS + "\n".join(body for _, body in _scripts()) + REPORT
    return _node(code, env={"RACE": json.dumps(race), **env})


def _race(with_place=True, **extra):
    place = [_p(1.1, 1.4), _p(1.5, 2.1), _p(2.4, 3.8), None]
    race = {
        "race_id": "20261231-oi-09", "name": "テスト", "venue": "大井",
        "race_no": 9, "post_time": "15:45", "surface": "ダ", "distance": 1200,
        "horses": _horses(4),
        "snapshots": [
            {"time": "15:30", "slot": "T-15", "odds": [2.0, 4.0, 8.0, 16.0],
             **({"place": place} if with_place else {})},
            {"time": "15:44", "slot": "F", "odds": [2.2, 3.8, 8.0, 15.0]},
        ],
    }
    race.update(extra)
    return race


def test_page_draws_place_section():
    out = _page(_race(exotic={"wide": {"1-2": 1.5}}))
    assert out["meta"].startswith("大井 9R")
    assert out["heat_rects"] == 4 * 2                    # 単勝のヒートマップは無傷
    assert out["place_hidden"] is False
    assert out["place_rects"] == 4 + 3                   # 単勝 4 本 + 複勝 3 本（4 番は複勝なし）
    assert out["place_fills"] == 2                       # 単勝と複勝で色が違う
    assert "4 馬4" in out["place_texts"] and "—" in out["place_texts"]
    assert "15:30（T-15）" in out["place_sub"]
    assert "3 / 4 頭" in out["place_sub"]
    assert "歪みを意味しない" in out["place_sub"]
    assert out["wide_hidden"] is False                   # ワイドの節も出る


def test_page_hides_place_without_data():
    out = _page(_race(with_place=False))
    assert out["heat_rects"] == 4 * 2
    assert out["place_hidden"] is True
    assert out["place_rects"] == 0


def test_page_keeps_other_sections_when_place_is_broken():
    """複勝の節が壊れても単勝のヒートマップとワイドの節は残り、複勝の節は隠れる。"""
    out = _page(_race(exotic={"wide": {"1-2": 2.0}}), BREAK_PLACE="1")
    assert out["heat_rects"] == 4 * 2
    assert out["place_hidden"] is True
    assert out["wide_hidden"] is False
    assert out["meta"].startswith("大井 9R")
