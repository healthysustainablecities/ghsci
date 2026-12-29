# Error catalogue

Every error the GHSCI API answers is an RFC 9457 problem document,
`application/problem+json` ([`17_API_DESIGN.md`](architecture/17_API_DESIGN.md),
"Error contract"). Its `code` names the problem and is the field a client
branches on. Its `type` is `https://docs.ghsci.org/errors/<code>`: the row of this
page that documents that code, at the anchor `#<code>`.

`docs.ghsci.org` does not serve this page yet. A host that publishes `docs/` there
serves it at `/errors/` and answers `/errors/<code>` with this page at `#<code>`.
Until then, the `type` URIs name these rows; read them here.

A code always arrives with the status listed for it. `context`, when present, holds
the facts named in the last column. Where a row says to retry, the response carries
`Retry-After` in seconds; wait that long.

`tests/unit/api/test_error_catalogue.py` fails when the app can answer a code this
page does not list, or with a status this page does not give it.

## Requests

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="request_validation_failed"></a>`request_validation_failed` | 400 | The request did not validate: a body that is not JSON, a missing field, a value of the wrong type or out of range. `context.errors` lists each failure with its `loc` and `msg`. Fix the input. |
| <a id="yaml_parse_error"></a>`yaml_parse_error` | 400 | A YAML body could not be parsed. Fix the YAML. |
| <a id="invalid_cursor"></a>`invalid_cursor` | 400 | The `page_token` could not be decoded. Ask for the first page again, without it. |
| <a id="cursor_version_unsupported"></a>`cursor_version_unsupported` | 400 | The `page_token` came from an older release. Ask for the first page again, without it. `context.version`. |
| <a id="invalid_idempotency_key"></a>`invalid_idempotency_key` | 400 | The `Idempotency-Key` header is present but unusable: empty, the wrong grammar for this operation, or out of range. Send a fresh key. |
| <a id="idempotency_key_conflict"></a>`idempotency_key_conflict` | 422 | This `Idempotency-Key` was used before for a different request. Use a new key for a new request; retrying this one cannot succeed. |
| <a id="not_found"></a>`not_found` | 404 | The resource does not exist, or belongs to someone else (a project you may not see is a 404, never a 403). Also the answer for a path no route serves. `context` names the id that was not found. |
| <a id="method_not_allowed"></a>`method_not_allowed` | 405 | The path exists but does not take this method. The `Allow` header lists the methods it takes. |
| <a id="unprocessable_content"></a>`unprocessable_content` | 422 | The request is well-formed but this operation cannot act on it; `detail` says why, for example a `minimum` sent without `format=summary`. |
| <a id="payload_too_large"></a>`payload_too_large` | 413 | The body is larger than this operation accepts: the server's body limit, or an upload's limit for its kind. `context.max_body_bytes` or `context.max_bytes`. |
| `http_<status>` | any | An HTTP refusal with no code of its own carries its status in its code, `http_406` for example. |

## Accounts and sign-in

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="invalid_credentials"></a>`invalid_credentials` | 401 | No active session, or the email, password or authenticator code is wrong. The response never says which. Sign in. |
| <a id="rate_limited"></a>`rate_limited` | 429 | Too many attempts or requests from this address, account or deployment. Retry after `Retry-After`. |
| <a id="password_policy"></a>`password_policy` | 400 | The new password does not meet the policy; `detail` says which rule. |
| <a id="invite_not_found"></a>`invite_not_found` | 404 | The invite link, or the invite an administrator named, does not exist: unknown, expired, revoked or already used. Ask an administrator for a new one. |
| <a id="invalid_token"></a>`invalid_token` | 400 | The invite token in an acceptance is unknown, expired, revoked or already used. Ask for a new invite. |
| <a id="signup_link_invalid"></a>`signup_link_invalid` | 404 | The account-confirmation link is unknown, expired, cancelled by another confirmed link, or already used, the password does not match the one chosen at sign-up, or the address's approval or account changed since. If you already confirmed, sign in with your email and password; otherwise create your account again. |
| <a id="reset_link_invalid"></a>`reset_link_invalid` | 404 | The password reset link is malformed, expired or already used, or the account changed since it was sent. Ask for a new one from the sign-in page. |
| <a id="not_permitted"></a>`not_permitted` | 403 | The action needs an administrator with a confirmed authenticator. |
| <a id="recent_mfa_required"></a>`recent_mfa_required` | 403 | The administrator's authentication is too old for this action. Verify the authenticator again and retry. |
| <a id="recent_sign_in_required"></a>`recent_sign_in_required` | 403 | The account signs in only with Google or GitHub, and its sign-in is too old to close it. Sign out, sign in again with the provider, and retry. |
| <a id="totp_already_enrolled"></a>`totp_already_enrolled` | 409 | This account already has a confirmed authenticator. Recovery is a new invite from an administrator. |
| <a id="auth_unavailable"></a>`auth_unavailable` | 503 | The identity store cannot be reached, or the deployment has no usable sign-in provider. Retry after `Retry-After`. |
| <a id="bootstrap_maintenance"></a>`bootstrap_maintenance` | 503 | The deployment is completing its multi-user cutover; project APIs are offline until it finishes. |
| <a id="cross_origin_rejected"></a>`cross_origin_rejected` | 403 | A change was requested from another site's page. Send it from the application itself. |

