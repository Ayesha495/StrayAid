"""AI confidence score for a rescue case (0-100), shown on Stitch screens 9-11.

    score = round(100 * (0.5 * photo + 0.3 * community + 0.2 * reports) * freshness)

- photo: the detector's animal confidence (0-1), combined across every report photo as
  "chance that at least one photo shows an animal": 1 - (1 - c1)(1 - c2)... One photo is
  just its own confidence; more photos of the same animal strengthen it.
- community: how people who checked the case on the map answered "Is this animal still
  there?" (CaseVerification): (confirmations + 1) / (confirmations + disputes + 2). It is
  0.5 before anyone answers and moves towards 1 or 0 as answers come in. Someone within
  NEARBY_METERS of the spot counts 1; anyone further away (or who didn't share their
  location) counts NEARBY_WEIGHT_FAR, since they're less likely to have seen the animal.
  Reporters can't verify their own case, and they don't choose its severity either.
- reports: 1 report 0.33, 2 reports 0.67, 3 or more 1
- freshness: 1 for the first 6 hours after the latest sighting, then falls in a straight
  line to 0.5 at 72 hours, and never lower. It only counts while no organization has
  responded: once a case is accepted the clock stops. A new report or a confirmation
  restarts it, because it shows the animal is still there.

Reports whose photo doesn't show an animal (detector confidence below 0.3) are refused
when submitted, to keep out false reports. `possibly_invalid` is set when the photo score
is that low (older reports) or when the community mostly says the animal isn't there.

"reports" counts different people: one person reporting the same spot again doesn't
strengthen the score (and their new report starts a new case, see case_matcher.py).

Severity: a case starts at medium. People who confirm a case can say it needs urgent help;
urgent confirmations worth URGENT_HIGH raise it to high and URGENT_CRITICAL to critical
(which alerts nearby organizations). It never drops back on its own.
"""

import threading
import time

from django.utils import timezone

POSSIBLY_INVALID_BELOW = 0.3
# A new report's photo needs at least this animal confidence to be accepted.
ANIMAL_REQUIRED = POSSIBLY_INVALID_BELOW

FRESH_HOURS = 6
FLOOR_HOURS = 72
FRESHNESS_FLOOR = 0.5

# Community verification (see the module docstring).
NEARBY_METERS = 1000
NEARBY_WEIGHT_FAR = 0.5
NEUTRAL_COMMUNITY = 0.5
DISPUTED_BELOW = 0.3
VERIFIED_FROM = 0.6
URGENT_HIGH = 1.0
URGENT_CRITICAL = 2.0


def report_weight(report_count):
    if report_count >= 3:
        return 1.0
    if report_count == 2:
        return 0.67
    if report_count == 1:
        return 0.33
    return 0.0


def combined_photo_confidence(confidences):
    """Chance that at least one photo shows an animal (None if no photo was scored)."""
    scored = [min(max(value, 0.0), 1.0) for value in confidences if value is not None]
    if not scored:
        return None
    miss = 1.0
    for value in scored:
        miss *= 1.0 - value
    return 1.0 - miss


def verification_weight(verification):
    """A nearby answer counts fully; a far-away or location-less one counts less."""
    distance = verification.distance_m
    return 1.0 if distance is not None and distance <= NEARBY_METERS else NEARBY_WEIGHT_FAR


def community_summary(verifications):
    """Counts and weights of the community's answers on one case."""
    from rescue.models import CaseVerification

    confirmed = disputed = urgent = 0.0
    counts = {"confirmations": 0, "disputes": 0, "urgent": 0, "nearby": 0}
    for verification in verifications:
        weight = verification_weight(verification)
        counts["nearby"] += weight == 1.0
        if verification.response == CaseVerification.CONFIRMED:
            confirmed += weight
            counts["confirmations"] += 1
            if verification.urgent:
                urgent += weight
                counts["urgent"] += 1
        else:
            disputed += weight
            counts["disputes"] += 1
    community = (confirmed + 1) / (confirmed + disputed + 2)
    if not counts["confirmations"] and not counts["disputes"]:
        status = "unverified"
    elif community >= VERIFIED_FROM:
        status = "verified"
    elif community <= 1 - VERIFIED_FROM:
        status = "disputed"
    else:
        status = "mixed"
    return {**counts, "weight": round(community, 4), "urgent_weight": urgent, "status": status}


def community_severity(current, urgent_weight):
    """The case severity after urgent confirmations: raised, never lowered."""
    from rescue.models import SEVERITY_ORDER

    if urgent_weight >= URGENT_CRITICAL:
        target = "critical"
    elif urgent_weight >= URGENT_HIGH:
        target = "high"
    else:
        return current
    rank = SEVERITY_ORDER.index(current) if current in SEVERITY_ORDER else 0
    return target if SEVERITY_ORDER.index(target) > rank else current


def freshness_factor(hours_unanswered):
    if hours_unanswered <= FRESH_HOURS:
        return 1.0
    slope = (1.0 - FRESHNESS_FLOOR) / (FLOOR_HOURS - FRESH_HOURS)
    return max(FRESHNESS_FLOOR, 1.0 - slope * (hours_unanswered - FRESH_HOURS))


def compute_confidence_score(detector_confidence, community, report_count, freshness=1.0):
    detector = min(max(detector_confidence or 0.0, 0.0), 1.0)
    community = NEUTRAL_COMMUNITY if community is None else min(max(community, 0.0), 1.0)
    value = 0.5 * detector + 0.3 * community + 0.2 * report_weight(report_count)
    return round(100 * value * freshness)


