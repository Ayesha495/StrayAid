from copy import copy

from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.audit import record
from organizations.permissions import IsOrganizationUser
from rescue.models import Case

from .models import AdoptionApplication, Animal, AnimalStatusChange, MedicalRecord, Sponsorship

from .serializers import (
    AdoptionApplicationSerializer,
    AnimalSerializer,
    AnimalStatusChangeSerializer,
    MedicalRecordSerializer,
    MyApplicationSerializer,
    NewSponsorshipSerializer,
    SponsorshipSerializer,
)


def detected_species(case):
    """"Dog" or "Cat" as the case or its best report photo shows it; "" when nobody knows."""
    from rescue.utils.scoring import best_scored_report

    label = (case.species or getattr(best_scored_report(case), "ai_animal_label", "") or "").lower()
    return label.capitalize() if label in {"dog", "cat"} else ""


def _person(user):
    return user.get_full_name() or user.username


def sync_case_with_animal(animal):
    """Keep the rescue case's status in step with the animal's: once a profile exists, the
    animal leads and the case follows. The animal's own notification already tells reporters
    what happened, so the case change stays quiet."""
    case = animal.case
    case._changed_by_animal = True
    if animal.status == Animal.STATUS_ADOPTABLE and case.status != "adoption":
        case.status = "adoption"
        case.save(update_fields=["status", "updated_at"])
    elif animal.status in Animal.LEFT_CARE and case.status != "closed":
        case.status = "closed"
        case.resolved_at = timezone.now()
        case.save(update_fields=["status", "resolved_at", "updated_at"])
    elif animal.status in [Animal.STATUS_RESCUED, Animal.STATUS_RECOVERING] and case.status != "rescued":
        case.status = "rescued"
        case.save(update_fields=["status", "updated_at"])


def check_status_move(animal, current, new, note, changes):
    """Refuse a lifecycle move that skips a step, leaves no reason, or lists an animal for
    adoption before it's ready. `changes` are the edits arriving with the move."""
    if new not in Animal.NEXT_STATUSES.get(current, []):
        labels = dict(Animal.STATUS_CHOICES)
        raise serializers.ValidationError({"status": f"{animal.name} can't go from {labels[current]} to {labels[new]}."})
    if not note and (new in Animal.LEFT_CARE or current in Animal.LEFT_CARE):
        raise serializers.ValidationError({"status_note": "Add a short note saying what happened."})
    if new == Animal.STATUS_ADOPTABLE:
        candidate = copy(animal)
        for field, value in changes.items():
            setattr(candidate, field, value)
        missing = [item["label"].lower() for item in candidate.readiness() if item["required"] and not item["done"]]
        if missing:
            raise serializers.ValidationError({"status": f"Before {animal.name} can be listed: {', '.join(missing)}."})


def log_status_change(animal, from_status, request, note=""):
    AnimalStatusChange.objects.create(animal=animal, from_status=from_status, to_status=animal.status, note=note, changed_by=request.user)


def close_open_applications(animal, keep=None):
    """Once an animal has left care, every other pending application is turned down and its
    applicant told, so nothing is left waiting on an animal that can't be adopted."""
    from notifications.services import notify_users

    now = timezone.now()
    body = (
        f"**{animal.name}** is no longer up for adoption. Thank you for offering a home."
        if animal.status in (Animal.STATUS_RELEASED, Animal.STATUS_DECEASED)
        else f"**{animal.name}** has found a home with another family. Thank you for offering yours."
    )
    others = animal.adoption_applications.select_for_update().filter(status="pending")
    if keep is not None:
        others = others.exclude(pk=keep.pk)
    for other in list(others):
        other.status = "rejected"
        other.decided_at = now
        other.save(update_fields=["status", "decided_at"])
        notify_users(
            [other.applicant_id],
            title="Adoption",
            body=body,
            data={"type": "adoption_decision", "application_id": other.id, "animal_id": animal.id, "status": "rejected"},
        )


def end_adoption(animal, request):
    """An adopted animal came back (the home didn't work out). Its approval ends here, which
    keeps "one approved application per animal" true when it is adopted again."""
    from notifications.services import notify_users

    for application in animal.adoption_applications.select_for_update().filter(status="approved"):
        application.status = "withdrawn"
        application.decided_at = timezone.now()
        application.save(update_fields=["status", "decided_at"])
        record("adoption.ended", request, application)
        notify_users(
            [application.applicant_id],
            title="Adoption",
            body=f"The adoption of **{animal.name}** has been closed by the rescue team.",
            data={"type": "adoption_decision", "application_id": application.id, "animal_id": animal.id, "status": "withdrawn"},
        )


