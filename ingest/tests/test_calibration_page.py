"""較正ページ（frontend/calibration.html）のスクリプトを node で動かす（#209）。

DOM は最小限のスタブで置き換え、fetch は与えた calibration.json を返す。
ネットワーク・AWS・ブラウザ非依存。node が無い環境では skip する。
"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend" / "calibration.html"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node が無い")

# 最小の DOM スタブ。要素は id で引け、子・属性・textContent を持つ。
# 最後に、テストが見たい要素を JSON で標準出力へ書く。
HARNESS = r"""
const DOC = JSON.parse(process.env.CALIB_DOC);
class El {
  constructor(tag) {
    this.tag = tag; this.children = []; this.attrs = {}; this.style = {};
    this.hidden = false; this.className = ""; this._text = "";
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join("|"); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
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
const HIDDEN_AT_START = new Set(["axes-section", "slot-section", "banei-section",
                                 "place-section", "monthly-section",
                                 "legend", "table"]);
globalThis.document = {
  documentElement: { dataset: {} },
  getElementById(id) {
    if (!byId[id]) { byId[id] = new El("div"); byId[id].hidden = HIDDEN_AT_START.has(id); }
    return byId[id];
  },
  createElement: tag => new El(tag),
  createElementNS: (_, tag) => new El(tag),
};
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.matchMedia = () => ({ matches: false });
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "#000" });
globalThis.innerWidth = 1200;
globalThis.fetch = async () => ({ ok: true, json: async () => DOC });

__PAGE_SCRIPT__

setTimeout(() => {
  const rows = id => document.getElementById(id).all("tr")
    .map(tr => tr.children.map(td => td.textContent));
  const circles = id => document.getElementById(id).all("circle")
    .map(c => ({ opacity: c.attrs["fill-opacity"] }));
  process.stdout.write(JSON.stringify({
    banei_hidden: document.getElementById("banei-section").hidden,
    banei_rows: rows("banei-table"),
    banei_circles: circles("banei-chart"),
    banei_note: document.getElementById("banei-note").textContent,
    table_rows: rows("table"),
    place_hidden: document.getElementById("place-section").hidden,
    place_rows: rows("place-table"),
    place_note: document.getElementById("place-note").textContent,
    chart_circles: circles("chart"),
    monthly_hidden: document.getElementById("monthly-section").hidden,
    monthly_rows: rows("monthly-table"),
    monthly_note: document.getElementById("monthly-note").textContent,
  }));
}, 50);
"""


def _bins(rows):
    """(n, mean_support, win_rate) の並びを _finalize_bins と同じ形にする。"""
    edges = [0.0, 0.05, 0.10, 0.15, 0.20, 0.30, 0.50, 1.0]
    out = []
    for i, (n, ms, wr) in enumerate(rows):
        out.append({"lo": edges[i], "hi": edges[i + 1], "n": n,
                    "mean_support": ms if n else None,
                    "win_rate": wr if n else None,
                    "payback": 0.777 if n else None,
                    "wins": round((wr or 0) * n)})
    return out


FLAT = _bins([(800, 0.025, 0.020), (190, 0.07, 0.06), (380, 0.12, 0.118),
              (610, 0.17, 0.178), (1350, 0.25, 0.259), (2230, 0.39, 0.39),
              (1120, 0.66, 0.662)])
BANEI = _bins([(300, 0.03, 0.021), (120, 0.075, 0.083), (60, 0.125, 0.15),
               (40, 0.175, 0.20), (35, 0.24, 0.2571), (25, 0.38, 0.40),
               (9, 0.58, 0.5556)])


def _run(doc: dict) -> dict:
    html = PAGE.read_text(encoding="utf-8")
    script = re.findall(r"<script>(.*?)</script>", html, re.S)[-1]
    js = HARNESS.replace("__PAGE_SCRIPT__", script)
    proc = subprocess.run([NODE, "-e", js], capture_output=True, text=True,
                          env={"CALIB_DOC": json.dumps(doc), "PATH": ""},
                          timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _doc(**extra):
    doc = {"total": FLAT, "n_days": 157, "n_races": 5887}
    doc.update(extra)
    return doc


def test_banei_section_shows_bins_with_n():
    out = _run(_doc(banei={"total": BANEI, "surged": BANEI, "calm": BANEI,
                           "since": "20260815", "n_races": 1500}))
    assert out["banei_hidden"] is False
    body = out["banei_rows"][1:]
    assert len(body) == 7
    assert [r[1] for r in body] == ["300", "120", "60", "40", "35", "25", "9"]
    # 予想勝率・実勝率・差（平地の表と同じ並び）
    assert body[0][2:] == ["3.0%", "2.1%", "-0.9pt"]
    assert "2026-08-15 以降" in out["banei_note"]
    assert "1500 レース" in out["banei_note"]
    assert "589 頭" in out["banei_note"]
    assert len(out["banei_circles"]) == 7


def test_banei_section_has_no_payback():
    """回収率は出さない（#173 は未決。平地の較正の表と揃える）。"""
    out = _run(_doc(banei={"total": BANEI, "since": "20260815", "n_races": 1500}))
    header = out["banei_rows"][0]
    assert header == ["支持率帯", "頭数", "予想勝率", "実勝率", "差"]
    cells = " ".join(c for r in out["banei_rows"] for c in r)
    assert "77" not in cells and "回収" not in cells
    assert "回収" not in out["banei_note"]


