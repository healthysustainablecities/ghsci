<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
	import { rateLimitMessage } from '#lib/admin/inviteTable.js';
	import { formatDateTime } from '#lib/utils.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import { Segmented } from '#lib/components/ui/segmented/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import IssuedInviteLinks from './IssuedInviteLinks.svelte';

	// The queue behind the public "request access" form.
	//
	// Paged with the server's KEYSET cursor, not an offset: the queue is worked
	// through while it is being read, and an offset skips or repeats rows
	// exactly when that happens.

	type AccessRequest = components['schemas']['AccessRequestOut'];

	const FILTERS = {
		pending: { label: m.admin_requests_pending, none: m.admin_requests_none_pending },
		invited: { label: m.admin_requests_invited, none: m.admin_requests_none_invited },
		dismissed: { label: m.admin_requests_dismissed, none: m.admin_requests_none_dismissed }
	};
	type Filter = keyof typeof FILTERS;

	/** `null` until the chosen filter's list has been read. */
	let requests = $state.raw<AccessRequest[] | null>(null);
	let pageToken = $state<string | null>(null);
	let filter = $state<Filter>('pending');
	let error = $state<string | null>(null);
	let loadFailed = $state<string | null>(null);
	let busy = $state<string | null>(null);

	// Two fast filter changes are two overlapping requests, and the network decides
	// which lands last. Every load takes a ticket; only the newest one may write.
	let generation = 0;

	async function load(append = false) {
		const ticket = ++generation;
		loadFailed = null;
		const { data, error: err } = await settled(
			api.GET('/api/v1/admin/access-requests', {
				params: {
					query: { status: filter, ...(append && pageToken ? { page_token: pageToken } : {}) }
				}
			})
		);
		if (ticket !== generation) return; // a newer load already owns the panel
		if (err || !data) {
			const message = problemMessage(err, m.admin_requests_load_failed());
			if (requests) error = message;
			else loadFailed = message;
			return;
		}
		requests = append && requests ? [...requests, ...data.items] : data.items;
		pageToken = data.next_page_token ?? null;
	}

	// Again when `filter`, which `load` reads, changes: the other filter's page
	// token must not carry over, nor its rows under this one's name.
	$effect(() => {
		pageToken = null;
		requests = null;
		void load();
	});

	async function invite(request: AccessRequest) {
		error = null;
		busy = request.id;
		// Conversion mints an invite, so it needs recent MFA (§4.9).
		const {
			data,
			error: err,
			response
		} = await withRecentMfa(() =>
			api.POST('/api/v1/admin/access-requests/{request_id}/invite', {
				params: { path: { request_id: request.id } }
			})
		);
		busy = null;
		if (err || !data) {
			// 409 when another administrator got there first — the server says so.
			// 429 because converting mints an invite, which is limited per address.
			error =
				rateLimitMessage(response, m.admin_invites_limited()) ??
				problemMessage(err, m.admin_requests_invite_failed());
			await load();
			return;
		}
		// The link goes to the shared panel, NOT to the clipboard: a credential
		// written there unasked is invisible and unverifiable.
		//
		// `role` mirrors the conversion route (routes/admin/access_requests.py),
		// which hardcodes it and does not send it back.
		issuedInvites.add({
			id: data.invite_id,
			email: request.email,
			role: 'member',
			url: data.invite_url,
			expiresAt: data.expires_at,
			issuedAt: Date.now(),
			delivery: data.delivery,
			purpose: 'invite'
		});
		toast.success(
			data.delivery === 'relay_sent'
				? m.admin_requests_sent({ email: request.email })
				: m.admin_requests_link_ready({ email: request.email })
		);
		await load();
	}

	async function dismiss(request: AccessRequest) {
		error = null;
		busy = request.id;
		const { error: err } = await api.PATCH('/api/v1/admin/access-requests/{request_id}', {
			params: { path: { request_id: request.id } },
			body: { status: 'dismissed' }
		});
		busy = null;
		if (err) error = problemMessage(err, m.admin_requests_dismiss_failed());
		await load();
	}
</script>

<section class="space-y-4">
	<h2 class="text-lg font-medium">{m.admin_access_requests()}</h2>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	<IssuedInviteLinks />

	<div class="flex flex-wrap items-center gap-2">
		<Segmented
			label={m.admin_requests_filter_label()}
			value={filter}
			onValueChange={(value) => (filter = value)}
			options={(Object.keys(FILTERS) as Filter[]).map((value) => ({
				value,
				label: FILTERS[value].label()
			}))}
		/>
		{#if requests}
			<span class="text-muted-foreground ms-auto text-xs">
				{m.admin_shown({ count: requests.length })}
			</span>
		{/if}
	</div>

	<QueryState
		loading={!requests}
		loadingMessage={m.admin_requests_loading()}
		failed={loadFailed}
		onretry={() => void load()}
		empty={requests?.length === 0}
	>
		{#snippet emptyState()}
			<p class="text-muted-foreground text-sm">{FILTERS[filter].none()}</p>
		{/snippet}
		<ul class="divide-y rounded-lg border">
			{#each requests as request (request.id)}
				<li class="flex items-start justify-between gap-4 px-3 py-3">
					<div class="min-w-0 space-y-0.5">
						<p class="text-sm font-medium">{request.email}</p>
						{#if request.note}
							<p class="text-muted-foreground text-sm">{request.note}</p>
						{/if}
						<p class="text-muted-foreground text-xs">
							{request.handled_at
								? m.admin_requests_handled({
										created: formatDateTime(request.created_at),
										handled: formatDateTime(request.handled_at)
									})
								: formatDateTime(request.created_at)}
						</p>
					</div>
					{#if request.status === 'pending'}
						<div class="flex shrink-0 gap-1">
							<Button size="sm" disabled={busy === request.id} onclick={() => invite(request)}>
								{m.admin_requests_invite()}
							</Button>
							<Button
								variant="ghost"
								size="sm"
								class="text-muted-foreground"
								disabled={busy === request.id}
								onclick={() => dismiss(request)}
							>
								{m.message_dismiss()}
							</Button>
						</div>
					{/if}
				</li>
			{/each}
		</ul>
	</QueryState>

	{#if pageToken}
		<Button variant="outline" size="sm" onclick={() => load(true)}>{m.admin_load_more()}</Button>
	{/if}
</section>
