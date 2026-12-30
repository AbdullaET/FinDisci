"""Scheduled runs: due periods, once-per-period claims, retries and the review job."""

from datetime import date, datetime, timedelta, timezone

import pytest
from flask import current_app

from findisci import scheduler
from findisci.agent import review as review_module
from findisci.agent.review import ReviewError
from findisci.extensions import db
from findisci.models import JOB_FAILED, JOB_OK, JOB_RUNNING, JobRun, Nudge, WeeklyReview, utc_naive
from tests.fake_anthropic import FakeClient, response, tool_use
from tests.test_review_agent import GOOD_REVIEW

MON_NOV_23_9AM = datetime(2026, 11, 23, 9, 0)


def submit(**changes):
    return response(tool_use("t1", "submit_review", {**GOOD_REVIEW, **changes}))


@pytest.mark.parametrize("now, monday", [
    (datetime(2026, 11, 23, 7, 59), date(2026, 11, 9)),   # Monday before 08:00: the week before last
    (datetime(2026, 11, 23, 8, 0), date(2026, 11, 16)),   # from 08:00: last week
    (datetime(2026, 11, 25, 22, 0), date(2026, 11, 16)),  # later in the week: still last week
    (datetime(2026, 11, 29, 23, 0), date(2026, 11, 16)),  # Sunday night: the week isn't over yet
])
def test_review_week_for(now, monday):
    assert scheduler.review_week_for(now) == (monday, monday + timedelta(days=6))


def test_review_hour_from_env(monkeypatch):
    monkeypatch.setenv("FINDISCI_REVIEW_HOUR", "19")
    assert scheduler.review_week_for(datetime(2026, 11, 23, 18, 0))[0] == date(2026, 11, 9)
    monkeypatch.setenv("FINDISCI_REVIEW_HOUR", "soon")
    assert scheduler.review_hour() == 8


def test_week_key():
    assert scheduler.week_key(date(2026, 11, 16)) == "2026-W47"
    assert scheduler.week_key(date(2026, 12, 28)) == "2026-W53"


def test_weekly_review_runs_once_and_nudges_when_the_model_speaks_up(eating_out_rule):
    client = FakeClient([submit(speak_up=True)])
    result = scheduler.job_weekly_review(MON_NOV_23_9AM, client=client)

    assert result.outcome == scheduler.RAN and result.period_key == "2026-W47"
    saved = WeeklyReview.query.one()
    assert (saved.week_start, saved.trigger, saved.speak_up) == (date(2026, 11, 16), "schedule", True)
    nudge = Nudge.query.one()
    assert nudge.dedupe_key == "review:2026-W47" and nudge.endpoint == "reviews.index"
    assert "16 Nov to 22 Nov is ready" in nudge.message
    run = JobRun.query.one()
    assert (run.job, run.period_key, run.status, run.attempts) == ("weekly_review", "2026-W47", JOB_OK, 1)

    # Again, an hour later: already done, and the (empty) fake model isn't called.
    again = scheduler.job_weekly_review(MON_NOV_23_9AM + timedelta(hours=1), client=FakeClient([]))
    assert again.outcome == scheduler.DONE
    assert WeeklyReview.query.count() == 1


def test_quiet_week_is_saved_without_a_nudge(eating_out_rule):
    result = scheduler.job_weekly_review(MON_NOV_23_9AM, client=FakeClient([submit(speak_up=False)]))
    assert result.outcome == scheduler.RAN and "quiet week" in result.message
    assert WeeklyReview.query.count() == 1 and Nudge.query.count() == 0


def test_code_overrides_the_model_when_a_rule_broke(eating_out_rule):
    # Week of 30 Nov: Eating out ended November at ₹4,202 of ₹4,000.
    now = datetime(2026, 12, 7, 9, 0)
    result = scheduler.job_weekly_review(now, client=FakeClient([submit(speak_up=False)]))
    assert result.outcome == scheduler.RAN
    nudge = Nudge.query.one()
    assert "A rule went over its limit that week." in nudge.message


def test_waits_without_recording_when_the_week_has_no_data(eating_out_rule):
    result = scheduler.job_weekly_review(datetime(2026, 12, 21, 9, 0), client=FakeClient([]))
    assert result.outcome == scheduler.WAITING and "No transactions" in result.message
    assert JobRun.query.count() == 0


def test_waits_without_recording_when_there_are_no_credentials(eating_out_rule, monkeypatch):
    def no_credentials():
        raise ReviewError("No Anthropic API credentials found.")
    monkeypatch.setattr(review_module, "make_client", no_credentials)
    result = scheduler.job_weekly_review(MON_NOV_23_9AM)
    assert result.outcome == scheduler.WAITING and "credentials" in result.message
    assert JobRun.query.count() == 0