def is_possibly_invalid(detector_confidence):
    return (detector_confidence or 0.0) < POSSIBLY_INVALID_BELOW


def answered_at(case):
    """When an organization first responded (the case left "reported"), or None."""
    if case.status == "reported":
        return None
    first_response = case.updates.exclude(status__in=["", "reported"]).order_by("created_at").first()
    return first_response.created_at if first_response else case.updated_at


def score_breakdown(case, now=None):
    """Every input to the case score, for saving it and for explaining it on screen 11."""
    from rescue.models import CaseVerification

    reports = list(case.reports.all())
    verifications = list(case.verifications.all())
    reporter_count = len({report.user_id for report in reports})
    photo = combined_photo_confidence([report.ai_animal_confidence for report in reports])
    community = community_summary(verifications)
    # The latest sighting: a new report, or someone confirming the animal is still there.
    latest_sighting = max(
        [report.created_at for report in reports]
        + [item.updated_at for item in verifications if item.response == CaseVerification.CONFIRMED],
        default=case.created_at,
    )
    responded = answered_at(case)
    # The clock runs from the latest sighting until an organization responds (or until now).
    end = responded or now or timezone.now()
    hours = max(0.0, (end - latest_sighting).total_seconds() / 3600)
    freshness = freshness_factor(hours)
    return {
        "photo": photo,
        "photo_count": sum(1 for report in reports if report.ai_animal_confidence is not None),
        "community": community["weight"],
        "verification": community,
        "report_count": reporter_count,
        "reports": report_weight(reporter_count),
        "hours_unanswered": round(hours, 1),
        "answered": responded is not None,
        "freshness": round(freshness, 4),
        "score": None
        if photo is None
        else compute_confidence_score(photo, community["weight"], reporter_count, freshness),
    }


def score_report(report):
    """Run the animal detector on a report's photo and store what it found.
    Returns False if the detector isn't available."""
    from rescue.ai.detector import UnreadablePhoto, detect_animal

    if not report.image:
        return False
    try:
        with report.image.open("rb") as image_file:
            result = detect_animal(image_file)
    except UnreadablePhoto:
        return False
    if result is None:
        return False
    report.ai_animal_confidence = result["confidence"]
    report.ai_animal_label = result["label"]
    report.ai_box = result["box"]
    report.save(update_fields=["ai_animal_confidence", "ai_animal_label", "ai_box"])
    return True


def best_scored_report(case):
    """The case's report with the strongest animal detection (None if none were scored)."""
    scored = [report for report in case.reports.all() if report.ai_animal_confidence is not None]
    return max(scored, key=lambda report: report.ai_animal_confidence, default=None)


def score_new_report(report):
    """Score a just-saved report. Once the model is loaded this is instant and done in the
    request; while the server is still loading it, the report is scored in the background
    so the reporter isn't kept waiting. Returns True if the score is already up to date."""
    from django.conf import settings

    from rescue.ai.detector import is_ready

    if is_ready() or not getattr(settings, "AI_SCORE_IN_BACKGROUND", True):
        score_report(report)
        refresh_case_score(report.case)
        return True

    threading.Thread(target=_score_in_background, args=(report.pk,), daemon=True).start()
    return False


def _score_in_background(report_id):
    from django.db import connection

    from rescue.models import Report

    try:
        report = Report.objects.select_related("case").get(pk=report_id)
        score_report(report)
        refresh_case_score(report.case)
    finally:
        connection.close()


def refresh_case_score(case, now=None):
    """Recalculate and save the case score. Unscored cases keep a null score.
    Returns True if anything changed."""
    breakdown = score_breakdown(case, now)
    score = breakdown["score"]
    invalid = (breakdown["photo"] is not None and is_possibly_invalid(breakdown["photo"])) or (
        breakdown["community"] < DISPUTED_BELOW
    )
    if case.confidence_score == score and case.possibly_invalid == invalid:
        return False
    case.confidence_score = score
    case.possibly_invalid = invalid
    case.save(update_fields=["confidence_score", "possibly_invalid"])
    return True


def refresh_unanswered_scores(now=None):
    """Re-save the scores of cases still waiting for an organization, since those fall
    over time. Answered cases are frozen, so they never need this."""
    from rescue.models import Case

    changed = 0
    for case in Case.objects.filter(status="reported", confidence_score__isnull=False).prefetch_related(
        "reports", "verifications"
    ):
        changed += refresh_case_score(case, now)
    return changed


# Lists that sort by score call this; it does the refresh at most every few minutes per
# server process, so no scheduled job is needed.
REFRESH_EVERY_SECONDS = 600
# None until the first refresh. (Not 0.0: the monotonic clock can start near zero after a
# reboot, which would skip the first refresh for ten minutes.)
_last_refresh = None
_refresh_lock = threading.Lock()


def _refresh_is_due():
    return _last_refresh is None or time.monotonic() - _last_refresh >= REFRESH_EVERY_SECONDS


def refresh_unanswered_scores_if_due():
    global _last_refresh
    if not _refresh_is_due():
        return
    with _refresh_lock:
        if not _refresh_is_due():
            return
        _last_refresh = time.monotonic()
    refresh_unanswered_scores()
    # Same cadence: warn teams about overdue cases and release the abandoned ones.
    from .accountability import enforce_deadlines

    enforce_deadlines()
