"""Months of past rescues for the demo organizations, so the dashboard's numbers, areas, heat
map and charts look like a team that has been working for a while. Part of seed_demo_data.

Every case here is reported by one of the COMMUNITY accounts below, so a re-run deletes and
rebuilds exactly these cases and nothing else. Numbers are deliberately modest: a small
volunteer team in a city rescues a few animals a week, not hundreds.
"""
import math
import random
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone

from accounts.models import DEMO_EMAIL_DOMAIN, User
from animals.models import Animal, AnimalStatusChange
from organizations.models import Organization
from rescue.models import Case, CaseRelease, CaseUpdate, Report
from rescue.signals import STATUS_MESSAGES

# Neighbourhoods each team works in, with a rough centre (lat, lng).
AREAS = {
    "Ducky paws Rescue": {
        # The same places (and spots) the rest of the seed uses for this team.
        "Kahuta Bazaar": (33.5925, 73.4890), "Hospital Road": (33.5961, 73.4851), "Lehtrar Road": (33.6052, 73.4975),
        "Narh Mor": (33.5824, 73.4793), "Kahuta Hill Road": (33.6003, 73.5049), "Kahuta Bus Stand": (33.5869, 73.4925),
    },
    "Paws & Care Rescue": {
        "F-6": (33.7250, 73.0750), "F-7": (33.7205, 73.0550), "F-8": (33.7100, 73.0350), "G-6": (33.7100, 73.0900),
        "G-7": (33.7000, 73.0700), "G-8": (33.6900, 73.0500), "G-9": (33.6800, 73.0300), "I-8": (33.6650, 73.0750),
    },
    "Hope Animal Shelter": {
        "Saddar": (33.5970, 73.0480), "Satellite Town": (33.6400, 73.0700), "Raja Bazaar": (33.6150, 73.0650),
        "Chaklala": (33.5900, 73.0800), "Westridge": (33.6050, 73.0200), "Commercial Market": (33.6350, 73.0750),
    },
    "Margalla Animal Welfare": {
        "E-11": (33.7000, 72.9700), "F-10": (33.6950, 73.0100), "F-11": (33.6850, 72.9900), "G-10": (33.6700, 73.0100),
    },
    "Safe Haven Rescue": {
        "G-11": (33.6650, 72.9900), "G-10": (33.6700, 73.0100), "I-10": (33.6450, 73.0400), "I-9": (33.6550, 73.0600),
    },
}

# Past rescues per team, open reports waiting near it right now, and cases it let lapse.
SIZES = {
    "Ducky paws Rescue": (138, 9, 2),
    "Paws & Care Rescue": (116, 11, 3),
    "Hope Animal Shelter": (72, 7, 2),
    "Margalla Animal Welfare": (58, 5, 1),
    "Safe Haven Rescue": (44, 5, 1),
}

# People who report strays now and then: they own every case made here.
COMMUNITY = [
    ("ayesha.noor", "Ayesha", "Noor"), ("imran.shah", "Imran", "Shah"), ("mehwish.ali", "Mehwish", "Ali"),
    ("danish.akhtar", "Danish", "Akhtar"), ("rabia.siddiq", "Rabia", "Siddiq"), ("kamran.butt", "Kamran", "Butt"),
    ("nida.farooq", "Nida", "Farooq"), ("asad.mirza", "Asad", "Mirza"), ("sana.javed", "Sana", "Javed"),
    ("waqas.ahmed", "Waqas", "Ahmed"), ("amna.yousaf", "Amna", "Yousaf"), ("faisal.rehman", "Faisal", "Rehman"),
]