class AnimalViewSet(viewsets.ModelViewSet):
    queryset = Animal.objects.select_related("case", "organization", "organization__user")
    serializer_class = AnimalSerializer

    def get_permissions(self):
        # Public users can browse animals, but only organizations can manage them.
        if self.action in ["public", "retrieve"]:
            return [AllowAny()]
        if self.action in ["apply", "sponsor"]:
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsOrganizationUser()]

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action in ["public", "retrieve", "apply", "sponsor"]:
            return queryset

        # Organization dashboards should only see animals they manage.
        organization = getattr(self.request.user, "organization_profile", None)
        if organization:
            return queryset.filter(organization=organization)
        return queryset.none()

    def perform_create(self, serializer):
        organization = self.request.user.organization_profile
        serializer.validated_data.pop("status_note", None)
        case = serializer.validated_data["case"]
        if case.organization_id != organization.id:
            raise serializers.ValidationError({"case": "You can only create animals for your own cases."})
        if serializer.validated_data.get("status", Animal.STATUS_RESCUED) not in Animal.STARTING_STATUSES:
            raise serializers.ValidationError({"status": "A new profile starts as rescued or recovering."})
        active_animals = Animal.objects.filter(organization=organization).exclude(status__in=Animal.LEFT_CARE).count()
        if organization.capacity and active_animals >= organization.capacity:
            raise serializers.ValidationError({"capacity": "Organization animal capacity has been reached."})
        extra = {}
        if not serializer.validated_data.get("species"):
            # The form doesn't ask when the report photo already showed a cat or dog.
            detected = detected_species(case)
            if detected:
                extra["species"] = detected
        animal = serializer.save(organization=organization, **extra)
        # Keep case status in sync with the new public outcome for the animal.
        sync_case_with_animal(animal)

    def perform_update(self, serializer):
        if serializer.instance.organization_id != self.request.user.organization_profile.id:
            raise serializers.ValidationError({"detail": "You can only update your own animals."})
        case = serializer.validated_data.get("case")
        if case is not None and case.organization_id != self.request.user.organization_profile.id:
            raise serializers.ValidationError({"case": "You can only link animals to your own cases."})
        with transaction.atomic():
            # The same lock the adoption decision takes, so a status edit can't slip between
            # an approval's check and its write.
            previous_status = Animal.objects.select_for_update().values_list("status", flat=True).get(pk=serializer.instance.pk)
            note = serializer.validated_data.pop("status_note", "").strip()
            new_status = serializer.validated_data.get("status", previous_status)
            if new_status != previous_status:
                check_status_move(serializer.instance, previous_status, new_status, note, serializer.validated_data)
            animal = serializer.save(organization=self.request.user.organization_profile)
            if animal.status != previous_status:
                # A status move can reopen or close the linked rescue workflow; plain edits don't touch it.
                sync_case_with_animal(animal)
                if animal.status in Animal.LEFT_CARE:
                    close_open_applications(animal)
                elif previous_status == Animal.STATUS_ADOPTED:
                    end_adoption(animal, self.request)
                log_status_change(animal, previous_status, self.request, note)
                record("animal.status_changed", self.request, animal, status_from=previous_status, status_to=animal.status)

    @action(detail=False, methods=["get"], permission_classes=[AllowAny], url_path="public")
    def public(self, request):
        queryset = super().get_queryset().exclude(status__in=Animal.UNLISTED)
        # The public feed supports simple filter chips on the frontend.
        status_filter = request.query_params.get("status")
        organization_id = request.query_params.get("organization_id")
        if status_filter:
            if status_filter not in dict(Animal.STATUS_CHOICES):
                return Response({"detail": "Unknown status."}, status=400)
            queryset = queryset.filter(status=status_filter)
        if organization_id:
            if not organization_id.isdecimal():
                return Response({"detail": "Unknown organization."}, status=400)
            queryset = queryset.filter(organization_id=organization_id)
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=["post"], url_path="apply")
    def apply(self, request, pk=None):
        """Send an adoption application (Stitch 14)."""
        animal = self.get_object()
        if animal.organization and animal.organization.user_id == request.user.id:
            return Response({"detail": "Organizations can't apply to adopt their own animals."}, status=400)
        already_applied = {"detail": f"You've already applied to adopt {animal.name}."}
        try:
            with transaction.atomic():
                # Checked under the animal's lock, so an application can't land just after an approval.
                status_now = Animal.objects.select_for_update().values_list("status", flat=True).get(pk=animal.pk)
                if status_now != Animal.STATUS_ADOPTABLE:
                    return Response({"detail": f"{animal.name} isn't up for adoption right now."}, status=400)
                if animal.adoption_applications.filter(applicant=request.user, status__in=AdoptionApplication.ACTIVE_STATUSES).exists():
                    return Response(already_applied, status=400)
                serializer = AdoptionApplicationSerializer(data=request.data)
                serializer.is_valid(raise_exception=True)
                application = serializer.save(animal=animal, applicant=request.user)
        except IntegrityError:
            return Response(already_applied, status=400)

        if animal.organization:
            from notifications.services import notify_users

            notify_users(
                [animal.organization.user_id],
                title="Adoption",
                body=f"**{application.full_name}** wants to adopt **{animal.name}**.",
                data={"type": "adoption_application", "application_id": application.id, "animal_id": animal.id},
            )
        return Response(AdoptionApplicationSerializer(application).data, status=201)

    @action(detail=True, methods=["post"], url_path="sponsor")
    def sponsor(self, request, pk=None):
        """Pledge support (Stitch 16). There's no payment gateway: people transfer to the
        organization's bank account and attach the receipt, and the organization confirms it."""
        animal = self.get_object()
        organization = animal.organization
        if animal.status == Animal.STATUS_ADOPTED:
            return Response({"detail": f"{animal.name} has been adopted and doesn't need sponsors any more."}, status=400)
        if animal.status in Animal.LEFT_CARE:
            return Response({"detail": f"{animal.name} is no longer in care."}, status=400)
        if not organization or not organization.bank_account_number:
            return Response({"detail": "This organization hasn't added bank details yet."}, status=400)
        if organization.user_id == request.user.id:
            return Response({"detail": "Organizations can't sponsor their own animals."}, status=400)
        if animal.sponsorships.filter(sponsor=request.user, status="pending").exists():
            return Response({"detail": f"Your last pledge for {animal.name} is still being checked."}, status=400)

        serializer = NewSponsorshipSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pledge = Sponsorship.objects.create(animal=animal, sponsor=request.user, **serializer.validated_data)

        from notifications.services import notify_users

        amount = f"PKR {pledge.amount_pkr:,}{' a month' if pledge.monthly else ''}"
        data = {"type": "sponsorship", "sponsorship_id": pledge.id, "animal_id": animal.id}
        notify_users(
            [organization.user_id],
            title="Sponsorship",
            body=f"**{_person(request.user)}** pledged {amount} for **{animal.name}**. Check the receipt.",
            data=data,
        )
        notify_users(
            [request.user.id],
            title="Sponsorship",
            body=f"Receipt uploaded for **{animal.name}**. **{organization.name}** will confirm your pledge soon.",
            data=data,
        )
        return Response(SponsorshipSerializer(pledge, context={"request": request}).data, status=201)

    @action(detail=False, methods=["get"], url_path="organization")
    def organization_animals(self, request):
        serializer = self.get_serializer(self.get_queryset(), many=True)
        return Response(serializer.data)

    @action(detail=True, methods=["get"], url_path="history")
    def history(self, request, pk=None):
        """The animal's moves through its lifecycle, newest first. For its own team only."""
        changes = self.get_object().status_changes.all()
        return Response(AnimalStatusChangeSerializer(changes, many=True).data)


