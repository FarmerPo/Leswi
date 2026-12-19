"""The memory-search weights the light installer leaves out (12-13): fetch, resume, verify, retry, and the window's
three actions. The pinned file is 610 MB, so every test here wears a small stand-in for its size and digest."""
import contextlib
import hashlib
import http.server
import pathlib
import queue
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from unittest import mock

from memorynet import caretaker, embed_model, local_model, web, web_inventory, web_model

BODY = b'0123456789abcdef'
DIGEST = hashlib.sha256(BODY).hexdigest()


class Source:
    """One download server: the same bytes served with or without ranges, or a status that fails."""

    def __init__(self, body=BODY, ranges=True, status=200):
        self.body, self.ranges, self.status = body, ranges, status
        self.hits, self.asked = 0, []

    def handler(self):
        source = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                source.hits += 1
                start = 0
                header = self.headers.get('Range')
                if header and source.ranges:
                    source.asked.append(header)
                    start = int(header.split('=')[1].split('-')[0])
                    self.send_response(206)
                    self.send_header('Content-Range', f'bytes {start}-{len(source.body) - 1}/{len(source.body)}')
                else:
                    self.send_response(source.status)
                part = source.body[start:]
                self.send_header('Content-Length', str(len(part)))
                self.end_headers()
                self.wfile.write(part)

            def log_message(self, *args):
                pass

        return Handler


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.folder = pathlib.Path(tempfile.mkdtemp(prefix='leswi-embed-'))
        self.servers = []
        patches = [mock.patch.object(embed_model, 'BYTES', len(BODY)),
                   mock.patch.object(embed_model, 'SHA256', DIGEST),
                   mock.patch.object(embed_model.Download, 'WAIT', (0.0, 0.0, 0.0)),
                   mock.patch.object(embed_model.Download, 'CHUNK', 5)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()

    def serve(self, source):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), source.handler())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        return f'http://127.0.0.1:{server.server_port}/model.gguf'

    def downloaded(self, *urls):
        target = self.folder / 'model.gguf'
        job = embed_model.Download(urls=urls, path=target, timeout=5)
        job.start()
        end = time.time() + 20
        while job.state()['phase'] == 'working' and time.time() < end:
            time.sleep(0.02)
        return job, job.state(), target

    def test_a_good_file_lands_and_can_be_used_again(self):
        source = Source()
        job, state, target = self.downloaded(self.serve(source))
        self.assertEqual(state['phase'], 'done', state)
        self.assertEqual(state['percent'], 100)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertFalse((self.folder / 'model.gguf.part').exists())
        self.assertTrue(state['present'])
        with mock.patch.object(embed_model, 'target', return_value=target):
            self.assertTrue(embed_model.present())  # the same size as the pinned one: no second download
            self.assertEqual(embed_model.Download(urls=(), path=target).start()['phase'], 'done')

    def test_a_same_size_corruption_can_be_repaired_twice_in_one_window(self):
        target = self.folder / 'model.gguf'
        source = Source()
        job = embed_model.Download(urls=(self.serve(source),), path=target, timeout=5)
        for index in (1, 2):
            target.write_bytes(BODY[::-1])
            self.assertTrue(job.needs_check())
            self.assertFalse(job.state()['present'])
            self.assertEqual(job.state()['phase'], 'idle')
            job.start()
            job.thread.join(10)
            self.assertEqual(job.state()['phase'], 'done')
            self.assertEqual(target.read_bytes(), BODY)
            self.assertFalse(job.needs_check())
            self.assertEqual(source.hits, index)

    def test_a_changed_destination_after_rename_is_not_success(self):
        target = self.folder / 'model.gguf'
        original = embed_model.os.replace

        def changed(part, final):
            original(part, final)
            if final == target:
                target.write_bytes(BODY[::-1])

        with mock.patch.object(embed_model.os, 'replace', side_effect=changed):
            _, state, _ = self.downloaded(self.serve(Source()))
        self.assertEqual(state['phase'], 'failed')
        self.assertFalse(state['present'])

    def test_other_bytes_are_thrown_away_and_never_kept(self):
        source = Source(body=b'fedcba9876543210')
        job, state, target = self.downloaded(self.serve(source))
        self.assertEqual(state['phase'], 'failed')
        self.assertIn('校验值', state['error'])
        self.assertFalse(target.exists())
        self.assertFalse((self.folder / 'model.gguf.part').exists())

    def test_a_broken_address_falls_over_to_the_next_source(self):
        broken, good = Source(status=404), Source()
        job, state, target = self.downloaded(self.serve(broken), self.serve(good))
        self.assertEqual(state['phase'], 'done', state)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertEqual(broken.hits, embed_model.Download.RETRIES)

    def test_a_half_file_is_resumed_not_started_over(self):
        part = self.folder / 'model.gguf.part'
        part.write_bytes(BODY[:6])
        source = Source()
        job, state, target = self.downloaded(self.serve(source))
        self.assertEqual(state['phase'], 'done', state)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertEqual(source.asked, ['bytes=6-'])

    def test_a_source_that_ignores_the_range_starts_over_without_breaking(self):
        part = self.folder / 'model.gguf.part'
        part.write_bytes(BODY[:6])
        source = Source(ranges=False)
        job, state, target = self.downloaded(self.serve(source))
        self.assertEqual(state['phase'], 'done', state)
        self.assertEqual(target.read_bytes(), BODY)

    def test_the_copy_a_full_install_carries_counts_as_present(self):
        """The program folder's weights are the model too: no button, and no second 610 MB fetched."""
        shipped = self.folder / 'shipped.gguf'
        shipped.write_bytes(BODY)  # the pinned size, as the full installer leaves it
        empty = self.folder / 'data' / 'model.gguf'
        with mock.patch.object(embed_model, 'target', return_value=empty):
            self.assertTrue(embed_model.present(also=(shipped,)))
            state = embed_model.Download(urls=(), path=empty, also=(shipped,)).start()
            self.assertEqual(state['phase'], 'done')
            self.assertEqual(state['percent'], 100)
            self.assertTrue(state['present'])
            self.assertFalse(empty.exists())  # nothing fetched, nothing copied

    def test_a_truncated_copy_in_the_program_folder_is_not_the_model(self):
        shipped = self.folder / 'shipped.gguf'
        shipped.write_bytes(BODY[:4])
        with mock.patch.object(embed_model, 'target', return_value=self.folder / 'data' / 'model.gguf'):
            self.assertFalse(embed_model.present(also=(shipped,)))

    def test_cancelling_leaves_nothing_claimed(self):
        job = embed_model.Download(urls=(), path=self.folder / 'model.gguf', timeout=5)
        job.cancel()
        state = job.state()
        self.assertEqual(state['phase'], 'idle')
        self.assertIn('取消', state['error'])
        self.assertFalse(state['present'])

    def test_a_full_disk_stops_at_once_and_says_so(self):
        """Three tries would fail the same way, and the words must not send the user to their connection."""
        source = Source()
        job = embed_model.Download(urls=(self.serve(source),), path=self.folder / 'model.gguf', timeout=5)
        with mock.patch.object(pathlib.Path, 'open', side_effect=OSError(28, 'No space left on device')):
            job.start()
            end = time.time() + 20
            while job.state()['phase'] == 'working' and time.time() < end:
                time.sleep(0.02)
        state = job.state()
        self.assertEqual(state['phase'], 'failed', state)
        self.assertEqual(state['reason'], 'disk')
        self.assertNotIn('接着下', state['error'])
        self.assertEqual(source.hits, 1)  # no retry loop against a disk that has no room
        self.assertFalse((self.folder / 'model.gguf').exists())

    def test_a_write_that_might_pass_is_still_retried(self):
        """No room cannot be waited out; a file held by something else can (antivirus, a folder that just went)."""
        source = Source()
        job = embed_model.Download(urls=(self.serve(source),), path=self.folder / 'model.gguf', timeout=5)
        with mock.patch.object(pathlib.Path, 'open', side_effect=OSError(13, 'Permission denied')):
            job.start()
            end = time.time() + 20
            while job.state()['phase'] == 'working' and time.time() < end:
                time.sleep(0.02)
        state = job.state()
        self.assertEqual(state['phase'], 'failed', state)
        self.assertEqual(state['reason'], 'disk')
        self.assertEqual(source.hits, embed_model.Download.RETRIES)

    def test_a_stalled_read_is_retried_and_still_keeps_what_arrived(self):
        class Stalled:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size):
                raise TimeoutError('timed out')

        job = embed_model.Download(urls=('http://127.0.0.1:9/x',), path=self.folder / 'model.gguf', timeout=5)
        with mock.patch.object(embed_model.urllib.request, 'urlopen', return_value=Stalled()):
            job.start()
            end = time.time() + 20
            while job.state()['phase'] == 'working' and time.time() < end:
                time.sleep(0.02)
        state = job.state()
        self.assertEqual(state['phase'], 'failed', state)
        self.assertEqual(state['reason'], 'timeout')  # not 'disk': nothing about this machine is wrong
        self.assertNotIn('磁盘', state['error'])


