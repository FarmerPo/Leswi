"""Opt-in public search and image downloads through fixed HTTPS providers."""
import json
import re
import struct
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .attachments import image_kind
from .tags import outside_code

BING = 'https://www.bing.com/'
REACTIONS = 'https://www.doutula.com/search?'
COMMONS_URL = 'https://commons.wikimedia.org/w/api.php?'
STICKER_LIMIT = 512 * 1024
MOODS = {'开心': 'smiling', '生气': 'angry', '难过': 'sad', '害羞': 'blushing', '疑惑': 'confused', '日常': 'waving'}
AGENT = 'Leswi/1.0 (optional public companion materials)'
FIND_STICKER = outside_code(r'<找表情>([^<\n]*)(?:</找表情>|$)')
REACTION_LINK = re.compile(r'<img\b[^>]*?\ssrc="(https://img\.doutupk\.com/production/uploads/image/[a-zA-Z0-9_/-]+\.(?:gif|png|jpe?g))"')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read(url, limit):
    opener = urllib.request.build_opener(NoRedirect())
    request = urllib.request.Request(url, headers={'User-Agent': AGENT, 'Accept-Encoding': 'identity'})
    with opener.open(request, timeout=3) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('response exceeds limit')
    return raw


def keyword(value):
    value = value.strip()
    if re.fullmatch(r'[\w \-]{2,48}', value) and not re.search(r'\d(?:[ -]*\d){4}', value):
        return value
    return ''


def topics(query):
    query = keyword(query)
    if not query:
        return []
    try:
        url = BING + 'news/search?' + urllib.parse.urlencode({'q': query, 'format': 'rss', 'adlt': 'strict'})
        feed = ET.fromstring(_read(url, 100000))
        return [{'标题': title[:110], '摘要': (item.findtext('description') or '').strip()[:180],
                 '链接': (item.findtext('link') or '').strip()[:500]}
                for item in feed.findall('./channel/item')[:4]
                if (title := (item.findtext('title') or '').strip())]
    except (OSError, ValueError, ET.ParseError):
        return []


def search_endpoint(value):
    if not isinstance(value, str) or len(value) > 300:
        raise ValueError('请输入有效的 SearXNG 地址。')
    value = value.strip().rstrip('/')
    if not value:
        return ''
    url = urllib.parse.urlsplit(value)
    if (not url.hostname or url.username or url.password or url.query or url.fragment
            or not (url.scheme == 'https' or url.scheme == 'http'
                    and url.hostname in ('localhost', '127.0.0.1', '::1'))):
        raise ValueError('SearXNG 请用 HTTPS 地址，本机服务可用 HTTP。')
    return value


def web_results(query, endpoint):
    query = keyword(query)
    if not query:
        return []
    if not endpoint:
        return topics(query)
    try:
        url = endpoint + '/search?' + urllib.parse.urlencode({'q': query, 'format': 'json', 'safesearch': 2})
        data = json.loads(_read(url, 200000))
        found = []
        for item in data.get('results', [])[:8]:
            title, link = item.get('title'), item.get('url')
            if isinstance(title, str) and isinstance(link, str) and link.startswith(('https://', 'http://')):
                found.append({'标题': title[:110], '链接': link[:500], '摘要': str(item.get('content') or '')[:180]})
        return found
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def reaction_image(query):
    """Search a reaction-image site and download only from its image host."""
    query = keyword(query)
    if not query:
        return None
    url = REACTIONS + urllib.parse.urlencode({'keyword': query})
    try:
        page = _read(url, 800000).decode('utf-8', errors='replace')
    except (OSError, ValueError):
        return None
    for picture in dict.fromkeys(REACTION_LINK.findall(page)[:4]):
        try:
            raw = _read(picture, STICKER_LIMIT)
            if raw.startswith((b'GIF87a', b'GIF89a')) and len(raw) >= 14:
                width, height = struct.unpack('<HH', raw[6:10])
                if 0 < width <= 1200 and 0 < height <= 1200 and raw.endswith(b';'):
                    return raw, picture, 'gif'
                continue
            return raw, picture, image_kind(raw)
        except (OSError, ValueError, struct.error):
            continue
    return None


def sticker(mood):
    if mood not in MOODS:
        return None
    request = {'action': 'query', 'format': 'json', 'formatversion': 2, 'generator': 'search',
               'gsrnamespace': 6, 'gsrlimit': 8, 'gsrsearch': f'{MOODS[mood]} emoji filemime:image/png',
               'prop': 'imageinfo', 'iiprop': 'url|mime|size|extmetadata',
               'iiextmetadatafilter': 'LicenseShortName', 'maxlag': 5}
    try:
        result = json.loads(_read(COMMONS_URL + urllib.parse.urlencode(request), 120000))
        for page in result.get('query', {}).get('pages', []):
            image = next(iter(page.get('imageinfo', [])), {})
            license_name = image.get('extmetadata', {}).get('LicenseShortName', {}).get('value', '')
            if license_name not in ('CC0', 'Public domain') or image.get('mime') != 'image/png':
                continue
            if not 0 < image['size'] <= STICKER_LIMIT or not all(0 < image.get(key, 0) <= 512 for key in ('width', 'height')):
                continue
            url = urllib.parse.urlsplit(image['url'])
            if url.scheme != 'https' or url.netloc != 'upload.wikimedia.org' or not url.path.startswith('/wikipedia/commons/'):
                continue
            raw = _read(url.geturl(), STICKER_LIMIT)
            if raw.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR') and len(raw) >= 33:
                width, height = struct.unpack('>II', raw[16:24])
                if 0 < width <= 512 and 0 < height <= 512:
                    return raw, f"https://commons.wikimedia.org/?curid={int(page['pageid'])}", license_name
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None
