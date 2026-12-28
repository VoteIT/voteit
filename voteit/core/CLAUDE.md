# voteit.core

The foundational app for the entire VoteIT project. It provides the abstract base classes, role and permission infrastructure, the Registry pattern, the custom User model, state machine signal integration, and shared REST API mixins that every other app depends on. No business logic lives here — only structural primitives and cross-cutting concerns.

## Abstract Base Classes (`abcs.py`)

Three context ABCs enforce a consistent interface across all models. Every model must inherit the appropriate one:

- `OrganisationContext` — anything scoped to an org; requires `.organisation` property
- `MeetingContext(AuditLogMixin, ABCModel)` — anything scoped to a meeting; requires `.meeting` property
- `AgendaItemContext(AuditLogMixin, ABCModel)` — anything scoped to an agenda item; requires `.agenda_item` property

`ABCModel` resolves the Django / `ABCMeta` metaclass conflict. Use it (or a subclass) instead of `models.Model` when you also need abstract methods.

`AuditLogMixin` is mixed into all three context classes, and into `User`. Its `get_additional_data()` annotates log entries with `{o, m, ai}`. `o` should be set whenever the object belongs to an organisation: the stats job and the `LogEntry` admin filter attribute entries by it rather than by the actor, who may be deleted, missing (jobs) or from another organisation. Getting `o` can cost a query for the meeting (two for agenda-item content), unless the relation is already loaded on the instance. Logged models outside the mixin (`Vote`, `MeetingGroupAnnotation`) delegate to their parent's `get_additional_data()`.

`BaseContent` (`models.py`) is the shared mixin for user-authored content — it adds `body` (rich text), `author`, `created`, `modified`, `mentions` (M2M to User), and `tags` (ArrayField).

## Role System

### Role (`role.py`)

`Role` extends `str`. This is intentional: roles compare equal to plain strings, hash identically, serialize to JSON, and can be stored in sets. Each role has a `title`, optional `description`, optional `predicate` (linked predicate), and a `requires` set of other roles.

When roles have requirements, adding role X automatically adds all roles that X requires (transitive). Removing role X also removes any role whose `requires` set includes X.

### Roles model (`models.py`)

`Roles(ABCModel)` is the abstract join table between a user and a context (e.g. `MeetingRoles`). Subclasses must declare:
- `context` — FK to the context model (e.g. Meeting)
- `valid_roles` — class-level dict mapping name → Role
- `assigned` — `RolesField` (see Fields below)

Mutations go through `.add(*roles)` and `.remove(*roles)` which fire the `roles_added` / `roles_removed` signals. A `Roles` row is auto-deleted when `.assigned` becomes empty.

`Roles.save()` enforces that the user and context belong to the same organisation. Testing users with `organisation=None` are exempt.

### RoleContextMixin (`models.py`)

Abstract mixin for any model that can have roles assigned to it (Meeting, Organisation). Provides:
- `add_roles(user, *roles)` / `remove_roles(user, *roles)` — delegate to the `Roles` subclass
- `get_roles(user)` → `set[Role] | None`
- `has_roles(user, *roles)` / `has_any_roles(user, *roles)` — efficient DB-level checks
- `get_userids_with_roles(*roles)` / `get_userids_with_any_roles(*roles)` — return PKs

All methods silently return an empty result for anonymous (unauthenticated) users via the `@real_user_only` decorator.

## Custom Fields (`fields.py`)

**`RolesField`** — stores a sorted comma-separated list of role names in a single `CharField`. Reads back as `list[str]`. Validates against `valid_keys` at the field level. Used as the `assigned` column on all `Roles` subclasses.

**`RichTextField`** — a `TextField` that runs an HTML cleaner (`strict_clean_html` by default) in `pre_save`. The cleaner is configurable; `relaxed_clean_html` is available for moderator-authored content.

## User Model (`models.py`)