class ReasonTests(unittest.TestCase):
    """The machine word the window turns into its own sentence: a full disk is not a dropped line, and a line that
    went quiet is not a full disk (review 12-14: that one sent people to look at their free space)."""

    def test_a_dropped_line_says_the_part_here_will_be_reused(self):
        sentence, reason, _ = embed_model.Download._reason(ConnectionResetError('reset by peer'))
        self.assertEqual(reason, 'stopped')
        self.assertIn('接着下', sentence)

    def test_a_full_disk_does_not_promise_to_carry_on(self):
        sentence, reason, _ = embed_model.Download._reason(OSError(28, 'No space left on device'))
        self.assertEqual(reason, 'disk')
        self.assertNotIn('接着下', sentence)

    def test_a_read_that_never_answered_is_the_lines_fault_not_the_disks(self):
        for exc in (TimeoutError('timed out'), urllib.error.URLError(TimeoutError('timed out'))):
            sentence, reason, _ = embed_model.Download._reason(exc)
            self.assertEqual(reason, 'timeout', exc)
            for word in ('磁盘', '空间', '权限'):
                self.assertNotIn(word, sentence)  # nothing to look at on this machine
            self.assertIn('接着下', sentence)  # the part here is still worth resuming

    def test_a_refused_connection_is_not_the_disks_either(self):
        sentence, reason, _ = embed_model.Download._reason(urllib.error.URLError(ConnectionRefusedError(111, 'refused')))
        self.assertEqual(reason, 'network')
        self.assertNotIn('磁盘', sentence)


