from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from notifications.models import Notification
from organizations.insights import area_name
from organizations.models import Organization

from .models import Case, CaseRelease, CaseUpdate
from .utils.accountability import deadlines, enforce_deadlines, track_record

User = get_user_model()


class AccountabilityTests(APITestCase):
    """A team that accepts a case and goes quiet is warned at 48 hours and loses it at 72."""

    def setUp(self):
        self.reporter = User.objects.create_user(email="r@example.com", username="r", password="x")
        team = User.objects.create_user(email="t@example.com", username="t", password="x", role="organization")
        self.org = Organization.objects.create(user=team, name="Safe Paws", city="Islamabad", latitude=33.7, longitude=73.0, radius=20)
        self.case = Case.objects.create(description="Dog", latitude=33.7, longitude=73.0, reported_by=self.reporter, area="G-11/2, Islamabad")
        self.case.organization, self.case.status = self.org, "assigned"
        self.case.save()
        self.accepted = self.case.updates.get(status="assigned").created_at

    def at(self, hours):
        return self.accepted + timedelta(hours=hours)

    def test_quiet_for_two_days_warns_the_team_once(self):
        self.assertEqual(enforce_deadlines(self.at(47)), (0, 0))
        self.assertEqual(enforce_deadlines(self.at(49)), (1, 0))
        self.assertEqual(enforce_deadlines(self.at(50)), (0, 0))  # already warned
        self.assertTrue(Notification.objects.filter(user=self.org.user, title="Case overdue").exists())
        self.case.refresh_from_db()
        self.assertEqual(deadlines(self.case, self.at(49)), (True, self.at(72)))

    def test_quiet_for_three_days_releases_the_case_and_tells_the_reporter(self):
        self.assertEqual(enforce_deadlines(self.at(73)), (0, 1))
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.organization_id), ("reported", None))
        self.assertTrue(CaseRelease.objects.filter(case=self.case, organization=self.org).exists())
        self.assertTrue(Notification.objects.filter(user=self.reporter, body__contains="open again").exists())
        record = track_record(self.org, self.at(73))
        self.assertEqual((record["accepted"], record["released"]), (1, 1))

    def test_an_update_resets_the_clock(self):
        CaseUpdate.objects.create(case=self.case, message="Vet visit booked.", created_at=self.at(60))
        self.assertEqual(enforce_deadlines(self.at(73)), (0, 0))
        self.case.refresh_from_db()
        self.assertEqual(self.case.organization, self.org)

    def test_track_record_counts_rescues_and_response_time(self):
        self.case.status = "rescued"
        self.case.save()
        record = track_record(self.org)
        self.assertEqual(record["rescued"], 1)
        self.assertIsNotNone(record["median_response_hours"])
        self.assertEqual(record["overdue_now"], 0)

    def test_area_names_are_tidied_for_the_dashboard(self):
        self.assertEqual(area_name("G-11/2, Islamabad"), "G-11")
        self.assertEqual(area_name("J672+H22, Islamabad"), "")
        self.assertEqual(area_name(""), "")
