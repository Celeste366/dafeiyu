"""Phone pairing for Docker: host-network and bridge modes, zero studio changes.

Reuses ``luo.phones`` pairing/HMAC/ALLOWED routing unchanged. In bridge mode
the listener binds 0.0.0.0:18768 but advertises the configured LAN address,
and only the advertised subnet or the container gateway may connect;
loopback and the container's own address are refused.
"""
import hashlib
import ipaddress
import socket
import socketserver
import threading

from luo.phones import PhoneHandler, Phones, _Listener


def _gateway():
    try:
        import struct
        for line in open('/proc/net/route').read().splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 3 and fields[1] == '00000000':
                return str(ipaddress.IPv4Address(struct.pack('<I', int(fields[2], 16))))
    except Exception:
        pass
    return None


def _own_addresses():
    found = set()
    try:
        for line in open('/proc/net/fib_trie').read().splitlines():
            line = line.strip()
            if line.startswith('+--') and ' ' in line:
                try:
                    found.add(line.split()[1])
                except IndexError:
                    pass
    except OSError:
        pass
    try:
        found.add(socket.gethostbyname(socket.gethostname()))
    except OSError:
        pass
    return found


class DockerPhones(Phones):
    desktop = 'Docker'

    def __init__(self, home, port, *, advertise=None, observed=None):
        super().__init__(home, port)
        self.advertise = advertise  # (ip, prefix) in bridge mode, else None
        self.observed = observed    # callable -> (ip, prefix, identity) | None

    def _look(self, epoch):
        if self.observed is not None:
            try:
                return self.observed()
            except Exception:
                return None
        return super()._look(epoch)

    def _apply(self, observed):
        if self.listener is not None and observed and self.listener.network != observed:
            self._disconnect()
        super()._apply(observed)

    def _listen(self, ip, prefix, identity):
        if self.advertise:
            return DockerListener((ip, prefix, identity), self, advertise=self.advertise)
        return _Listener((ip, self.port), self, prefix)


class DockerListener(_Listener):
    def __init__(self, network, phones, *, advertise):
        self.network = network
        advertise_ip, advertise_port = advertise
        # Bind everywhere in bridge mode; the advertised host is what QR codes and
        # the phone's Host/Origin checks see, so PhoneHandler needs no changes.
        socketserver.BaseServer.__init__(self, ('0.0.0.0', advertise_port), PhoneHandler)
        self._configure(('0.0.0.0', advertise_port), phones, network[1])
        # _configure built the subnet from the bind address; rebuild it from the LAN ip.
        self.subnet = ipaddress.IPv4Network((advertise_ip, network[1]), strict=False)
        self.host = f'{advertise_ip}:{advertise_port}'
        self.gateway = _gateway()
        self.own = _own_addresses()

    def verify_request(self, request, client_address):
        ip = client_address[0]
        try:
            address = ipaddress.IPv4Address(ip)
        except ValueError:
            return False
        if address.is_loopback or ip in self.own:
            return False
        if address not in self.subnet and ip != self.gateway:
            return False
        return super().verify_request(request, (ip, client_address[1])) \
            if address in self.subnet else self._gate(request, client_address)

    def _gate(self, request, client_address):
        import time
        deadline = time.monotonic() + 20
        with self.gate:
            peers = [peer for _, peer in self.clients.values()]
            if len(peers) >= 32 or peers.count(client_address[0]) >= 12:
                return False
            self.clients[request] = deadline, client_address[0]
            return True


def bridge_observed(ip, prefix):
    identity = hashlib.sha256(f'docker-lan {ip}/{prefix}'.encode()).hexdigest()[:32]
    return ip, prefix, identity