## Personal access tokens

A token that is unknown, expired or revoked is `invalid_credentials` (401), with
`WWW-Authenticate: Bearer error="invalid_token"`.

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="ambiguous_credentials"></a>`ambiguous_credentials` | 400 | The request carried an access token and the session cookie. Send one: a script sends only the token. |
| <a id="token_not_accepted"></a>`token_not_accepted` | 403 | No access token can perform this operation: token management, passwords, the authenticator, administration. Use a signed-in browser session. |
| <a id="insufficient_scope"></a>`insufficient_scope` | 403 | The token's scopes do not include the one this operation needs. Create a token that has it. `context.required_scope`. |
| <a id="password_required"></a>`password_required` | 403 | The account signs in with Google or GitHub only and has no password to confirm a new token with. Ask an administrator for a link to set one. |
| <a id="token_limit_reached"></a>`token_limit_reached` | 409 | The account holds as many access tokens as it may. Revoke one first. |
| <a id="token_not_found"></a>`token_not_found` | 404 | No access token of yours has this id: unknown, already revoked, or another account's. |

## Administration

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="user_not_found"></a>`user_not_found` | 404 | No account has this id. |
| <a id="invite_pending"></a>`invite_pending` | 409 | A pending invite already exists for this address. Resend that one. |
| <a id="invite_not_live"></a>`invite_not_live` | 409 | The invite cannot be resent: it was accepted, revoked, resent by someone else a moment ago, or expired too long ago. `context.state` says which. |
| <a id="approval_lifetime_too_long"></a>`approval_lifetime_too_long` | 400 | The requested `expires_in_days` exceeds the longest invitation lifetime this deployment allows (`auth.invite_max_lifetime_s`). Ask for fewer days. |
| <a id="domain_not_allowed"></a>`domain_not_allowed` | 400 | The email domain is not one this deployment invites. |
| <a id="access_request_not_pending"></a>`access_request_not_pending` | 409 | Another administrator already handled this access request. Reload the queue. |
| <a id="last_active_admin"></a>`last_active_admin` | 409 | The change would leave no active administrator. |
| <a id="self_deletion"></a>`self_deletion` | 409 | An administrator cannot delete their own account. Ask another administrator. |
| <a id="confirmation_mismatch"></a>`confirmation_mismatch` | 400 | The typed confirmation address does not match the account being deleted. |
| <a id="account_deletion_in_progress"></a>`account_deletion_in_progress` | 409 | The account is being deleted and is frozen until that finishes or is resumed. |
| <a id="transfer_in_flight"></a>`transfer_in_flight` | 409 | An ownership transfer involving this account is still running. Retry when it ends. |
| <a id="transfer_refused"></a>`transfer_refused` | 409 | The project cannot be transferred now; `detail` says why. |
| <a id="transfer_target_invalid"></a>`transfer_target_invalid` | 400 | The destination must be an existing, active account. |
| <a id="destination_codename_conflict"></a>`destination_codename_conflict` | 409 | The destination owner already has a project with this codename. Rename one, then retry with the same `Idempotency-Key`. |
| <a id="usage_refresh_in_progress"></a>`usage_refresh_in_progress` | 409 | A storage measurement is already running. Follow it instead of starting another. |
| <a id="usage_refresh_unavailable"></a>`usage_refresh_unavailable` | 503 | This deployment cannot measure storage. |

