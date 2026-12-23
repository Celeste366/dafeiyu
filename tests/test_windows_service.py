"""Rules of the Windows service that hold without Windows: the broker channel and version choices."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from luo import events, preview_image, public_reader
from windows import lifecycle, socket_broker, supervisor


class Peer:
    def share(self, pid):
        return b'handle'

    def set_inheritable(self, value):
        pass

    def close(self):
        pass


@contextmanager
def channel(**options):
    read_request, write_request = os.pipe()
    read_response, write_response = os.pipe()
    with (os.fdopen(read_request, 'rb') as requests, os.fdopen(read_response, 'rb') as received,
          os.fdopen(write_response, 'wb') as responses, ThreadPoolExecutor(8) as threads,
          patch.object(socket_broker.socket, 'fromshare', lambda data: Peer(), create=True)):
        with os.fdopen(write_request, 'wb') as sent:
            broker = threads.submit(socket_broker.serve_sockets, requests, responses, 1,
                                    {'qq': ('127.0.0.1', 1)}, **options)
            yield socket_broker.SocketClient(sent, received), threads
        broker.result(timeout=5)


class Channel(unittest.TestCase):
    def test_two_downloads_from_one_host_do_not_exclude_each_other(self):
        both = threading.Barrier(2, timeout=5)

        def dial(address):
            both.wait()
            return Peer()

        with patch.object(socket_broker, '_connect', dial), channel(media=('media.test',)) as (client, threads):
            loads = [threads.submit(client.connect, 'media', 'media.test') for _ in range(2)]
            self.assertTrue(all(load.result(timeout=5) for load in loads))
            with self.assertRaises(ConnectionError):
                client.connect('media', 'other.test')

    def test_pending_downloads_stay_bounded(self):
        go = threading.Event()

        def dial(address):
            go.wait(5)
            return Peer()

        with patch.object(socket_broker, '_connect', dial), channel(media=('media.test',)) as (client, threads):
            with ThreadPoolExecutor(socket_broker._MAX_MEDIA) as extra:
                try:
                    loads = [extra.submit(client.connect, 'media', 'media.test')
                             for _ in range(socket_broker._MAX_MEDIA)]
                    until = time.monotonic() + 5
                    while client.number < len(loads) and time.monotonic() < until:
                        time.sleep(.01)
                    with self.assertRaises(ConnectionError):
                        client.connect('media', 'media.test')
                finally:
                    go.set()
                self.assertTrue(all(load.result(timeout=5) for load in loads))
            self.assertTrue(client.connect('media', 'media.test'))

    def test_a_broken_page_answers_at_once(self):
        def http(*request):
            raise IncompleteRead(b'')

        with channel(http=http) as (client, _):
            started = time.monotonic()
            with self.assertRaisesRegex(ConnectionError, 'refused'):
                client.fetch('page', 'https://page.test/', 5)
            self.assertLess(time.monotonic() - started, 3)

    def test_a_feed_follows_the_owners_choice_not_the_chat_link_rules(self):
        seen = []

        def send(address, target, end, guard):
            seen.append((address.hostname, target))
            return 200, 'application/xml', b'<rss/>'

        links = 'https://www.reddit.com/r/python/.rss', 'https://feeds.example.com', 'https://a.example.com/rss?spm=1'
        with patch.object(public_reader, '_send', send):
            for link in links:
                self.assertEqual(supervisor.network_http('feed', link, 5)[0], 200)
        self.assertEqual(seen, [('www.reddit.com', '/r/python/.rss'), ('feeds.example.com', '/'),
                                ('a.example.com', '/rss?spm=1')])
        with patch.object(public_reader, '_send', send), self.assertRaises(ValueError):
            supervisor.network_http('feed', 'http://www.example.com/rss', 5)
        self.assertEqual(urlsplit(links[0]), events._url(links[0]))


class Versions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = lifecycle.Installation(Path(folder.name) / 'app', create=True)
        self.started = []
        self.broken = set()

        @contextmanager
        def workbench(folder, installation, **options):
            self.started.append(folder)
            if folder in self.broken:
                raise supervisor.FailedStart('synthetic')
            yield 'process', 'address'

        for owner, name, value in (
            (supervisor, 'workbench', workbench),
            (lifecycle.Installation, '_release', lambda app, reference: reference['version']),
            (lifecycle.Installation, '_bootstrap', lambda *_: None),
            (lifecycle.Installation, '_trial', lambda *_: None),
        ):
            change = patch.object(owner, name, value)
            change.start()
            self.addCleanup(change.stop)

    @staticmethod
    def release(version):
        return dict(version=version, manifest=version.replace('.', '')[:1] * 64)

    def test_a_failed_upgrade_returns_to_the_older_version(self):
        old, new = self.release('1.0.0'), self.release('2.0.0')
        self.app._activate(new, old)
        self.broken.add('2.0.0')
        with self.app.running():
            self.assertEqual(self.app._state(), dict(active=old, previous=None))
        self.app._activate(new, old)
        self.assertEqual(self.app.rollback(failed=new), '1.0.0')

    def test_a_manual_rollback_is_not_undone_by_one_failed_start(self):
        old, new = self.release('1.0.0'), self.release('2.0.0')
        self.app._activate(new, old)
        self.assertEqual(self.app.rollback(), '1.0.0')
        self.broken.add('1.0.0')
        with self.assertRaises(supervisor.FailedStart), self.app.running():
            self.fail('a version the user left was started')
        self.assertIsNone(self.app.rollback(failed=old))
        self.assertEqual(self.app._state(), dict(active=old, previous=new))
        self.assertEqual(self.started, ['1.0.0'])
        self.assertEqual(self.app.rollback(), '2.0.0')

    def test_a_stop_file_held_by_another_program_is_read_again(self):
        self.app.stop_signal.write_bytes(b'run')
        with patch.object(Path, 'read_bytes', side_effect=PermissionError):
            self.assertFalse(self.app._stop_requested(b'run'))
        self.assertTrue(self.app._stop_requested(b'run'))

    def test_an_interrupted_change_never_pairs_a_new_key_with_the_old_provider(self):
        binding = self.app.root / 'binding.json'
        binding.write_text(json.dumps(dict(enabled=True, provider='old')), 'utf-8')
        events_seen = []

        class Vault:
            def set(self, name, value):
                events_seen.append(json.loads(binding.read_bytes()))
                raise OSError('synthetic interruption')

        with patch.object(supervisor, 'binding_routes', lambda doc: {}), \
                patch.object(self.app, 'vault', lambda create: Vault()), self.assertRaises(OSError):
            self.app.configure(dict(enabled=True, provider='new'), dict(model='synthetic'))
        self.assertEqual(events_seen, [dict(enabled=False)])
        self.assertEqual(self.app.binding(), dict(enabled=False))


class Pictures(unittest.TestCase):
    def test_without_image_tools_no_folder_is_created(self):
        clip = b'\0\0\0\x18ftypisom' + bytes(64)
        with patch.object(preview_image.native, 'IMAGE_TOOLS', False), \
                patch.object(preview_image.tempfile, 'TemporaryDirectory', side_effect=AssertionError):
            self.assertEqual(preview_image.film(clip), [])
            self.assertEqual(preview_image.preview(b'\0\0\0\x18ftypheic' + bytes(64)), b'')
            self.assertEqual(preview_image.grid(b'GIF89a' + bytes(64)), b'')


if __name__ == '__main__':
    unittest.main()
