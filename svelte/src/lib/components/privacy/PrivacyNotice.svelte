<script lang="ts">
	// The privacy notice GDPR Article 13 asks for, rendered from
	// `GET /api/v1/privacy`.
	//
	// Two authors, kept apart as the API keeps them. What the application does
	// is stated in sentences fixed here and filled from the settings the server
	// enforces — how long a session lives, when old requests are swept, which
	// services receive what. What only the operator of a deployment knows (who
	// they are, their legal basis, their host, their logs and backups) arrives
	// as their own words, and where they have not said it the page says exactly
	// that rather than guessing: GHSCI is open source, and the people running a
	// copy of it are not the people who wrote it.
	import type { components } from '#lib/api/schema.js';
	import { BASEMAP_ORIGIN } from '#lib/components/map/basemap.js';
	import { around } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';
	import { getLocale } from '#lib/paraglide/runtime.js';
	import { formatNumber } from '#lib/utils.js';

	type Notice = components['schemas']['PrivacyNotice'];

	let { notice }: { notice: Notice } = $props();

	const operator = $derived(notice.operator);
	const retention = $derived(notice.retention);

	const PROVIDER_NAMES: Record<string, string> = { google: 'Google', github: 'GitHub' };
	const providers = $derived(
		new Intl.ListFormat(getLocale(), { type: 'disjunction' }).format(
			notice.oauth_providers.map((provider) => PROVIDER_NAMES[provider] ?? provider)
		)
	);
	const maps = `OpenFreeMap (${new URL(BASEMAP_ORIGIN).host})`;

	/** A span of seconds in the reader's words: days when it is whole days,
	 *  hours when whole hours, minutes otherwise. */
	function span(seconds: number): string {
		const [unit, size] =
			seconds % 86400 === 0
				? (['day', 86400] as const)
				: seconds % 3600 === 0
					? (['hour', 3600] as const)
					: (['minute', 60] as const);
		return formatNumber(Math.round(seconds / size), {
			style: 'unit',
			unit,
			unitDisplay: 'long'
		});
	}
	const days = (count: number) => span(count * 86400);

	const [rightsBefore, rightsAfter] = around((link) =>
		m.privacy_rights_self_service({ preferences: link })
	);
</script>

