# Changelog

What changed in each release, newest first. The GitHub release notes carry the full detail and the upgrade steps.
Update the Mac helper before the server whenever its version changes.

## 0.19.0

- **Approve clients by signing in at your identity provider instead of typing the owner password.** With `OIDC_ISSUER`,
  `OIDC_CLIENT_ID` and `OIDC_OWNER` set, the consent page shows one button, "Approve with <OIDC_NAME>", and sends the browser
  to the provider (OpenID Connect authorization code flow with PKCE, state and nonce; any provider with discovery works:
  authentik, Keycloak, Authelia, Entra ID, Google...). The request is approved only when the ID token that comes back is
  validly signed by the provider, was issued to this server and for this sign-in, and its `OIDC_OWNER_CLAIM` (default `sub`)
  is one of `OIDC_OWNER`. Anyone else with an account there is refused, and refusals count towards the same lockout as wrong
  passwords. A sign-in can only be finished by the browser that started it.
- **One way in, not two.** While `OIDC_ISSUER` is set, the owner password no longer approves a client on the consent page. It
  is still required to start the server and still opens `/outbox`. Clients that are already connected stay connected, and
  nothing changes for MCP clients: this server remains their authorization server (registration, tokens and refresh as before).
- Register `<MCP_PUBLIC_URL>/login/sso/callback` as the redirect URI at the provider. `OIDC_CLIENT_SECRET` is optional (leave
  it out for a public client). ID tokens must be signed with the provider's key (RS/PS/ES/EdDSA); `HS256` and `none` are
  refused. A half-set `OIDC_*` stops the server at start instead of falling back to the password.

## 0.18.0

