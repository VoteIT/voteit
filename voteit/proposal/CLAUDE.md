# proposal

Manages proposals (motions/amendments) within meeting agenda items. Supports regular text proposals and diff proposals (amendments to a reference document). Handles state transitions, permission checks, WebSocket broadcasting, CSV/JSON export, and pluggable proposal-ID generation.

## Tests

```bash
python manage.py test voteit.proposal --keepdb --failfast
```

## Key files

- `models.py` — `Proposal`, `DiffProposal` (MTI), `TextDocument`, `TextParagraph`; bind to state machine via `StateMachineModelMixin` (access as `proposal.sm`)
- `statemachines.py` — `ProposalStateMachine`: states PUBLISHED / RETRACTED / VOTING / APPROVED / DENIED / UNHANDLED
- `rules.py` — django-rules permission predicates for ADD / CHANGE / DELETE / RETRACT
- `signals.py` — post-save/pre-delete handlers that broadcast to ParticipantsChannel and ModeratorsChannel
- `messages.py` — `ProposalChanged`, `ProposalDeleted`, `TextDocumentChanged/Deleted` WebSocket messages (no `*.added`; the client upserts on `pk`)
- `diff.py` — `Changes` class: word-level HTML diff between original and amended text
- `app/proposal_id/userid.py` — `new_prop_id` / `preview_prop_id`: proposal IDs like `"john-doe-1"`
- `rest_api/views.py` — `ProposalViewSet`, `TextDocumentViewSet`, `ExportProposalsViewSet`
- `rest_api/serializers.py` — Morphic serializer pattern for Proposal vs DiffProposal

## Non-obvious design decisions

### Multi-table inheritance + InheritanceManager
`DiffProposal` extends `Proposal` via Django MTI. Querysets call `.select_subclasses()` (django-model-utils `InheritanceManager`) to return concrete types. The morphic serializer then dispatches to the right DRF serializer at runtime based on `get_model_shortname(instance)`.

### Morphic serializers
`GenericProposalSerializer` and `GenericCreateProposalSerializer` override `__new__` to swap themselves with the correct concrete serializer chosen from a registry keyed by shortname (`"proposal"` or `"diff_proposal"`). Do not use them with `many=True`.

### Proposal-ID policy
`Proposal.save()` calls `new_prop_id()` from `app/proposal_id/userid.py` for a new ID: `"username-1"`, `"username-2"`, etc., numbered per meeting. `preview_prop_id()` gives the not-yet-numbered form (`"username-{n}"`) used by the proposal preview endpoint.

### prop_id is always added to tags
`Proposal.save()` ensures `prop_id` appears in the `tags` list. This is how proposals can be cross-referenced by tag from other content.
Anonymising the author renames it everywhere, see `rename_proposal_ids` in `voteit/core/anonymise.py`.
Changing author, meeting group or as_group through the API gives the proposal a prop_id of the new base, unless other content in the meeting has the old one in its tags (`has_prop_id_references`); then it keeps it. Body hashtags are copied into tags by `RichTextSerializerMixin`, except on agenda items. The preview endpoint takes the edited proposal's `pk` and answers `prop_id_locked`.

### State machine transitions carry permission guards
Events such as `retract`, `lock_for_vote`, `approve`, `deny` are defined in `ProposalStateMachine` with `validators` that check permissions (not only at the API layer). The `RETRACT` permission string is exposed as `PERM_RETRACT = "retract"` in `__init__.py`. Trigger events via `proposal.sm.send(event_name, user=request.user)` or through the `POST /{id}/event/` REST endpoint.

### Signal-driven WebSocket broadcasting
`signals.py` uses post_save / pre_delete signals to publish to `voteit.messaging` channels. Initial state lives in `collectors.py`: `attach_proposals()` bundles proposals with `app_state.add_batch(ProposalChanged, ...)`, arriving as one `proposal.changed.batch` (efficient initial load). Private agenda items are only sent to ModeratorsChannel. `@disable_on_raw_save` prevents broadcasts during data migrations.

### TextDocument + TextParagraph lifecycle
`TextDocument.save()` is wrapped in `transaction.atomic()` and calls `create_text_paragraphs()` to split body on double newlines. `TextParagraph.tag` = `"{base_tag}-{paragraph_id}"`. A DiffProposal references a single `TextParagraph` — you cannot edit or delete a `TextDocument` that already has diff proposals (enforced by the `has_no_proposals` predicate on CHANGE/DELETE of TextDocument).
