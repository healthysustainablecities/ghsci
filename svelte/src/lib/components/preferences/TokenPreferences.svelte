<script lang="ts">
	// Personal access tokens (21_MULTI_USER.md §4.10), for scripts and notebooks
	// that cannot hold a browser session. Created after re-authenticating the way
	// this account can — the server says which in `reauthentication` — shown
	// once, listed by name and public prefix, revoked from the list.
	//
	// The token is held in this component's state only, until Done or a reload:
	// never in a store, storage or the query cache, so it cannot outlive the
	// screen it was shown on.
	import { Copy, Trash2 } from '@lucide/svelte';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import RecentMfaDialog from '#lib/components/admin/RecentMfaDialog.svelte';
	import AuthField from '#lib/components/auth/AuthField.svelte';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input, PasswordInput } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { around } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { formatDate, formatDateTime } from '#lib/utils.js';
	import PreferenceRow from './PreferenceRow.svelte';
	import PreferenceSection from './PreferenceSection.svelte';

	type TokenList = components['schemas']['TokenList'];
	type Token = components['schemas']['TokenOut'];
	type Created = components['schemas']['TokenCreated'];
	type Scope = Token['scopes'][number];

	const SCOPES: Record<Scope, { label: () => string; description: () => string }> = {
		'projects:read': {
			label: m.tokens_scope_projects_read,
			description: m.tokens_scope_projects_read_description
		},
		'workflows:run': {
			label: m.tokens_scope_workflows_run,
			description: m.tokens_scope_workflows_run_description
		}
	};
	const LIFETIMES = [7, 30, 90, 180, 365];
	// A protocol literal, the same in every language, so it is not a message.
	const HEADER = 'Authorization: Bearer …';

	let list = $state<TokenList | null>(null);
	let loadFailed = $state(false);

	let name = $state('');
	let chosen = $state<Record<Scope, boolean>>({ 'projects:read': true, 'workflows:run': false });
	let days = $state('');
	let password = $state('');
	let creating = $state(false);
	let createError = $state<string | null>(null);
	let passwordError = $state<string | null>(null);
	let created = $state<Created | null>(null);

	let revoking = $state<Token | null>(null);
	let confirmOpen = $state(false);
	let revokeError = $state<string | null>(null);

	const [usageBefore, usageAfter] = around((header) => m.tokens_usage({ header }));

	async function load() {
		const { data, error } = await api.GET('/api/v1/auth/tokens');
		if (error || !data) {
			loadFailed = true;
			return;
		}
		loadFailed = false;
		list = data;
		if (!days) days = String(data.default_expires_in_days);
	}

	$effect(() => {
		if (authStore.user) void load();
	});

	const lifetimes = $derived(
		list
			? [...new Set([...LIFETIMES, list.default_expires_in_days])]
					.filter((value) => value <= list!.max_expires_in_days)
					.sort((a, b) => a - b)
					.map((value) => ({ value: String(value), label: m.tokens_expiry_days({ days: value }) }))
			: []
	);
	const scopes = $derived((list?.scopes ?? []).filter((scope) => chosen[scope]));
	const unavailable = $derived(list?.reauthentication === 'unavailable');
	const canCreate = $derived(
		!creating &&
			!unavailable &&
			name.trim() !== '' &&
			scopes.length > 0 &&
			(list?.reauthentication !== 'password' || password !== '')
	);

	function failure(error: unknown, status: number | undefined): string {
		const code = (error as { code?: unknown } | undefined)?.code;
		if (status === 429) return m.tokens_rate_limited();
		if (code === 'token_limit_reached') return m.tokens_limit_reached();
		if (code === 'recent_mfa_required') return m.tokens_reverify();
		if (code === 'password_required') return m.tokens_password_unavailable();
		return m.tokens_create_failed();
	}

	async function create(event: SubmitEvent) {
		event.preventDefault();
		if (!list || !canCreate) return;
		createError = passwordError = null;
		creating = true;
		const reauthentication = list.reauthentication;
		const body = {
			name: name.trim(),
			scopes,
			expires_in_days: Number(days),
			...(reauthentication === 'password' ? { current_password: password } : {})
		};
		const call = () => api.POST('/api/v1/auth/tokens', { body });
		// An administrator's proof is a fresh authenticator code: the prompt
		// appears only when the last one is more than an hour old, then retries.
		const { data, error, response } =
			reauthentication === 'authenticator' ? await withRecentMfa(call) : await call();
		creating = false;
		password = '';
		if (error || !data) {
			if (response?.status === 401) passwordError = m.tokens_wrong_password();
			else createError = failure(error, response?.status);
			return;
		}
		created = data;
		name = '';
		await load();
	}

	function askRevoke(token: Token) {
		revoking = token;
		revokeError = null;
		confirmOpen = true;
	}

	async function revoke() {
		const token = revoking;
		if (!token) return;
		const { error } = await api.DELETE('/api/v1/auth/tokens/{token_id}', {
			params: { path: { token_id: token.id } }
		});
		// A 404 is a token already gone, which is what was asked for.
		if (error && (error as { code?: unknown }).code !== 'token_not_found') {
			revokeError = m.tokens_revoke_failed();
			return;
		}
		if (created?.id === token.id) created = null;
		await load();
	}
</script>