def test_failures_are_retried_later_and_given_up_on(eating_out_rule):
    def broken_client():
        return FakeClient([response(stop_reason="max_tokens")])

    first = scheduler.job_weekly_review(MON_NOV_23_9AM, client=broken_client())
    assert first.outcome == scheduler.FAILED
    run = JobRun.query.one()
    assert (run.status, run.attempts) == (JOB_FAILED, 1)

    soon = scheduler.job_weekly_review(MON_NOV_23_9AM + timedelta(minutes=20), client=FakeClient([]))
    assert soon.outcome == scheduler.WAITING

    later = MON_NOV_23_9AM
    for attempt in (2, 3):
        later += scheduler.RETRY_AFTER + timedelta(minutes=1)
        assert scheduler.job_weekly_review(later, client=broken_client()).outcome == scheduler.FAILED
        db.session.refresh(run)
        assert run.attempts == attempt

    gave_up = scheduler.job_weekly_review(later + timedelta(hours=5), client=FakeClient([]))
    assert gave_up.outcome == scheduler.DONE and "Gave up after 3" in gave_up.message


def test_a_retry_can_succeed(eating_out_rule):
    scheduler.job_weekly_review(MON_NOV_23_9AM, client=FakeClient([response(stop_reason="max_tokens")]))
    later = MON_NOV_23_9AM + timedelta(hours=2)
    assert scheduler.job_weekly_review(later, client=FakeClient([submit()])).outcome == scheduler.RAN
    run = JobRun.query.one()
    assert (run.status, run.attempts) == (JOB_OK, 2)


def test_claim_is_once_per_period(app, owner):
    now = datetime(2026, 11, 23, 9, 0)
    run = scheduler.claim("demo", "p1", now)
    assert isinstance(run, JobRun) and run.status == JOB_RUNNING
    # Someone else is still running it.
    assert scheduler.claim("demo", "p1", now + timedelta(minutes=5))[0] == scheduler.BUSY
    # A run left "running" for hours crashed; it may be taken over.
    stale = scheduler.claim("demo", "p1", now + timedelta(hours=2))
    assert isinstance(stale, JobRun) and stale.attempts == 2
    scheduler.finish(stale, JOB_OK, "fine", now + timedelta(hours=2))
    assert scheduler.claim("demo", "p1", now + timedelta(hours=3))[0] == scheduler.DONE
    assert scheduler.claim("demo", "p2", now) is not None


def test_nudge_job_runs_once_an_hour(eating_out_rule):
    now = datetime(2026, 11, 24, 9, 10)
    first = scheduler.job_nudges(now)
    assert first.outcome == scheduler.RAN and first.period_key == "2026-11-24T09"
    assert first.message == "1 new nudge."
    assert scheduler.job_nudges(now + timedelta(minutes=30)).outcome == scheduler.DONE
    assert scheduler.job_nudges(now + timedelta(hours=1)).message == "0 new nudges."


def test_one_broken_job_does_not_stop_the_others(eating_out_rule, monkeypatch):
    def explode(**_):
        raise RuntimeError("bug")
    monkeypatch.setitem(scheduler.JOBS, "weekly_review", explode)
    results = scheduler.run_due_jobs(datetime(2026, 11, 24, 9, 0))
    outcomes = {r.job: r.outcome for r in results}
    assert outcomes == {"nudges": scheduler.RAN, "weekly_review": scheduler.FAILED}


def test_old_runs_are_pruned(app, owner):
    now = datetime(2026, 11, 24, 9, 0)
    old = scheduler.claim("demo", "old", now - timedelta(days=90))
    scheduler.finish(old, JOB_OK, "", now - timedelta(days=90))
    scheduler.claim("demo", "new", now)
    assert scheduler.prune_runs(now) == 1
    assert [r.period_key for r in JobRun.query] == ["new"]


def test_run_forever_rounds(eating_out_rule, monkeypatch):
    def no_credentials():
        raise ReviewError("No Anthropic API credentials found.")
    monkeypatch.setattr(review_module, "make_client", no_credentials)
    lines, sleeps = [], []
    scheduler.run_forever(15, echo=lines.append, sleep=sleeps.append, rounds=2)
    assert sleeps == [900]
    assert len(lines) == 4 and any("nudges" in line for line in lines)


def test_scheduled_run_command(eating_out_rule, monkeypatch):
    def no_credentials():
        raise ReviewError("No Anthropic API credentials found.")
    monkeypatch.setattr(review_module, "make_client", no_credentials)
    cli = current_app.test_cli_runner()

    result = cli.invoke(args=["scheduled-run", "--now", "2026-11-24T09:00"])
    assert result.exit_code == 0, result.output
    assert "nudges 2026-11-24T09: ran. 1 new nudge." in result.output
    assert "weekly_review 2026-W47: waiting. No Anthropic API credentials found." in result.output

    only = cli.invoke(args=["scheduled-run", "--now", "2026-11-24T10:00", "--job", "nudges"])
    assert "weekly_review" not in only.output

    bad = cli.invoke(args=["scheduled-run", "--now", "Tuesday"])
    assert bad.exit_code != 0 and "--now must look like" in bad.output


def test_utc_naive_reads_naive_times_as_local():
    local = datetime(2026, 11, 24, 9, 0)
    assert utc_naive(local) == local.astimezone(timezone.utc).replace(tzinfo=None)
    assert utc_naive(datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc)) == datetime(2026, 11, 24, 9, 0)
