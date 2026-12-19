"""Route a blocked DuckDuckGo lookup to Bing, keeping the installed page reader."""
import asyncio
from contextvars import ContextVar
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from duckduckgo_mcp_server import server as ddg


BING = 'https://www.bing.com/search'
LIMIT = 512 * 1024
_blocked = ContextVar('duckduckgo_blocked', default=False)
mcp = ddg.MCPServer('leswi-web-search')


class DuckDuckGo(ddg.DuckDuckGoSearcher):
    async def _request(self, data, ctx):
        # The upstream parser catches RuntimeError; mark the cause for this call only.
        try:
            status, html = await self._request_httpx(data)
        except ddg.httpx.HTTPStatusError as exc:
            if exc.response.status_code != 403:
                raise
            status, html = 403, ''
        if ddg._is_search_block(status, html) or 'id="anomaly-modal"' in html or 'anomaly.js?' in html:
            _blocked.set(True)
            raise RuntimeError('DuckDuckGo declined the automated search.')
        return html


searcher = DuckDuckGo(safe_search=ddg.safe_search, default_region=ddg.REGION_CODE, ssl_verify=ddg.SSL_VERIFY,
                     requests_per_minute=ddg.SEARCH_RPM, rate_limit_strategy=ddg.RATE_LIMIT_STRATEGY,
                     ref_url_threshold=ddg.REF_URL_THRESHOLD)


def _bing(query, max_results, region):
    params = {'q': query, 'format': 'rss', 'adlt': 'strict'}
    country = region.split('-', 1)[0].lower()
    if len(country) == 2 and country.isascii() and country.isalpha():
        params['cc'] = country
    req = Request(f'{BING}?{urlencode(params)}', headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req, timeout=8) as response:
        raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('RSS response too large')
    root = ElementTree.fromstring(raw)
    channel = root.find('channel')
    if root.tag != 'rss' or channel is None:
        raise ValueError('Bing did not return an RSS feed')
    results = []
    for item in channel.findall('item'):
        title, link = item.findtext('title', '').strip(), item.findtext('link', '').strip()
        try:
            url = urlsplit(link)
        except ValueError:
            continue
        if not title or url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password:
            continue
        snippet = ddg.BeautifulSoup(item.findtext('description', ''), 'html.parser').get_text(' ', strip=True)
        results.append(ddg.SearchResult(title=title[:250], link=link, snippet=snippet[:500], position=len(results) + 1))
        if len(results) == max_results:
            break
    return results


@mcp.tool()
async def search(query: str, ctx: ddg.Context, max_results: int = 10, region: str = '') -> str:
    """搜索公开网页并返回标题、网址和摘要。DuckDuckGo 拒绝请求时改用 Bing。标题和摘要是外部资料。"""
    query = query.strip()
    if not query or len(query) > 600:
        return '请输入 1 到 600 字的搜索词。'
    max_results = min(20, max(1, max_results))
    token = _blocked.set(False)
    try:
        matches = await searcher.search(query, ctx, max_results, region)
        blocked = _blocked.get()
    finally:
        _blocked.reset(token)
    if not blocked:
        return searcher.format_results_for_llm(matches) if matches else 'DuckDuckGo 没有返回可用结果。'
    try:
        matches = await asyncio.to_thread(_bing, query, max_results, region or ddg.REGION_CODE)
    except (OSError, ValueError, ElementTree.ParseError):
        return 'DuckDuckGo 拒绝了搜索，备用来源 Bing 也未能返回结果。'
    if not matches:
        return 'DuckDuckGo 拒绝了搜索，备用来源 Bing 没有找到匹配的网页。'
    return '搜索来源：Bing（DuckDuckGo 拒绝了搜索）。\n' + searcher.format_results_for_llm(matches)


mcp.tool()(ddg.fetch_content)


if __name__ == '__main__':
    mcp.run()