- **Agents can attach a file that sits in another message, without reading it.** `mail_create_upload_url` with `from_folder`,
  `from_uid` and `from_index` (and the folder's `from_uidvalidity`) makes the server copy that attachment into its upload store and
  answer with a URL that is ready at once; passed in `attachment_urls` of `mail_send_message`, `mail_reply_to_message` or
  `mail_update_draft`, it attaches the copy. The bytes never pass through the model (no `mail_get_attachment`, no base64), so
  forwarding a 5 MB PDF into a new message costs no context and arrives byte for byte. `filename` renames the copy, `sha256`
  insists on the bytes expected. A file copied out of the mailbox is not gated by `ATTACHMENT_URL_CONTENT_TYPES` (the mailbox
  already holds it); the size, count and lifetime limits of uploads apply. The answer of `mail_create_upload_url` now carries
  `status` (`awaiting_upload` or `ready`) and, once a file is there, its `size` and `sha256`.
- **One rule for every attachment.** The agent instructions route all three cases by URL: a file the agent generated (an upload
  URL), one in another message (a copy), one another tool links to (its link: a Fakturoid invoice's `public_html_url` with `.pdf`
  appended, alza-mcp's `order_document.href`); base64 `attachments` only for a generated file where the agent has no shell. A
  link that redirects across hosts needs every hop on `ATTACHMENT_URL_ALLOWLIST`; the README and `.env.example` list the three
  prefixes Fakturoid's PDF passes through.

## 0.17.0

- **Agents can attach files they generated (`mail_create_upload_url`).** A hosted server now hands an agent a one-time https
  URL on its own address (`<MCP_PUBLIC_URL>/upload/<token>`); the agent sends the file's bytes to it from a shell
  (`curl -T report.docx <url>`) and passes the same URL in `attachment_urls` of `mail_send_message`, `mail_reply_to_message`
  or `mail_update_draft`, which attach the server's copy. The bytes never pass through the model, so nothing is retyped,
  shrunk or mangled on the way. Only a signed-in MCP client can mint a URL; the token (32 random bytes, kept on disk only as
  a hash) is the upload's only credential; a URL takes one file, of the type its name says, on `ATTACHMENT_URL_CONTENT_TYPES`
  and within `ATTACHMENT_URL_MAX_BYTES`, its first bytes checked; nothing is ever served back from it (no GET). URLs and
  files live for `ATTACHMENT_UPLOAD_TTL_SECONDS` (an hour), at most 20 at once and 100 MiB together, in `DATA_DIR/uploads`
  (owner-only files). `ALLOW_ATTACHMENT_UPLOADS=false` turns it off; it is never on over stdio or read-only. It works without
  an `ATTACHMENT_URL_ALLOWLIST`: the server's own upload URLs need no entry.
- **A sha256 to match.** `attachments[].sha256` and `attachment_urls[].sha256` (hex, as `sha256sum` prints it) are optional:
  bytes with another hash are refused before anything is sent, queued or saved, so a base64 string a model mistyped, or a
  file that changed at its link, is caught at the tool call and not after a round trip through `mail_get_attachment`.
  `mail_create_upload_url` takes a `sha256` too and refuses an upload of other bytes.
- **More types are checked by their first bytes.** Besides PDF, a file sent as Word, Excel or PowerPoint (OOXML and the
  OpenDocument types), zip, the old `.doc`/`.xls`/`.ppt`, PNG, JPEG, GIF, WebP, TIFF, BMP or gzip must start as such a file
  does, for downloads and uploads alike; a login page sent under one of those types is refused. Which types are accepted is
  still `ATTACHMENT_URL_CONTENT_TYPES` (`application/pdf` by default): list the Office or image types there to attach them.
  A downloaded file with no name of its own gets the right extension for these types on every system.

## 0.16.0

- **Attachments from a link (`attachment_urls`).** `mail_send_message`, `mail_reply_to_message` and `mail_update_draft`
  (`draft=true` included) take `attachment_urls: [{url, filename?}]`, up to 20, next to `attachments`. The server downloads
  each file and attaches it, so a file another tool links to (alza-mcp's `order_document.href`) never passes through the
  model as base64. The owner-approval page, the outbox and drafts treat these files exactly like base64 attachments.
  `mail_update_draft`: `attachments` still replaces the draft's files; `attachment_urls` adds to them.
- **Off unless `ATTACHMENT_URL_ALLOWLIST` lists https URL prefixes.** A URL must be https, without credentials, on the host
  and port of an entry and under its path in whole segments (`/Apps/pdfdoc.asp` matches `/Apps/pdfdoc.asp?d=1`, never
  `/Apps/pdfdoc.aspx`). It is checked as it will be sent, after `..` is resolved; encoded dots or slashes and backslashes are
  refused. Redirects are followed by hand, at most 3, and every hop must match too. A malformed entry stops the server.
- **Public addresses only.** Every name is resolved and refused if any address is private, loopback, link-local, CGNAT,
  IPv6 unique-local, multicast or wraps one of those (IPv4-mapped, NAT64); the connection then goes to the address that
  was checked, so DNS rebinding cannot swap it. Unsubscribe page visits use the same, now stricter, check.
- **Limits.** `ATTACHMENT_URL_MAX_BYTES` (10 MiB) per file, read as it arrives and abandoned past the limit; 20 MiB for all
  files of one message (iCloud's message limit); 20 seconds for all links of one call, well inside the tool time limit, so
  a message is never sent after the agent was told the call failed. `ATTACHMENT_URL_CONTENT_TYPES` (`application/pdf`): a
  PDF must also start with `%PDF-`, so a login page sent as `application/pdf` is refused.
- **All or nothing.** If one link fails, nothing is sent, queued or saved, and the error names the link (its position,
  host and path) and why.
- **Filenames:** the one given, else the server's `Content-Disposition`, else the link's last path segment with `.pdf`
  added; without path separators, control or bidi characters, at most 120 characters.
- **Access keys stay out of logs.** Logs and errors name a link by scheme, host and path only; Alza's links carry an
  access key in `x=`.
- `mail_update_draft` keeps a draft's files as they are, without holding them to `MAX_ATTACHMENT_BYTES` again, so a draft
  with a downloaded 8 MB invoice can still be changed.

## 0.15.0

- **Fix: consent boxes are unticked before an unsubscribe form is sent.** Some unsubscribe pages show the marketing consent as
  a ticked box next to the unsubscribe button (Bloomreach/Exponea: "Souhlas se zasíláním e-mailů", sent as
  `category email=grant`). Sending the form with it ticked, as 0.13 and 0.14 did, tells the sender to keep the consent. A
  ticked box whose label is a consent to receive mail (cs, en, de, pl wording) or whose value is `grant` is now left out, and
  the step says what was `unticked`. Boxes whose own label says unsubscribe, and survey reasons, are sent as they were.
- **`UNSUBSCRIBE_LINKS_CONFIRM=false` skips the preview.** With `ALLOW_UNSUBSCRIBE_LINKS=true`, the first
  `mail_unsubscribe_from_list` call then opens the unsubscribe page straight away; the result still names the website and
  the address entered. Default `true` (preview and `confirm_token` first) is unchanged.

## 0.14.0

- **Unsubscribe forms that ask for your email address.** When an unsubscribe page wants the address typed in (and often
  repeated), the server now enters the one address that sender mailed: with Hide My Email the alias itself, taken from
  iCloud's `X-ICLOUD-HME` header and only when it matches the message's recipient; never the address the alias forwards to,
  which would undo the alias. Without an alias, one of your own addresses the message was sent to directly (add other
  aliases to `OWNER_ADDRESSES`). The preview names that address (`email_for_forms`) and the `confirm_token` covers it. At
  most two empty email fields are filled ("email", "repeat email"); a form with a CAPTCHA (reCAPTCHA, hCaptcha, Turnstile,
  Friendly Captcha), any other field to type, a password or a file is still left for you, and hidden fields are never filled.
- **The message is marked read when you unsubscribe from it.** Once `mail_unsubscribe_from_list` carries an unsubscribe
  out (one-click request sent, unsubscribe email sent or queued for approval, web page opened), whatever the sender's answer,
  the message gets `\Seen` and the result says `marked_read`. A preview or a refusal (Junk, no unsubscribe option, sending
  off) leaves it as it was.
- **Czech unsubscribe pages that say "Odhlášení proběhlo úspěšně" count as done.** The noun alone is still treated as a
  heading, not a result, but with a finished verb (proběhlo, bylo úspěšné / dokončeno / provedeno) or "jste se
  odhlásili" the page is recognised as a finished unsubscribe. Before, such a page (Exponea, seen on Planeo) was reported
  as uncertain, and when it repeated the optional reason form underneath, the visit stopped at "same form again".

## 0.13.0

- **Unsubscribing through a web page, after the owner confirms.** When a sender has no one-click or mailto unsubscribe,
  `mail_unsubscribe_from_list` can now open its unsubscribe page: the one in List-Unsubscribe, or the link in the body whose
  own text or the sentence just before it says unsubscribe (cs, en, de, fr, es, pl, sk). Off unless
  `ALLOW_UNSUBSCRIBE_LINKS=true` (always off when `READ_ONLY`). Two steps: the first call returns a preview (sender,
  website, link text) and a `confirm_token` bound to that message and URL; only a call with it opens the page. The server
  then clicks through up to three confirmation steps, each only on a single obvious form on the same site that asks for
  nothing typed. Every hop must be a public address and the connection goes to the address that was checked (no DNS
  rebinding), a redirect may not re-send a form to another site, the whole visit has a 45-second limit and pages are read
  up to 512 KB after decompression. The result says whether the page reports the address removed, with its text.

## 0.12.1

- **Agents are told which tool is for which job.** The server's instructions now open with a short WHICH TOOL map: one line
  per goal (find mail, write mail, file mail, people, calendar, reminders, notes, files, messages, health...) naming the tool
  for each step. It is built from the tools actually registered, so `TOOLS=essential`, a read-only server or an area that is
  off never points an agent at a tool it does not have. Tests check that every tool is in the map and that the instructions
  name only real tools. Three routing hints the map now covers were shortened in the rules.

## 0.12.0

- **Breaking: tool names.** Every tool is now `<area>_<verb>_<noun>`. The 36 names that had a verb alone are renamed below.
  `TOOLS` still accepts the old names (with a warning). Clients see the new names after reconnecting; update any prompt,
  allow list or deny list that names a tool.

  | Old | New | Old | New |
  |---|---|---|---|
  | `mail_search` | `mail_search_messages` | `reminders_list` | `reminders_list_reminders` |
  | `mail_send` | `mail_send_message` | `reminders_create` | `reminders_create_reminder` |
  | `mail_reply` | `mail_reply_to_message` | `reminders_update` | `reminders_update_reminder` |
  | `mail_forward` | `mail_forward_message` | `reminders_complete` | `reminders_complete_reminder` |
  | `mail_mark` | `mail_mark_messages` | `reminders_move` | `reminders_move_reminder` |
  | `mail_move` | `mail_move_messages` | `reminders_delete` | `reminders_delete_reminder` |
  | `mail_delete` | `mail_delete_messages` | `notes_list` | `notes_list_notes` |
  | `mail_unsubscribe` | `mail_unsubscribe_from_list` | `notes_read` | `notes_read_note` |
  | `calendar_rsvp` | `calendar_respond_to_event` | `notes_create` | `notes_create_note` |
  | `contacts_search` | `contacts_search_contacts` | `notes_update` | `notes_update_note` |
  | `contacts_get` | `contacts_get_contact` | `notes_append` | `notes_append_to_note` |
  | `contacts_create` | `contacts_create_contact` | `notes_move` | `notes_move_note` |
  | `contacts_update` | `contacts_update_contact` | `notes_delete` | `notes_delete_note` |
  | `contacts_delete` | `contacts_delete_contact` | `drive_list` | `drive_list_folder` |
  | `shortcuts_list` | `shortcuts_list_shortcuts` | `drive_search` | `drive_search_files` |
  | `shortcuts_run` | `shortcuts_run_shortcut` | `drive_read` | `drive_read_file` |
  | `drive_move` | `drive_move_item` | `drive_write` | `drive_write_file` |
  | `drive_trash` | `drive_trash_item` | `health_refresh` | `health_refresh_data` |

  Mac helper operation names are unchanged.
- **Apple Health** (`ENABLE_HEALTH`, off by default; Mac helper 0.7.0): daily figures, one day in detail, and freshness from
  exports the owner's iPhone writes with a Shortcut, kept in a private store on the Mac, plus a one-off import of the Health
  app's full export. Overlapping exports never count twice; a day without data is reported as missing, not as zero.
- **ChatGPT can sign in by default:** `OAUTH_ALLOWED_REDIRECT_HOSTS` now also lists `chatgpt.com` and `chat.openai.com`, and
  their origins are accepted, next to Claude and local clients such as Codex. Every sign-in still needs the owner password;
  a deployment that sets the variable itself keeps its own list.
- **Hidden text in mail:** Outlook's styling no longer sets off the warning; it appears only when the hidden part reads like
  instructions to an assistant. `mail_get_message(show_hidden=true)` shows what was hidden, marked as untrusted.

## 0.11.0

- **Injection hardening** (#71): an invitation allowlist and attendee cap (`INVITE_ALLOWLIST`, `MAX_ATTENDEES`); text hidden
  in HTML mail removed with a warning; subjects, display names and listings screened, not only bodies; an optional
  classifier of your own (`SAFETY_SCREEN=command:<path>`); agent-added contact addresses journaled and marked
  (`CONTACTS_ALLOW_EMAIL_CHANGES`); `MAIL_MAX_AGE_DAYS`; the agent cannot rewrite its own notes file in iCloud Drive.
- **iCloud MCP Control**, a menu bar app for the Mac (`menubar/`): status, health, pause, restart and stop, owner passcode,
  iCloud app-specific password, and the connected apps (which ones, when each was last used, sign out one or all).
- Admin API for it, off unless `ADMIN_PORT` is set: loopback only, on its own port, token in `DATA_DIR/admin-token`.
- Pause: while `DATA_DIR/paused` exists every tool except the diagnostics answers that the server is paused.
- A passcode or app-specific password changed through the admin API is stored in `DATA_DIR/overrides.json` and takes
  precedence over the environment.
- The approval page has a "Discard all" button per queue. It clears only the messages shown on the page, so one queued later
  stays. An exact repeat of a waiting message is queued once, and a full queue tells the agent not to retry.
- Safety warnings on a stranger's text in more places: unsubscribe results, the sample in a bulk-action preview, and the
  subjects shown before deleting a mail folder.
- A calendar event with an unreadable date (a malformed invitation) is left out of listings instead of failing them. The booking
  extractor keeps the other events of an attachment when one is broken.
- Fuzz tests for the parsers that read other people's data: contact cards, invitations and repeat rules, booking data,
  List-Unsubscribe headers and the Messages decoder.

## 0.10.0

- Apple Maps (`ENABLE_MAPS`, Mac helper 0.6.0): `maps_get_travel_time` (walking, cycling, driving, public transport; for a
  departure or arrival time) and `maps_search_places`. With Maps on, calendar travel time uses a measured value first, else a
  labelled Apple Maps estimate.
- iMessage (`ENABLE_IMESSAGE`): `imessage_list_chats`, `imessage_read_chat`, `imessage_search_messages` over your own Messages
  history (the whole history unless `IMESSAGE_MAX_AGE_DAYS` limits it; `IMESSAGE_HIDDEN_CHATS` hides chats; service senders
  such as banks and one-time codes are hidden unless `IMESSAGE_HIDE_SHORT_CODES=false`; handles match however they are
  written), and a "Catch up on my messages" prompt.
- iMessage sending (`imessage_send_message`), off by default: owner approval on `/outbox` by default (independent of mail),
  an allowlist that starts empty, and a never-send list on the server and on the Mac itself. iMessage only; each send confirmed.

## 0.9.0

- Saved drafts: `mail_send_draft` sends a draft exactly as saved (same checks and approval as `mail_send`; the draft then goes to
  Trash), `mail_update_draft` changes one without losing it.
- Mail folders: `mail_update_folder` renames, `mail_delete_folder` deletes; a folder's mail always goes to Trash first, after a
  confirm step. The mailbox's own folders are refused.
- Calendars: `calendar_create_calendar`, `calendar_update_calendar` (rename), `calendar_delete_calendar` (never the default
  calendar; one with events only after a preview and its token).
- Contact groups, in the format the Contacts app uses: list, read, create, rename, add and remove members, delete (only the
  group, never its members). A contact shows the groups it is in. Fixed: a group card was listed as if it were a person.
- Reminders (Mac helper 0.5.0): repeating reminders, extra alerts, listing completed reminders with when they were done, and
  creating, renaming and deleting lists (deleting a list with reminders needs a preview and its token: Reminders has no trash).
- A server call that needs a newer Mac helper says so and asks for the update, instead of failing with "unknown operation".

## 0.8.0

- **Calendar reads cannot be stalled by a stranger's invitation:** a series that would repeat more than 48 times a day
  (every second or minute, or an hourly or daily rule multiplied up with BYMINUTE / BYSECOND lists) is no longer expanded.
  The calendar library expanded such rules before our guard saw them, so one invitation could hang a read until the tool
  timed out. Only the series' dated exceptions come through; the result counts the skipped series in `series_not_expanded`
  and never repeats their text. New and updated events refuse such rules too.
- **Stale message numbers are always caught on destructive mail actions:** `uidvalidity` is now required on `mail_delete`,
  `mail_move` and `mail_mark`. Breaking: a call without it is refused, and the agent retries with the value every search,
  thread and changes result carries.
- **Forwarded state is back:** mail results say `forwarded` again (lost in 0.6.0 when results became leaner).
- The Mac's hostname is no longer shown by `icloud_get_helper_status`.
- Mac helper 0.4.2: note backups older than 30 days move to the Trash once a day (never deleted outright).
- The sign-in and outbox pages follow the system light or dark mode.
- A failing integration test now fails the build; `CHANGELOG.md` and `CONTRIBUTING.md` added.

## 0.7.0

- Every tool name follows `area_verb_noun`; eleven tools renamed (`mail_changes` became `mail_list_changes`, `icloud_now`
  became `icloud_get_time`, and so on). `TOOLS` still accepts the old names.
- `mail_send` and `mail_reply` explain attachments; the instructions say which areas need the Mac helper.
- Mac helper 0.4.1.

## 0.6.0

- Calendar about four times faster on real iCloud (warm connections, all calendars read at once); mail reads fetch text
  only; sign-in at start (`WARMUP_ON_START`).
- Instructions built from the enabled tools; your own rules with `AGENT_NOTES_FILE`; `icloud_get_time` (then `icloud_now`),
  replies owed, clash and duplicate checks, invitations still to answer.
- One safe retry on a dropped connection, never after a write; timeouts name the slow step. Mac helper 0.4.0.

## 0.5.0

- Security hardening from a full audit (read-only mode, IMAP search text, invitations on recurring events, no duplicate
  events on retry, contact card fields, scrubbed errors). `reminders_move`.

## 0.4.2

- Privacy release.

## 0.4.1

- `calendar_move_event`; a privacy check on every pull request.

## 0.4.0

- Reused mail connections, what-changed tokens, newsletter radar, safe bulk clean-up with undo, safe unsubscribe, exact
  bookings, editable notes, search inside Drive files, birthdays, Shortcuts.

## 0.3.0

- One-click Claude Desktop bundle, free time, RSVP, single dates of a series, invitation delivery reports, all-folder
  search, the health check.

## 0.2.0

- Local mode for Claude Desktop and Claude Code, postal addresses, reading many messages at once, PyPI.
