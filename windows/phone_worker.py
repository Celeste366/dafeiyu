"""Run the shared pairing and HTTP handlers inside the workbench AppContainer."""
from contextlib import suppress
import socket
import socketserver
import threading

from luo.phones import PhoneHandler, Phones, _Listener
from .phone import PORT


class WindowsPhones(Phones):
    desktop = 'Windows'

    def __init__(self, home, broker):
        super().__init__(home, PORT)
        self.broker = broker

    def _look(self, epoch):
        try:
            networks = self.broker.phone('look')
            if self.stop.is_set() or epoch != self.epoch:
                return None
            row = min(networks, key=lambda row: self._rank(row[0], row[2]), default=None)
            return tuple(row) if row is not None else None
        except (OSError, TypeError, ValueError):
            return None

    def _apply(self, observed):
        if self.listener is not None and self.listener.network != observed:
            self._disconnect()
        super()._apply(observed)

    def _listen(self, ip, prefix, identity):
        return BrokerListener((ip, prefix, identity), self)


class BrokerListener(_Listener):
    def __init__(self, network, phones):
        self.network = network
        address = network[0], PORT
        socketserver.BaseServer.__init__(self, address, PhoneHandler)
        self._configure(address, phones, network[1])
        self.host = f'{address[0]}:{address[1]}'
        self.closed = threading.Event()
        self.broker = phones.broker
        self.broker.phone('open', network)

    def serve_forever(self, _interval):
        while not self.closed.is_set():
            try:
                peer = self.broker.connect('phone')
            except OSError:
                self.closed.wait(.15)
                continue
            try:
                address = peer.getpeername()
            except OSError:
                peer.close()
                continue
            if self.closed.is_set() or not self.verify_request(peer, address):
                peer.close()
                continue
            try:
                self.process_request(peer, address)
            except (OSError, RuntimeError):
                self.shutdown_request(peer)

    def server_close(self):
        self.closed.set()
        with suppress(OSError):
            self.broker.phone('close')
        with self.gate:
            for peer in self.clients:
                with suppress(OSError):
                    peer.shutdown(socket.SHUT_RDWR)

    def close(self):
        self.server_close()
        self.worker.join(.5)
