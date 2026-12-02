from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.accounts import access
from apps.accounts.serializers import PREVIEW_SIZE, TeammateSerializer
from apps.hackathons.models import (
    Announcement,
    Challenge,
    Criterion,
    Evaluation,
    Hackathon,
    Judge,
    Participant,
    Score,
    Submission,
    Team,
    TeamMember,
    TeamUpdate,
)
from apps.hackathons import participation
from apps.hackathons.scoring import leaderboard
from apps.hackathons.serializers import (
    AnnouncementSerializer,
    ChallengeSerializer,
    CreateTeamSerializer,
    CriterionSerializer,
    EvaluationInputSerializer,
    EvaluationSerializer,
    HackathonSerializer,
    JoinByCodeSerializer,
    JoinTeamSerializer,
    JudgeSerializer,
    ManagedParticipantSerializer,
    ManagedTeamSerializer,
    MyTeamSerializer,
    ParticipantSerializer,
    RegistrationSerializer,
    SubmissionSerializer,
    TeamSerializer,
    TeammateInviteSerializer,
    TeamSettingsSerializer,
    TeamUpdateSerializer,
    TransitionSerializer,
)
from apps.invitations import services as invitations
from apps.invitations.models import Invitation
from apps.invitations.serializers import BulkInviteSerializer, InvitationSerializer
from apps.notifications import emails

ROLE = access.Role.HACKATHON_MANAGER
Status = Hackathon.Status
PUBLIC_STATUSES = [Status.PUBLISHED, Status.JUDGING, Status.COMPLETED, Status.CANCELLED]
TRANSITIONS = {
    Status.DRAFT: {Status.PUBLISHED},
    Status.PUBLISHED: {Status.JUDGING, Status.CANCELLED},
    Status.JUDGING: {Status.COMPLETED, Status.CANCELLED},
    Status.COMPLETED: set(),
    # Restoring: back to where it was cancelled from (checked in `transition`).
    Status.CANCELLED: {Status.PUBLISHED, Status.JUDGING},
}


def visible_hackathons(request):
    """Published hackathons for everyone; drafts only for the organization's managers."""
    hackathons = Hackathon.objects.select_related("organization").annotate(
        team_count=Count("teams", distinct=True),
        participant_count=Count("participants", distinct=True),
        submission_count=Count("teams__submission", distinct=True),
    ).prefetch_related(
        Prefetch(
            "participants",
            queryset=Participant.objects.select_related("profile").order_by("registered_at")[:PREVIEW_SIZE],
            to_attr="preview_participants",
        )
    ).order_by("-starts_at", "-id")
    return hackathons.filter(
        Q(status__in=PUBLIC_STATUSES)
        | Q(organization_id__in=access.managed_org_ids(request, ROLE))
    )


def hackathon_context(request, hackathons) -> dict:
    """Per-request lookups the HackathonSerializer needs, fetched once for a list."""
    context = {
        "managed_org_ids": set(), "judging_ids": set(), "my_teams": {}, "registered_ids": set(),
        "judge_scored": {},
    }
    profile = access.profile_of(request)
    if profile is None:
        return context
    ids = [h.id for h in hackathons]
    context["managed_org_ids"] = access.managed_org_ids(request, ROLE)
    context["judging_ids"] = set(
        Judge.objects.filter(profile=profile, hackathon__in=ids).values_list(
            "hackathon_id", flat=True
        )
    )
    context["my_teams"] = dict(
        TeamMember.objects.filter(profile=profile, hackathon__in=ids).values_list(
            "hackathon_id", "team_id"
        )
    )
    context["registered_ids"] = set(
        Participant.objects.filter(profile=profile, hackathon__in=ids).values_list("hackathon_id", flat=True)
    )
    context["judge_scored"] = dict(
        Evaluation.objects.filter(judge__profile=profile, judge__hackathon__in=ids)
        .values("judge__hackathon_id")
        .annotate(scored=Count("id"))
        .values_list("judge__hackathon_id", "scored")
    )
    return context