class WindowActionTests(unittest.TestCase):
    """web_model: the three words the page sends, and the model refresh after the weights arrive."""

    class Job:
        def __init__(self, present=False):
            self.calls, self.exists = [], present

        def state(self):
            return {'present': self.exists, 'phase': 'done' if self.exists else 'idle', 'error': '', 'done': 0,
                    'total': 1, 'percent': 0}

        def start(self):
            self.calls.append('start')

        def cancel(self):
            self.calls.append('cancel')

    def app(self, chat=None, present=False):
        return types.SimpleNamespace(chat=chat, embed_download=self.Job(present))

    def test_the_window_counts_the_program_folders_copy_as_there(self):
        """A full install keeps its weights in the program folder: that window shows no button and fetches nothing."""
        with tempfile.TemporaryDirectory(prefix='leswi-embed-') as folder:
            shipped = pathlib.Path(folder) / 'shipped.gguf'
            shipped.write_bytes(b'x')
            app = types.SimpleNamespace(chat=None)
            with mock.patch.object(local_model, 'EMBED_MODEL', shipped), \
                    mock.patch.object(embed_model, 'SHA256', hashlib.sha256(b'x').hexdigest()), \
                    mock.patch.object(embed_model, 'BYTES', 1):
                download = web_model.job(app)
                self.assertIn(shipped, download.also)
                state = web_model.act(app, {})
                self.assertTrue(state['present'])  # the button stays hidden
                self.assertEqual(web_model.act(app, {'do': 'start'})['phase'], 'done')  # and nothing is fetched

    def test_start_and_cancel_reach_the_download(self):
        app = self.app()
        web_model.act(app, {'do': 'start'})
        web_model.act(app, {'do': 'cancel'})
        web_model.act(app, {})
        self.assertEqual(app.embed_download.calls, ['start', 'cancel'])
        self.assertEqual(web_model.act(app, {'do': 'status'})['phase'], 'idle')

    def test_an_unknown_word_is_refused(self):
        with self.assertRaises(ValueError):
            web_model.act(self.app(), {'do': 'delete_everything'})

    def test_arrived_weights_point_the_embedding_server_at_themselves(self):
        with tempfile.TemporaryDirectory(prefix='leswi-embed-') as folder:
            weights = pathlib.Path(folder) / 'model.gguf'
            weights.write_bytes(b'x')
            server = types.SimpleNamespace(model=pathlib.Path(folder) / 'old.gguf', stopped=0)
            server.stop = lambda: setattr(server, 'stopped', server.stopped + 1)
            models = types.SimpleNamespace(embed_server=server)
            with mock.patch.object(local_model, 'embed_path', return_value=weights), \
                    mock.patch.object(embed_model, 'SHA256', hashlib.sha256(b'x').hexdigest()), \
                    mock.patch.object(embed_model, 'BYTES', 1):
                self.assertTrue(local_model.refresh_embed_model(models))
                self.assertEqual(pathlib.Path(server.model), weights)
                self.assertEqual(server.stopped, 1)
                self.assertTrue(local_model.refresh_embed_model(models))  # already there: nothing restarted
                self.assertEqual(server.stopped, 1)

    def test_a_half_written_copy_is_never_handed_to_the_server(self):
        with tempfile.TemporaryDirectory(prefix='leswi-embed-') as folder:
            weights = pathlib.Path(folder) / 'model.gguf'
            weights.write_bytes(b'x')
            server = types.SimpleNamespace(model=pathlib.Path(folder) / 'old.gguf', stopped=0)
            server.stop = lambda: setattr(server, 'stopped', server.stopped + 1)
            with mock.patch.object(local_model, 'embed_path', return_value=weights), \
                    mock.patch.object(embed_model, 'BYTES', 2):  # half of the pinned file
                self.assertFalse(local_model.refresh_embed_model(types.SimpleNamespace(embed_server=server)))
                self.assertEqual(server.stopped, 0)


