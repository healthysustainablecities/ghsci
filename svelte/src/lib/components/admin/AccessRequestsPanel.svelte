<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
	import { rateLimitMessage } from '#lib/admin/inviteTable.js';
	import { formatDateTime } from '#lib/utils.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import IssuedInviteLinks from './IssuedInviteLinks.svelte';

	// The queue behind the public "request access" form.
	//
	// Paged with the server's KEYSET cursor, not an offset: the queue is worked
	// through while it is being read, and an offset skips or repeats rows
	// exactly when that happens.

	type AccessRequest = components['schemas']['AccessRequestOut'];

	let requests = $state.raw<AccessRequest[]>([]);
	let pageToken = $state<string | null>(null);
	let filter = $state<'pending' | 'invited' | 'dismissed'>('pending');
	let error = $state<string | null>(null);
	let busy = $state<string | null>(null);

	// Two fast tab clicks are two overlapping requests, and the network decides
	// which lands last. Every load takes a ticket; only the newest one may write.
	let generation = 0;

	async function load(append = false) {
		const ticket = ++generation;
		const { data, error: err } = await api.GET('/api/v1/admin/access-requests', {
			params: {
				query: { status: filter, ...(append && pageToken ? { page_token: pageToken } : {}) }
			}
		});
		if (ticket !== generation) return; // a newer load already owns the panel
		if (err) {
			error = problemMessage(err, 'Could not load access requests.');
			return;
		}
		requests = append ? [...requests, ...data.items] : data.items;
		pageToken = data.next_page_token ?? null;
	}

	// Again when `filter`, which `load` reads, changes: the other filter's page
	// token must not carry over.
	$effect(() => {
		pageToken = null;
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
				rateLimitMessage(response, 'that invitation') ??
				problemMessage(err, 'Could not invite that person.');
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
				? `Invitation for ${request.email} submitted to the relay.`
				: `Invitation link for ${request.email} is ready above.`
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
		if (err) error = problemMessage(err, 'Could not dismiss that request.');
		await load();
	}
</script>

<section class="space-y-4">
	<div class="flex items-baseline justify-between gap-4">
		<h2 class="text-lg font-medium">Access requests</h2>
		<div class="flex gap-1 text-sm">
			{#each ['pending', 'invited', 'dismissed'] as value (value)}
				<button
					type="button"
					class={filter === value
						? 'bg-accent text-accent-foreground rounded-md px-2.5 py-1 font-medium capitalize'
						: 'text-muted-foreground hover:bg-accent hover:text-accent-foreground rounded-md px-2.5 py-1 capitalize'}
					aria-pressed={filter === value}
					onclick={() => (filter = value as typeof filter)}
				>
					{value}
				</button>
			{/each}
		</div>
	</div>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	<IssuedInviteLinks />

	{#if requests.length === 0}
		<p class="text-muted-foreground text-sm">Nothing {filter}.</p>
	{:else}
		<ul class="divide-y rounded-md border">
			{#each requests as request (request.id)}
				<li class="flex items-start justify-between gap-4 px-3 py-3">
					<div class="min-w-0 space-y-0.5">
						<p class="text-sm font-medium">{request.email}</p>
						{#if request.note}
							<p class="text-muted-foreground text-sm">{request.note}</p>
						{/if}
						<p class="text-muted-foreground text-xs">
							{formatDateTime(request.created_at)}{request.handled_at
								? ` · handled ${formatDateTime(request.handled_at)}`
								: ''}
						</p>
					</div>
					{#if request.status === 'pending'}
						<div class="flex shrink-0 gap-1">
							<Button size="sm" disabled={busy === request.id} onclick={() => invite(request)}>
								Invite
							</Button>
							<Button
								variant="ghost"
								size="sm"
								class="text-muted-foreground"
								disabled={busy === request.id}
								onclick={() => dismiss(request)}
							>
								Dismiss
							</Button>
						</div>
					{/if}
				</li>
			{/each}
		</ul>
	{/if}

	{#if pageToken}
		<Button variant="outline" size="sm" onclick={() => load(true)}>Load more</Button>
	{/if}
</section>
