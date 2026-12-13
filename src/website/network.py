"""Direct-socket admission policy; forwarded headers are never an identity source."""
from ipaddress import ip_address, ip_network
import re


def address(value):
    if not isinstance(value, str) or '%' in value:
        raise ValueError('需要无 scope 的数值 IP')
    parsed = ip_address(value)
    return parsed.ipv4_mapped if parsed.version == 6 and parsed.ipv4_mapped else parsed


class NetworkPolicy:
    def __init__(self, config):
        section = config.get('network', {
            'listen_host': '127.0.0.1',
            'allowed_cidrs': ['127.0.0.1/32', '::1/128'],
        })
        if not isinstance(section, dict) or set(section) != {'listen_host', 'allowed_cidrs'}:
            raise ValueError('network 必须包含 listen_host 与 allowed_cidrs')
        self.listen_host = str(address(section['listen_host']))
        values = section['allowed_cidrs']
        if not isinstance(values, list) or any(not isinstance(x, str) or '/' not in x or '%' in x for x in values):
            raise ValueError('allowed_cidrs 必须为 CIDR 字符串数组')
        self.allowed = tuple(ip_network(x, strict=True) for x in values)

    @property
    def loopback_only(self):
        return address(self.listen_host).is_loopback

    def permits_peer(self, peer):
        try:
            ip = address(peer)
            original = ip_address(peer)
        except (ValueError, TypeError):
            return False
        return any(candidate.version == network.version and candidate in network
                   for candidate in (ip, original) for network in self.allowed)

    def origin(self, scope, headers, port):
        """Validate Host against the accepted socket destination; fail closed."""
        server = scope.get('server')
        if not isinstance(server, (tuple, list)) or len(server) != 2 or type(server[1]) is not int or server[1] != port:
            return None
        try:
            destination = address(server[0])
        except (ValueError, TypeError):
            return None
        if destination.is_unspecified or scope.get('scheme') not in ('http', 'https'):
            return None
        hosts = headers.getlist('host')
        if len(hosts) != 1:
            return None
        host = hosts[0]
        match = re.fullmatch(r'(localhost|[0-9.]+|\[[0-9a-fA-F:.]+\]):([0-9]{1,5})', host, re.IGNORECASE)
        if not match or match[2] != str(port):
            return None
        name = match[1]
        if name.lower() == 'localhost':
            if not destination.is_loopback:
                return None
        else:
            try:
                if name.startswith('[') and ip_address(name[1:-1]).version != 6:
                    return None
                if address(name.strip('[]')) != destination:
                    return None
            except ValueError:
                return None
        return scope['scheme'] + '://' + host
