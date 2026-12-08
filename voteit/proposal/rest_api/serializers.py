from copy import copy
from typing import OrderedDict

from django.db import transaction

from django.utils.text import slugify
from django.utils.translation import gettext as _
from rest_framework import exceptions
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from voteit.agenda.models import AgendaItem
from voteit.core.rest_api.serializers import BaseModelSerializer
from voteit.core.rest_api.serializers import ExportBaseSerializerMixin
from voteit.core.rest_api.serializers import RichTextSerializerMixin
from voteit.core.rest_api.utils import validate_model_add
from voteit.core.rest_api.validators import ValidateGroupAIContext
from voteit.core.utils import get_model_shortname
from voteit.proposal.app.proposal_id import has_prop_id_references
from voteit.proposal.app.proposal_id import new_prop_id
from voteit.proposal.app.proposal_id import preview_prop_id
from voteit.proposal.app.proposal_id import prop_id_needs_change
from voteit.proposal.diff import Changes
from voteit.proposal.models import DiffProposal
from voteit.proposal.models import Proposal
from voteit.proposal.models import TextDocument
from voteit.proposal.models import TextParagraph

__all__ = (
    "GenericCreateProposalSerializer",
    "GenericProposalSerializer",
    "ProposalDetailSerializer",
    "ProposalCreateSerializer",
    "DiffProposalCreateSerializer",
    "DiffProposalDetailSerializer",
    "TextParagraphSerializer",
    "TextDocumentSerializer",
)


class GenericCreateProposalSerializer(serializers.Serializer):
    """
    Select serializer based on instance shortname.

    Don't subclass this, but register any model serializers you'd like to use.

    >>> serializer = GenericCreateProposalSerializer(data={'shortname': 'proposal'})
    >>> serializer.__class__.__name__
    'ProposalCreateSerializer'

    >>> serializer = GenericCreateProposalSerializer(data={'shortname': 'diff_proposal'})
    >>> serializer.__class__.__name__
    'DiffProposalCreateSerializer'

    The default is a regular proposal
    >>> serializer = GenericCreateProposalSerializer(data={})
    >>> serializer.__class__.__name__
    'ProposalCreateSerializer'
    """

    registry = {}

    def __new__(cls, *args, **kwargs):
        shortname = kwargs.get("data", {}).get("shortname", "proposal")
        if shortname is None:
            raise exceptions.ValidationError({"shortname": "Required"})
        try:
            serializer = cls.registry[shortname]
        except (KeyError, TypeError):
            # TypeError: unhashable, e.g. a list
            raise exceptions.ValidationError({"shortname": "No such type"})
        return serializer(*args, **kwargs)


class GenericProposalSerializer(serializers.Serializer):
    """
    Select serializer based on instance shortname.

    Don't subclass this, but register any model serializers you'd like to use.

    >>> from voteit.proposal.models import Proposal
    >>> dummy = Proposal()
    >>> serializer = GenericProposalSerializer(dummy)
    >>> serializer.__class__.__name__
    'ProposalDetailSerializer'

    >>> from voteit.proposal.models import DiffProposal
    >>> diff_dummy = DiffProposal()
    >>> serializer = GenericProposalSerializer(diff_dummy)
    >>> serializer.__class__.__name__
    'DiffProposalDetailSerializer'
    """

    registry = {}

    def __new__(cls, instance, *args, many=False, **kwargs):
        if many:
            raise ValueError("Can't use many on this serializer")
        shortname = get_model_shortname(instance)
        try:
            serializer = cls.registry[shortname]
        except KeyError:
            raise exceptions.ValidationError({"shortname": "No such type"})
        return serializer(instance, *args, **kwargs)


AUTHOR_FIELDS = ("author", "meeting_group", "as_group")


def is_prop_id_locked(proposal: Proposal) -> bool:
    """
    The proposal, with any new author, group or as_group set but not saved,
    should get another prop_id but other content refers to the current one.
    """
    return prop_id_needs_change(proposal) and has_prop_id_references(proposal)


class ProposalDetailSerializer(RichTextSerializerMixin, BaseModelSerializer):
    shortname = serializers.SerializerMethodField()

    class Meta:
        model = Proposal
        read_only_fields = [
            "created",
            "modified",
            "state",
            "prop_id",
            "state",
            "pk",
            "agenda_item",
            "shortname",
        ]
        fields = read_only_fields + [
            "author",
            "body",
            "meeting_group",
            "mentions",
            "tags",
            "as_group",
        ]

    def get_shortname(self, instance):
        return get_model_shortname(instance)

    def update(self, instance: Proposal, validated_data: dict):
        """
        A new author, group or as_group gives the proposal a prop_id of that base,
        unless other content refers to the current one as a tag.
        """
        author_attrs = {
            f: validated_data[f] for f in AUTHOR_FIELDS if f in validated_data
        }
        if not author_attrs:
            return super().update(instance, validated_data)
        with transaction.atomic():
            for f, value in author_attrs.items():
                setattr(instance, f, value)
            if prop_id_needs_change(instance) and not has_prop_id_references(instance):
                old = instance.prop_id
                instance.prop_id = new_prop_id(instance)
                instance.tags = [t for t in instance.tags if t != old]
                if "tags" in validated_data:
                    validated_data["tags"] = [
                        t for t in validated_data["tags"] if t != old
                    ]
            return super().update(instance, validated_data)