class SelectionTests(unittest.TestCase):
    """Which copy is loaded. The window and the embedding server must decide by the same rule, and an older or
    damaged copy must never shadow the one this program checked (review 12-14)."""

    def setUp(self):
        self.folder = pathlib.Path(tempfile.mkdtemp(prefix='leswi-embed-'))
        patcher = mock.patch.object(embed_model, 'BYTES', len(BODY))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.shipped = self.folder / 'shipped.gguf'  # the program folder's copy, a full install's
        self.fetched = self.folder / 'data' / 'model.gguf'  # the data folder's, this program's own
        for patcher in (mock.patch.object(embed_model, 'SHA256', DIGEST),
                        mock.patch.object(local_model, 'EMBED_MODEL', self.shipped),
                        mock.patch.object(embed_model, 'target', return_value=self.fetched)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def models(self, **options):
        program = self.folder / 'stub.exe'
        program.touch()
        with mock.patch.object(local_model, 'chat_setup', return_value=(program, program, [])), \
                mock.patch.object(local_model, 'embed_setup', return_value=(program, [])):
            return local_model.LocalModels(**options)

    def test_bad_weights_block_warmup_and_direct_launch(self):
        self.fetched.parent.mkdir()
        for bad in (BODY[:4], BODY[::-1]):
            self.fetched.write_bytes(bad)
            models = self.models()
            server = models.embed_server
            worker = caretaker.Caretaker.__new__(caretaker.Caretaker)
            worker.models, worker.stopping, worker.status = models, threading.Event(), {}
            lane = queue.Queue()
            lane.put(('warmup', None, None))
            lane.put(None)
            with mock.patch.object(models, 'embed') as embed, mock.patch.object(local_model.subprocess, 'Popen') as launch:
                worker._fast_loop(lane)
                self.assertEqual(worker.status['model'], 'missing')
                self.assertFalse(server.available())
                with self.assertRaises(FileNotFoundError):
                    server.ensure()
                embed.assert_not_called()
                launch.assert_not_called()
            self.assertFalse(web_model.act(types.SimpleNamespace(chat=None), {})['present'])
            with mock.patch.object(local_model, 'chat_models', return_value=[]):
                rows = web_inventory._models(types.SimpleNamespace(models=models, work_members={}), {'builtin': [], 'added': []}, {})
            self.assertTrue(rows[-1]['reason'])
            self.fetched.write_bytes(BODY)
            self.assertTrue(worker._embed_server_ready())
            self.assertTrue(server.available())

    def test_same_size_damage_uses_the_verified_fallback_even_at_launch(self):
        self.fetched.parent.mkdir()
        self.fetched.write_bytes(BODY[::-1])
        self.shipped.write_bytes(BODY)
        models = self.models()
        server = models.embed_server
        self.assertEqual(local_model.embed_path(), self.shipped)
        self.assertTrue(web_model.act(types.SimpleNamespace(chat=types.SimpleNamespace(models=models)), {})['present'])
        with mock.patch.object(local_model.subprocess, 'Popen') as launch, \
                mock.patch.object(local_model, '_bind_to_us'), mock.patch.object(server, '_ready', return_value=True):
            server.ensure()
            self.assertEqual(launch.call_args.args[0][2], str(self.shipped))
            launch.return_value.poll.return_value = None
            self.shipped.write_bytes(BODY[::-1])
            with self.assertRaises(FileNotFoundError):
                server.ensure()
            launch.return_value.terminate.assert_called_once()
            launch.assert_called_once()

    def test_replacing_an_unchanged_size_invalidates_both_digest_results(self):
        self.shipped.write_bytes(BODY)
        with mock.patch.object(embed_model, '_digest', wraps=embed_model._digest) as digest:
            models = self.models()
            self.assertEqual(digest.call_count, 0)  # startup is cheap
            job = embed_model.Download(also=(self.shipped,))
            for count, content in enumerate((BODY, BODY[::-1], BODY), 1):
                if count > 1:
                    other = self.folder / 'replacement'
                    other.write_bytes(content)
                    other.replace(self.shipped)
                self.assertTrue(job.needs_check())
                self.assertEqual(digest.call_count, count - 1)  # heartbeat never reads the weights
                for _ in range(4):
                    self.assertEqual(job.state()['present'], content == BODY)
                    self.assertEqual(models.embed_server.available(), content == BODY)
                self.assertEqual(digest.call_count, count)

    def test_file_replaced_during_hash_is_not_trusted(self):
        self.shipped.write_bytes(BODY)
        def swapped(path):
            other = self.folder / 'replacement'
            other.write_bytes(BODY[::-1])
            other.replace(path)
            return DIGEST
        with mock.patch.object(embed_model, '_digest', side_effect=swapped):
            self.assertFalse(embed_model.usable(self.shipped))
        self.assertFalse(embed_model.usable(self.shipped))

    def test_status_does_not_hold_the_room_lock_or_double_hash_during_warmup(self):
        self.shipped.write_bytes(BODY)
        models = self.models()
        room, lock = types.SimpleNamespace(models=models), threading.Lock()
        entered, release = threading.Event(), threading.Event()
        @contextlib.contextmanager
        def scope(space):
            with lock:
                yield room
        app = web.WebApp.__new__(web.WebApp)
        app.request_space = scope
        def waiting(path):
            entered.set()
            release.wait(5)
            return DIGEST
        results = []
        with mock.patch.object(embed_model, '_digest', side_effect=waiting) as digest:
            request = threading.Thread(target=lambda: results.append(
                app.window_action('embed_model', {'space': 'A'})['present']))
            request.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(lock.locked())
                self.assertTrue(app.embed_download.needs_check())
                warmup = threading.Thread(target=lambda: results.append(models.embed_server.available()))
                warmup.start()
            finally:
                release.set()
                request.join(5)
            warmup.join(5)
            self.assertEqual(results, [True, True])
            self.assertEqual(digest.call_count, 1)

    def test_gpu_switch_keeps_the_guard_without_pinning_custom_models(self):
        self.shipped.write_bytes(BODY[::-1])
        models = self.models()
        server = models.embed_server.server
        with mock.patch.object(local_model, 'chat_setup', return_value=(server, server, [])), \
                mock.patch.object(local_model, 'embed_setup', return_value=(server, ['-ngl', '0'])), \
                mock.patch.object(local_model, 'save_config'):
            models.switch(server, False)
        self.assertFalse(models.embed_server.available())
        self.assertTrue(models.chat_server.available())
        self.assertTrue(self.models(embed_model=server).embed_server.available())
        self.assertFalse(self.models(embed_model=self.shipped).embed_server.available())

    def test_a_normal_install_loads_its_own_copy_and_fetches_nothing(self):
        self.shipped.write_bytes(BODY)
        self.assertEqual(local_model.embed_path(), self.shipped)
        app = types.SimpleNamespace(chat=None)
        self.assertTrue(web_model.act(app, {})['present'])  # no button
        self.assertEqual(web_model.act(app, {'do': 'start'})['phase'], 'done')
        self.assertFalse(self.fetched.exists())  # and no second 610 MB

    def test_a_truncated_program_copy_never_shadows_a_good_one(self):
        self.shipped.write_bytes(BODY[:4])  # an install that stopped halfway
        self.fetched.parent.mkdir()
        self.fetched.write_bytes(BODY)  # what this program checked before keeping it
        self.assertFalse(embed_model.usable(self.shipped))
        self.assertEqual(local_model.embed_path(), self.fetched)  # the server gets the good one, not the stub
        self.assertTrue(embed_model.present(also=(self.shipped,)))
        job = embed_model.Download(urls=(), path=self.fetched, also=(self.shipped,))
        self.assertEqual(job.state()['present'], True)  # the window shows no button for a second 610 MB

    def test_the_checked_copy_wins_when_both_are_whole(self):
        self.shipped.write_bytes(BODY)  # same size, whatever its bytes
        self.fetched.parent.mkdir()
        self.fetched.write_bytes(BODY)
        self.assertEqual(local_model.embed_path(), self.fetched)  # the one whose digest was read

    def test_after_a_repair_everything_points_at_the_good_copy(self):
        self.shipped.write_bytes(BODY[:4])
        server = types.SimpleNamespace(model=self.shipped, stopped=0)
        server.stop = lambda: setattr(server, 'stopped', server.stopped + 1)
        models = types.SimpleNamespace(embed_server=server)
        self.assertEqual(local_model.embed_path(), self.fetched)  # nothing usable: the download's place
        self.assertFalse(embed_model.present(also=(self.shipped,)))  # so the repair button is there
        self.assertFalse(local_model.refresh_embed_model(models))  # and the stub is not loaded meanwhile
        self.fetched.parent.mkdir()
        self.fetched.write_bytes(BODY)  # the verified copy lands
        self.assertTrue(local_model.refresh_embed_model(models))
        self.assertEqual(pathlib.Path(server.model), self.fetched)  # the running server moves to it
        self.assertEqual(server.stopped, 1)
        with mock.patch.object(local_model, 'chat_setup', return_value=(self.shipped, self.shipped, [])), \
                mock.patch.object(local_model, 'embed_setup', return_value=(self.shipped, [])):
            started = local_model.LocalModels()  # a fresh program picks it up without a restart
        self.assertEqual(pathlib.Path(started.embed_server.model), self.fetched)


if __name__ == '__main__':
    unittest.main()
