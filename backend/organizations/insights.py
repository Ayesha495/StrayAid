"""The infographic parts of an organization's dashboard: what the team has achieved, where the
animals still waiting are and how urgent they are, and the stories of animals it rehomed."""
import re

from core.media import media_url
from rescue.models import SEVERITY_ORDER, Case
from rescue.utils.accountability import track_record

WAITING = "waiting"
RESCUED = "rescued"
# Cases a team has finished the rescue on (the animal is safe).
RESCUED_STATUSES = ("rescued", "adoption", "closed")
# A Google plus code ("J672+H22") is an address of last resort, not a place people recognise.
PLUS_CODE = re.compile(r"^[A-Z0-9]{4,}\+[A-Z0-9]{2,}$")


def area_name(raw):
    """"G-11/2, Islamabad" -> "G-11"; "" when there is no usable place name."""
    name = (raw or "").split(",")[0].strip()
    name = re.sub(r"/\d+$", "", name)
    return "" if not name or PLUS_CODE.match(name) else name


def dashboard_insights(organization, request, within_radius):
    """impact, areas, heat and stories for the dashboard. `within_radius(case)` says whether an
    unclaimed case is inside the team's service area (only those are the team's to see)."""
    own = list(Case.objects.filter(organization=organization).only("id", "area", "status", "severity", "latitude", "longitude"))
    open_nearby = [
        case
        for case in Case.objects.filter(organization__isnull=True, status="reported").only("id", "area", "severity", "latitude", "longitude", "status")
        if within_radius(case)
    ]
    waiting = open_nearby + [case for case in own if case.status in ("assigned", "in_progress")]
    rescued = [case for case in own if case.status in RESCUED_STATUSES]

    impact = track_record(organization)
    impact["areas_covered"] = len({area_name(case.area) for case in own if area_name(case.area)})
    impact["waiting"] = len(waiting)

    return {
        "impact": impact,
        "areas": _areas(waiting, rescued),
        "heat": [_point(case, WAITING) for case in waiting] + [_point(case, RESCUED) for case in rescued],
        "stories": _stories(organization, request),
    }


def _areas(waiting, rescued, limit=8):
    rows = {}

    def row(case):
        name = area_name(case.area)
        if not name:
            return None
        return rows.setdefault(name, {"area": name, "waiting": {level: 0 for level in SEVERITY_ORDER}, "rescued": 0})

    for case in waiting:
        if (entry := row(case)) is not None:
            entry["waiting"][case.severity if case.severity in SEVERITY_ORDER else "medium"] += 1
    for case in rescued:
        if (entry := row(case)) is not None:
            entry["rescued"] += 1

    # Most urgent first: critical outweighs any number of lower ones, then the count waiting.
    def urgency(entry):
        counts = entry["waiting"]
        return tuple(counts[level] for level in reversed(SEVERITY_ORDER)) + (entry["rescued"],)

    return sorted(rows.values(), key=urgency, reverse=True)[:limit]


def _point(case, group):
    # About 100 m: enough for a heat map, without pinpointing anyone's street door.
    return {"lat": round(case.latitude, 3), "lng": round(case.longitude, 3), "group": group, "severity": case.severity}


def _stories(organization, request, limit=4):
    from animals.models import Animal

    adopted = (
        Animal.objects.filter(organization=organization, status=Animal.STATUS_ADOPTED)
        .exclude(image="")
        .exclude(image__isnull=True)
        .select_related("case")
        .prefetch_related("status_changes")
        .order_by("-updated_at")[:limit]
    )
    stories = []
    for animal in adopted:
        homed = next((change.created_at for change in animal.status_changes.all() if change.to_status == Animal.STATUS_ADOPTED), animal.updated_at)
        found = animal.case.created_at if animal.case_id else animal.created_at
        stories.append({
            "id": animal.id,
            "name": animal.name,
            "species": animal.species,
            "image": media_url(request, animal.image),
            "area": area_name(animal.case.area) if animal.case_id else "",
            "found_on": found,
            "home_on": homed,
            "days_to_home": max((homed - found).days, 0),
            "story": animal.description,
        })
    return stories