class HackathonViewSet(viewsets.ModelViewSet):
    lookup_field = "slug"
    serializer_class = HackathonSerializer
    filterset_fields = ["organization", "status"]
    search_fields = ["title", "tagline", "theme", "description"]
    ordering_fields = ["starts_at", "created_at"]

    def get_queryset(self):
        hackathons = visible_hackathons(self.request).prefetch_related("challenges", "criteria")
        profile = access.profile_of(self.request)
        managed = access.managed_org_ids(self.request, ROLE)
        # Signed out, the profile is None and these match nobody.
        registered = Participant.objects.filter(profile=profile).values("hackathon_id")
        judging = Judge.objects.filter(profile=profile).values("hackathon_id")
        scopes = {
            # Hackathons the member takes part in or judges.
            "mine": Q(id__in=registered) | Q(id__in=judging),
            "judging": Q(id__in=judging),
            "managed": Q(organization_id__in=managed),
            # The public list leaves out unlisted hackathons; their pages still open.
            None: Q(listed=True) | Q(organization_id__in=managed) if self.action == "list" else Q(),
        }
        return hackathons.filter(scopes.get(self.request.query_params.get("scope"), Q()))

    def get_serializer_context(self):
        return {**super().get_serializer_context(), **getattr(self, "_hackathon_context", {})}

    def _with_context(self, hackathons):
        self._hackathon_context = hackathon_context(self.request, hackathons)

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.filter_queryset(self.get_queryset()))
        self._with_context(page)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    def get_object(self):
        hackathon = super().get_object()
        self._with_context([hackathon])
        return hackathon

    # --- who is asking ---------------------------------------------------

    def _can_manage(self, hackathon) -> bool:
        return access.can_manage(self.request, hackathon.organization_id, ROLE)

    def _manageable(self):
        hackathon = self.get_object()
        access.require_manage(self.request, hackathon.organization_id, ROLE)
        return hackathon

    def _judge(self, hackathon):
        profile = access.profile_of(self.request)
        return hackathon.judges.filter(profile=profile).first() if profile else None

    def _my_membership(self, hackathon):
        membership = (
            TeamMember.objects.filter(hackathon=hackathon, profile=access.profile_of(self.request))
            .select_related("team")
            .first()
        )
        if membership is None:
            raise NotFound("You are not in a team for this hackathon.")
        return membership

    def _my_team_response(self, team, status_code=status.HTTP_200_OK):
        team = Team.objects.select_related("hackathon").prefetch_related(
            "members__profile",
            Prefetch(
                "invitations",
                queryset=Invitation.objects.filter(status=Invitation.Status.PENDING).select_related("profile"),
                to_attr="pending_invitations",
            ),
        ).get(pk=team.pk)
        return Response(MyTeamSerializer(team).data, status=status_code)

    # --- the hackathon itself --------------------------------------------

    def perform_create(self, serializer):
        access.require_manage(self.request, serializer.validated_data["organization_id"], ROLE)
        hackathon = serializer.save(created_by=access.profile_of(self.request))
        hackathon.team_count = hackathon.participant_count = hackathon.submission_count = 0
        self._with_context([hackathon])
        serializer.context.update(self._hackathon_context)

    def perform_update(self, serializer):
        access.require_manage(self.request, serializer.instance.organization_id, ROLE)
        serializer.save()

    def perform_destroy(self, hackathon):
        access.require_manage(self.request, hackathon.organization_id, ROLE)
        if hackathon.status != Status.DRAFT:
            raise ValidationError("Only drafts can be deleted. Cancel a published hackathon instead.")
        hackathon.delete()

    @action(detail=True, methods=["post"])
    def transition(self, request, slug=None):
        """Publish, start judging, publish the results (complete), cancel, or restore a cancelled one."""
        hackathon = self._manageable()
        data = TransitionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        target = data.validated_data["status"]
        if target not in TRANSITIONS[hackathon.status]:
            raise ValidationError(
                f"A hackathon that is {hackathon.get_status_display().lower()} cannot become {target}."
            )
        if hackathon.status == Status.CANCELLED:
            restore_to = hackathon.cancelled_from or Status.PUBLISHED
            if target != restore_to:
                raise ValidationError(
                    f"This hackathon was cancelled while {Status(restore_to).label.lower()}, "
                    "so it can only be restored to that."
                )
        elif target == Status.JUDGING and not hackathon.criteria.exists():
            raise ValidationError("Add at least one judging criterion before judging starts.")
        hackathon.cancelled_from = hackathon.status if target == Status.CANCELLED else ""
        hackathon.status = target
        hackathon.save(update_fields=["status", "cancelled_from", "updated_at"])
        return Response(self.get_serializer(hackathon).data)

    # --- registration and teams -----------------------------------------

    def _registration(self, hackathon):
        registration = hackathon.participants.filter(profile=access.profile_of(self.request)).first()
        if registration is None:
            raise NotFound("You are not registered for this hackathon.")
        return registration

    def _require_participant_or_manager(self, hackathon):
        if not (self._can_manage(hackathon) or hackathon.participants.filter(profile=access.profile_of(self.request)).exists()):
            raise PermissionDenied("Register for this hackathon to see who is taking part.")

    @action(detail=True, methods=["post", "patch", "delete"], permission_classes=[permissions.IsAuthenticated])
    def registration(self, request, slug=None):
        """POST registers the member, PATCH says whether they are looking for a team, DELETE withdraws."""
        hackathon = self.get_object()
        profile = access.profile_of(request)
        if request.method == "POST":
            if hackathon.participants.filter(profile=profile).exists():
                raise ValidationError("You are already registered for this hackathon.")
            registration = participation.register(hackathon, profile)
            return Response(RegistrationSerializer(registration).data, status=status.HTTP_201_CREATED)
        registration = self._registration(hackathon)
        if request.method == "PATCH":
            data = RegistrationSerializer(registration, data=request.data, partial=True)
            data.is_valid(raise_exception=True)
            data.save()
            return Response(data.data)
        if hackathon.status != Status.PUBLISHED:
            raise ValidationError("You can only withdraw while the hackathon is open.")
        if hackathon.team_members.filter(profile=profile).exists():
            raise ValidationError("Leave your team before you withdraw.")
        registration.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"], permission_classes=[permissions.IsAuthenticated])
    def participants(self, request, slug=None):
        """Who is registered, with their team. Leaders use it to find people looking for a team."""
        hackathon = self.get_object()
        self._require_participant_or_manager(hackathon)
        teams = dict(hackathon.team_members.values_list("profile_id", "team__name"))
        registrations = hackathon.participants.select_related("profile")
        serializer = ManagedParticipantSerializer if self._can_manage(hackathon) else ParticipantSerializer
        return Response(serializer(registrations, many=True, context={"teams": teams}).data)

    @action(detail=True, methods=["get", "post"])
    def teams(self, request, slug=None):
        """GET lists the teams, for its managers and participants. POST creates a team the member leads."""
        hackathon = self.get_object()
        if request.method == "GET":
            self._require_participant_or_manager(hackathon)
            teams = hackathon.teams.prefetch_related("members__profile").select_related(
                "submission", "hackathon"
            )
            serializer = ManagedTeamSerializer if self._can_manage(hackathon) else TeamSerializer
            return Response(serializer(teams, many=True).data)
        data = CreateTeamSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        team = participation.create_team(hackathon, access.profile_of(request), data.validated_data["name"])
        return self._my_team_response(team, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="teams/join")
    def join_team(self, request, slug=None):
        """Join a team with the code its leader shared."""
        hackathon = self.get_object()
        data = JoinTeamSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        team = hackathon.teams.filter(invite_code=data.validated_data["invite_code"]).first()
        if team is None:
            raise ValidationError({"invite_code": "No team has this invite code."})
        participation.join(team, access.profile_of(request))
        return self._my_team_response(team, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path=r"teams/(?P<team_id>\d+)/join")
    def join_open_team(self, request, slug=None, team_id=None):
        """Join an open team with one click."""
        team = get_object_or_404(self.get_object().teams, id=team_id)
        if not team.is_open:
            raise PermissionDenied("This team is invite only. Ask its leader for the code.")
        participation.join(team, access.profile_of(request))
        return self._my_team_response(team, status.HTTP_201_CREATED)

    @action(
        detail=True, methods=["get", "patch"], url_path="my-team",
        permission_classes=[permissions.IsAuthenticated],
    )
    def my_team(self, request, slug=None):
        """GET shows the member's team. PATCH lets its leader rename it or open it to anyone."""
        hackathon = self.get_object()
        membership = self._my_membership(hackathon)
        if request.method == "PATCH":
            if not membership.is_leader:
                raise PermissionDenied("Only the team leader changes the team.")
            if hackathon.status != Status.PUBLISHED:
                raise ValidationError("Teams are fixed once judging starts.")
            data = TeamSettingsSerializer(membership.team, data=request.data, partial=True)
            data.is_valid(raise_exception=True)
            try:
                with transaction.atomic():
                    data.save()
            except IntegrityError as exc:
                raise ValidationError({"name": "A team with this name already exists."}) from exc
        return self._my_team_response(membership.team)

    @action(detail=True, methods=["post"], url_path="my-team/invitations")
    def invite_teammate(self, request, slug=None):
        """The leader invites someone by email, or a participant looking for a team by their `sub`."""
        hackathon = self.get_object()
        membership = self._my_membership(hackathon)
        if not membership.is_leader:
            raise PermissionDenied("Only the team leader invites people.")
        if not hackathon.registration_open:
            raise ValidationError("Registration has closed, so teams can no longer grow.")
        data = TeammateInviteSerializer(data=request.data, context={"hackathon": hackathon})
        data.is_valid(raise_exception=True)
        invitations.invite(
            Invitation.Kind.TEAM, data.validated_data["email"], access.profile_of(request),
            profile=data.validated_data.get("profile"), team=membership.team, hackathon=hackathon,
        )
        return self._my_team_response(membership.team, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="my-team/leave")
    def leave_team(self, request, slug=None):
        """Leave the team, staying registered. Leadership passes on; an empty team is removed."""
        hackathon = self.get_object()
        membership = self._my_membership(hackathon)
        if hackathon.status != Status.PUBLISHED:
            raise ValidationError("Teams are fixed once judging starts.")
        participation.leave(membership, by=access.profile_of(request))
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["delete"], url_path=r"my-team/members/(?P<member_id>\d+)")
    def remove_member(self, request, slug=None, member_id=None):
        hackathon = self.get_object()
        membership = self._my_membership(hackathon)
        if not membership.is_leader:
            raise PermissionDenied("Only the team leader removes members.")
        if hackathon.status != Status.PUBLISHED:
            raise ValidationError("Teams are fixed once judging starts.")
        member = get_object_or_404(membership.team.members, id=member_id)
        if member.id == membership.id:
            raise ValidationError("To go yourself, leave the team.")
        participation.leave(member, by=membership.profile)
        return self._my_team_response(membership.team)

    def _organised_member(self, team_id, member_id):
        hackathon = self._manageable()
        if hackathon.status != Status.PUBLISHED:
            raise ValidationError("Teams are fixed once judging starts.")
        return get_object_or_404(
            TeamMember.objects.select_related("team__hackathon", "profile"),
            hackathon=hackathon, team_id=team_id, id=member_id,
        )

    @action(detail=True, methods=["delete"], url_path=r"teams/(?P<team_id>\d+)/members/(?P<member_id>\d+)")
    def remove_team_member(self, request, slug=None, team_id=None, member_id=None):
        """An organiser takes someone out of a team. They stay registered."""
        participation.leave(self._organised_member(team_id, member_id), by=access.profile_of(request))
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path=r"teams/(?P<team_id>\d+)/members/(?P<member_id>\d+)/leader")
    def make_team_leader(self, request, slug=None, team_id=None, member_id=None):
        """An organiser hands a team's leadership to one of its members."""
        participation.make_leader(self._organised_member(team_id, member_id))
        return Response(status=status.HTTP_204_NO_CONTENT)

    # --- submissions and judging ------------------------------------------

    @action(detail=True, methods=["put"], url_path="my-team/submission")
    def submit(self, request, slug=None):
        """Create or update the team's project submission, until the deadline."""
        hackathon = self.get_object()
        team = self._my_membership(hackathon).team
        if not hackathon.submissions_open:
            raise ValidationError("Submissions for this hackathon are closed.")
        if team.members.count() < hackathon.min_team_size:
            raise ValidationError(
                f"Teams need at least {hackathon.min_team_size} members to submit."
            )
        data = SubmissionSerializer(
            getattr(team, "submission", None), data=request.data, context={"hackathon": hackathon}
        )
        data.is_valid(raise_exception=True)
        data.save(team=team)
        TeamUpdate.objects.create(team=team, author=access.profile_of(request), kind=TeamUpdate.Kind.PROJECT_UPDATED, text="The team project was updated")
        return self._my_team_response(team)

    @action(detail=True, methods=["get"])
    def submissions(self, request, slug=None):
        """Managers and judges see submissions; everyone does once results are published."""
        hackathon = self.get_object()
        judge = self._judge(hackathon)
        if not (hackathon.results_published or judge or self._can_manage(hackathon)):
            raise PermissionDenied("Projects are shown once the results are published.")
        submissions = (
            Submission.objects.filter(team__hackathon=hackathon)
            .select_related("team", "challenge")
            .prefetch_related("team__members__profile")
        )
        mine = {}
        if judge:
            evaluations = judge.evaluations.prefetch_related("scores")
            mine = {e.submission_id: EvaluationSerializer(e).data for e in evaluations}
        return Response(
            [
                {
                    **SubmissionSerializer(s).data,
                    "members": [m.profile.display_name for m in s.team.members.all()],
                    "my_evaluation": mine.get(s.id),
                }
                for s in submissions
            ]
        )

    @action(detail=True, methods=["put"], url_path=r"submissions/(?P<submission_id>\d+)/evaluation")
    def evaluate(self, request, slug=None, submission_id=None):
        """A judge scores a submission against every criterion. Can be revised while judging."""
        hackathon = self.get_object()
        judge = self._judge(hackathon)
        if judge is None:
            raise PermissionDenied("Only this hackathon's judges score submissions.")
        if hackathon.status != Status.JUDGING:
            raise ValidationError("Scoring is open only while the hackathon is being judged.")
        submission = get_object_or_404(Submission, id=submission_id, team__hackathon=hackathon)
        data = EvaluationInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        criteria = {c.id: c for c in hackathon.criteria.all()}
        given = {s["criterion"]: s["value"] for s in data.validated_data["scores"]}
        if set(given) != set(criteria):
            raise ValidationError({"scores": "Give one score for every criterion."})
        for criterion_id, value in given.items():
            if value > criteria[criterion_id].max_score:
                raise ValidationError(
                    {"scores": f"{criteria[criterion_id].name} is out of "
                               f"{criteria[criterion_id].max_score}."}
                )
        with transaction.atomic():
            evaluation, _ = Evaluation.objects.update_or_create(
                submission=submission, judge=judge,
                defaults={"comment": data.validated_data["comment"]},
            )
            evaluation.scores.all().delete()
            Score.objects.bulk_create(
                Score(evaluation=evaluation, criterion_id=c, value=v) for c, v in given.items()
            )
        return Response(EvaluationSerializer(evaluation).data)

    @action(detail=True, methods=["get"])
    def leaderboard(self, request, slug=None):
        """Rankings: for managers at any time, for everyone once results are published."""
        hackathon = self.get_object()
        if not (hackathon.results_published or self._can_manage(hackathon)):
            raise PermissionDenied("The leaderboard is shown once the results are published.")
        judges = hackathon.judges.count()
        return Response(
            [
                {
                    "rank": row["rank"],
                    "score": row["score"],
                    "evaluations": row["evaluations"],
                    "judges": judges,
                    "submission": SubmissionSerializer(row["submission"]).data,
                }
                for row in leaderboard(hackathon)
            ]
        )

    @action(detail=True, methods=["get"])
    def judges(self, request, slug=None):
        hackathon = self._manageable()
        judges = hackathon.judges.select_related("profile")
        return Response(JudgeSerializer(judges, many=True).data)

    @action(detail=True, methods=["get", "post"])
    def invitations(self, request, slug=None):
        """Managers invite judges and participants by email, whether or not they have an account yet.

        GET lists the invitations still waiting for an answer. POST sends one per address;
        an address that cannot be invited is reported, and the others are still sent.
        """
        hackathon = self._manageable()
        if request.method == "POST":
            data = BulkInviteSerializer(data=request.data)
            data.is_valid(raise_exception=True)
            kind = data.validated_data["kind"]
            refused = {}
            for email in dict.fromkeys(e.lower() for e in data.validated_data["emails"]):
                try:
                    invitations.invite(kind, email, access.profile_of(request), hackathon=hackathon)
                except ValidationError as exc:
                    refused[email] = exc.detail["email"]
            return Response({"refused": refused}, status=status.HTTP_201_CREATED)
        pending = hackathon.invitations.filter(
            kind__in=[Invitation.Kind.JUDGE, Invitation.Kind.PARTICIPANT], status=Invitation.Status.PENDING
        ).select_related("profile")
        return Response(InvitationSerializer(pending, many=True).data)

    @action(detail=True, methods=["delete"], url_path=r"judges/(?P<judge_id>\d+)")
    def remove_judge(self, request, slug=None, judge_id=None):
        hackathon = self._manageable()
        get_object_or_404(hackathon.judges, id=judge_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get", "post"], url_path="my-team/updates")
    def team_updates(self, request, slug=None):
        membership = self._my_membership(self.get_object())
        profile = access.profile_of(request)
        context = {"profile": profile, "membership": membership}
        if request.method == "POST":
            data = TeamUpdateSerializer(data=request.data, context=context)
            data.is_valid(raise_exception=True)
            update = TeamUpdate.objects.create(team=membership.team, author=profile, kind=TeamUpdate.Kind.DISCUSSION, text=data.validated_data["text"])
            return Response(TeamUpdateSerializer(update, context=context).data, status=status.HTTP_201_CREATED)
        updates = membership.team.updates.select_related("author").all()
        return Response(TeamUpdateSerializer(updates, many=True, context=context).data)

    @action(detail=True, methods=["patch", "delete"], url_path=r"my-team/updates/(?P<update_id>\d+)")
    def team_update_detail(self, request, slug=None, update_id=None):
        membership = self._my_membership(self.get_object())
        update = get_object_or_404(membership.team.updates, id=update_id)
        if update.kind != TeamUpdate.Kind.DISCUSSION:
            raise PermissionDenied("System activity cannot be edited.")
        profile = access.profile_of(request)
        if update.author_id != profile.sub and not membership.is_leader:
            raise PermissionDenied("You cannot modify another member's update.")
        if request.method == "DELETE":
            update.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        data = TeamUpdateSerializer(update, data=request.data, partial=True, context={"profile": profile, "membership": membership})
        data.is_valid(raise_exception=True)
        data.save()
        return Response(data.data)

    @action(detail=True, methods=["get"], url_path=r"my-team/members/(?P<member_sub>[A-Za-z0-9._:-]+)/profile")
    def team_member_profile(self, request, slug=None, member_sub=None):
        membership = self._my_membership(self.get_object())
        member = get_object_or_404(membership.team.members, profile_id=member_sub)
        return Response(TeammateSerializer(member.profile).data)


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def join_by_code(request):
    """One box for every 6-digit code: a hackathon's registers you, a team's also puts you in it."""
    data = JoinByCodeSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    hackathon, team = participation.join_by_code(data.validated_data["code"], access.profile_of(request))
    return Response({"hackathon": hackathon.slug, "team_id": team.id if team else None})


class HackathonChildViewSet(
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Challenges and criteria. They are read as part of the hackathon; managers write them."""

    permission_classes = [permissions.IsAuthenticated]
    model = None
    locked_message = ""

    def _hackathon(self):
        hackathon = get_object_or_404(
            visible_hackathons(self.request), slug=self.kwargs["hackathon_slug"]
        )
        access.require_manage(self.request, hackathon.organization_id, ROLE)
        if self.locked(hackathon):
            raise ValidationError(self.locked_message)
        return hackathon

    def locked(self, hackathon) -> bool:
        return False

    def get_queryset(self):
        return self.model.objects.filter(hackathon=self._hackathon())

    def perform_create(self, serializer):
        serializer.save(hackathon=self._hackathon())


class ChallengeViewSet(HackathonChildViewSet):
    model = Challenge
    serializer_class = ChallengeSerializer


class CriterionViewSet(HackathonChildViewSet):
    model = Criterion
    serializer_class = CriterionSerializer
    locked_message = "Criteria are fixed once judging starts."

    def locked(self, hackathon) -> bool:
        return hackathon.status not in (Status.DRAFT, Status.PUBLISHED)


class AnnouncementViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Anyone who can see the hackathon reads its announcements; its managers post and remove them."""

    serializer_class = AnnouncementSerializer
    pagination_class = None

    def _hackathon(self):
        return get_object_or_404(visible_hackathons(self.request), slug=self.kwargs["hackathon_slug"])

    def get_queryset(self):
        return Announcement.objects.filter(hackathon=self._hackathon())

    def perform_create(self, serializer):
        hackathon = self._hackathon()
        access.require_manage(self.request, hackathon.organization_id, ROLE)
        notify = serializer.validated_data.pop("notify", False)
        announcement = serializer.save(hackathon=hackathon, created_by=access.profile_of(self.request))
        if notify:
            announcement.emailed_to = emails.hackathon_announcement(announcement)

    def perform_destroy(self, announcement):
        access.require_manage(self.request, announcement.hackathon.organization_id, ROLE)
        announcement.delete()
