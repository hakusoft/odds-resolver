"""壊してはいけない約束を機械的に守る（#178）。ネットワーク・AWS 非依存。

日次ループが PR を無人でマージする。レビューの目をすり抜けても、
ここが赤ければマージされない。**このファイルを緩める PR はループがマージしない。**

- 取得元名は公開物に書かない。URL は `ingest/source.py` の BASE にだけ置く
- 取得元への HTTP は `source.fetch` だけが行う（Crawl-Delay を守る唯一の関所）
- Crawl-Delay 60 秒は絶対制約
"""
import pathlib
import re
import subprocess
import sys
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ingest import source  # noqa: E402

SOURCE_FILE = "ingest/source.py"
# 取得元名をこのファイルに書かないため、BASE から実行時に組み立てる
_HOST = urllib.parse.urlparse(source.BASE).hostname
_BRAND = _HOST.split(".")[-3] if _HOST.count(".") >= 2 else _HOST.split(".")[0]

_HTTP = re.compile(r"\b(urllib\.request|urlopen|http\.client|import requests|"
                   r"from requests|httpx|aiohttp)\b")


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                         text=True, check=True).stdout
    return [p for p in out.splitlines() if (ROOT / p).is_file()]


def _text(path: str) -> str | None:
    try:
        return (ROOT / path).read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def test_brand_is_derived():
    assert _BRAND and len(_BRAND) >= 4


def test_source_name_only_in_source_py():
    leaks = []
    for p in _tracked():
        if p == SOURCE_FILE:
            continue
        t = _text(p)
        if t is not None and _BRAND in t.lower():
            leaks.append(p)
    assert leaks == [], f"取得元名が {SOURCE_FILE} の外にある: {leaks}"


def test_http_only_through_source_fetch():
    """取得元に触れる経路を source.fetch 1 本に絞る。

    テストはスタブのために urllib を参照してよい。tools も手元実行だが、
    取得元へのアクセスは同じ関所を通すので例外にしない。
    """
    bad = []
    for p in _tracked():
        if not p.endswith(".py") or p == SOURCE_FILE:
            continue
        if p.startswith("ingest/tests/"):
            continue
        t = _text(p)
        if t is not None and _HTTP.search(t):
            bad.append(p)
    assert bad == [], f"source.fetch 以外で HTTP を使っている: {bad}"


def test_crawl_delay_is_at_least_60():
    assert source.CRAWL_DELAY_SEC >= 60