## Projects

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="no_draft"></a>`no_draft` | 404 | The project exists but has no draft configuration yet. Start from the defaults. |
| <a id="draft_changed"></a>`draft_changed` | 412 | The settings were changed elsewhere since you read them, so your save was refused. Read the draft again and repeat your change. |
| <a id="project_id_taken"></a>`project_id_taken` | 409 | A copy was asked for under the id of another project. Retry with a new id; retrying with the same id returns the copy already made. |
| <a id="protected_project"></a>`protected_project` | 403 | The server's own copy of a built-in example cannot be deleted. Your own copy can. `context.codename`. |
| <a id="conflict"></a>`conflict` | 409 | The project is busy: a workflow is running, or another process holds its database. `context.reason` says what. Wait for it to finish, or cancel it. |
| <a id="project_db_busy"></a>`project_db_busy` | 409 | Another process owns the project's database. Retry shortly. |
| <a id="db_locked"></a>`db_locked` | 409 | The project's database is locked by another process, usually a finishing analysis. Retry shortly. |
| <a id="db_connection_closed"></a>`db_connection_closed` | 409 | The project's database was closed during the request, as when an analysis takes it over. Retry shortly. |
| <a id="unresolvable_config"></a>`unresolvable_config` | 400 | The configuration asks for something this version cannot run, such as an unsupported region kind. |
| <a id="precondition_failed"></a>`precondition_failed` | 409 | The change would break an invariant of the stored data; `detail` says which. |
| <a id="region_resolution_failed"></a>`region_resolution_failed` | 400 | The region could not be turned into a study area; `detail` says why. |
| <a id="geocoder_unavailable"></a>`geocoder_unavailable` | 503 | The place search provider cannot be reached. Retry after `Retry-After`. |
| <a id="upload_rejected"></a>`upload_rejected` | 400 | The upload was refused: uploads are disabled here, the kind is unknown, or the file is not a format that kind accepts. `context.kind` and `context.ext` for a content mismatch. |
| <a id="snapshot_not_ready"></a>`snapshot_not_ready` | 409 | There are no finished results of the project's current data to save. Run the analysis, then save the snapshot. |
| <a id="snapshot_inputs_missing"></a>`snapshot_inputs_missing` | 409 | The server no longer has some of the files the results were made from, so nothing was saved. A new run reuses what it already has and does not bring them back: reset the project's data, run the analysis, then save. `context.missing` names them. |
| <a id="snapshot_unusable"></a>`snapshot_unusable` | 409 | The snapshot cannot be downloaded or run again: one of its files is missing or damaged, or, to run it again, this version cannot read its settings. `context.reason` says which. |
| <a id="upload_quota_exceeded"></a>`upload_quota_exceeded` | 413 | The upload would take your uploads past this server's quota per account. Delete uploads you no longer need, or ask an administrator to raise the quota. `context.used_bytes` and `context.quota_bytes`. |
| <a id="upload_storage_full"></a>`upload_storage_full` | 507 | The server is short of disk space for uploads. An administrator has to free some; retrying will not help until then. |
| <a id="deletion_not_resumable"></a>`deletion_not_resumable` | 409 | The deletion already completed, so there is nothing to resume. |
| <a id="deletion_not_yours"></a>`deletion_not_yours` | 403 | The deletion belongs to another account. |

## Templates

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="instantiation_requires_identity"></a>`instantiation_requires_identity` | 409 | Templates are instantiated into an account, and authentication is disabled on this deployment. |
| <a id="template_changed"></a>`template_changed` | 409 | The template changed since it was shown. Review it again before instantiating. `context.template_id`, `context.live_version`. |
| <a id="template_already_instantiated"></a>`template_already_instantiated` | 409 | You already have a project from this template. Open it, or delete it to start again. `context.project_id`, `context.project_name`. |

## Analysis

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="workflow_run_in_use"></a>`workflow_run_in_use` | 409 | The run cannot be removed from the history: it is the latest one, or the current results come from it. `context.workflow_run_id`. |
| <a id="active_workflow_exists"></a>`active_workflow_exists` | 409 | A workflow is already running for this project. Follow it rather than starting another. `context.project_id`. |
| <a id="workflow_request_invalid"></a>`workflow_request_invalid` | 422 | The workflow request names an unknown or inconsistent phase selection. |
| <a id="phase_prerequisite_stale"></a>`phase_prerequisite_stale` | 409 | An earlier phase is not current. Start from `context.recommended_start_phase`. |
| <a id="pipeline_running"></a>`pipeline_running` | 409 | An analysis holds the project's data. Poll until it finishes. `context.project_id`. |
| <a id="duplicate_run"></a>`duplicate_run` | 409 | An identical indicator run is already recorded or running. |
| <a id="duplicate_ingestion"></a>`duplicate_ingestion` | 409 | This source was already ingested with the same idempotency key. |
| <a id="scenario_immutable"></a>`scenario_immutable` | 409 | The scenario already has results computed from it and cannot change. |
| <a id="dependency_cycle"></a>`dependency_cycle` | 422 | The indicators depend on one another in a loop. |
| <a id="expectation_failure"></a>`expectation_failure` | 422 | A data source failed its loader's checks, for example too few records. |