class MedicalRecordViewSet(viewsets.ModelViewSet):
    """An animal's medical history. Anyone can read what the team shares; only the animal's
    team sees team-only entries and changes anything."""

    serializer_class = MedicalRecordSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_permissions(self):
        if self.action == "list":
            return [AllowAny()]
        return [IsAuthenticated(), IsOrganizationUser()]

    def get_queryset(self):
        organization = getattr(self.request.user, "organization_profile", None)
        return MedicalRecord.objects.filter(animal__organization=organization) if organization else MedicalRecord.objects.none()

    def list(self, request):
        animal_id = request.query_params.get("animal", "")
        animal = Animal.objects.select_related("organization").filter(pk=animal_id).first() if animal_id.isdecimal() else None
        if not animal:
            return Response({"detail": "Unknown animal."}, status=404)
        records = animal.medical_records.all()
        own = bool(animal.organization and request.user.is_authenticated and animal.organization.user_id == request.user.id)
        if not own:
            records = records.filter(is_public=True)
        return Response(self.get_serializer(records, many=True).data)

    def perform_create(self, serializer):
        animal = serializer.validated_data["animal"]
        if animal.organization_id != self.request.user.organization_profile.id:
            raise serializers.ValidationError({"animal": "You can only add records for your own animals."})
        entry = serializer.save(created_by=self.request.user)
        # Doing something again settles the follow-up the earlier entry was waiting for.
        animal.medical_records.filter(kind=entry.kind, title__iexact=entry.title, date__lte=entry.date).exclude(pk=entry.pk).update(next_due=None)
        # The profile's yes/no facts follow the history, and saving one tells followers itself.
        fact = {"vaccination": "vaccinated", "sterilization": "sterilized"}.get(entry.kind)
        new_vaccine = entry.kind == "vaccination" and entry.title.lower() not in {name.lower() for name in animal.vaccines}
        if new_vaccine:
            animal.vaccines = [*animal.vaccines, entry.title]
        if fact and not getattr(animal, fact):
            setattr(animal, fact, True)
            animal.save(update_fields=[fact, "vaccines", "updated_at"])
            return
        if new_vaccine:
            animal.save(update_fields=["vaccines", "updated_at"])
        if entry.is_public:
            from notifications.signals import notify_medical_update

            notify_medical_update(animal, entry.title)

    def perform_update(self, serializer):
        serializer.save(animal=serializer.instance.animal)