class ProposalCreateSerializer(RichTextSerializerMixin, BaseModelSerializer):
    """
    Also used to preview proposals. Previewing an edit of an existing proposal,
    the view puts it in the context as "proposal".
    """

    prop_id = serializers.SerializerMethodField()
    prop_id_locked = serializers.SerializerMethodField()

    def _edited_proposal(self, data: dict) -> Proposal | None:
        """The proposal being edited, as the previewed data would leave it. Not saved."""
        proposal = self.context.get("proposal")
        if proposal is None:
            return None
        edited = copy(proposal)
        for f in AUTHOR_FIELDS:
            if f in data:
                setattr(edited, f, data[f])
        return edited

    def get_prop_id(self, instance):
        if isinstance(instance, Proposal):
            return instance.prop_id
        # Preview: instance is validated_data, nothing has been saved yet
        edited = self._edited_proposal(instance)
        if edited is not None and (
            not prop_id_needs_change(edited) or is_prop_id_locked(edited)
        ):
            return edited.prop_id
        return preview_prop_id(
            author=instance.get("author"),
            meeting_group=instance.get("meeting_group"),
            as_group=instance.get("as_group", False),
        )

    def get_prop_id_locked(self, instance) -> bool:
        if isinstance(instance, Proposal):
            return False
        edited = self._edited_proposal(instance)
        return edited is not None and is_prop_id_locked(edited)

    class Meta:
        model = Proposal
        read_only_fields = [
            "pk",
            "prop_id",
            "prop_id_locked",
        ]
        fields = [
            "author",
            "agenda_item",
            "body",
            "meeting_group",
            "mentions",
            "prop_id",
            "tags",
            "as_group",
        ] + read_only_fields
        validators = (ValidateGroupAIContext(),)
        extra_kwargs = {
            "agenda_item": {"required": True},
        }

    def validate_agenda_item(self, value):
        validate_model_add(self, Proposal, value)
        return value


class DiffProposalCreateSerializer(ProposalCreateSerializer):
    body_diff_brief = serializers.SerializerMethodField()

    class Meta(ProposalCreateSerializer.Meta):
        model = DiffProposal
        fields = [
            "paragraph",
            "body_diff_brief",
        ] + ProposalCreateSerializer.Meta.fields

    def get_body_diff(
        self, instance: OrderedDict | DiffProposal, brief: bool = False
    ) -> str:
        if isinstance(instance, DiffProposal):
            ch = Changes(instance.paragraph.body, instance.body)
        elif isinstance(instance, dict):
            para = instance["paragraph"]
            if isinstance(para, TextParagraph):
                para = para.pk
            text = TextParagraph.objects.get(pk=para)
            ch = Changes(text.body, instance["body"])
        else:
            raise TypeError("Not a diff proposal or a dict")
        return ch.get_html(brief=brief)

    def get_body_diff_brief(self, instance: OrderedDict | DiffProposal) -> str:
        return self.get_body_diff(instance, brief=True)

    def validate(self, attrs: OrderedDict):
        attrs = super().validate(attrs)
        if isinstance(attrs["paragraph"], TextParagraph):
            if attrs["paragraph"].body == attrs["body"]:
                raise ValidationError({"body": [_("Identical with original text")]})
        else:
            raise TypeError("Got something other than TextParagraph as 'paragraph'")
        return attrs

    def validate_agenda_item(self, value):
        validate_model_add(self, DiffProposal, value)
        return value


class DiffProposalDetailSerializer(ProposalDetailSerializer):
    body_diff_brief = serializers.SerializerMethodField()

    class Meta(ProposalDetailSerializer.Meta):
        model = DiffProposal
        read_only_fields = [
            "paragraph",
            "body_diff_brief",
        ] + ProposalDetailSerializer.Meta.read_only_fields
        fields = read_only_fields + ProposalDetailSerializer.Meta.fields

    def get_body_diff_brief(self, instance: DiffProposal) -> str:
        ch = Changes(instance.paragraph.body, instance.body)
        return ch.get_html(brief=True)

    def validate_body(self, value):
        if self.instance.paragraph.body == value:
            raise ValidationError(_("Identical with original text"))
        return value


