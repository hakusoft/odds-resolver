"""レースページ（frontend/race.html）のワイドの行列を node で動かす（#211）。

- `wideMatrix`（`<script id="wide-lib">` の純粋な計算）を単独で動かし、
  races/{id}.json の `exotic.wide` から行列を正しく組むかを見る
- ページのスクリプト全体を最小の DOM スタブの上で動かし、節が出る・隠れる・
  単勝のヒートマップを巻き込んで壊れないことを見る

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
    libs = [body for attrs, body in _scripts() if 'id="wide-lib"' in attrs]
    assert len(libs) == 1, "wide-lib のスクリプトが 1 つだけあること"
    return libs[0]


def _node(code: str, env: dict | None = None) -> dict:
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True,
                         timeout=30, env={**(env or {}), "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _matrix(race):
    code = _lib() + f"\nprocess.stdout.write(JSON.stringify(wideMatrix({json.dumps(race)})));"
    return _node(code)


def _horses(n):
    return [{"num": i, "name": f"馬{i}"} for i in range(1, n + 1)]


# --- wideMatrix ---------------------------------------------------------------

def test_shares_are_normalized_inverse_odds():
    race = {"horses": _horses(3),
            "exotic": {"wide": {"1-2": 2.0, "1-3": 4.0, "2-3": 4.0}}}
    m = _matrix(race)
    assert m["nums"] == [1, 2, 3]
    assert m["n"] == 3 and m["expected"] == 3
    # 1/2 : 1/4 : 1/4 → 0.5 : 0.25 : 0.25
    assert m["cells"]["1-2"] == {"odds": 2.0, "share": 0.5}
    assert m["cells"]["1-3"]["share"] == pytest.approx(0.25)
    assert sum(c["share"] for c in m["cells"].values()) == pytest.approx(1.0)
    assert m["maxShare"] == pytest.approx(0.5)


def test_missing_pairs_stay_out_of_denominator():
    """取れていない組は分母に入らない（market_from_odds と同じ考え方）。"""
    race = {"horses": _horses(4),
            "exotic": {"wide": {"1-2": 3.0, "3-4": 3.0}}}
    m = _matrix(race)
    assert m["n"] == 2 and m["expected"] == 6
    assert m["cells"]["1-2"]["share"] == pytest.approx(0.5)
    assert "1-3" not in m["cells"]


def test_reversed_keys_are_normalized_and_counted_once():
    race = {"horses": _horses(3),
            "exotic": {"wide": {"2-1": 2.0, "1-2": 9.9, "3-1": 2.0}}}
    m = _matrix(race)
    assert set(m["cells"]) == {"1-2", "1-3"}
    assert m["cells"]["1-2"]["odds"] == 2.0          # 先に来た方を採る
    assert m["cells"]["1-2"]["share"] == pytest.approx(0.5)


def test_bad_entries_are_dropped():
    race = {"horses": _horses(3),
            "exotic": {"wide": {"1-2": 2.0, "1-1": 3.0, "1-2-3": 5.0,
                                "x-2": 4.0, "2-3": 0, "1-3": None,
                                "1-9": 4.0}}}            # 9 番は出走表に無い
    m = _matrix(race)
    assert list(m["cells"]) == ["1-2"]
    assert m["cells"]["1-2"]["share"] == pytest.approx(1.0)


def test_without_horses_numbers_come_from_keys():
    race = {"horses": [], "exotic": {"wide": {"2-5": 4.0, "5-7": 4.0}}}
    m = _matrix(race)
    assert m["nums"] == [2, 5, 7] and m["expected"] == 3


@pytest.mark.parametrize("race", [
    {"horses": _horses(3)},
    {"horses": _horses(3), "exotic": {}},
    {"horses": _horses(3), "exotic": {"umatan": {"1-2": 5.0}}},
    {"horses": _horses(3), "exotic": {"wide": {}}},
    {"horses": _horses(3), "exotic": {"wide": {"1-2": 0}}},
])
def test_no_wide_returns_null(race):
    assert _matrix(race) is None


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
const HIDDEN_AT_START = new Set(["wide-section", "surge-legend"]);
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
if (process.env.BREAK_WIDE) {
  // 描画の途中で落ちるワイドの節（壊れたときに単勝側を巻き込まないかを見る）
  byId["wide-chart"] = new El("div");
  byId["wide-chart"].appendChild = () => { throw new Error("boom"); };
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
  const sec = document.getElementById("wide-section");
  const chart = document.getElementById("wide-chart");
  const rects = chart.all("rect");
  process.stdout.write(JSON.stringify({
    meta: document.getElementById("race-meta").textContent,
    heat_rects: document.getElementById("chart").all("rect").length,
    wide_hidden: sec.hidden,
    wide_rects: rects.length,
    wide_filled: rects.filter(r => r.attrs.fill && r.attrs.fill !== "none").length,
    wide_dashed: rects.filter(r => r.attrs["stroke-dasharray"]).length,
    wide_texts: chart.all("text").map(t => t._text),
    wide_sub: document.getElementById("wide-sub").textContent,
  }));
}, 50);
"""


def _page(race, **env):
    code = HARNESS + "\n".join(body for _, body in _scripts()) + REPORT
    return _node(code, env={"RACE": json.dumps(race), **env})


def _race(**extra):
    race = {
        "race_id": "20261230-oi-09", "name": "テスト", "venue": "大井",
        "race_no": 9, "post_time": "15:45", "surface": "ダ", "distance": 1200,
        "horses": _horses(4),
        "snapshots": [
            {"time": "15:30", "slot": "T-15", "odds": [2.0, 4.0, 8.0, 16.0]},
            {"time": "15:44", "slot": "F", "odds": [2.2, 3.8, 8.0, 15.0]},
        ],
    }
    race.update(extra)
    return race


def test_page_draws_wide_matrix():
    race = _race(exotic={"wide": {"1-2": 1.5, "1-3": 2.4, "1-4": 5.1,
                                  "2-3": 4.0, "2-4": 123.4}})   # 3-4 は欠け
    out = _page(race)
    assert out["meta"].startswith("大井 9R")
    assert out["heat_rects"] == 4 * 2                    # 単勝のヒートマップは無傷
    assert out["wide_hidden"] is False
    assert out["wide_rects"] == 6                        # 4C2 の上三角
    assert out["wide_filled"] == 5
    assert out["wide_dashed"] == 1
    assert "1.5" in out["wide_texts"] and "123" in out["wide_texts"]
    assert "取れた組 5 / 6" in out["wide_sub"] and "4 頭" in out["wide_sub"]


def test_page_hides_wide_without_data():
    out = _page(_race())
    assert out["heat_rects"] == 4 * 2
    assert out["wide_hidden"] is True
    assert out["wide_rects"] == 0


def test_page_keeps_heatmap_when_wide_is_broken():
    """ワイドの節が壊れても単勝のヒートマップと見出しは残り、節は隠れる。"""
    race = _race(exotic={"wide": {"1-2": 2.0}})
    out = _page(race, BREAK_WIDE="1")
    assert out["heat_rects"] == 4 * 2
    assert out["wide_hidden"] is True
    assert out["meta"].startswith("大井 9R")