`User(AbstractUser)` adds:
- `organisation` — FK to Organisation (nullable only to ease testing; should never be null in production)
- `userid` — optional human-readable ID (lowercase alphanumeric + `-_`); unique per organisation
- `identity_id` — opaque string used to link accounts across organisations (e.g. for SSO)
- `img_url` — external profile image URL
- `image` — uploaded profile image (stored at `org_{org_id}/images/{uuid}.{ext}`)
- `anonymised` — when `anonymise.anonymise_user` blanked the row, or null. Exposed read-only on `UserSerializer` / `UserListSerializer`; the frontend renders a "removed user" label for it
- `removal_requested` — GDPR: when the user asked to be removed, or null. Set and cleared by the user via `POST /api/user/request-removal/` with `{"request_removal": bool}`, or cleared by aborting with the token from the email (`POST /api/user/abort-removal/`)

`userid` uniqueness is enforced per organisation via a `UniqueConstraint`. The `UserIDValidator` restricts charset to `[a-z0-9-_]`.

On `post_save` (not on create) / `pre_delete`, an `InvalidateUserCache` WebSocket message is broadcast to the user's own `OrganisationChannel` to flush any SPA-side cache. Every socket joins that channel on connect, so it reaches everyone who could hold a cached copy. A user without an organisation publishes nothing.

## Sessions (`sessions.py`)

`POST /api/user/logout/` accepts `{"everywhere": true}`, which has to end sessions
Django gives no way to enumerate — the production `SESSION_ENGINE` is cache-backed,
so there is not even a table to scan. A `user_logged_in` receiver (`signals.py`) records the
session key in the cache, and `end_tracked_sessions(user_pk)` deletes each one
through the configured store.

It is **best effort**, and deliberately not relied on alone. The cache list is
read-modify-write, so two near-simultaneous logins can lose a key.
What covers every *connected* device regardless is the second layer: `close_user_connections(pk,
flush_session=True)` asks each consumer to delete its own session on the way out
(`voteit/messaging/close.py`). This module is what additionally reaches a device
that is logged in but has no socket open.

An ordinary logout closes only that session's sockets and calls `forget_session`,
so it does not leave a dead key behind.

Tests that touch the cache must use `IsolatedCacheMixin` from `testing.py` — the
default cache lives for the whole run and is never cleared between tests.

## Removal requests (`removal.py`)

`POST /api/user/request-removal/` sets `removal_requested` and, on commit, schedules an
email `REMOVAL_EMAIL_DELAY_MINUTES` (default 10) later in the `long` queue (`enqueue_in`, job id `user-removal-email-<pk>`).
The email is the guard against someone else requesting removal from the owner's
unattended session, so it goes to the account's address with an abort link to the
frontend (`ABORT_REMOVAL_URL`). It is written in the language active during the request.
That page POSTs the token to `/api/user/abort-removal/` (AllowAny).

The link is not a GET that aborts: mail scanners open links, and would silently abort
genuine requests.

The token is signed over the user pk and the `removal_requested` timestamp, so it dies when
the request is withdrawn or made again. The job checks the same timestamp before sending.
Cancelling the job on abort is therefore only tidiness, and a failed cancel can't send a
stale email. Requesting again while a request stands keeps the original time and sends nothing.

When the job runs on a user whose report says `no_activity`, it deletes the user instead.
On `log_trail` it anonymises them instead (`anonymise_user`) and sends the removal confirmation;
there's nothing for a manager to judge, but deleting would leave their log entries without an actor.
It holds a row lock, so an abort can't slip in between the check and the delete. The abort
takes the same lock and only clears the request it was given, on a row that isn't
anonymised, so losing that race is a 400 rather than a 500 or a false success. A user
without an organisation can't be emailed and makes the job raise. After
commit it ends tracked sessions, closes sockets (`LOGGED_OUT_EVERYWHERE`, flushing
sessions) and emails a removal confirmation. A delete blocked by `RESTRICT` (content the
report can't place, like a post without an agenda item) is logged, and the regular abort
email goes out instead.

`remove_user(user, language)` is the manager's removal (see `RemovalRequestsViewSet.remove`
in `voteit.organisation`). It deletes the user when the report says `no_activity` and the
delete isn't blocked, and calls `anonymise_user` otherwise (`log_trail` included). Either way it ends access,
cancels the queued email, clears any postpone and sends the removal confirmation after commit. The caller holds the row lock.
`end_user_access(user_pk)` (`sessions.py`) is the shared "log out everywhere" for code
running outside the user's own request.