class ApplicationViewSet(viewsets.GenericViewSet):
    """"My Applications" (Stitch 15). People see the applications they sent; organizations
    see the ones sent for their animals and approve or reject them."""

    permission_classes = [IsAuthenticated]
    serializer_class = MyApplicationSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = AdoptionApplication.objects.select_related("animal", "animal__organization", "applicant")
        if getattr(user, "organization_profile", None):
            return queryset.filter(animal__organization__user=user)
        return queryset.filter(applicant=user)

    def list(self, request):
        queryset = self.get_queryset()
        animal_id = request.query_params.get("animal", "")
        if animal_id.isdecimal():
            # One animal's record keeps them all, so the team can still find who adopted it.
            queryset = queryset.filter(animal_id=animal_id)
        elif getattr(request.user, "organization_profile", None):
            # A team's review list is about animals still looking for a home; finished animals'
            # applications are done with (the adopter still sees theirs in My Applications).
            queryset = queryset.exclude(animal__status__in=Animal.LEFT_CARE)
        if request.query_params.get("status") in dict(AdoptionApplication.STATUS_CHOICES):
            queryset = queryset.filter(status=request.query_params["status"])
        return Response(self.get_serializer(queryset, many=True).data)

    def retrieve(self, request, pk=None):
        return Response(self.get_serializer(self.get_object()).data)

    @action(detail=True, methods=["post"], url_path="withdraw")
    def withdraw(self, request, pk=None):
        application = self.get_object()
        if application.applicant_id != request.user.id:
            return Response({"detail": "Only the person who applied can withdraw."}, status=403)
        with transaction.atomic():
            current = AdoptionApplication.objects.select_for_update().get(pk=application.pk)
            if current.status not in AdoptionApplication.ACTIVE_STATUSES:
                return Response({"detail": "This application is already closed."}, status=400)
            application.status = "withdrawn"
            application.decided_at = timezone.now()
            application.save(update_fields=["status", "decided_at"])

        from notifications.services import notify_users

        animal = application.animal
        notify_users(
            [animal.organization.user_id] if animal.organization else [],
            title="Adoption",
            body=f"**{application.full_name}** withdrew their application for **{animal.name}**.",
            data={"type": "adoption_withdrawn", "application_id": application.id, "animal_id": animal.id},
        )
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["post"], url_path="decide")
    def decide(self, request, pk=None):
        """The organization approves or rejects a pending application."""
        application = self.get_object()
        animal = application.animal
        if not animal.organization or animal.organization.user_id != request.user.id:
            return Response({"detail": "Only the animal's organization can decide."}, status=403)
        decision = request.data.get("status")
        if decision not in ("approved", "rejected"):
            return Response({"detail": "Choose approved or rejected."}, status=400)
        taken = {"detail": f"{animal.name} already has an approved application."}
        try:
            # Two people approving at once (or a double tap) queue on the animal's row: the
            # second re-reads everything after the first has finished and is refused.
            with transaction.atomic():
                locked_animal = Animal.objects.select_for_update().get(pk=animal.pk)
                current = AdoptionApplication.objects.select_for_update().get(pk=application.pk)
                if current.status != "pending":
                    return Response({"detail": "Only pending applications can be decided."}, status=400)
                if decision == "approved" and (
                    locked_animal.status == Animal.STATUS_ADOPTED
                    or locked_animal.adoption_applications.filter(status="approved").exists()
                ):
                    return Response(taken, status=400)
                # Taken off the adoption list (back in treatment, say): applications wait on hold.
                if decision == "approved" and locked_animal.status != Animal.STATUS_ADOPTABLE:
                    return Response({"detail": f"{animal.name} isn't open for adoption right now."}, status=400)
                application.status = decision
                application.decided_at = timezone.now()
                application.save(update_fields=["status", "decided_at"])
                if decision == "approved":
                    # The animal is adopted: the other pending applicants are turned down and
                    # told, and its reporters and followers hear from the animal's own update.
                    close_open_applications(locked_animal, keep=application)
                    locked_animal.status = Animal.STATUS_ADOPTED
                    locked_animal._skip_notify_user_ids = {application.applicant_id}
                    locked_animal.save(update_fields=["status", "updated_at"])
                    sync_case_with_animal(locked_animal)
                    log_status_change(locked_animal, Animal.STATUS_ADOPTABLE, request, f"Adopted by {application.full_name}.")
                record(f"adoption.{decision}", request, application, animal_id=animal.id)
        except IntegrityError:
            return Response(taken, status=400)

        from notifications.services import notify_users

        organization = animal.organization.name
        body = (
            f"Your application for **{animal.name}** has been approved! 🎉 **{organization}** will call you to arrange a visit."
            if decision == "approved"
            else f"Your application for **{animal.name}** wasn't approved this time. Thank you for offering a home."
        )
        notify_users(
            [application.applicant_id],
            title="Adoption",
            body=body,
            data={"type": "adoption_decision", "application_id": application.id, "animal_id": animal.id, "status": decision},
        )
        return Response(self.get_serializer(application).data)


