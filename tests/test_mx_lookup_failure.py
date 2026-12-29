"""A DNS lookup that doesn't answer says nothing about an address: only a
definite "no such domain / no mail host" may grade it invalid."""

from types import SimpleNamespace

import dns.exception
import dns.resolver
import pytest

from harvey.integrations import email_finder as ef

MX = [SimpleNamespace(preference=20, exchange="backup.acme.com."),
      SimpleNamespace(preference=10, exchange="mx.acme.com.")]


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(ef, "_mx_cache", {})
    monkeypatch.setattr(ef, "_hunter_api_key", lambda: "")

    async def deliverable(email, mx_type, env):
        return "verified", False
    monkeypatch.setattr(ef, "_verify_candidate", deliverable)


def answer(monkeypatch, **by_type):
    """Each record type answers with a list or raises an error."""
    def resolve(name, rtype, **kw):
        result = by_type[rtype]
        if isinstance(result, list):
            return result
        raise result
    monkeypatch.setattr(dns.resolver, "resolve", resolve)


@pytest.mark.parametrize("error", [
    dns.resolver.LifetimeTimeout(timeout=5, errors=[]),
    dns.resolver.NoNameservers(),
    dns.exception.Timeout(),
    OSError("network is unreachable"),
])
@pytest.mark.asyncio
async def test_unanswered_lookup_is_inconclusive_and_not_remembered(monkeypatch, error):
    answer(monkeypatch, MX=error)
    assert await ef.verify_published_address("info@acme.com") == "guess"
    found = await ef.find_email("Jane", "Doe", "acme.com")
    assert (found.status, found.email) == ("guess", "jane.doe@acme.com")
    assert await ef.verify_email_smtp("info@acme.com") is None
    # The same process asks again once the network is back.
    answer(monkeypatch, MX=MX)
    assert await ef.verify_published_address("info@acme.com") == "verified"


@pytest.mark.asyncio
async def test_no_such_domain_is_invalid(monkeypatch):
    answer(monkeypatch, MX=dns.resolver.NXDOMAIN(), A=dns.resolver.NXDOMAIN())
    assert await ef.verify_published_address("info@acme.com") == "invalid"
    assert (await ef.find_email("Jane", "Doe", "acme.com")).status == "invalid"


@pytest.mark.parametrize("a_record, expected", [
    (dns.resolver.NoAnswer(), "invalid"),
    (["192.0.2.1"], "verified"),            # no MX: mail goes to the A record's host
    (dns.exception.Timeout(), "guess"),
])
@pytest.mark.asyncio
async def test_no_mx_record_falls_back_to_the_a_record(monkeypatch, a_record, expected):
    answer(monkeypatch, MX=dns.resolver.NoAnswer(), A=a_record)
    assert await ef.verify_published_address("info@acme.com") == expected


@pytest.mark.asyncio
async def test_null_mx_is_invalid(monkeypatch):
    answer(monkeypatch, MX=[SimpleNamespace(preference=0, exchange=".")])
    assert await ef.verify_published_address("info@acme.com") == "invalid"


@pytest.mark.asyncio
async def test_normal_lookup_uses_the_preferred_host(monkeypatch):
    answer(monkeypatch, MX=MX)
    assert await ef.get_mx_host("acme.com") == "mx.acme.com"
    assert await ef.verify_published_address("info@acme.com") == "verified"