# Animals that found homes, for the dashboard's rescue stories. Team's own Stitch images only.
STORIES = {
    "Ducky paws Rescue": [
        ("Sultan", "Dog", "27_s3_a_joyful_smiling_family_outdoors_in.jpg",
         "Found near {area} with a deep cut on his shoulder. Six weeks of dressings later he went home with a family of four, and the kids say he is now the boss of the park."),
        ("Badal", "Dog", "18_s21_rescued_street_dog_in_golden_sunlight.jpg",
         "Reported limping along {area} in the rain. An X-ray showed a cracked paw; after a month of rest he was adopted by a retired teacher who walks him every evening."),
        ("Chini", "Cat", "20_s23_close_up_portrait_of_a_vulnerable.jpg",
         "One of three kittens found in a drain near {area}. Bottle-fed by our volunteers for three weeks, she now sleeps on a sofa in Rawalpindi."),
        ("Sheru", "Dog", "21_s24_a_portrait_shot_of_an_injured.jpg",
         "Hit by a motorbike on {area}. His front leg healed in a splint, and the shopkeeper who first called us came back to adopt him."),
    ],
    "Paws & Care Rescue": [
        ("Mithu", "Cat", "32_s3_young_abandoned_grey_tabby_cat_nestled.jpg",
         "Left in a cardboard box in {area} with a neighbour's note asking for help. Dewormed, vaccinated and adopted by a family of students two weeks later."),
        ("Tiger", "Dog", "33_s7_rescue_animal_dog_looking_at_camera.jpg",
         "Living under a parked car in {area}, too scared to come out. It took three visits and a lot of biscuits; he now has a garden and a family in E-7."),
        ("Gulabo", "Cat", "25_s24_a_small_calico_kitten_playing_safely.jpg",
         "Found alone and dehydrated behind a bakery in {area}. Our volunteer fostered her until she was strong, and she was adopted at her first open day."),
    ],
}

TROUBLE = {
    "critical": [("Hit by a car", "was hit by a car and can't stand. Bleeding from the back leg."),
                 ("Badly injured", "has a deep wound on the neck and is very weak.")],
    "high": [("Injured", "is limping badly and won't put weight on one leg."),
             ("Sick", "is lying in the same spot since morning, eyes and nose running.")],
    "medium": [("Limping", "is limping but still walking around, looks hungry."),
               ("Skin infection", "has patches of missing fur and keeps scratching.")],
    "low": [("Thin", "looks underweight but is alert and friendly."),
            ("Lost", "seems lost, has an old collar but no tag.")],
}
SEVERITY_WEIGHTS = [("critical", 12), ("high", 28), ("medium", 45), ("low", 15)]


def _pick(rng, weighted):
    return rng.choices([value for value, _ in weighted], [weight for _, weight in weighted])[0]


def _near(rng, centre, spread=0.004):
    return centre[0] + rng.uniform(-spread, spread), centre[1] + rng.uniform(-spread, spread)


def _new_case(rng, organization, area, centre, reporter, severity, created, status):
    species = "Dog" if rng.random() < 0.64 else "Cat"
    label, detail = rng.choice(TROUBLE[severity])
    lat, lng = _near(rng, centre)
    city = organization.city or "Islamabad"
    case = Case.objects.create(
        # Not "Dog — Area": the main seed finds its own cases by titles shaped like that.
        title=f"{label} {species.lower()} at {area}",
        description=f"A {species.lower()} near {area} {detail}",
        latitude=lat, longitude=lng, species=species.lower(), area=f"{area}, {city}",
        severity=severity, status=status, reported_by=reporter,
        organization=organization if status != "reported" else None,
        assigned_to=organization.user if status != "reported" else None,
    )
    # .update() so the history below is the case's only history (the save signal adds one).
    Case.objects.filter(pk=case.pk).update(created_at=created)
    case.updates.all().delete()
    case.created_at = created
    return case


def _history(case, organization, steps):
    """steps: [(status, when)], already in order."""
    CaseUpdate.objects.bulk_create([
        CaseUpdate(case=case, status=status, created_at=when,
                   message=STATUS_MESSAGES[status].format(organization=organization.name))
        for status, when in steps
    ])


def _response_hours(rng, severity):
    hours = math.exp(rng.gauss(math.log(2.4), 0.7)) * (0.5 if severity == "critical" else 1)
    return min(max(hours, 0.3), 20)


def _seed_stories(rng, organization, adopted_cases):
    """Give a few adopted cases a full animal profile with a photo and a short story."""
    images = settings.DEMO_OWN_IMAGES_DIR
    for name, species, image, story in STORIES.get(organization.name, []):
        case = next((case for case in adopted_cases if case.species == species.lower() and not hasattr(case, "animal_made")), None)
        if not case:
            continue
        case.animal_made = True
        home = case.updates.get(status="closed").created_at
        animal = Animal.objects.create(
            case=case, organization=organization, name=name, species=species, status=Animal.STATUS_ADOPTED,
            description=story.format(area=case.area.split(",")[0]), health="healthy",
            vaccinated=True, vaccines=["Rabies", "DHPP" if species == "Dog" else "FVRCP"], sterilized=True,
            age=rng.randint(1, 4) if species == "Dog" else 0, gender=rng.choice(["Male", "Female"]),
            image=ContentFile((images / image).read_bytes(), name=image),
        )
        change = AnimalStatusChange.objects.create(animal=animal, from_status=Animal.STATUS_ADOPTABLE, to_status=Animal.STATUS_ADOPTED, note="Adopted.")
        AnimalStatusChange.objects.filter(pk=change.pk).update(created_at=home)
        Animal.objects.filter(pk=animal.pk).update(created_at=case.created_at + timedelta(hours=8), updated_at=home)


