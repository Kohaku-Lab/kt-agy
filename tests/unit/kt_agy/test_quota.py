"""``kt_agy/quota.py``: reading and caching account quota from ``agy``."""

import asyncio
import json

import pytest

from kt_agy.errors import (
    AcpAuthRequired,
    AgyError,
    AgyNoQuotaError,
    AgyProcessError,
    AgyVersionError,
)
from kt_agy.quota import (
    AgyQuota,
    QuotaBucket,
    QuotaCache,
    QuotaGroup,
    parse_quota_output,
    read_quota,
)


def test_parse_quota_output_normalizes_groups_buckets_and_tsv_fallback():
    raw = json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "description": "Shared weekly and 5h limits.",
                    "remaining_credits": 120.0,
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "g-wk",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 1.2,
                                    "reset_time": "2027-01-03T01:53:01Z",
                                },
                                {
                                    "name": "Requests",
                                    "remaining_amount": 15.0,
                                },
                                {
                                    "id": "g-off",
                                    "name": "Five Hour Limit Remaining",
                                    "disabled": True,
                                },
                            ],
                        }
                    ],
                },
            },
        }
    )
    quota = parse_quota_output(f"Fetching...\n{raw}\n")
    assert quota.description == "Shared weekly and 5h limits."
    assert quota.remaining_credits == 120
    assert len(quota.groups) == 1
    buckets = quota.groups[0].buckets
    assert buckets[0].remaining_fraction == 1.0
    assert buckets[0].window == "weekly"
    assert buckets[1].remaining_amount == 15
    assert buckets[1].id == "gemini-models-requests-1"
    assert buckets[2].disabled is True

    tsv = json.dumps(
        {
            "status": "SUCCESS",
            "response": (
                "Gemini Models\tWeekly Limit Remaining\t81%\t2027-01-03T01:53:01Z\n"
                "Gemini Models\tCounted\t25 remaining\t\n"
                "Claude\t5h\tdisabled\t\n"
                "Claude\tPreview\tquota info unavailable\t\n"
            ),
        }
    )
    fallback = parse_quota_output(tsv)
    assert [g.name for g in fallback.groups] == ["Gemini Models", "Claude"]
    assert fallback.groups[0].buckets[0].remaining_fraction == pytest.approx(0.81)
    assert fallback.groups[0].buckets[1].remaining_amount == 25
    assert fallback.groups[1].buckets[0].disabled is True
    assert fallback.groups[1].buckets[1].remaining_fraction is None


def test_parse_quota_output_reports_error_status():
    with pytest.raises(AcpAuthRequired):
        parse_quota_output(json.dumps({"status": "ERROR", "error": "Not signed in"}))
    with pytest.raises(AgyError, match="API key"):
        parse_quota_output(
            json.dumps(
                {"status": "ERROR", "error": {"message": "API key has no quota"}}
            )
        )


async def test_read_quota_from_usage_subcommand_and_legacy_fallback(fake_agy):
    quota = await read_quota(str(fake_agy.binary))
    assert fake_agy.usage_calls() == [["usage", "--json"]]
    assert [g.name for g in quota.groups] == ["Gemini Models", "Claude and GPT models"]
    assert quota.groups[0].buckets[0].remaining_fraction == pytest.approx(0.81)
    assert quota.groups[1].buckets[1].disabled is True
    assert fake_agy.received() == []

    fake_agy.quota("legacy")
    legacy = await read_quota(str(fake_agy.binary))
    assert fake_agy.usage_calls()[-2:] == [
        ["usage", "--json"],
        ["-p", "/usage", "--output-format", "json"],
    ]
    assert len(legacy.groups) == 2


async def test_read_quota_handles_credits_tsv_and_errors(fake_agy):
    fake_agy.quota("credits")
    credits = await read_quota(str(fake_agy.binary))
    assert credits.remaining_credits == 250
    assert credits.groups[0].buckets[0].remaining_amount == 40
    assert credits.groups[0].buckets[1].remaining_fraction is None

    fake_agy.quota("tsv")
    tsv = await read_quota(str(fake_agy.binary))
    assert len(tsv.groups) == 2

    fake_agy.quota("auth")
    for version, command in (("1.5.20", "agy acp --login"), ("1.6.7", "agy login")):
        fake_agy.version(version)
        with pytest.raises(AcpAuthRequired) as signed_out:
            await read_quota(str(fake_agy.binary))
        assert signed_out.value.command == command

    fake_agy.quota("apikey")
    with pytest.raises(AgyNoQuotaError, match="GEMINI_API_KEY"):
        await read_quota(str(fake_agy.binary))

    fake_agy.quota("badjson")
    with pytest.raises(AgyProcessError, match="Cannot read agy usage JSON"):
        await read_quota(str(fake_agy.binary))

    asked = len(fake_agy.usage_calls())
    fake_agy.version("1.4.9")
    with pytest.raises(AgyVersionError):
        await read_quota(str(fake_agy.binary))
    assert len(fake_agy.usage_calls()) == asked


async def test_quota_cache_shares_inflight_fetches_and_respects_force():
    calls = []
    gate = asyncio.Event()
    sample = AgyQuota(
        groups=(
            QuotaGroup(
                "Gemini Models", buckets=(QuotaBucket("w", "Weekly", "weekly", 0.5),)
            ),
        )
    )

    async def fetch(binary):
        calls.append(binary)
        await gate.wait()
        return sample

    cache = QuotaCache(fetch, ttl=60.0)
    first = asyncio.create_task(cache.get("/bin/agy"))
    second = asyncio.create_task(cache.get("/bin/agy"))
    await asyncio.sleep(0.02)
    gate.set()
    assert await first == sample and await second == sample
    assert calls == ["/bin/agy"]
    await cache.get("/bin/agy")
    assert calls == ["/bin/agy"]
    await cache.get("/bin/agy", force=True)
    assert calls == ["/bin/agy", "/bin/agy"]


async def test_quota_cache_keeps_a_failure_and_drops_the_figures_before_it():
    """A signed-out agy is not started for every look, nor shown with its old figures."""
    answers = [AgyQuota(groups=()), AcpAuthRequired("auth"), AgyQuota(groups=())]
    calls = []

    async def fetch(binary):
        calls.append(binary)
        answer = answers[len(calls) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    cache = QuotaCache(fetch, ttl=60.0)
    await cache.get(None)
    with pytest.raises(AcpAuthRequired):
        await cache.get(None, force=True)
    with pytest.raises(AcpAuthRequired):
        await cache.get(None)
    assert len(calls) == 2
    assert await cache.get(None, force=True) == answers[2]