def test_banei_thin_bins_are_marked():
    out = _run(_doc(banei={"total": BANEI, "since": "20260815", "n_races": 1500}))
    body = out["banei_rows"][1:]
    marked = [r[0] for r in body if r[0].endswith("※")]
    assert marked == ["50–100% ※"]
    assert "※ = 頭数 20 未満" in out["banei_note"]
    opac = [c["opacity"] for c in out["banei_circles"]]
    assert opac == ["0.85"] * 6 + ["0.35"]


@pytest.mark.parametrize("banei", [
    None,
    {"total": _bins([(0, None, None)] * 7), "since": None, "n_races": 0},
    {"since": "20260815"},
])
def test_banei_section_hidden_without_data(banei):
    doc = _doc() if banei is None else _doc(banei=banei)
    out = _run(doc)
    assert out["banei_hidden"] is True
    assert out["banei_rows"] == []
    assert out["banei_circles"] == []


def test_flat_table_unchanged_and_not_mixed_with_banei():
    """平地の表・図は total だけで描き、ばんえいの数字を混ぜない。"""
    out = _run(_doc(banei={"total": BANEI, "since": "20260815", "n_races": 1500}))
    body = out["table_rows"][1:]
    assert [r[1] for r in body] == ["800", "190", "380", "610", "1350", "2230", "1120"]
    # 平地の表には ※ を付けない（従来どおり）
    assert not any(r[0].endswith("※") for r in body)
    assert len(out["chart_circles"]) == 7


def _place_bins(rows):
    """(n, mean_support, place_rate) の並びを _finalize_place と同じ形にする。"""
    edges = [0.0, 0.05, 0.10, 0.15, 0.20, 0.30, 0.50, 1.0]
    out = []
    for i, (n, ms, pr) in enumerate(rows):
        out.append({"lo": edges[i], "hi": edges[i + 1], "n": n,
                    "mean_support": ms if n else None,
                    "place_rate": pr if n else None,
                    "payback": 0.777 if n else None,
                    "hits": round((pr or 0) * n)})
    return out


PLACE = _place_bins([(700, 0.026, 0.081), (180, 0.072, 0.2333), (350, 0.123, 0.36),
                     (560, 0.172, 0.4821), (1200, 0.251, 0.6125), (2000, 0.391, 0.795),
                     (15, 0.61, 0.9333)])


def test_place_section_shows_bins_with_n():
    out = _run(_doc(place={"total": PLACE, "surged": PLACE, "calm": PLACE,
                           "since": "20260802"}))
    assert out["place_hidden"] is False
    body = out["place_rows"][1:]
    assert [r[1] for r in body] == ["700", "180", "350", "560", "1200", "2000", "15"]
    # 予想勝率（単勝の平均支持率）と 3 着内率
    assert body[0][2:] == ["2.6%", "8.1%"]
    assert body[4][2:] == ["25.1%", "61.3%"]
    assert "2026-08-02 以降" in out["place_note"]
    assert "5005 頭" in out["place_note"]


def test_place_section_has_no_payback_and_no_diff():
    """回収率は出さない（#173 は未決）。3 着内率と単勝支持率の差も出さない。"""
    out = _run(_doc(place={"total": PLACE, "since": "20260802"}))
    header = out["place_rows"][0]
    assert header == ["支持率帯", "頭数", "予想勝率", "3着内率"]
    cells = " ".join(c for r in out["place_rows"] for c in r)
    assert "77" not in cells and "回収" not in cells and "pt" not in cells
    assert "回収" not in out["place_note"]


def test_place_thin_bins_are_marked():
    out = _run(_doc(place={"total": PLACE, "since": "20260802"}))
    marked = [r[0] for r in out["place_rows"][1:] if r[0].endswith("※")]
    assert marked == ["50–100% ※"]
    assert "※ = 頭数 20 未満" in out["place_note"]


@pytest.mark.parametrize("place", [
    None,
    {"total": _place_bins([(0, None, None)] * 7), "since": None},
    {"since": "20260802"},
])
def test_place_section_hidden_without_data(place):
    doc = _doc() if place is None else _doc(place=place)
    out = _run(doc)
    assert out["place_hidden"] is True
    assert out["place_rows"] == []


