"""Synthetic native network observations and pairing over a brokered connection."""
from contextlib import closing
from http.client import HTTPConnection
import json
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from luo import studio
from windows import phone, phone_worker


class WindowsPhone(unittest.TestCase):
    def test_only_observed_private_wifi_can_open_a_lan_listener(self):
        wifi = dict(address='192.168.10.6', prefix=24, gateway='192.168.10.1',
                    name='Fixture Wi-Fi', mac='04-12-34-56-78-9A')
        records = phone.parse_survey(json.dumps([wifi, dict(wifi, address='8.8.8.8'),
                                                 dict(wifi, address='127.0.0.1'),
                                                 dict(wifi, mac='FF-FF-FF-FF-FF-FF')]))
        self.assertEqual(len(records), 1)
        other = phone.parse_survey(json.dumps([dict(wifi, mac='04-12-34-56-78-9B')]))
        self.assertNotEqual(records[0][2], other[0][2])
        with closing(phone.Coordinator(Mock(side_effect=[records, other]))) as coordinator:
            with self.assertRaises(PermissionError):
                coordinator.command('open', list(records[0]))
            self.assertEqual(coordinator.command('look', None), records)
            with self.assertRaises(PermissionError):
                coordinator.command('open', list(other[0]))
            listener = Mock()
            with (patch.object(phone.socket, 'socket', return_value=listener),
                  patch.object(phone.socket, 'SO_EXCLUSIVEADDRUSE', -5, create=True)):
                self.assertTrue(coordinator.command('open', list(records[0])))
            listener.bind.assert_called_once_with(('192.168.10.6', phone.PORT))
            listener.setsockopt.assert_called_once_with(socket.SOL_SOCKET, -5, 1)
            out, inside = Mock(), Mock()
            listener.accept.side_effect = [(out, ('192.168.11.4', 5001)), (inside, ('192.168.10.4', 5002))]
            self.assertIsNone(coordinator.accept())
            out.close.assert_called_once()
            self.assertIs(coordinator.accept(), inside)
            self.assertEqual(coordinator.command('look', None), other)
            listener.close.assert_called_once()
            self.assertIsNone(coordinator.accept())

    def test_shared_pairing_handler_with_a_brokered_tcp_connection(self):
        fixture = ('127.0.0.1', 24, 'e' * 32)
        with (tempfile.TemporaryDirectory() as home, studio.start(home, 0) as server,
              socket.create_server(('127.0.0.1', 0)) as lan):
            self.addCleanup(server.studio.shutdown)
            lan.settimeout(.25)
            broker = SimpleNamespace(
                phone=lambda action, value=None: [list(fixture)] if action == 'look' else True,
                connect=lambda _route: lan.accept()[0],
            )
            manager = phone_worker.WindowsPhones(home, broker)
            manager.app = server.studio
            server.studio.phones.close()
            server.studio.phones = manager
            try:
                self.assertEqual(manager.mac('phone-switch', {'on': True})['state'], 'open')
                manager.refresh()
                pairing = manager.mac('phone-pair', {})['pairing']
                self.assertTrue(pairing['qr'])
                headers = {'Host': manager.host, 'Origin': 'http://' + manager.host,
                           'Content-Type': 'application/json'}
                with closing(HTTPConnection(*lan.getsockname(), timeout=3)) as mobile:
                    secret = pairing['url'].partition('#')[2]
                    mobile.request('POST', '/pair', studio.raw({'secret': secret}), headers)
                    response = mobile.getresponse()
                    self.assertEqual(response.status, 200)
                    headers.update(Cookie=response.getheader('Set-Cookie').split(';')[0])
                    response.read()
                    mobile.request('GET', '/', headers=headers)
                    response = mobile.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertNotIn(server.studio.csrf.encode(), response.read())
                    device = manager.devices[0]
                    headers['X-ALuo'] = manager.csrf(device)
                    mobile.request('POST', '/api/phone-state', b'{}', headers)
                    response = mobile.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.loads(response.read())['desktop'], 'Windows')
                    mobile.request('POST', '/api/authorize', b'{}', headers)
                    response = mobile.getresponse()
                    self.assertEqual(response.status, 403)
                    response.read()
                manager.mac('phone-remove', {'id': device['id']})
                self.assertIsNone(manager.authenticate(manager.listener, headers['Cookie'].partition('=')[2]))
            finally:
                manager.close()
