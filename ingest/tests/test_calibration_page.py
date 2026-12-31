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
    chart_circles: circles("chart"),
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
