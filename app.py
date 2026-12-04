import argparse
import logging
from collections import Counter
from contextlib import closing
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from string import Template
from urllib.parse import parse_qs, urlsplit

from search import PORRIDGE, ROOT, SENTIMENTS, analyze, build_database, connect, expand_query, retrieve, setting

EXAMPLES = ("혼밥하기 좋은 라멘집", "데이트 분위기 좋은 곳", "푸짐하고 가성비 좋은 식당")


def restaurant_card(result, aspects, cited_reviews, sample_size, ai_enabled):
    topics = "".join(
        f'<li><span>{escape(label)}</span><progress value="{count}" '
        f'max="{result["text_total"]}" aria-label="{escape(label)} 언급 비율"></progress>'
        f'<span>{count / result["text_total"]:.0%} · {count}건</span></li>'
        for label, count in result["topics"]
    )
    evidence = {row["id"]: row for row in [*result["reviews"], *cited_reviews]}
    reviews = "".join(
        f'<blockquote id="R{row["id"]}"><small>[R{row["id"]}] '
        f'{escape(row["visit_date"])}{" · 사진 리뷰" if row["photo"] else ""}</small>'
        f'<p>{escape(row["body"][:450])}{"…" if len(row["body"]) > 450 else ""}</p></blockquote>'
        for row in evidence.values()
    )
    insights = []
    for label, text, ratings in aspects:
        labels = SENTIMENTS if label != "요청과의 적합성" else {
            "positive": "조건 지지", "mixed": "일부 충족", "negative": "조건 반박",
        }
        counts = Counter(ratings.values())
        bars = "".join(f'<span class="{mood}" style="flex:{counts[mood]}"></span>'
                       for mood in labels if counts[mood])
        legend = " · ".join(f'{name} {counts[mood]}건' for mood, name in labels.items())
        links = " ".join(
            f'<a href="#{ref}" title="{labels[mood]}">[{ref}]</a>' for ref, mood in ratings.items()
        )
        insights.append(f'''<section><h3>{escape(label)}</h3>
          <div class="sentiment" aria-hidden="true">{bars}</div><p class="legend">{legend}</p>
          <p>{escape(text)}</p><p class="refs">{links}</p></section>''')
    analysis = (
        f'<p class="note">리뷰 표본 {sample_size}건에서 AI가 각 항목의 근거로 선택한 리뷰만 집계했습니다. '
        '막대는 항목별 의견 구성입니다. 출처 번호를 누르면 리뷰 발췌문이 열립니다.</p>'
        f'<div class="insights">{"".join(insights)}</div>' if insights else
        '<p class="note">AI 분석을 가져오지 못했습니다. 주제별 집계와 리뷰 근거를 확인할 수 있습니다.</p>'
        if ai_enabled else
        '<p class="note">.env에 OpenAI API 키를 입력하면 항목별 분석을 볼 수 있습니다.</p>'
    )
    menus = "".join(
        f'<li><span>{escape(row["name"])}</span><strong>{escape(row["price"])}</strong></li>'
        for row in result["menus"]
    )
    menu_section = f'<h3>수집 메뉴 일부</h3><ul class="menu">{menus}</ul>' if menus else ""
    return f'''<article class="card">
        <div class="rank">검색 결과 1위</div><h2>{escape(result["name"])}</h2>
        <div class="metrics">
          <div><span>전체 리뷰</span><strong>{result["total"]:,}</strong></div>
          <div><span>본문 있는 리뷰</span><strong>{result["text_total"]:,}</strong></div>
          <div><span>사진 리뷰</span><strong>{result["photos"]:,}</strong></div>
        </div>
        <h3>AI 리뷰 분석 · 항목별 의견</h3>{analysis}
        <h3>전체 리뷰의 주제별 언급</h3>
        <ul class="topics">{topics}</ul>
        <p class="note">본문이 있는 전체 리뷰 중 해당 표현을 포함한 비율입니다. 긍정과 부정 표현을 모두 집계하며 한 리뷰가 여러 주제에 포함될 수 있습니다.</p>
        {menu_section}
        <details open><summary>검색 및 분석 근거 리뷰 ({len(evidence)}건)</summary>
          <div class="evidence">{reviews}</div>
        </details>
      </article>'''


def render(query):
    key = setting("OPENAI_API_KEY") if query else ""
    keywords = expand_query(key, query) if key and not PORRIDGE.search(query) else []
    with closing(connect()) as db:
        coverage = db.execute("""
            SELECT COUNT(DISTINCT place_id), COUNT(*), SUM(body <> '') FROM review
        """).fetchone()
        result = retrieve(db, query, keywords) if query else None
    if result:
        aspects, cited, size = analyze(key, query, result) if key else ([], [], 0)
        content = restaurant_card(result, aspects, cited, size, bool(key))
    elif PORRIDGE.search(query):
        content = '<section class="summary"><h2>요청 조건을 확인할 수 있는 식당이 없습니다</h2><p>수집한 리뷰에서 요청하신 죽 메뉴와 조건을 함께 뒷받침하는 근거를 찾지 못했습니다.</p></section>'
    elif query:
        content = '<section class="summary"><h2>관련 리뷰를 찾지 못했습니다</h2><p>메뉴명이나 찾는 상황을 짧게 입력해 보세요.</p></section>'
    else:
        content = '''<section class="summary"><h2>오늘은 어떤 곳을 찾으세요?</h2>
        <p>메뉴나 상황을 검색하면 리뷰 원문과 식당별 언급 주제를 함께 볼 수 있습니다.</p></section>'''

    examples = "".join(
        f'<button name="example" value="{escape(example)}">{escape(example)}</button>'
        for example in EXAMPLES
    )
    return Template((ROOT / "index.html").read_text(encoding="utf-8")).substitute(
        query=escape(query), examples=examples, content=content,
        coverage=f"식당 {coverage[0]}곳 · 리뷰 {coverage[1]:,}건 · 본문 {coverage[2]:,}건",
    )


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path not in {"/", "/analysis", "/analysis.html"}:
            self.send_error(404)
            return
        params = parse_qs(url.query)
        query = params.get("example", params.get("q", [""]))[0].strip()[:200]
        try:
            if url.path == "/":
                payload = render(query).encode("utf-8")
            else:
                payload = (ROOT / "analysis.html").read_bytes()
        except Exception:
            logging.exception("Page render failed")
            self.send_error(500)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main():
    parser = argparse.ArgumentParser(description="신촌 맛집 리뷰 검색 데모")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    build_database()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
