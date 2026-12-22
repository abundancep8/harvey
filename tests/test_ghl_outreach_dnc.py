"""Everyone our CRM is emailing is do-not-contact for Harvey, and a stale CRM list holds first emails only."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from harvey import config as cfg
from tests.test_outbox_native import (  # noqa: F401  (state is a fixture)
    FakeProvider, make_sender, seed_prospect, state,
)

BODY = "Hello there. A short note about your calls. Hear from you soon."


def _write(emails, age_min=0):
    at = datetime.now(timezone.utc) - timedelta(minutes=age_min)
    cfg.GHL_DNC_FILE.write_text(json.dumps({"at": at.isoformat(), "emails": emails}), encoding="utf-8")


def _now_iso():
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def test_crm_list_is_do_not_contact_and_last_good_is_kept():
    _write(["Pat@Firm.example"])
    assert cfg.ghl_outreach_dnc() == (["pat@firm.example"], True)
    assert "pat@firm.example" in cfg.live_do_not_contact(object())
    cfg.GHL_DNC_FILE.write_text("{broken", encoding="utf-8")
    assert cfg.ghl_outreach_dnc() == (["pat@firm.example"], True)      # last good kept (its own age decides freshness)
    _write(["pat@firm.example"], age_min=60)
    assert cfg.ghl_outreach_dnc() == (["pat@firm.example"], False)     # stale
    cfg.GHL_DNC_FILE.unlink()
    assert cfg.ghl_outreach_dnc()[0] == ["pat@firm.example"]            # missing: still the last good list


@pytest.mark.asyncio
async def test_listed_contact_gets_nothing_and_the_email_waits_approved(state):
    _write(["jane@acme.example"])
    pid = await seed_prospect(state, email="jane@acme.example")
    item = await state.add_outbox_item(prospect_id=pid, to_email="jane@acme.example", subject="hello there",
                                       body=BODY, send_at=_now_iso(), status="approved", kind="sequence")
    provider = FakeProvider()
    await make_sender(state, provider)._drain_due()
    row = await state.get_outbox_item(item)
    assert provider.sent == [] and row["status"] == "approved"            # never "failed": retried every cycle
    _write([])                                                            # the CRM stops emailing them
    await make_sender(state, provider)._drain_due()
    assert len(provider.sent) == 1


@pytest.mark.asyncio
async def test_stale_list_holds_first_emails_only_when_the_last_good_list_is_not_empty(state):
    _write(["someone@else.example"], age_min=120)                         # a CRM sequence is running, list stale
    pid = await seed_prospect(state, email="al@other.example")
    item = await state.add_outbox_item(prospect_id=pid, to_email="al@other.example", subject="hello there",
                                       body=BODY, send_at=_now_iso(), status="approved", kind="sequence")
    provider = FakeProvider()
    await make_sender(state, provider)._drain_due()
    assert provider.sent == [] and (await state.get_outbox_item(item))["status"] == "approved"
    _write(["someone@else.example"])                                      # fresh again
    await make_sender(state, provider)._drain_due()
    assert len(provider.sent) == 1


@pytest.mark.asyncio
async def test_empty_list_even_stale_changes_nothing(state):
    """Gate closed: the CRM list is empty, so Harvey sends exactly as before, whatever the file's age."""
    _write([], age_min=600)
    pid = await seed_prospect(state, email="al@other.example")
    await state.add_outbox_item(prospect_id=pid, to_email="al@other.example", subject="hello there",
                                body=BODY, send_at=_now_iso(), status="approved", kind="sequence")
    provider = FakeProvider()
    await make_sender(state, provider)._drain_due()
    assert len(provider.sent) == 1


def test_missing_file_and_empty_list_hold_nothing():
    cfg.GHL_DNC_FILE.unlink()
    assert cfg.crm_hold_reason("a@b.example", 1) == ""


@pytest.mark.asyncio
async def test_stale_crm_list_does_not_stall_follow_ups_to_people_not_on_it(state):
    _write(["other@firm.example"], age_min=120)
    pid = await seed_prospect(state, email="al@other.example", status="contacted")
    old = (datetime.now(timezone.utc) - timedelta(days=10)).replace(tzinfo=None).isoformat(timespec="seconds")
    first = await state.add_outbox_item(prospect_id=pid, to_email="al@other.example", subject="hello there", body=BODY,
                                        send_at=old, status="approved", kind="sequence", campaign_id="c1", step=1)
    await state.update_outbox_item(first, status="sent", sent_at=old)
    item = await state.add_outbox_item(prospect_id=pid, to_email="al@other.example", subject="Re: hello there", body=BODY,
                                       send_at=_now_iso(), status="approved", kind="sequence", campaign_id="c1", step=2)
    provider = FakeProvider()
    await make_sender(state, provider)._drain_due()
    assert len(provider.sent) == 1 and (await state.get_outbox_item(item))["status"] == "sent"
