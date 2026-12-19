"""Which local model the caretaker uses: the exam's choice by default, the saved choice when there is one."""
from concurrent.futures import Future, ThreadPoolExecutor
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from memorynet import local_model


class CaretakerModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.chosen = self.tmp / 'Qwen3.5-4B-Q4_K_M.gguf'
        self.small = self.tmp / 'small.gguf'
        self.other = self.tmp / 'other.gguf'
        self.vulkan = self.tmp / 'llama-server.exe'
        for f in (self.chosen, self.small, self.other, self.vulkan):
            f.write_bytes(b'x')
        self.patches = [mock.patch.object(local_model, 'CHAT_MODEL', self.chosen),
                        mock.patch.object(local_model, 'SMALL_MODEL', self.small),
                        mock.patch.object(local_model, 'vulkan_server', lambda: self.vulkan)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_default_is_the_exam_choice_on_the_graphics_card(self):
        with mock.patch.object(local_model, 'load_config', lambda: {}):
            model, server, extra = local_model.chat_setup()
        self.assertEqual(model, self.chosen)
        self.assertEqual(server, self.vulkan)
        self.assertIn('-ngl', extra)

    def test_saved_choice_wins(self):
        with mock.patch.object(local_model, 'load_config', lambda: {'chat_model': str(self.other), 'gpu': True}):
            self.assertEqual(local_model.chat_setup()[0], self.other)

    def test_missing_files_fall_back(self):
        gone = self.tmp / 'gone.gguf'
        with mock.patch.object(local_model, 'load_config', lambda: {'chat_model': str(gone)}):
            self.assertEqual(local_model.chat_setup()[0], self.chosen)
            self.chosen.unlink()
            self.assertEqual(local_model.chat_setup()[0], self.small)


class EmbeddingPlaceTest(unittest.TestCase):
    """2026-11-08: the embedding model runs on the graphics card with the caretaker, else on the CPU."""
    def setUp(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.vulkan, self.cpu = tmp / 'vulkan' / 'llama-server.exe', tmp / 'cpu' / 'llama-server.exe'
        for f in (self.vulkan, self.cpu):
            f.parent.mkdir()
            f.write_bytes(b'x')

    def setup(self, config, vulkan=True, cpu=True, gpu=None):
        with mock.patch.object(local_model, 'load_config', lambda: config), \
                mock.patch.object(local_model, 'vulkan_server', lambda: self.vulkan if vulkan else None), \
                mock.patch.object(local_model, 'SERVER', self.cpu if cpu else self.cpu.with_name('gone.exe')):
            return local_model.embed_setup(gpu)

    def test_on_the_graphics_card_by_default(self):
        server, extra = self.setup({})
        self.assertEqual(server, self.vulkan)
        self.assertEqual(extra[extra.index('-ngl') + 1], '99')
        self.assertIn('--embeddings', extra)

    def test_the_cpu_when_the_card_is_turned_off_or_missing(self):
        for config, vulkan, gpu in (({'gpu': False}, True, None), ({}, False, None), ({}, True, False)):
            server, extra = self.setup(config, vulkan=vulkan, gpu=gpu)
            self.assertEqual(server, self.cpu)
            self.assertNotIn('-ngl', extra)

    def test_only_the_card_build_runs_on_the_cpu_when_asked(self):
        server, extra = self.setup({'gpu': False}, cpu=False)
        self.assertEqual(server, self.vulkan)
        self.assertEqual(extra[extra.index('-ngl') + 1], '0')

    def test_switching_the_card_moves_the_embedding_server_too(self):
        with mock.patch.object(local_model, 'load_config', lambda: {}), \
                mock.patch.object(local_model, 'save_config', lambda *a: None), \
                mock.patch.object(local_model, 'vulkan_server', lambda: self.vulkan), \
                mock.patch.object(local_model, 'SERVER', self.cpu):
            models = local_model.LocalModels()
            self.assertEqual(models.embed_server.server, self.vulkan)
            models.switch(models.chat_server.model, False)
            self.assertEqual(models.embed_server.server, self.cpu)
            kept = models.embed_server
            models.switch(models.chat_server.model, False)
            self.assertIs(models.embed_server, kept)  # nothing changed: the running server stays


class EmbeddingConcurrencyTest(unittest.TestCase):
    def test_identical_queries_share_only_the_running_model_request(self):
        with mock.patch.object(local_model, 'load_config', return_value={}):
            models = local_model.LocalModels()
        started, joined, release = threading.Event(), threading.Event(), threading.Event()
        response = {'data': [{'index': 0, 'embedding': [3, 4]}]}
        wait_for_result = Future.result

        def post(_path, _body):
            if started.is_set():
                joined.set()  # The unfixed path sends a second request.
            started.set()
            release.wait(3)
            return response

        def await_shared(future, timeout=None):
            joined.set()
            return wait_for_result(future, timeout)

        with mock.patch.object(models.embed_server, 'post', side_effect=post) as request, \
                mock.patch.object(Future, 'result', await_shared), ThreadPoolExecutor(max_workers=2) as workers:
            try:
                first = workers.submit(models.embed, ['同一个问题'], query=True)
                self.assertTrue(started.wait(3))
                second = workers.submit(models.embed, ['同一个问题'], query=True)
                self.assertTrue(joined.wait(3))
            finally:
                release.set()
            a, b = first.result(), second.result()
            self.assertEqual(request.call_count, 1)
            self.assertIsNot(a, b)
            local_model.np.testing.assert_allclose(a, [[.6, .8]])
            local_model.np.testing.assert_array_equal(a, b)
            models.embed(['同一个问题'], query=True)
            self.assertEqual(request.call_count, 2)


if __name__ == '__main__':
    unittest.main()
