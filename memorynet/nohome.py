"""Leswi without the home (user 2026-12-08: the user build does not carry the yard; the developer build keeps it).

The user build leaves out the home's files (PARTS, and webui/yard). What the rest of Leswi takes from them comes from here
then: the same names, doing nothing. PRESENT is read from the files themselves, so a missing import is never mistaken
for a build without the home (a broken homescene.py in the developer build still fails loudly)."""
import pathlib

HERE = pathlib.Path(__file__).parent
PARTS = ('home', 'homenet', 'homecall', 'homegather', 'homedesk', 'homefocus', 'homeuser', 'home_wakes', 'homescene',
         'web_yard', 'yard_bodies', 'yard_layout', 'yard_cache', 'yardmotions')
PRESENT = (HERE / 'homescene.py').is_file() and (HERE / 'web_yard.py').is_file()


class HomeMixin:
    """groupchat's home scene: nobody is ever at home, so nothing there is held, moved or woken."""
    def _home_to_desk(self, entries):
        pass

    def _home_recover(self, member, space=None):
        pass

    def _home_yield(self, members, one=False, space=None):
        pass


class YardApp:
    """web's home window: there is none to open."""
    def yard_engine(self):
        return None


def yard_root():
    return None


def home_request(path):
    return False


def request_limit(path):
    return 40 * 1024 * 1024  # (web_yard.request_limit's own default)


def get(handler, app, url, query):
    return False


def post(handler, app, url, query, raw):
    return False


def page(handler, app, name):
    return handler._send(404, {'error': '没有这个文件'})