{#snippet fact(label: string, value: string | null | undefined, unstated: string)}
	<div class="space-y-0.5">
		<dt class="text-sm font-medium">{label}</dt>
		<dd class="text-sm">
			{#if value}
				<span class="whitespace-pre-line">{value}</span>
			{:else}
				<span class="text-muted-foreground italic">{unstated}</span>
			{/if}
		</dd>
	</div>
{/snippet}

<article class="space-y-8">
	<header class="space-y-2">
		<h1 class="text-2xl font-semibold tracking-tight">{m.privacy_title()}</h1>
		<p class="text-muted-foreground text-sm">{m.privacy_intro()}</p>
	</header>

	<section class="space-y-3">
		<h2 class="text-lg font-medium">{m.privacy_controller_heading()}</h2>
		<dl class="space-y-3">
			{@render fact(
				m.privacy_controller_label(),
				operator.controller_name,
				m.privacy_controller_unstated()
			)}
			{@render fact(
				m.privacy_contact_label(),
				operator.controller_contact,
				m.privacy_contact_unstated()
			)}
			{@render fact(m.privacy_dpo_label(), operator.dpo_contact, m.privacy_dpo_unstated())}
		</dl>
	</section>

	<section class="space-y-3">
		<h2 class="text-lg font-medium">{m.privacy_data_heading()}</h2>
		<ul class="list-disc space-y-2 pl-5 text-sm">
			{#if notice.accounts}
				<li>{m.privacy_data_account()}</li>
				<li>{m.privacy_data_credentials()}</li>
				<li>{m.privacy_data_sessions()}</li>
				{#if notice.oauth_providers.length}
					<li>{m.privacy_data_providers({ providers })}</li>
				{/if}
				{#if notice.access_requests}
					<li>{m.privacy_data_access_requests()}</li>
				{/if}
				<li>{m.privacy_data_invitations()}</li>
				<li>{m.privacy_data_projects()}</li>
				<li>{m.privacy_data_security_events()}</li>
				{#if retention}
					<li>{m.privacy_data_rate_limits({ span: span(retention.rate_limit_window_s) })}</li>
				{/if}
			{:else}
				<li>{m.privacy_no_accounts()}</li>
			{/if}
			<li>
				{#if operator.access_log_addresses === 'network'}
					{m.privacy_data_web_log_network()}
				{:else if operator.access_log_addresses === 'full'}
					{m.privacy_data_web_log_full()}
				{:else}
					{m.privacy_data_web_log_unstated()}
				{/if}
			</li>
		</ul>
	</section>

	<section class="space-y-3">
		<h2 class="text-lg font-medium">{m.privacy_basis_heading()}</h2>
		<dl class="space-y-3">
			{@render fact(m.privacy_basis_label(), operator.legal_basis, m.privacy_basis_unstated())}
		</dl>
		{#if notice.accounts}
			<p class="text-sm">{m.privacy_required()}</p>
		{/if}
	</section>

	<section class="space-y-3">
		<h2 class="text-lg font-medium">{m.privacy_recipients_heading()}</h2>
		<dl class="space-y-3">
			{@render fact(
				m.privacy_hosting_label(),
				operator.hosting_provider,
				m.privacy_hosting_unstated()
			)}
			{@render fact(
				m.privacy_transfers_label(),
				operator.third_country_transfers,
				m.privacy_transfers_unstated()
			)}
		</dl>
		<ul class="list-disc space-y-2 pl-5 text-sm">
			{#if notice.oauth_providers.length}
				<li>{m.privacy_recipient_providers({ providers })}</li>
			{/if}
			{#if notice.mail_delivery === 'smtp'}
				<li>{m.privacy_recipient_mail_smtp()}</li>
			{:else if notice.mail_delivery === 'manual'}
				<li>{m.privacy_recipient_mail_manual()}</li>
			{/if}
			<li>{m.privacy_recipient_maps({ service: maps })}</li>
			<li>{m.privacy_recipient_geocoder({ service: notice.geocoder })}</li>
		</ul>
	</section>

	<section class="space-y-3">
		<h2 class="text-lg font-medium">{m.privacy_retention_heading()}</h2>
		<ul class="list-disc space-y-2 pl-5 text-sm">
			{#if retention}
				<li>{m.privacy_retention_account()}</li>
				<li>{m.privacy_retention_uploads()}</li>
				<li>
					{m.privacy_retention_sessions({
						idle: span(retention.session_idle_ttl_s),
						absolute: span(retention.session_absolute_ttl_s),
						admin_idle: span(retention.admin_session_idle_ttl_s),
						admin_absolute: span(retention.admin_session_absolute_ttl_s),
						sweep: span(retention.expired_session_sweep_s)
					})}
				</li>
				{#if notice.access_requests}
					<li>
						{m.privacy_retention_access_requests({
							span: days(retention.access_request_retention_days)
						})}
					</li>
				{/if}
				<li>
					{m.privacy_retention_invitations({
						ttl: span(retention.invite_ttl_s),
						span: days(retention.invite_retention_days)
					})}
				</li>
				<li>{m.privacy_retention_deleted()}</li>
			{/if}
			<li>
				{#if operator.log_retention_days}
					{m.privacy_retention_logs({ span: days(operator.log_retention_days) })}
				{:else}
					<span class="text-muted-foreground italic">{m.privacy_retention_logs_unstated()}</span>
				{/if}
			</li>
			<li>
				{#if operator.backup_retention_days}
					{m.privacy_retention_backups({ span: days(operator.backup_retention_days) })}
				{:else}
					<span class="text-muted-foreground italic">{m.privacy_retention_backups_unstated()}</span>
				{/if}
			</li>
		</ul>
	</section>

	<section class="space-y-3">
		<h2 class="text-lg font-medium">{m.privacy_rights_heading()}</h2>
		<p class="text-sm">{m.privacy_rights()}</p>
		{#if notice.accounts}
			<p class="text-sm">
				{rightsBefore}<a
					href="/preferences/account"
					class="underline underline-offset-4 hover:no-underline"
				>
					{m.privacy_rights_preferences_link()}
				</a>{rightsAfter}
			</p>
		{/if}
		<dl class="space-y-3">
			{@render fact(
				m.privacy_authority_label(),
				operator.supervisory_authority,
				m.privacy_authority_unstated()
			)}
		</dl>
	</section>
</article>
