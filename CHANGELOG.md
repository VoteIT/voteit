# Changelog

## 1.10.2 (unreleased)

- **No format suffixes in URLs**: URLs like `/api/meetings.json` answer 404, in the token API too. Before, many of them
  failed with a 500. Use `?format=json` or the `Accept` header instead.
- **Faster subscriptions**: Worker containers that only handle the `default` queue run jobs without forking, and reuse
  their database connection. Clients get their data sooner when many connect at once, with less load on Postgres. The
  database connection pool is off in all worker containers (`DB_POOL=0`). A crashing job now stops its worker, so those
  containers need a restart policy. Use `worker default --worker-class rq.Worker` for the old behaviour
  (#432).

## 1.10.1 (2026-12-18)

- **Admin removed**: With `DEBUG` off, `/admin/` is a 404 unless already authenticated as staff.

## 1.10.0 (2026-12-15)

- **Poll editing**: Moderators can change a private or upcoming poll's `proposals`, `settings`, `p_ord` and
  `withheld_result` with `PATCH /api/polls/<pk>/`, not only its title and body. Proposals must be on the poll's
  agenda item and not retracted or unhandled, or already in the poll, and the poll method's start check must pass. In
  an upcoming poll, added proposals are locked for voting and removed ones published again, unless another upcoming or
  ongoing poll holds them.
- **Polls with decided proposals**: Polls can include approved, denied and voting proposals, not only published ones.
  Retracted and unhandled proposals are refused, also when creating a poll. Approved and denied proposals are locked
  for voting when the poll starts.
- **Polls in archived meetings**: Moderators can no longer change a private or upcoming poll when its meeting or agenda
  item is archived. Adding, changing, deleting and changing state of polls is also blocked while the meeting is
  `archiving` or `deleting`. Before, only the agenda item was checked, and it keeps its state until the meeting is
  fully archived.
- **Missing poll settings**: Creating or changing a poll without settings that its method requires, like `winners` for
  `scottish_stv`, answers 400. Before, the poll was created and the request failed with a 500.
- **New prop_id on author change**: Changing a proposal's author, meeting group or `as_group` gives it a prop_id
  based on the new author, unless other content in the meeting refers to the old one in its tags. Then it keeps it.
  `POST /api/proposals/preview/` takes the edited proposal's `pk` and answers `prop_id_locked` when the id has
  to stay.
- **Updates keep the author**: An update that doesn't send `author` keeps the existing author. Before, a moderator
  editing only the body of a proposal or discussion post became its author.
- **Deleting meeting groups**: A delete blocked by proposals or discussion posts posted as the group (or without
  author), or by other groups delegating to it, answers 400 with `code: "group_delete_blocked"` and the counts in
  `blocked`. Before, the delegation case answered 403. `GET /api/meeting-groups/<pk>/delete-info/` reports what
  blocks a delete and how many proposals and posts would lose their group. `bulk-delete` deletes the groups it can
  and lists the rest in `skipped`, instead of deleting none. VoteIT/voteit_frontend#274
- **Proposal ID policies removed**: The policy registry and `Meeting.proposal_id_policy_name` are gone, replaced by
  plain functions in `voteit/proposal/utils.py`. Dialects no longer take `proposal_id_policy_name`.
- **Feature** - The token API exposes the agenda at `/token-api/agenda-items/`.

## 1.9.0 (2026-12-02)

- **Meeting activity per year**: `MeetingStats.yearly_activity` counts log entries per year, kept after
  `archive_auditlog` deletes them.
- Other changes related to voteit_org, so this release was mostly for those changes.

## 1.8.0 (2026-11-26)

- **Duplicate accounts at login**: An id proxy login that reaches several accounts now pauses and lets the person pick
  one or merge them (`/api/identity-account-options/`, new setting `CHOOSE_ACCOUNT_URL`). Unused duplicates are merged
  silently. Merges are refused for org managers, pending removals, accounts not tied to the identity, and accounts
  with votes, electoral registers or groups in the same meeting.
- **Invites used by another account**: `GET /api/handle-matched-invites/?include_used=1` also lists matching invites
  that another account accepted, for upcoming and ongoing meetings. If that account has the same identity, the
  response gives `switch_to`. Otherwise it gives a partly masked name and the last login.
- **User merge**: Merges are auditlogged, lock both accounts, and combine group memberships instead of dropping
  the source's votes. Admin change history stays on the merged-away account, and changed memberships are pushed
  to clients.
- **Removal requests keep the log trail**: Users who made log entries are anonymised rather than deleted, even when
  the meetings they took part in have since been deleted. The new classification `log_trail` is anonymised
  without waiting for a manager. Removal reports include `log_entries`. Only users with no activity and no log
  entries are deleted now.
- **Active users with dialects**: A dialect that configures `active_users` no longer enables it on an upcoming
  meeting, so people entering before the start aren't marked as active. It's enabled when the meeting goes ongoing.
  Components opt in with the new adapter flag `enable_on_start_when_required`.
- **Several proposals per request**: `POST /api/proposals/preview/` takes and returns a list (max 20); a single
  object now gives 400. New `POST /api/proposals/bulk-create/` saves all or nothing.
- **Meeting group titles**: Titles are unique per meeting, ignoring case, and `groupid` is required. REST create
  and bulk-create generate a missing groupid. A bulk-create row without groupid updates the group with that
  title, if there is one. Imports, clones and dialects
  that add a title already used by a group with another groupid are rejected. The migration fills blank
  groupids and titles, and renames duplicate titles by appending the groupid.
- **One component per name**: A meeting can only have one component of each name, now enforced by the database.
- **Validation errors on the right field**: A malformed `agenda_item` or `meeting` is reported under that field,
  instead of under `meeting_group` or `component_name`.

## 1.7.0 (2026-11-17)

- **Removal requests**: Users can ask to have their account removed, with an emailed abort link and a lockout while
  the request is pending. Users without activity are deleted, org managers review the rest and delete or anonymise
  them. New settings: `ABORT_REMOVAL_URL`, `REMOVAL_EMAIL_DELAY_MINUTES`, `REMOVAL_WAIT_HOURS`.
- **Clearing votes**: Users can clear their own votes once a meeting has been closed for `vote_retention_days`.
  Organisations can enable `auto_clear_votes` to have a nightly job do it.
- **Organisation default language** for emails sent outside a request.
- **Auditlog archive**: `manage.py archive_auditlog` moves old entries to the `auditlog_archive` storage
  (`AUDITLOG_ARCHIVE_ROOT`). Stats now attribute log entries by organisation. Migrations normalise older entries.
- **Bugfix** - With the "Automatic always" electoral register policy, users who became potential voters
  while the meeting was upcoming or closed got no voting rights once it started. The register is now updated
  when the meeting becomes ongoing.

## 1.6.2 (2026-11-09)

- **Bugfix** - Repeated IRV results are marked randomized when a random tiebreak decided any round.
  Scottish STV and IRV now use stvpoll's calculate functions.
- **Bugfix** - Cycling a meeting API key only works on active keys (revoked or expired gives 400). The new key keeps
  the old key's expiry date instead of never expiring, and the old key is revoked instead of deleted.
- **Security** - Users can only subscribe to their own organisation's websocket channel. Before, any logged-in user
  could subscribe to another organisation's channel and receive its role changes, user updates and notices.
- **Security** - Meeting participants no longer see each other's email addresses. User lists from `/api/users/`,
  `/api/meeting-roles/` and `/api/speaker-system-roles/` only include email for moderators, org managers and
  superusers, and only they can search users by email.

## 1.6.1 (2026-11-09)

- **Dependency upgrades**

## 1.6.0 (2026-11-04)

- **Presence check models dropped**: Electoral registers made from presence checks are kept, and the `presence_check` ER policy
  stays registered so old meetings still show it.
- **Dependency upgrades**: certifi (critical CA fix), social-auth-core 6.2 / social-auth-app-django 7.2
  (OAuth2 state and OIDC nonce bound to the session, single use, 30 min lifetime – logins in progress at
  deploy must restart; brings migrations), chanx 2.12 (anonymous sockets close with 4401), python-dateutil 3.0.
- **Nonces from abandoned logins** are removed by `cleanup_social_auth_leftovers` along with partials and codes.
- **Dependency upgrades**: Mostly minor version bumps except python-dateutil that moved to 4.0.

## 1.5.1 (2026-10-27)

- **Hello Denmark**, localisation added.

## 1.5.0 (2026-10-20)

- **Dependency upgrades**: redis 8, django-rq 4, etc. Major django-rq upgrade that changed default commit mode!
- **rq-scheduler replaced by rq's built-in cron**: `@schedule_job` only collects jobs now, and
  `manage.py rqcron voteit.core.cron` (entrypoint `cron`) runs them. Run exactly one instance; it takes
  no lock. Cron strings are now UTC, not Europe/Stockholm.
- **Names changed locally are kept**: login no longer overwrites first/last name (#397).
- **New users are saved once**, with `userid` set on create (#398).

## 1.4.2 (2026-10-14)

- **Bugfix** - `GET /api/organisation/` sets the `csrftoken` cookie. Nothing else
  did, so in a fresh browser the login form was posted without a token and got a 403.

## 1.4.1 (2026-10-14)

- **uvicorn 0.54**: `--ws auto` now picks the `websockets-sansio` implementation.
  It reports a lost connection as 1005 rather than 1006.
- **Sends to a closed socket are dropped** instead of ending the consumer before
  `websocket_disconnect` ran (Sentry: "Unexpected ASGI message 'websocket.send'...").
- **Sockets leave their groups on disconnect**, subscriptions included, instead of
  lingering until `group_expiry`.

## 1.4.0 (2026-10-14)

Login flow, upgraded to social-auth-core 6 / social-auth-app-django 7.

- **Cross-origin login posts**: `/login/<backend>/` accepts POSTs without a CSRF
  token from origins the provider trusts - `get_login_origins()`.
- **Standard login flow via IDProxy**: The /o/authorize/ page handles any quirks instead, so login can be initiated normally.

## 1.3 (2026-10-09)

Organisation-specific layout

- **Logo and primary color** per organisation. Shown in few places so far, so this functionality is a stub.
- **Bugfix** - `ensure_userid` was run before name fields saved, so it was empty the first time.

## 1.2 (2026-09-29)

Terms of service.

- **Global and per-organisation terms of service** with a required-from date.
  Login pauses at `ACCEPT_TOS_URL` until the current version is accepted.
  New `/api/terms-of-service/` and `/api/global-terms-of-service/`.
- `AgendaItem.related_modified` is no longer a field, it's looked up instead.

## 1.1 (2026-09-28)

Multiple login providers per organisation.

- **Login via generic providers** alongside the id proxy. Providers get
  `primary` / `hidden` flags and a sort order for the login screen. Top one means default.
- **Several credentials per account.** New `/api/user/connections/`,
  `connect/` and `disconnect/`. New logins are matched against existing users;
  when ambiguous the user is sent to `LINK_ACCOUNT_URL` and picks from
  `/api/account-link-options/`.
- **User payload** gains `login_provider` (this session's provider, pair with
  its `logout_url`) and `member_ids` (own user only, `user.inv` on change).
- **Member ID invitations**: invites can match on provider-vouched
  member ids.
- Weekly job deletes meetings that never started and have been pending deletion
  for more than 7 days.

## 1.0 (2026-09-14)

Replaces the `channels-envelope` websocket library with
[chanx](https://pypi.org/project/chanx/), and upgrades pydantic from v1 to v2.
The two had to land together: envelope is pydantic v1 throughout, so it pinned
the whole codebase to v1.

### Breaking changes — frontend

- **Wire format**: `{"t": ..., "p": ..., "i": ..., "s": ...}` becomes
  `{"action": ..., "payload": ...}`. The `i` (message id) and `s` (state) fields
  are gone.
- **`*.added` messages are gone.** Every one is now `*.changed`; the client
  should upsert. The 20 types that had both actions lose the `.added` one, and
  the four that only had `.added` (`er`, `vote`, `reaction`, `roles`) are
  renamed. 82 outgoing message types become 62.
  Note `reaction.changed` and `roles.changed` are _deltas_, not object upserts,
  and keep their partner actions (`reaction.deleted`, `roles.removed`) — branch
  on the action pair rather than inferring intent from the name.
- **Batch messages** Runs of the same message now collapse
  into a generated per-type `<action>.batch`, whose payload is
  `{"items": [<the normal payload>, ...]}` — typed, and described in the schema.
  A batch may carry **one** item: live updates only collapse at
  `VOTEIT_BATCH_THRESHOLD` (3) or more, but initial state is always sent
  batched however few rows there are. Do not treat `.batch` as "several".
- **New `s.closing`** The server warns before it closes a
  socket. The frame carries only `{"code": ...}`.
- **New `s.msg`**: `{"type": "info"|"warning"|"error", "message": "..."}`
  — an arbitrary notice to show the user, already translated.
- **`POST /api/user/logout/` takes an optional body.** `{"everywhere": true}`
  also ends the user's other sessions, on every device, and closes their
  sockets.
- **`channel.subscribed` no longer carries `app_state`.** Subscribing now
  streams: `channel.subscribed`, then the initial state as one or more of the
  new **`channel.state`** messages, then the new **`channel.state_complete`**.
- **Initial state arrives bundled and named.** A `channel.state` payload is
  `{pk, channel_type, seq, sections}`; each section is `{name, complete,
failed, messages}`, where `name` identifies the server-side collector that
  produced it and `messages` holds ordinary outgoing messages verbatim. The
  names of every collector that will contribute are listed on
  `channel.subscribed` as `collectors`, so the client knows up front what to
  expect and, from `complete`, exactly when each part has fully arrived.
  Sections are packed to just under 1 MB per frame
  (`VOTEIT_APP_STATE_BUNDLE_BYTES`), so a meeting that used to take 50-100
  separate frames now takes one or two. A collector that fails marks its own
  section `failed`.
- **The `meeting` channel is gone.** A client opening a meeting subscribed twice:
  `meeting`, then one of `participants` / `moderators`. Now it subscribes **once**,
  to `participants` or `moderators`, and everything that used to arrive on
  `meeting` arrives on whichever of the two it is on.
- **The organisation channel is subscribed for you.** An authenticated socket is
  now subscribed to the organisation the user belongs to as part of connecting.
- **Component settings JSON Schema** (`/api/*-components/`) is now pydantic v2
  output: `$defs` rather than `definitions`, `anyOf` for optional fields, and
  draft 2020-12 refs.
- **AsyncAPI**: `/asyncapi/docs/` and `/asyncapi/schema/` (DEBUG only) publish
  the full message contract, and `chanx generate-client` can generate a typed
  client from it.

### Breaking changes — deployment

- **The `conn` and `ts` RQ queues are removed.** Connection tracking is now done
  inline from the consumer.
- **`ASGI_APPLICATION` moves to `project.asgi.application`**.
- **New `voteit_messaging_connection` table** replaces `envelope_connection`.
  The app label is `voteit_messaging`, not `messaging`: an unrelated
  `voteit.messaging` app existed in 2021, and long-lived databases still carry
  its `messaging.0001_initial` row, which would make Django skip our initial
  migration as already applied. The migration copies existing rows;
  `envelope_connection` is deliberately left in place so this release can be
  rolled back.
- The websocket now enforces `AllowedHostsOriginValidator`, which it did not
  before. Verify `ALLOWED_HOSTS` covers the SPA's origin.
- **`manage.py close_sockets [--message "..." --type warning]`** disconnects
  clients, sending them an `s.msg` first if given one. Meant for
  just before a restart; it ends nobody's session.
- **`manage.py online_connections [--window MINUTES]`** prints online per org.
- **`manage.py send_notice --type error --message "..." [--organisation N]`**
  sends an `s.msg` to everyone or to one
  organisation.
- **Development runs uvicorn too** (`make run`, `make up`). `manage.py
runserver` no longer serves websockets: the `daphne` app is gone from
  `INSTALLED_APPS`, so runserver falls back to its WSGI handler. Daphne remains
  a _dev_ dependency because `channels.testing` imports it, and is no longer in
  the image.

### Changes

- **`channel_subscribed` is replaced by an app state collector registry.** The
  signal is gone. Each app declares `AppStateCollector` subclasses in its own
  `collectors.py` with a `name`, the `channels` they serve, an `order`, and a
  cheap `applicable()` that keeps a switched-off feature from being announced
  at all. `voteit/messaging/registry.py` holds `app_state_collectors` and
  `collectors_for()`; the names are unique project-wide because they go on the
  wire.
- **pydantic v2**. Messages raised by our own validators are unchanged: v2's
  `"Value error, "` prefix is stripped before the message reaches the API.
  Errors from a model validator, which belong to no single field, are reported
  under `non_field_errors` (v1 used `__root__`).
- Vote serialisation is byte-for-byte identical to v1, deliberately. Serialised
  votes are used verbatim as counter keys and are hashed into
  `ballot_checksum`, so a formatting change would have split identical ballots
  across two keys for any poll open across the upgrade.
- `conlist(unique_items=True)` is replaced by an explicit validator that runs
  _after_ field coercion, so duplicates differing only in case or whitespace
  are now correctly rejected on invite CSV upload.
- `Connection` gains indexes; the equivalent lookup went from a 38ms sequential
  scan to 0.1ms on a table of ~860k rows.
- **Stale connections are cleaned up.** `close_stale_connections` runs every 30
  minutes and stamps close code 1006 on open rows that have been silent longer
  than `VOTEIT_CONNECTION_STALE_JOB_AFTER` (1h). Nothing reaped this table
  before, so rows from crashed workers stayed "open" forever and bloated the
  partial index behind every presence query. No visible count changes — those
  rows were already outside the `online()` window — and a socket that turns out
  to be alive resets its own code on the next message. Setting
  `VOTEIT_CONNECTION_RETENTION_DAYS` (default `None`, off) additionally deletes
  long-closed rows; `voteit.stats.HistoryLog` already holds the daily
  aggregates they feed.
- **State machines are bound lazily.** `statemachine.mixins.MachineMixin` built
  a whole `StateChart` inside every `Model.__init__` — so once per row of every
  queryset, on the seven models that carry one.
- **token-api / invites**
  - add / remove roles actions added. (Rather than just set).
  - Invites related to moderator roles can no longer be modified this way.

### Fixes

- A websocket disconnect whose ASGI message carried no close code used to write
  the `Connection` row back as still open. It now records 1006.
- **Logging out left the websockets open.** The socket's user is resolved once,
  at handshake, so nothing told the other tab its login was gone — it kept
  running with an identity that no longer existed. `POST /api/user/logout/` now
  closes the sockets belonging to that session.

## v0.47 (2026-08-17)

Continued WebSocket-to-REST migration: vote casting, bulk agenda item operations,
SFS delegation vote weights, and room text-marking are now REST endpoints instead of
incoming WebSocket messages. Dependency cleanup and a couple of small fixes round out
the release.

### Breaking changes

- **Vote casting moved to REST**: Votes are now cast via `POST /api/votes/`
  (`{"poll": 1, "vote": {...}}` or `{"poll": 1, "abstain": true}`) instead of an
  incoming WebSocket message. It's an upsert — casting again just overwrites the
  existing vote, and abstaining overwrites a previous vote (and vice versa). Returns
  `201` on first cast, `200` on update.
- **Bulk agenda item operations moved to REST**: `POST /api/agenda-items/bulk-change/`
  (state, `block_discussion`, `block_proposals`, combinable) and
  `POST /api/agenda-items/bulk-delete/` (blocked while the meeting is ongoing) replace
  the equivalent WebSocket messages.
- **SFS delegation vote weights moved to REST**: `POST /api/sfs-delegation-voters/{pk}/set/`
- **Room text-marking moved to REST**: `POST /api/rooms/{pk}/mark-text/` relays a text
  selection to `RoomChannel` subscribers.

### Changes

- **New votes schedules jobs**: Rather than sending one message per vote to all
  subscribers, new votes schedules exactly one job unless it already exists.
  This removes one of the major bottlenecks with voting throughput.
- **`python-graph-core` and `setuptools` dependencies dropped**: Both were legacy
  leftovers from `python3-vote-core`, unrelated to VoteIT itself.
- **Poll vote validation generalised**: The "does this vote reference real proposals"
  check used by Dutt, Schulze and Scottish STV is now a shared
  `PollMethod.unmatched_proposal_pks()` helper.
- **Tests use a dedicated Redis db**: `make test`, `make test-deps` and `make coverage`
  now point `REDIS_CACHE_LOCATION` at db `9` instead of sharing the dev cache's db.

### Fixes

- \*\*`/invites/bulk-revoke/` contained a bug that caused server error.

## v0.46 (2026-06-18)

The headline change is a full replacement of `django-fsm` with `python-statemachine` across all
workflow-driven models. The new state machines are more explicit, testable, and expose a uniform
REST interface. Several smaller improvements and fixes accompany the refactoring.

### Breaking changes

- **`django-fsm` removed**: All state-machine logic now lives in `python-statemachine` (`StateChart`
  subclasses). Models no longer carry FSM field helpers — state is stored in the existing
  `state` field but driven by `instance.sm`. Any code that called FSM transition methods
  directly must be updated to use `instance.sm.<event>()`.
- **Component state replaced with `enabled` bool**: `MeetingComponent` and `OrganisationComponent`
  no longer use a workflow for on/off state.

### New features

- **Unified statemachine REST endpoint**: `GET /api/state-machines/` returns all
  state machines (state, available events, metadata).
- **Event endpoint returns available transitions**: The `POST /{id}/event/` endpoint now includes
  the current state and the list of currently allowed events in its response.
- **Admin action for statemachine transitions**: Admins can now trigger state-machine events
  directly from the Django admin change list.
- **Member dialects moved into core repo**: The `sfs`, `skk`, and `skr` voting-behaviour plugins
  (previously in the separate `member_dialects` sub-package) are now part of `voteit/app/` and
  no longer require a separate install. The `member_dialects` dependency has been dropped.

### Changes

- **Poll execution restructured**: Several poll transitions (collect → calculate → finish) are
  now automatic, reducing the need for explicit moderator actions. Ballot finalisation
  (checksum, weight application, ER-cleanup) is a dedicated method on the model.
- **Polls require ongoing meeting and agenda item**: A poll can no longer be started if the
  meeting or agenda item is not in an ongoing state.
- **Group deletion allowed**: Meeting groups can now be deleted through the rest interface. Bulk operation requires upcoming meeting.
- **Token API: cap at 5 active keys per meeting**: Creating a sixth active API key for a meeting
  is now blocked.

### Fixes

- **Switch user authentication backend fixed**: The wrong authentication backend was selected, causing
  users to never be authenticated. Only applied to the switch user operation.
- **Proposals editable when agenda item is closed** (#378): Proposal editing was
  blocked when the parent agenda item was closed; this is now allowed.
- **Empty electoral register not created when disabled**: An empty ER record was created even
  when the ER policy was disabled; the guard now prevents this.
- **Preview cooldown removed**: The preview transition had an unintended cooldown.

## v0.45 (2026-06-03)

Continued REST migration, invite improvements, security hardening,
and project housekeeping (AGPL licence, README, CONTRIBUTING).

### New features

- **Invite file upload endpoint**: Invites can now be imported via a file upload REST endpoint.
  Blank lines are allowed (useful when pasting from Excel). Includes a session lock to prevent
  concurrent imports, and improved importer structure with stricter validation.
- **Invite and annotations combined**: Instead of separate actions, invites can be created and/or annotated
  via the same REST action.
- **Meeting clone endpoint**: New REST endpoint for cloning meeting data.

### Changes

- **Proposals no longer locked for vote after poll**: All proposals that aren't approved or denied are now published again.
- **Meeting groups — bulk REST endpoints**: `bulk_create` and `bulk_delete` for meeting groups
  are now REST endpoints rather than WebSocket messages. `bulk_delete` is restricted to upcoming meetings.
- **Management command aligned with REST**: The invite management command now mirrors the REST
  interface behaviour.
- **Speaker lists**: Starting a new speaker while another is speaking was blocked before. Now the old speaker is simply stopped.

### Security

- **XML anchor attack prevention**: Blocked anchor entities in XML/HTML input to prevent
  billion-laughs-style attacks.
- **Extra sanitisation layer in schemas**: An additional strip pass is applied in schemas to avoid
  depending solely on downstream sanitisers.
- **Rich-text field enforcement**: Fields that accept HTML are now `RichTextField` so that HTML
  cleaning fires correctly. (The Django models `clean` methods never fire in DRF views.)
- **Unsigned file upload size limit**: Unsigned file uploads are permitted but at a reduced
  maximum size. (Related to imports)

### Project

- **AGPL licence**: The project is now licensed under AGPL. Licence files added.
- **README and CONTRIBUTING docs**: New top-level documentation for contributors.
- **GitHub PR template** and **security policy** added.
- **ruff in pre-commit**: `ruff` is now run as a pre-commit hook.

## v0.44 (2026-05-25)

Focused on optional meeting token-based API-access and moving messages that don't need to be websocket operations
to regular rest interfaces in preparation of refactoring to ChanX.

### New features

- **Token API**: New `voteit.token_api` app for programmatic access to meeting resources.
  API keys are scoped to a single meeting and carry per-resource permission scopes
  (`resource.action` or `resource.*`). Keys are issued via the admin or a moderator-only
  REST endpoint, expire after 120 days, and can be revoked.
  Includes views for invites and meeting info, rate limiting, and full auditlog attribution.
  See `voteit/token_api/README.md`. #374

### Changes

- **`Role` now subclasses `str`**: `Role` objects serialize directly as JSON, compare equal to plain strings, and hash the same way.
- **Internal API changes**: The following resources use REST instead of messages, in preparations for websocket refactoring:
  - **Role**: Meetings, speaker systems, and organisations now expose `available`, `add_roles`, and `remove_roles` REST actions, replacing the previous WebSocket message-based role assignment.
  - **Reactions**: Reactions can now be set, removed, and listed via `POST/DELETE /api/reactions/`.
  - **Active users**: `ActiveUserViewSet` with list, retrieve, and purge actions.
  - **Electoral register creation**: `trigger_create` and `manual_create`.
  - **Agenda `last_read`**: The `update_last_read` action.
  - **Speaker system**: New `SpeakerSystemRolesViewSet`.

## v0.43 (2026-05-18)

### New features

- **User image upload**: Users can now upload a profile image. A `purge_user_images` management command is available to clean up orphaned image files.
- **User merger (admin)**: Admin interface for merging duplicate user accounts, transferring roles, votes, proposals, and other relations to the surviving account.
- **User deactivation job**: Background job to automatically deactivate user accounts that have not been used.
- **Online view in organisation admin**: Optional per-organisation view showing currently connected users, implemented as a separate admin page to avoid costly connection queries in the main list.

### Changes

- **Voter weight refactored**: Voter weight is now stored as `voter_data` on the poll model (via data migration), replacing the separate `VoterWeight` model. Fixes #327.
- **`last_modified_by` removed**: The unused field has been dropped from `AgendaItem`, `DiscussionPost`, `Poll`, `Proposal`, `TextDocument`, and `Organisation`. Auditlog covers this information.
- **Proposal optimisations**: Faster queryset handling with `select_subclasses`; fixes a bug where subclasses were not selected in certain views.
- **Agenda speedups**: Reduced query count on agenda item endpoints.
- **`get_object` caching**: Permission-checking views now cache `get_object()` to avoid redundant fetches per request.
- **Social auth cleared on user deactivation**: Deactivating a user now removes associated social auth entries.
- **Dialect install/uninstall endpoints**: REST endpoints for installing and removing meeting dialects.
- **Bugfix — dialect uninstall no longer clears group memberships**: Uninstalling a dialect that had roles was incorrectly removing group memberships. Fixes #369.
- **python-vote-core updated**: Upgraded to avoid deprecated dependencies. Fixes #339.