class SponsorshipViewSet(viewsets.GenericViewSet):
    """Pledges you made, or (for organizations) pledges to check against receipts."""

    permission_classes = [IsAuthenticated]
    serializer_class = SponsorshipSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = Sponsorship.objects.select_related("animal", "animal__organization", "sponsor")
        if getattr(user, "organization_profile", None):
            return queryset.filter(animal__organization__user=user)
        return queryset.filter(sponsor=user)

    def list(self, request):
        return Response(self.get_serializer(self.get_queryset(), many=True).data)

    @action(detail=True, methods=["post"], url_path="review")
    def review(self, request, pk=None):
        pledge = self.get_object()
        animal = pledge.animal
        if not animal.organization or animal.organization.user_id != request.user.id:
            return Response({"detail": "Only the animal's organization can check receipts."}, status=403)
        decision = request.data.get("status")
        if decision not in ("confirmed", "rejected"):
            return Response({"detail": "Choose confirmed or rejected."}, status=400)
        with transaction.atomic():
            current = Sponsorship.objects.select_for_update().get(pk=pledge.pk)
            if current.status != "pending":
                return Response({"detail": "This pledge has already been checked."}, status=400)
            pledge.status = decision
            pledge.save(update_fields=["status"])
            record(f"sponsorship.{decision}", request, pledge, amount_pkr=pledge.amount_pkr)

        from notifications.services import notify_users

        organization = animal.organization.name
        body = (
            f"**{organization}** confirmed your PKR {pledge.amount_pkr:,} pledge for **{animal.name}**. Thank you! 💚"
            if decision == "confirmed"
            else f"**{organization}** couldn't match your receipt for **{animal.name}**. Message them to sort it out."
        )
        notify_users(
            [pledge.sponsor_id],
            title="Sponsorship",
            body=body,
            data={"type": "sponsorship", "sponsorship_id": pledge.id, "animal_id": animal.id, "status": decision},
        )
        return Response(self.get_serializer(pledge).data)
