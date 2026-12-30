import csv

from django.db import models
from django.db import transaction
from django.http import Http404
from django.http import HttpResponse
from django.utils.translation import gettext as _
from rest_framework import status
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from voteit.core.rest_api import router
from voteit.core.rest_api.mixins import StateMachineMixin
from voteit.core.rest_api.mixins import VerboseAutoPermissionViewSetMixin
from voteit.core.rest_api.request import AuthenticatedRequest
from voteit.meeting.models import Meeting
from voteit.meeting.roles import ROLE_MODERATOR
from voteit.proposal import MAX_BULK_PROPOSALS
from voteit.proposal.models import Proposal
from voteit.proposal.models import TextDocument
from voteit.proposal.rest_api import serializers
from voteit.proposal.rest_api.serializers import GenericExportProposalSerializer

__all__ = [
    "ProposalViewSet",
    "TextDocumentViewSet",
    "ExportProposalsViewSet",
]


@router.register("proposals", basename="proposal")
class ProposalViewSet(
    VerboseAutoPermissionViewSetMixin, StateMachineMixin, ModelViewSet
):
    request: AuthenticatedRequest  # pyright: ignore[reportIncompatibleVariableOverride]
    serializer_class = serializers.GenericProposalSerializer  # Morphic
    permission_type_map = {
        **VerboseAutoPermissionViewSetMixin.permission_type_map,
        "create": None,
        "preview": None,
        "bulk_create": None,
        "event": None,
        "state_machine": None,
    }

    def get_serializer_class(self):
        if self.action == "create":
            return serializers.GenericCreateProposalSerializer
        elif self.action == "list":
            return serializers.ProposalDetailSerializer
        return super().get_serializer_class()

    def get_queryset(self):
        # Proposal and subtypes!
        if self.action == "list":
            return Proposal.objects.none()
        user = self.request.user
        return (
            Proposal.objects.filter(
                models.Q(
                    agenda_item__meeting__roles__user=user,
                    agenda_item__meeting__roles__assigned__contains=ROLE_MODERATOR,
                )
                | models.Q(agenda_item__meeting__roles__user=user)
                & ~models.Q(agenda_item__state="private")
            )
            .select_related("agenda_item__meeting")
            .select_subclasses()
            .distinct()
        )

    def _get_edited_proposal(self, pk) -> Proposal:
        """
        A proposal the request user may change, for previewing an edit of it.
        """
        try:
            proposal = self.get_queryset().get(pk=pk)
        except (Proposal.DoesNotExist, ValueError, TypeError):
            raise ValidationError({"pk": [_("No such proposal")]})
        if not self.request.user.has_perm(Proposal.get_perm("change"), proposal):
            raise ValidationError({"pk": [_("You may not change this proposal")]})
        return proposal

    def _validate_many(self, request, preview: bool = False) -> list:
        """
        Validate a list of proposals, each with its own (morphic) serializer.
        Errors are raised as a list aligned with the input, like DRFs ListSerializer.
        A preview item with a pk previews an edit of that proposal.
        """
        items = request.data
        if not isinstance(items, list) or not items:
            raise ValidationError(
                {"non_field_errors": [_("Expected a non-empty list of proposals")]}
            )
        if len(items) > MAX_BULK_PROPOSALS:
            raise ValidationError(
                {
                    "non_field_errors": [
                        _("You can add at most %(max)s proposals at a time")
                        % {"max": MAX_BULK_PROPOSALS}
                    ]
                }
            )
        serializers_ = []
        errors = []
        for item in items:
            if not isinstance(item, dict):
                errors.append({"non_field_errors": [_("Expected an object")]})
                continue
            context = self.get_serializer_context()
            try:
                if preview and item.get("pk") is not None:
                    context["proposal"] = self._get_edited_proposal(item["pk"])
                serializer = self.get_serializer(data=item, context=context)
            except ValidationError as exc:
                # Bad shortname or pk
                errors.append(exc.detail)
                continue
            serializer.is_valid()
            errors.append(serializer.errors)
            serializers_.append(serializer)
        if any(errors):
            raise ValidationError(errors)
        return serializers_

    @action(
        methods=["post"],
        detail=False,
        serializer_class=serializers.GenericCreateProposalSerializer,
    )
    def preview(self, request, *args, **kwargs):
        data = [
            serializer.to_representation(serializer.validated_data)
            for serializer in self._validate_many(request, preview=True)
        ]
        return Response(data=data)

    @action(
        methods=["post"],
        detail=False,
        url_path="bulk-create",
        serializer_class=serializers.GenericCreateProposalSerializer,
    )
    def bulk_create(self, request, *args, **kwargs):
        # Validate everything before saving anything
        serializers_ = self._validate_many(request)
        with transaction.atomic():
            for serializer in serializers_:
                serializer.save()
        return Response(
            data=[serializer.data for serializer in serializers_],
            status=status.HTTP_201_CREATED,
        )


@router.register("text-documents", basename="text-document")
class TextDocumentViewSet(VerboseAutoPermissionViewSetMixin, ModelViewSet):
    serializer_class = serializers.TextDocumentSerializer
    permission_type_map = {
        **VerboseAutoPermissionViewSetMixin.permission_type_map,
        "create": None,  # Handled by qs
        "retrieve": None,
    }

    def get_serializer_class(self):
        if self.action == "create":
            return serializers.CreateTextDocumentSerializer
        return super().get_serializer_class()

    def get_queryset(self):
        if self.action == "list":
            return TextDocument.objects.none()
        user = self.request.user
        return TextDocument.objects.filter(
            models.Q(
                agenda_item__meeting__roles__user=user,
                agenda_item__meeting__roles__assigned__contains=ROLE_MODERATOR,
            )
            | models.Q(agenda_item__meeting__roles__user=user)
            & ~models.Q(agenda_item__state="private")
        ).distinct()


@router.register("export-proposals", basename="export-proposals")
class ExportProposalsViewSet(viewsets.GenericViewSet):
    serializer_class = serializers.GenericExportProposalSerializer  # Morphic

    def get_queryset(self):
        return Meeting.objects.filter(
            roles__user=self.request.user, roles__assigned__contains=ROLE_MODERATOR
        )

    def list(self, request):
        return Response(data=[])

    def get_export_qs(self, meeting: Meeting):
        return (
            Proposal.objects.all()
            .select_subclasses()
            .select_related("author", "meeting_group", "agenda_item__meeting")
            .filter(agenda_item__in=meeting.agenda_items.all())
            .order_by("agenda_item__order", "created")
        )

    @action(
        methods=["get"],
        detail=True,
    )
    def csv(self, request, *args, **kwargs):
        meeting = self.get_object()
        export_qs = self.get_export_qs(meeting)
        if not export_qs.exists():
            raise Http404("No data yet")
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = (
            f'attachment; filename="proposals_{meeting.pk}_export.csv"'
        )
        # FIXME:Get proper field headers
        fieldnames = GenericExportProposalSerializer.get_all_field_names()
        writer = csv.DictWriter(response, fieldnames=fieldnames)
        writer.writeheader()
        for item in export_qs:
            serializer = GenericExportProposalSerializer(item)
            writer.writerow(serializer.data)
        return response

    @action(
        methods=["get"],
        detail=True,
        renderer_classes=[JSONRenderer],
    )
    def json(self, request, *args, **kwargs):
        meeting = self.get_object()
        export_qs = self.get_export_qs(meeting)
        data = [self.get_serializer(item).data for item in export_qs]
        return Response(
            data,
            headers={
                "Content-Disposition": f'attachment; filename="proposals_{meeting.pk}_export.json"'
            },
        )
