"""The window's side of the memory-search weights the light installer leaves out (12-13).

Status, start and cancel for one download held by the program. The window polls this while the small
installer waits for its 610 MB; nothing else in the software is stuck behind it.
"""
import contextlib
import threading

from . import local_model

LOCK = threading.Lock()  # the one download, however many windows ask at once


def job(app):
    with LOCK:
        found = getattr(app, 'embed_download', None)
        if found is None:
            from . import embed_model
            # Always consider the bundled copy as well, even after a repair.
            found = app.embed_download = embed_model.Download(also=(local_model.EMBED_MODEL,))
        return found


def act(app, body):
    def scope():
        if hasattr(app, 'request_space'):
            return app.request_space(body.get('space'))
        return contextlib.nullcontext(getattr(app, 'chat', None))

    doing = str(body.get('do') or 'status')
    # Validate the room first, then keep disk reads on this HTTP worker without holding the chat lock.
    with scope() as room:
        models = getattr(room, 'models', None)
    download = job(app)
    if doing == 'start':
        download.start()
    elif doing == 'cancel':
        download.cancel()
    elif doing != 'status':
        raise ValueError('未知的模型下载操作。')
    state = download.state()
    local_model.refresh_embed_model(models)
    with scope() as current:
        if current is not room:
            return state
        if not state['present']:
            app.embed_settled = False
        elif state['phase'] == 'done' and not getattr(app, 'embed_settled', False):
            app.embed_settled = True
            caretaker = getattr(current, 'caretaker', None)
            if caretaker is not None:
                caretaker.maintain()
    return state