While a request is pending the user is locked out of the REST API by the default
permission, `voteit.core.rest_api.permissions.IsAuthenticated`: a 403 with
`"code": "removal_requested"` in the body. Actions that stay open are listed by name in the
view's `removal_requested_actions` -- on `UserView`, the reads, `logout`, `switch` and
`request_removal`. Don't set `IsAuthenticated` explicitly where the default would do.

Logging in to an account with a pending request is stopped by the
`stop_if_removal_requested` pipeline step, which redirects to the same abort page
with a fresh token (`abort_removal_path`).

`get_removal_reports(users)` (`get_removal_report(user)` for one) gathers what removing a user would affect, for org managers
(`/api/removal-requests/`, `voteit.organisation`). It lists it explicitly rather than as a
score, because managers can't read a number. Per meeting, it reports roles, used invite,
group titles, and counts of proposals, discussion posts, votes, speaker entries,
ongoing polls the user can vote in, vote transfers (given or received) and reactions.
Vote transfers and reactions cascade on delete, so they are there to keep such a user
out of `no_activity`. `log_entries` counts the auditlog entries the user is actor of,
except those on their own `User` row and on `UserSocialAuth` (both go with the user), and
those a merge wrote (correlation id starting with `MERGE_CID_PREFIX`). It costs
13 queries for any number of users.

A meeting is listed if any of these touch it, so content outlives removed roles.
`classification`, least to most in need of care: `no_activity` (nothing listed and no
`log_entries`, the only class that is deleted), `log_trail` (no meeting listed, but
`log_entries`: e.g. everything they did was in a meeting since deleted), `inactive_meetings`, `active_meeting` (upcoming or ongoing),
`ongoing_poll` (in the electoral register of an ongoing poll), `organisation_roles`
(trumps the rest: it changes who runs the organisation). `removable_after` is the request
time plus `REMOVAL_WAIT_HOURS` (default 3), which gives the owner time to abort.

## Anonymising (`anonymise.py`)