{#if authStore.isAdmin}
	<RecentMfaDialog />
{/if}

<ConfigSection title={m.tokens_title()} description={m.tokens_description()}>
	{#if !authStore.user}
		<!-- A `disabled` deployment has no accounts and the section is hidden
			 there; this answers someone who typed its address. -->
		<InlineMessage variant="info" title={m.tokens_need_account()} />
	{:else if !list}
		{#if loadFailed}
			<InlineMessage
				variant="error"
				title={m.tokens_load_failed()}
				actionLabel={m.try_again()}
				onAction={load}
			/>
		{:else}
			<LoadingState size="inline" message={m.loading()} />
		{/if}
	{:else}
		<!-- A failed re-read keeps what is on screen: a new token is shown only once. -->
		{#if loadFailed}
			<InlineMessage variant="error" title={m.tokens_load_failed()} />
		{/if}
		{#if created}
			<PreferenceSection
				class="border-primary/40"
				title={m.tokens_created_title()}
				description={m.tokens_created_description()}
			>
				<div class="flex flex-wrap items-center gap-2">
					<code class="bg-muted min-w-0 flex-1 rounded px-2 py-1.5 font-mono text-xs break-all">
						{created.token}
					</code>
					<CopyButton text={created.token}>
						<Copy class="size-4" aria-hidden="true" />
						{m.tokens_copy()}
					</CopyButton>
				</div>
				<p class="text-muted-foreground text-xs">
					{usageBefore}<code class="text-foreground font-mono">{HEADER}</code>{usageAfter}
				</p>
				<div>
					<Button variant="ghost" size="sm" onclick={() => (created = null)}>
						{m.tokens_created_done()}
					</Button>
				</div>
			</PreferenceSection>
		{/if}

		<PreferenceSection title={m.tokens_create_title()}>
			<form class="space-y-4" onsubmit={create}>
				<div class="space-y-2">
					<Label for="token-name">{m.tokens_name_label()}</Label>
					<Input
						id="token-name"
						bind:value={name}
						maxlength={100}
						autocomplete="off"
						placeholder={m.tokens_name_placeholder()}
						disabled={unavailable}
					/>
				</div>

				<fieldset class="space-y-2">
					<legend class="text-sm font-medium">{m.tokens_scopes_label()}</legend>
					{#each list.scopes as scope (scope)}
						<div class="flex items-start gap-2">
							<Checkbox
								id={`token-scope-${scope}`}
								bind:checked={chosen[scope]}
								disabled={unavailable}
								class="mt-0.5"
							/>
							<div class="space-y-0.5">
								<Label for={`token-scope-${scope}`}>{SCOPES[scope].label()}</Label>
								<p class="text-muted-foreground text-xs">{SCOPES[scope].description()}</p>
							</div>
						</div>
					{/each}
				</fieldset>

				<PreferenceRow label={m.tokens_expiry_label()}>
					<Select
						bind:value={days}
						options={lifetimes}
						aria-label={m.tokens_expiry_label()}
						disabled={unavailable}
						class="w-48 max-w-full"
					/>
				</PreferenceRow>

				{#if list.reauthentication === 'password'}
					<AuthField
						id="token-password"
						label={m.tokens_password_label()}
						hint={m.tokens_password_description()}
						error={passwordError}
					>
						{#snippet children(field)}
							<PasswordInput {...field} bind:value={password} autocomplete="current-password" />
						{/snippet}
					</AuthField>
				{:else if list.reauthentication === 'authenticator'}
					<p class="text-muted-foreground text-xs">{m.tokens_authenticator_note()}</p>
				{:else}
					<InlineMessage variant="info" title={m.tokens_password_unavailable()} />
				{/if}

				{#if createError}
					<InlineMessage variant="error" title={createError} />
				{/if}
				<div>
					<Button type="submit" disabled={!canCreate} loading={creating}>
						{creating ? m.tokens_creating() : m.tokens_create()}
					</Button>
				</div>
			</form>
		</PreferenceSection>

		<PreferenceSection title={m.tokens_list_title()} description={m.tokens_list_description()}>
			{#if revokeError}
				<InlineMessage variant="error" title={revokeError} />
			{/if}
			{#if list.items.length === 0}
				<p class="text-muted-foreground text-sm">{m.tokens_none()}</p>
			{:else}
				<ul class="divide-y">
					{#each list.items as token (token.id)}
						<li class="flex flex-wrap items-start justify-between gap-3 py-3 first:pt-0 last:pb-0">
							<div class="min-w-0 space-y-1">
								<div class="flex flex-wrap items-center gap-2">
									<span class="text-sm font-medium break-all">{token.name}</span>
									{#each token.scopes as scope (scope)}
										<Badge variant="secondary">{SCOPES[scope].label()}</Badge>
									{/each}
									{#if token.expired}
										<Badge variant="destructive">{m.tokens_expired()}</Badge>
									{/if}
								</div>
								<code class="text-muted-foreground block font-mono text-xs">{token.prefix}…</code>
								<p class="text-muted-foreground text-xs">
									{m.tokens_created_at({ date: formatDate(token.created_at) })} ·
									{token.last_used_at
										? m.tokens_last_used({ date: formatDateTime(token.last_used_at) })
										: m.tokens_never_used()} ·
									{token.expired
										? m.tokens_expired_on({ date: formatDate(token.expires_at) })
										: m.tokens_expires_on({ date: formatDate(token.expires_at) })}
								</p>
							</div>
							<Button
								variant="ghost"
								size="sm"
								class="text-muted-foreground hover:text-destructive"
								onclick={() => askRevoke(token)}
							>
								<Trash2 class="size-4" aria-hidden="true" />
								{m.tokens_revoke()}
							</Button>
						</li>
					{/each}
				</ul>
			{/if}
		</PreferenceSection>
	{/if}
</ConfigSection>

<ConfirmDialog
	bind:open={confirmOpen}
	title={m.tokens_revoke_title({ name: revoking?.name ?? '' })}
	description={m.tokens_revoke_description()}
	confirmLabel={m.tokens_revoke()}
	onconfirm={revoke}
/>