GenericProposalSerializer.registry["proposal"] = ProposalDetailSerializer
GenericProposalSerializer.registry["diff_proposal"] = DiffProposalDetailSerializer
GenericCreateProposalSerializer.registry["proposal"] = ProposalCreateSerializer
GenericCreateProposalSerializer.registry["diff_proposal"] = DiffProposalCreateSerializer


class TextParagraphSerializer(serializers.ModelSerializer):
    class Meta:
        model = TextParagraph
        read_only_fields = [
            "paragraph_id",
            "pk",
            "body",
            "tag",
        ]
        fields = read_only_fields


def adjust_tag(value: str) -> str:
    return slugify(value)[:25]


class CreateTextDocumentSerializer(BaseModelSerializer):
    class Meta:
        model = TextDocument
        read_only_fields = [
            "created",
            "modified",
            "pk",
        ]
        fields = read_only_fields + [
            "agenda_item",
            "body",
            "base_tag",
            "title",
        ]
        extra_kwargs = {
            "agenda_item": {"required": True},
        }

    def validate(self, attrs: dict) -> dict:
        attrs = super().validate(attrs)
        attrs["base_tag"] = base_tag = adjust_tag(attrs["base_tag"])
        ai = attrs["agenda_item"]
        if isinstance(ai, AgendaItem):
            ai = ai.pk
        if TextDocument.objects.filter(agenda_item=ai, base_tag=base_tag).exists():
            raise ValidationError({"base_tag": _("Must be unique for agenda item")})
        return attrs

    def validate_agenda_item(self, value):
        validate_model_add(self, TextDocument, value)
        return value


class TextDocumentSerializer(serializers.ModelSerializer):
    paragraphs = serializers.SerializerMethodField()

    class Meta:
        model = TextDocument
        read_only_fields = [
            "created",
            "modified",
            "pk",
            "agenda_item",
            "paragraphs",
        ]
        fields = read_only_fields + [
            "body",
            "base_tag",
            "title",
        ]

    def get_paragraphs(self, instance: TextDocument):
        return list(
            TextParagraphSerializer(
                instance.text_paragraphs.all().order_by("paragraph_id"), many=True
            ).data
        )

    def validate(self, attrs: dict) -> dict:
        attrs = super().validate(attrs)
        if "base_tag" in attrs:
            attrs["base_tag"] = base_tag = adjust_tag(attrs["base_tag"])
            if (
                self.instance.agenda_item.text_documents.filter(base_tag=base_tag)
                .exclude(pk=self.instance.pk)
                .exists()
            ):
                raise ValidationError({"base_tag": _("Must be unique for agenda item")})
        return attrs


class GenericExportProposalSerializer(serializers.Serializer):
    """
    Select serializer based on instance shortname.

    Don't subclass this, but register any model serializers you'd like to use.

    >>> from voteit.proposal.models import Proposal
    >>> dummy = Proposal()
    >>> serializer = GenericExportProposalSerializer(dummy)
    >>> serializer.__class__.__name__
    'ExportProposalSerializer'

    >>> from voteit.proposal.models import DiffProposal
    >>> diff_dummy = DiffProposal()
    >>> serializer = GenericExportProposalSerializer(diff_dummy)
    >>> serializer.__class__.__name__
    'ExportDiffProposalSerializer'
    """

    registry = {}

    def __new__(cls, instance, *args, many=False, **kwargs):
        if many:
            raise ValueError("Can't use many on this serializer")
        shortname = get_model_shortname(instance)
        try:
            serializer = cls.registry[shortname]
        except KeyError:
            raise exceptions.ValidationError({"shortname": "No such type"})
        return serializer(instance, *args, **kwargs)

    @classmethod
    def get_all_field_names(cls) -> list[str]:
        result = list(cls.registry["proposal"].Meta.fields)
        for serializer in [
            serializer
            for (name, serializer) in cls.registry.items()
            if name != "proposal"
        ]:
            for fname in serializer.Meta.fields:
                if fname not in result:
                    result.append(fname)
        return result


class ExportProposalSerializer(ProposalDetailSerializer, ExportBaseSerializerMixin):
    class Meta(DiffProposalDetailSerializer.Meta):
        fields = (
            list(
                x for x in ProposalDetailSerializer.Meta.fields if x not in ["mentions"]
            )
            + ExportBaseSerializerMixin.Meta.fields
        )


class ExportDiffProposalSerializer(
    ExportBaseSerializerMixin, DiffProposalDetailSerializer
):
    class Meta(DiffProposalDetailSerializer.Meta):
        fields = (
            list(
                x
                for x in DiffProposalDetailSerializer.Meta.fields
                if x not in ["body_diff_brief", "mentions"]
            )
            + ExportBaseSerializerMixin.Meta.fields
        )


GenericExportProposalSerializer.registry["proposal"] = ExportProposalSerializer
GenericExportProposalSerializer.registry["diff_proposal"] = ExportDiffProposalSerializer