def test_flat_table_not_mixed_with_place():
    """平地の較正の表は total だけで描き、複勝の数字を混ぜない。"""
    out = _run(_doc(place={"total": PLACE, "since": "20260802"}))
    body = out["table_rows"][1:]
    assert [r[1] for r in body] == ["800", "190", "380", "610", "1350", "2230", "1120"]
    assert body[0][3] == "2.0%"


# --- 月ごとの較正（#221） ---

def _raw(rows):
    """by_date の日別の集計（archive の _empty_bins と同じ形）を作る。

    rows は帯ごとの (n, sum_support, wins)。payback は回収率が漏れないかを
    見るため、目立つ値を入れておく。
    """
    return [{"n": n, "sum_support": s, "wins": w, "payback": 12.345}
            for n, s, w in rows]


ZERO7 = [(0, 0.0, 0)] * 7


def _by_date():
    # 2026-12 に 2 日、2027-01 に 1 日。帯 0 と帯 5 だけに頭数を入れる
    d1 = _raw([(100, 2.5, 3)] + ZERO7[1:5] + [(50, 20.0, 21)] + ZERO7[6:])
    d2 = _raw([(60, 1.5, 0)] + ZERO7[1:5] + [(40, 16.0, 15)] + ZERO7[6:])
    d3 = _raw([(10, 0.3, 1)] + ZERO7[1:5] + [(30, 12.0, 12)] + ZERO7[6:])
    return {
        "20261230": {"races": 30, "banei_races": 0, "sets": {"total": d1}},
        "20261231": {"races": 25, "banei_races": 0, "sets": {"total": d2}},
        "20270101": {"races": 12, "banei_races": 0, "sets": {"total": d3}},
    }


def test_monthly_section_groups_days_by_month():
    out = _run(_doc(by_date=_by_date()))
    assert out["monthly_hidden"] is False
    head, *rows = out["monthly_rows"]
    assert head[:3] == ["月", "日数", "レース"]
    assert head[3] == "0–5%" and head[-1] == "50–100%"
    assert [r[0] for r in rows] == ["2026-12", "2027-01", "全期間"]
    dec, jan, _ = rows
    assert dec[1:3] == ["2", "55"]
    # 帯 0: 勝ち 3/160 − 支持率 4.0/160 = -0.625pt
    assert dec[3] == "-0.6pt (160)"
    # 帯 5: 36/90 − 36/90 = 0
    assert dec[8] == "+0.0pt (90)"
    # 頭数の無い帯は —
    assert dec[4] == "—"
    assert jan[1:3] == ["1", "12"]
    # 帯 0 は n=10 < 20 なので ※
    assert jan[3] == "+7.0pt (10) ※"


def test_monthly_total_row_matches_sum_of_days():
    out = _run(_doc(by_date=_by_date()))
    total = out["monthly_rows"][-1]
    assert total[0] == "全期間"
    assert total[1:3] == ["3", "67"]
    # 帯 0: 4/170 − 4.3/170 = -0.176pt
    assert total[3] == "-0.2pt (170)"
    # 帯 5: 48/120 − 48/120
    assert total[8] == "+0.0pt (120)"


def test_monthly_thin_cells_are_noted():
    out = _run(_doc(by_date=_by_date()))
    assert "※" in out["monthly_note"]
    assert "20" in out["monthly_note"]


def test_monthly_section_has_no_payback():
    out = _run(_doc(by_date=_by_date()))
    text = json.dumps(out["monthly_rows"], ensure_ascii=False)
    assert "回収" not in text
    assert "12.3" not in text and "1234" not in text


@pytest.mark.parametrize("by_date", [None, {}, {"20270101": {"races": 0, "sets": {"total": _raw(ZERO7)}}}])
def test_monthly_section_hidden_without_data(by_date):
    doc = _doc() if by_date is None else _doc(by_date=by_date)
    out = _run(doc)
    assert out["monthly_hidden"] is True
    assert out["monthly_rows"] == []


def test_monthly_counts_old_format_days():
    by_date = _by_date()
    # sets を持たない古い形式の日（bins だけ）も同じに数える
    by_date["20261229"] = {"races": 5,
                           "bins": _raw([(40, 1.0, 2)] + ZERO7[1:])}
    out = _run(_doc(by_date=by_date))
    dec = out["monthly_rows"][1]
    assert dec[0] == "2026-12"
    assert dec[1:3] == ["3", "60"]
    # 帯 0: 5/200 − 5.0/200 = 0
    assert dec[3] == "+0.0pt (200)"


def test_flat_table_not_mixed_with_monthly():
    plain = _run(_doc())["table_rows"]
    with_monthly = _run(_doc(by_date=_by_date()))["table_rows"]
    assert plain == with_monthly