## Maps

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="superseded_generation"></a>`superseded_generation` | 410 | The map generation in the URL has been replaced. Read the layers again for the current one. `context.current_generation`. |
| <a id="grid_layer_unavailable"></a>`grid_layer_unavailable` | 409 | A value on the grid is not computed for the current grid, or its file is damaged. Run the analysis again; the message names a damaged file, which must be removed first. |
| <a id="tile_read_timeout"></a>`tile_read_timeout` | 503 | A map tile took too long to read. Retry after `Retry-After`. |

## Timetables (GTFS)

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="gtfs_no_study_area"></a>`gtfs_no_study_area` | 409 | Timetables are found for the study area, and the project has none yet. Set it under Study area. |
| <a id="gtfs_catalogue_unavailable"></a>`gtfs_catalogue_unavailable` | 503 | The timetable catalogue cannot be reached and no copy is cached. Retry after `Retry-After`. |
| <a id="gtfs_feed_unreadable"></a>`gtfs_feed_unreadable` | 422 | The timetable's file could not be downloaded, or is not a GTFS zip. |
| <a id="gtfs_checked_on_add"></a>`gtfs_checked_on_add` | 422 | The timetable's server sends its file whole, so it is checked once added. |
| <a id="gtfs_service_day_invalid"></a>`gtfs_service_day_invalid` | 422 | The project's timetable hours or days cannot be measured. |
| <a id="gtfs_link_refused"></a>`gtfs_link_refused` | 422 | The link is not an https link to a GTFS zip on the public internet. |
| <a id="gtfs_link_key_unkept"></a>`gtfs_link_key_unkept` | 422 | The link has a query string, which may hold a key, and this server cannot keep one sealed apart from the project. Use a link without one, or ask the administrator to set `GHSCI_GTFS__LINK_SECRET_KEYS`. |
| <a id="gtfs_busy"></a>`gtfs_busy` | 503 | Every timetable check slot is taken. Retry after `Retry-After`. |

## Server

| Code | Status | Meaning and what to do |
| --- | --- | --- |
| <a id="db_unavailable"></a>`db_unavailable` | 503 | The server has as much database work queued as it accepts. Retry after `Retry-After`. `context.reason` is `gate_full` or `admission_timeout`. |
| <a id="maintenance_in_progress"></a>`maintenance_in_progress` | 503 | A factory reset or a deployment holds the server; changes are refused, reads still work. Retry after `Retry-After`. `context.reason`. |
| <a id="maintenance_unsafe_configuration"></a>`maintenance_unsafe_configuration` | 409 | A configured reset target failed its safety check; nothing was changed. `context.categories`. |
| <a id="maintenance_cleanup_failed"></a>`maintenance_cleanup_failed` | 500 | A reset could not clear every target. It is safe to retry. `context.categories`. |
| <a id="runtime_incompatible"></a>`runtime_incompatible` | 503 | The server runs a database build not validated for this operation. Tell the operator. |
| <a id="internal_error"></a>`internal_error` | 500 | An unexpected error. `detail` carries a reference to quote to the operator. |
| <a id="db_invalidated"></a>`db_invalidated` | 500 | A fatal database error left the database unusable until it is reopened. Tell the operator. |
| <a id="orchestration_invariant"></a>`orchestration_invariant` | 500 | An internal invariant of the run machinery failed. Tell the operator. |
| <a id="catalog_sync_failed"></a>`catalog_sync_failed` | 500 | The indicator catalogue could not be synchronised. Tell the operator. |
| <a id="indicator_definition_invalid"></a>`indicator_definition_invalid` | 500 | An indicator definition is invalid; raised at startup. |
| <a id="loader_definition_invalid"></a>`loader_definition_invalid` | 500 | A data loader definition is invalid; raised at startup. |