def seed_history(stdout, password):
    now = timezone.now()
    reporters = []
    for username, first, last in COMMUNITY:
        user, _ = User.objects.get_or_create(
            email=f"{username}{DEMO_EMAIL_DOMAIN}",
            defaults={"username": username.replace(".", "_"), "first_name": first, "last_name": last},
        )
        user.set_password(password)
        user.save()
        reporters.append(user)
    Case.objects.filter(reported_by__in=reporters).delete()

    photos = {
        species: list(
            Report.objects.filter(ai_animal_label=species, user__email__endswith=DEMO_EMAIL_DOMAIN)
            .exclude(image="").values_list("image", flat=True).distinct()
        )
        for species in ("dog", "cat")
    }

    made = 0
    for name, areas in AREAS.items():
        organization = Organization.objects.filter(name__iexact=name).first()
        if not organization:
            continue
        rng = random.Random(name)
        past, waiting, lapsed = SIZES[name]
        places = list(areas.items())
        finished = []

        for _ in range(past):
            area, centre = rng.choice(places)
            severity = _pick(rng, SEVERITY_WEIGHTS)
            # Spread over eight months, a little busier lately.
            created = now - timedelta(days=240 * rng.random() ** 1.3, hours=rng.uniform(0, 12)) - timedelta(days=21)
            case = _new_case(rng, organization, area, centre, rng.choice(reporters), severity, created, "closed")
            accepted = created + timedelta(hours=_response_hours(rng, severity))
            on_way = accepted + timedelta(minutes=rng.randint(20, 240))
            rescued = on_way + timedelta(minutes=rng.randint(30, 180))
            steps = [("reported", created), ("assigned", accepted), ("in_progress", on_way), ("rescued", rescued)]
            if rng.random() < 0.48:
                listed = rescued + timedelta(days=rng.randint(8, 30))
                steps += [("adoption", listed), ("closed", listed + timedelta(days=rng.randint(4, 25)))]
            else:
                # Treated and returned to its street, or kept by a neighbour.
                steps.append(("closed", rescued + timedelta(days=rng.randint(3, 20))))
            steps = [(status, min(when, now - timedelta(hours=1))) for status, when in steps]
            _history(case, organization, steps)
            Case.objects.filter(pk=case.pk).update(resolved_at=steps[-1][1])
            finished.append(case)

        _seed_stories(rng, organization, [case for case in finished if case.updates.filter(status="adoption").exists()])

        # Honest numbers: a few cases this team accepted and then let lapse.
        for case in rng.sample(finished, lapsed):
            CaseRelease.objects.create(case=case, organization=organization, created_at=case.created_at + timedelta(days=3))

        for _ in range(waiting):
            area, centre = rng.choice(places)
            severity = _pick(rng, SEVERITY_WEIGHTS)
            created = now - timedelta(hours=rng.uniform(1, 40))
            case = _new_case(rng, organization, area, centre, rng.choice(reporters), severity, created, "reported")
            _history(case, organization, [("reported", created)])
            species = case.species
            if photos.get(species):
                Report.objects.create(
                    case=case, user=case.reported_by, image=rng.choice(photos[species]), description=case.description,
                    latitude=case.latitude, longitude=case.longitude, area=case.area,
                    ai_animal_label=species, ai_animal_confidence=round(rng.uniform(0.78, 0.97), 2),
                )

        # One accepted case gone quiet for two days: the overdue badge, with a day left to act.
        area, centre = rng.choice(places)
        created = now - timedelta(hours=56)
        case = _new_case(rng, organization, area, centre, rng.choice(reporters), "high", created, "assigned")
        _history(case, organization, [("reported", created), ("assigned", now - timedelta(hours=52))])
        made += past + waiting + 1

    stdout.write(f"Rescue history: {made} cases across {len(AREAS)} teams.")
