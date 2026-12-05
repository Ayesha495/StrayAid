"""Holding rescue teams to a case they accepted.

A team that accepts a case and then posts nothing (no status change, no note) for two days is
told the case is overdue. After three days the case goes back to the open pool, so another
team can take the animal, and its reporters are told. Each release is kept as a CaseRelease
and counts against the team's public track record.

Nothing is scheduled: this runs with the score refresh that case lists already trigger
(scoring.refresh_unanswered_scores_if_due).
"""
from datetime import timedelta
from statistics import median

from django.db import transaction
from django.utils import timezone

OVERDUE_AFTER = timedelta(hours=48)
RELEASE_AFTER = timedelta(hours=72)
ACTIVE_STATUSES = ("assigned", "in_progress")


def last_activity(case):
    """When the case last moved or got a note; its report time if never."""
    times = [update.created_at for update in case.updates.all()]
    return max(times, default=case.created_at)


def deadlines(case, now=None):
    """(overdue, release_at) for a case a team is working on; (False, None) otherwise."""
    if case.status not in ACTIVE_STATUSES or not case.organization_id:
        return False, None
    now = now or timezone.now()
    last = last_activity(case)
    return now - last >= OVERDUE_AFTER, last + RELEASE_AFTER


def enforce_deadlines(now=None):
    """Warn teams about overdue cases and release the ones past three days. Returns
    (warned, released) counts."""
    from rescue.models import Case

    now = now or timezone.now()
    warned = released = 0
    cases = Case.objects.filter(status__in=ACTIVE_STATUSES, organization__isnull=False).select_related("organization")
    for case in cases.prefetch_related("updates"):
        quiet = now - last_activity(case)
        if quiet >= RELEASE_AFTER:
            released += _release(case, now)
        elif quiet >= OVERDUE_AFTER and not case.overdue_warned_at:
            _warn(case, now)
            warned += 1
    return warned, released


def _warn(case, now):
    from notifications.services import notify_users
    from rescue.models import Case

    Case.objects.filter(pk=case.pk).update(overdue_warned_at=now)
    release_at = timezone.localtime(last_activity(case) + RELEASE_AFTER)
    notify_users(
        [case.organization.user_id],
        title="Case overdue",
        body=(
            f"Case {case.reference} has had no update for two days. Post an update by "
            f"**{release_at:%d %b, %I:%M %p}** or it goes back to other rescue teams."
        ),
        data={"type": "case_overdue", "case_id": case.pk},
    )


def _release(case, now):
    from notifications.services import notify_users
    from notifications.signals import case_audience
    from rescue.models import Case, CaseRelease, CaseUpdate

    from .scoring import refresh_case_score

    organization = case.organization
    with transaction.atomic():
        # A team posting an update at this very moment wins: re-check under the lock.
        locked = Case.objects.select_for_update().filter(pk=case.pk, organization=organization, status__in=ACTIVE_STATUSES).first()
        if not locked or now - last_activity(locked) < RELEASE_AFTER:
            return 0
        CaseRelease.objects.create(case=locked, organization=organization, created_at=now)
        # .update() skips the save signals: this release writes its own history entry and notices.
        Case.objects.filter(pk=locked.pk).update(status="reported", organization=None, assigned_to=None, overdue_warned_at=None)
        CaseUpdate.objects.create(
            case=locked,
            status="reported",
            message=f"{organization.name} posted no update for three days, so the case is open again for other rescue teams.",
            created_at=now,
        )
    locked.refresh_from_db()
    refresh_case_score(locked, now)

    reporters, followers = case_audience(locked)
    data = {"type": "case_status", "case_id": locked.pk, "status": "reported"}
    notify_users(
        list(reporters | followers),
        title="Rescue Update",
        body=f"Case {locked.reference} is open again: **{organization.name}** didn't update it for three days, so other rescue teams nearby can take it.",
        data=data,
    )
    notify_users(
        [organization.user_id],
        title="Case released",
        body=f"Case {locked.reference} went back to open reports after three days without an update.",
        data=data,
    )
    return 1


def response_hours(case):
    """Hours from the report until a team accepted it, or None if no team has."""
    accepted = min((update.created_at for update in case.updates.all() if update.status == "assigned"), default=None)
    return (accepted - case.created_at).total_seconds() / 3600 if accepted else None


def track_record(organization, now=None):
    """The team's public record: what it took on, what it finished, how fast it answers."""
    from rescue.models import Case

    now = now or timezone.now()
    cases = list(Case.objects.filter(organization=organization).prefetch_related("updates").select_related("animal"))
    hours = [value for value in (response_hours(case) for case in cases) if value is not None]
    homes = sum(
        1
        for case in cases
        if case.status == "closed"
        and (
            getattr(getattr(case, "animal", None), "status", None) == "adopted"
            or (getattr(case, "animal", None) is None and any(update.status == "adoption" for update in case.updates.all()))
        )
    )
    released = organization.case_releases.count()
    return {
        "accepted": len(cases) + released,
        "rescued": sum(1 for case in cases if case.status in ("rescued", "adoption", "closed")),
        "homes_found": homes,
        "median_response_hours": round(median(hours), 1) if hours else None,
        "overdue_now": sum(1 for case in cases if deadlines(case, now)[0]),
        "released": released,
    }