`anonymise_user(user)` is for users who can't be deleted. It keeps the pk and every
reference to the row (roles, content, invites' `used_by`) and blanks what
identifies the person:
- On the row: names, email, `userid`, `identity_id`, `img_url` and `image` (the file is
  deleted after commit). `username` becomes `removed-<pk>`, since it's unique and
  required. The password becomes unusable, and `is_active` / `is_staff` /
  `is_superuser` are cleared. `last_login` is kept. `anonymised` is set.
- `user_data` on invites they used is emptied.
- Votes are deleted. Closed polls keep their ballots and result on the poll, so
  nothing changes there; ongoing polls get their status (vote count) republished.
- Login methods are deleted. They hold the provider's uid, tokens and verified
  addresses, and would otherwise lead a new login back to this row.
- After commit, tracked sessions end and sockets close with `LOGGED_OUT_EVERYWHERE`.
- `blank_mentions` empties @mentions of them and sets their `data-value` to `REMOVED_MENTION`
  (`:removed:`, which can't be a userid): in every `BaseContent` body, and in the bodies
  auditlog keeps in `changes`. Quill stores the name in the body. The frontend shows its own
  translated label for such mentions (CSS in `App.vue`). Written with `update()`, so no new log entry
  holds the old body, `modified` stays and nothing is pushed: open clients see it after a reload.
  Also run by a `pre_delete` receiver on `User`, since a deleted user's mentions keep the name too.
- `rename_proposal_ids` gives their proposals IDs that don't identify them: `removed_userid(pk)`
  plus a number (`removed-user-12-1`), in the organisation's `get_language()`. The old number is
  kept when that ID is free in the meeting, else the next free one (`new_prop_id` numbers per
  meeting too). Every proposal they authored is renamed, except IDs of a meeting group
  (`<groupid>-N` for any group in the meeting, since a proposal can change group). Within that
  meeting it renames the hashtag exactly (`eva-1` leaves `eva-10`): `prop_id`, `tags` on every
  `BaseContent`, hashtag spans in bodies (`data-id`, `data-value`, text; written with `_FORMATTER`),
  and the same fields in auditlog `changes` (logged `tags` is the `str()` of the list). Written
  with `update()` like `blank_mentions`: no log entry, no signals, `modified` stays, open clients
  see it after a reload. Not run on delete: `Proposal.author` is `RESTRICT`, so no proposals remain.

Exports (proposals, discussion posts, participants, voters, speakers) show
`removed_user_label(pk)` ("Removed user (12)", translated) in place of the name and
`removed_userid(pk)` (the label slugified, "removed-user-12") in place of the userid.

Auditlog entries are kept, but `blank_actor_details` clears `actor_email` and
`remote_addr` on every entry the user made. A `pre_delete` receiver on `User` does the
same for every delete, since afterwards `actor` is null and the entries can't be found.
Since `User` is logged on names and email, its own log entries still hold the old
values. Scrubbing those is left to a later job, as are log copies of a user's proposals
that were deleted before they were anonymised or deleted: they keep the old `prop_id`.

## Registry Pattern (`component.py`)

`Registry(Dict[str, T])` is a typed dict that doubles as a decorator:

```python
some_registry = Registry(AbstractBase)


@some_registry
class MyConcrete(AbstractBase):
    name = "my_key"  # used as registry key; falls back to __name__.lower()


@some_registry("explicit_key")
class AnotherConcrete(AbstractBase): ...
```

Registration validates that the class is a non-abstract subclass (or instance, for object registries) of the required type. `registry.choices()` returns `[(key, title)]` pairs for use in Django choice fields.

### Registries in use (`registries.py`)

- `predicates` — `PredicateRegistry(Predicate)`: all permission predicates; populated via `@predicate` decorator
- `content_types` — `ContentRegistry(Model)`: all named Django models; populated at app startup from `class_prepared` signal; supports `get_natural_key(obj)`

## Predicate System (`predicate.py`)

`Predicate` extends `rules.Predicate` with:
- `.role` — optional back-link to a `Role` whose check this predicate implements
- `.output()` — serialisable `PredicateOutput` Pydantic schema (used by frontend tooling)
- Optional verbose logging controlled by `VERBOSE_PERMISSION_LOG` / `PERMISSON_LOG_FAIL_ONLY` settings

Use the `@predicate` decorator (from `decorators.py`) rather than `@rules.predicate`. It registers the predicate in the `predicates` registry and links it bidirectionally to a role if `role=` is supplied.

## PERM Constants (`__init__.py`)

```python
from voteit.core import PERM

PERM.VIEW  # "view"
PERM.ADD  # "add"
PERM.CHANGE  # "change"
PERM.DELETE  # "delete"
PERM.MODERATE  # "moderate"
PERM.HANDLE  # "handle"
PERM.CHANGE_ROLES  # "change_roles"
PERM.VIEW_ROLES  # "view_roles"
PERM.CHANGE_STATE  # "change_state"
PERM.ARCHIVE  # "archive"
PERM.MANAGE  # "manage"
PERM.NOT_ALLOWED  # "__not_allowed"
```

These are combined with model names by `RulesModelMixin.get_perm()` to produce full permission strings like `"meeting.moderate"`. Always reference `PERM.*` constants rather than raw strings.

## State Machine Integration (`statemachines.py`)

`TransitionSignalMixin` is mixed into every state machine class in the project. It fires Django signals around each transition:

- `before_sm_transition` — sent before a transition executes; args: `instance`, `source`, `target`, `event`
- `after_sm_transition` — sent after a transition completes; same args

State machine classes follow the naming convention `*StateMachine` and inherit from `StateChart` and `TransitionSignalMixin`. Models bind their state machine via `StateMachineModelMixin` (same module); the machine is accessible as `instance.sm`.

`StateMachineModelMixin` replaces the upstream `statemachine.mixins.MachineMixin`, which built a machine inside every `Model.__init__` — once per row of every queryset, at 209 µs / 31 kB for a `MeetingInvite` and 946 µs / 143 kB for a `Poll`, on rows that almost never read `.sm`. Here `sm` is a `cached_property`, built on first access. This is safe because every such model gives `state` a non-null default, which makes `SyncEngine.start()` an early return, and because the machine reads `state` off the model live rather than snapshotting it. `voteit/core/tests/test_statemachine.py` pins both invariants.

## Shared Rules / Predicates (`rules.py`)

Common predicates available to all apps:

- `is_author` — `instance.author == user`
- `is_author_or_group_author_member` — author check or group membership check
- `is_user` — `instance.user == user`
- `is_not_archived` — state not in archived states for meeting or agenda item
- `is_not_finished` — state not in finished states
- `is_not_private` — state is not `None` or `"private"`

## REST API Mixins (`rest_api/mixins.py`)

### `VerboseAutoPermissionViewSetMixin`

Extends `rules.contrib.rest_framework.AutoPermissionViewSetMixin`. Two additions:
1. Caches the `get_object()` result for the lifetime of a request (avoids a second DB hit when `AutoPermissionViewSetMixin.initial()` and the action handler both call `get_object()`)
2. When `VERBOSE_PERMISSIONS=True` in settings, a `PermissionDenied` response includes the specific permission string and the target object, to help with debugging

The `permission_type_map` extends the base class to mark `"metadata"` and `"transitions"` as `None` (no permission check).

### `StateMachineMixin`

Adds one action to any ViewSet whose model uses `StateMachineModelMixin`:
- `POST|GET|PATCH /…/{id}/event/` — sends an event to the instance's state machine; wraps the call in a durable atomic transaction. `GET` returns the current state without sending anything. The browsable-API description for this action renders the machine as a mermaid diagram (`_sm_to_mermaid`).

Events are dispatched by `SMEventSerializer`, which calls `instance.sm.send(event, user=user)`.

Schema introspection is **not** on this mixin. `StateMachinesViewSet` (`rest_api/views.py`) publishes every registered machine read-only and unauthenticated at `GET /api/state-machines/` and `GET /api/state-machines/<MachineName>/`.

### `ModelContextMixin`

Helper for ViewSets that need to look up a context object (e.g. a Meeting) from request data. Subclasses declare `context_queryset` and optionally `context_lookup_kwarg` / `context_lookup_field`. Call `self.get_context(request)` inside an action.

### Serializer mixins (`rest_api/serializers.py`)

`BaseModelSerializer` validates `author` and `meeting_group` with meeting-scoped permission checks, both in `validate()`. `get_meeting(attrs)` finds the meeting from the instance, the context's `meeting`, or validated `agenda_item` / `meeting` — never from `initial_data`. `RichTextSerializerMixin` auto-extracts hashtags from body into `tags` and numeric `@mentions` into `mentions` (filtered to actual meeting participants).

`PydanticFieldSerializer` bridges Pydantic models and DRF JSON fields — dumps inbound Pydantic instances, passthrough for plain dicts.

## Central Router (`rest_api/router.py`)

```python
from voteit.core.rest_api.router import register


@register("my-prefix", basename="my-base")
class MyViewSet(ViewSet): ...
```

All ViewSets in the project register themselves here. The router is a `DefaultRouter` instance; its URLs are included in the root urlconf at `/api/`.

## Decorators (`decorators.py`)

| Decorator | Purpose |
|-----------|---------|
| `@predicate(role=...)` | Wrap a function as a `Predicate`, register it in the predicates registry, and optionally link it to a `Role` |
| `@on_transaction_commit` | Delay function execution until after the current DB transaction commits; runs immediately if not in an atomic block |
| `@disable_on_raw_save` | Skip signal handler when `raw=True` (e.g. during `loaddata`) |
| `@ensure_atomic` | Assert that the decorated function is called within an active atomic block |
| `@receiver_all_subclasses(signal, sender=Base)` | Connect a signal handler to all models that subclass `sender` |
| `@has_exact_filter(*names)` | Assert that a Manager method's queryset has specific exact filters applied (guards against accidental cross-tenant queries) |
| `@schedule_job(cron_string, ...)` | Run a function on a cron schedule (UTC) in the `long` RQ queue. Only collects the job; `voteit/core/cron.py` hands them to `manage.py rqcron voteit.core.cron`, which must run as a single instance |
| `@csrf_exempt_for_origins(get_origins)` | Skip CSRF for requests whose `Origin` (or `Referer`) is in `get_origins(request, *args, **kwargs)`; everyone else gets Django's usual check. Used for `social:begin`, see `voteit/organisation/views.py` |

## Signals (`signals.py`)

Custom Django signals defined here:

- `remember_session_key` — receiver on Django's `user_logged_in`, feeding `sessions.py`. Connected to the signal rather than to any one view so every way in (password, social auth, `switch`, `force_login`) is covered
- `roles_added` — fired after roles are added; args: `sender` (Roles class), `instance` (Roles row), `roles` (set of Role)
- `roles_removed` — symmetric
- `before_sm_transition` / `after_sm_transition` — state machine lifecycle hooks (see State Machine Integration above)

`VoteitConsumer.post_authentication` sends a `VersionMessage` with the `BACKEND_VERSION` and `FRONTEND_VERSION` env vars to every newly connected client. (The envelope-era `consumer_connected` signal and its `send_versions` receiver are gone.)

## WebSocket Messages (`messages/`)

Four outgoing message types defined here:

- `VersionMessage` (`s.versions`) — backend + frontend version strings; sent on every WebSocket connect
- `RolesChanged` (`roles.changed`) / `RolesRemoved` (`roles.removed`) — notifies clients of role changes with `{user_pk, roles, pk, model}`. These are **deltas**, not object upserts: branch on the action pair, not on the name.
- `InvalidateUserCache` (`user.inv`) — tells the SPA to re-fetch user data after a save or delete
- `Notice` (`s.msg`) — an arbitrary `{type, message}` notice for connected clients, where `type` is `info` / `warning` / `error`. Unrelated to anything else: no pk, no owning model, and not part of the connection lifecycle. Sent on its own with `manage.py send_notice`, or beside a close (`voteit/messaging/close.py`), since `s.closing` carries only a close code

## Background Jobs (`jobs.py`)

`deactivate_unused_users` — runs weekly (Monday 04:35 UTC). Deactivates users who have not logged in for 30 days AND have no meeting or organisation roles; an account that never took part in anything is almost always a registration made by mistake.

The delete is the point, not incidental: the account is left deactivated, and `do_complete` refuses an inactive user.

## Workers (`workers.py`)

`DjangoSimpleWorker` runs jobs without forking and keeps its database connection between them.
`docker-entrypoint.sh` uses it for workers that only handle the `default` queue; `long` keeps rq's forking
worker, since its jobs can run for minutes. Process-global state survives between jobs, so a job in
`default` must not leave any behind (an activated language, for instance).

## User merging (`user_merger.py`)

`UserMerger(source, target, dry_run=False, same_person=False)` moves everything owned by
`source` onto `target` and deactivates `source` (never deletes it). `merge_users` is the
management command; `UserAdmin.merge_users_action` is the admin path, with a dry-run preview.

`same_person=True` skips the `identity_id` equality check, and the admin merge passes it:
only the id proxy writes `identity_id`, so two accounts belonging to one person through any
other provider never match on it, and without the override the admin could not merge exactly
the duplicates this rollout produces. A human confirming both rows in the admin is what the
override stands for. Never set it from a guess.

`user_activity_score(user)` counts meeting roles, votes, proposals and discussion posts. A
zero means nothing of the person's own is on the row.

`pick_merge_target(users, session_user=None)` is the one rule for which account the others are
merged into, shared by the admin merge and the login pipeline: elevated (org roles, staff,
superuser) first, then most activity, then the signed-in account, then the latest login.

**Audit trail.** The merger moves most rows with `update()`, which sends no signals, so it
writes its own auditlog entries:
- `log_reassignment(obj, field, old, new)` -- an UPDATE on each moved row of a registered
  model, e.g. `{"user": [old pk, new pk]}`. Electoral registers get `voter`, speaker lists
  `speaker`. Also used by `pipeline._transfer_social_auths`.
- One summary entry per account: `{"merged_from": ["None", source pk]}` on the target,
  `{"merged_into": ["None", target pk]}` on the source, with a summary under
  `additional_data["merge"]`. Only pks in `changes`, which is what `voteit.stats.archive` keeps.
- Every entry of one merge, the ones role signals write included, shares the correlation id
  `merger.cid` and gets `actor` (the admin, or the person merging at login). Both are set with
  `ContextVar.set`/`reset` and a `pre_save` receiver on `LogEntry`, not auditlog's
  `set_actor()`/`set_extra_data()`: those don't restore the previous context on exit and would
  drop the actor the middleware set for the rest of the request.
- Nothing is written for a dry run or under `disable_auditlog()`.

`run()` locks both rows (`select_for_update`, pk order) and validates inside the transaction,
against the rows as they are then. The target must be active and have no `removal_requested`:
two logins merging the same accounts at once would otherwise deactivate each other's target,
and removing the target would take the merged votes and login methods along. An inactive
source is allowed, it may be a leftover the admin is cleaning up.

Group memberships are moved first, with `update()` so role and votes stay: deleting the
source's `MeetingRoles` afterwards cascades into its memberships
(`meeting.signals.remove_group_memberships`). When both are in the same group, the source's
`votes` are added to the target's membership, so the members still add up to
`MeetingGroup.votes`, and the target takes the source's `role` if it has none of its own.

`crucial_meetings(user)` / `merge_conflicts(users)` — meetings where an account voted, is in an
electoral register or a meeting group. Two accounts with crucial data in the same meeting
must not be merged by their owner, see `resolve_identity_accounts` in `voteit.organisation`.

## Middleware (`middleware.py`)

`SentryUserMiddleware` attaches `{"id": user.pk}` to the Sentry scope and nothing else.
It exists because `send_default_pii` is **off** in `project/settings.py` — which is what
keeps request bodies, headers, cookies and IP addresses out of Sentry, but also stops the
Django integration attaching any user at all. Only added to `MIDDLEWARE` when a
`SENTRY_DSN` is configured. `sentry_sdk` is imported in `__init__`, not at module scope:
that package is in the `docker` extra and absent from a plain dev install, while this module
gets imported by anything that walks the package — `test_docs`'s doctest loader, for one.

Secrets are kept out separately, by an `EventScrubber` with an extended denylist. Sentry's
default list matches key names **exactly** and stops at `secret` and `token`, so
`client_secret`, `access_token` and `id_token` would otherwise sail straight through — and
`recursive=True` matters because they arrive nested inside dicts like PSA's request params
and `extra_data`, where a non-recursive scrubber only ever reads the outer name.

## Managers (`managers.py`)

`AutoInheritanceManager` / `AutoInheritanceQuerySet` — wraps `model_utils.InheritanceManager` and calls `select_subclasses()` automatically on every queryset. `instance_of()` is explicitly disabled here; use a plain `InheritanceManager` if you need it.

## Request Locking (`rest_api/lock.py`)

`RequestLock` — a per-session concurrency guard backed by Django's cache. Raises `LockAlreadyRunning` (→ 409) if a matching request is already processing, or `LockCooldownActive` (→ 429) if a cooldown window is active. Acquire with `lock.acquire(request)`, always release in a `finally` block.

## REST API Filters (`rest_api/filters.py`)

`ActionAnnotatedDjangoFilterBackend` — annotates the filterset with `view_action` and `view_detail` from the view, allowing filterset classes to vary behaviour by action.

`RequiredModelChoiceFilter` — a `ModelChoiceFilter` that returns `qs.none()` if the value is empty, preventing accidental unfiltered querysets.

## Tests

```bash
python manage.py test voteit.core --keepdb --failfast
```

Doctests across all modules are run via `test_docs.py` using `load_doctests` from `testing.py`. Most utility functions, field behaviour, and the predicate/registry systems are covered by doctests in-situ.

`TEST_RUNNER` is `test_runner.VoteITTestRunner`, which keeps tests off the developer's redis: the cache (and cache-backed sessions) becomes `LocMemCache`, the channel layer `InMemoryChannelLayer`, and RQ queues move to redis db 15, flushed at start.

`testing.py` exports several helpers for use across the project:

- `FakeCommit` — context manager that flushes `on_commit` hooks inside a test transaction (avoids needing `TransactionTestCase`)
- `run_permission_tests(tester, url=..., method=..., expected=[...])` — iterates a matrix of (user, expected_status) pairs, rolling back after each via savepoints
- `mk_usertag(value)` / `mk_hashtag(tag)` — produce Quill editor mention HTML for use in body field tests
- `load_doctests(tests, package)` — wires a package's doctests into Django's test loader
- `IsolatedCacheMixin` / `isolated_cache` / `ISOLATED_CACHES` — a per-process cache, emptied before each test. Anything that both writes and reads the cache needs this: the default one lives for the whole run and is never cleared, so such a test passes alone and fails in a full run

## Non-obvious Design Decisions

**`Role` inherits from `str`** so roles can be stored in sets, used as dict keys, compared to plain strings, and serialised to JSON without any custom handling. The downside is that `repr` and `__str__` differ — `repr` shows `Title (name)` while `str` gives the name only.

**`models_to_register` is a module-level set** (`__init__.py`). The `class_prepared` signal adds every model to it, and `CoreConfig.ready()` drains it into `content_types`. This two-phase approach avoids importing models before the app registry is ready.

**`VerboseAutoPermissionViewSetMixin` caches `get_object()`** because `AutoPermissionViewSetMixin.initial()` calls `get_object()` for permission checks before the action handler also calls it. Without the cache this causes two identical DB queries per detail request.

**`RolesField` stores data as CSV in a `CharField`** rather than a PostgreSQL `ArrayField`. This predates the project's move to Postgres and is kept for compatibility. The `assigned` field on `Roles` subclasses is the stored form; `from_db_value` unpacks it back to `list[str]` transparently.

**`@on_transaction_commit` runs immediately when not in an atomic block** (i.e. during doctests). This is intentional and documented — it makes doctests work without needing explicit transactions.

**`@ensure_atomic` is the complement** — it raises `RuntimeError` if not inside an atomic block. Use it on methods that must never run outside a transaction (e.g. ER creation).

**`has_exact_filter` guards Manager methods** against accidentally fetching rows without tenant-scoping. A manager method decorated with `@has_exact_filter("organisation")` will raise `IntegrityError` if called on a queryset that lacks an `organisation=...` filter.

**`SMEventSerializer` dispatches events by calling `instance.sm.send(event, user=user)`** rather than looking up a transition method by name. The `user` kwarg is passed through to state machine guards so permission checks inside guards have access to the requesting user.

**Content type names are explicitly declared** via the `name` class attribute on models (`name = "meeting"`, etc.). This short name is the registry key used throughout the system (predicates, signals, WebSocket messages, API payloads). If `name` is absent or `None`, it falls back to `__name__.lower()`.
