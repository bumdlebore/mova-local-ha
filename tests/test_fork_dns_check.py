"""Fork change (bumdlebore/mova-local-ha): the setup page's DNS check asks the host's DNS server.

Upstream asks the default gateway. On a network where DHCP hands out a separate DNS server (a Pi-hole, say) the
gateway answers with the vendor cloud's address, so the check fails while the robot, which asks the DNS server,
connects fine. Kept in its own file so the fork's changes stay apart from upstream's tests.
"""
from test_main import run, wcfg
from test_preflight import NAME, _dns

from mova_local import __main__ as entry

# The shape of a Supervisor /network/info answer, as `ha network info --raw-json` returned it on HAOS (2026-12-12).
NETWORK_INFO = {"interfaces": [
    {"interface": "eth1", "primary": False, "ipv4": {"address": ["198.51.100.7/24"], "nameservers": ["198.51.100.53"]}},
    {"interface": "enp6s18", "primary": True,
     "ipv4": {"address": ["192.0.2.44/24"], "gateway": "192.0.2.1", "nameservers": ["192.0.2.53", "192.0.2.54"]}},
]}


def test_primary_dns_is_the_first_ipv4_nameserver_of_the_primary_interface():
    assert entry.primary_dns_ipv4(NETWORK_INFO) == "192.0.2.53"


def test_primary_dns_skips_entries_the_check_cannot_ask():
    info = {"interfaces": [{"primary": True, "ipv4": {"nameservers": ["not-an-ip", "2001:db8::53", "127.0.0.1",
                                                                     "192.0.2.53"]}}]}
    assert entry.primary_dns_ipv4(info) == "192.0.2.53"


def test_primary_dns_is_none_without_one():
    assert entry.primary_dns_ipv4({"interfaces": [{"primary": True, "ipv4": {"nameservers": []}}]}) is None
    assert entry.primary_dns_ipv4({"interfaces": [{"primary": True, "ipv4": None}]}) is None
    assert entry.primary_dns_ipv4({}) is None
    assert entry.primary_dns_ipv4(None) is None


def _preflight_ctx(monkeypatch, tls_files, tmp_path, network_info, **options):
    """The Context run_preflight hands to preflight.run_all, with the Supervisor answering network_info."""
    async def supervisor_get(path):
        return network_info if path == "/network/info" else None

    async def run_all(ctx):
        return []

    async def go():
        app = await entry.start(wcfg(tls_files, broker_port=0, web_port=0, **options), tmp_path, "127.0.0.1")
        try:
            monkeypatch.setattr(entry, "supervisor_get", supervisor_get)
            monkeypatch.setattr(entry.preflight, "run_all", run_all)
            ctx, _ = await entry.run_preflight(app)
            return ctx
        finally:
            await entry.stop(app)
    return run(go(), 60)


def test_dns_check_asks_the_hosts_dns_server(monkeypatch, tls_files, tmp_path):
    assert _preflight_ctx(monkeypatch, tls_files, tmp_path, NETWORK_INFO).resolver == "192.0.2.53"


def test_dns_check_falls_back_to_the_gateway_without_a_supervisor_answer(monkeypatch, tls_files, tmp_path):
    assert _preflight_ctx(monkeypatch, tls_files, tmp_path, None).resolver is None  # None: the default gateway


def test_dns_check_resolver_option_wins_over_the_hosts_dns_server(monkeypatch, tls_files, tmp_path):
    """Upstream 0.3.17 added the option (#17); when it is set the fork does not ask the Supervisor."""
    ctx = _preflight_ctx(monkeypatch, tls_files, tmp_path, NETWORK_INFO, dns_check_resolver="192.0.2.99")
    assert ctx.resolver == "192.0.2.99"


def test_wrong_answer_names_the_server_it_asked():
    (r,) = _dns({}, [NAME], answer="198.51.100.7")
    assert r.outcome == "wrong_answer"
    assert r.message == f"{NAME}: 127.0.0.1 answers 198.51.100.7 instead of 192.0.2.10"

