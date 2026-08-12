<script lang="ts">
	import { toast } from 'svelte-sonner';
	import {
		CircleCheck,
		CircleSlash,
		Clock,
		Hourglass,
		Mail,
		MailX,
		MailQuestion
	} from '@lucide/svelte';
	import { withRecentMfa } from '$lib/admin/recentMfa.svelte';
	import {
		DELIVERY_VARIANTS,
		STATE_VARIANTS,
		deliveryHint,
		deliveryLabel,
		emailLabel,
		inviteState,
		isDeletedAccount,
		isLive,
		rateLimitMessage,
		mailtoInvite,
		type Invite
	} from '$lib/admin/inviteTable';
	import { formatDateTime } from '$lib/utils';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { SelectField } from '$lib/components/ui/select';
	import { InlineMessage } from '$lib/components/ui/inline-message';

	// Create, resend, revoke.
	//
	// Resend is a server operation that ROTATES the token on the same row. It
	// replaced a client-side revoke-then-create, which minted a new row, quietly
	// rewrote `purpose` to `invite`, and on half-failure left the address with no
	// working invitation at all — a state the old copy had to apologise for.

	let invites = $state<Invite[]>([]);
	let cursor = $state<string | null>(null);
	// Off by default. One address can still accumulate rows — a revoked invite
	// plus its replacement — and a list where the same person appears four times
	// hides the one line that says what is true NOW.
	let showHistory = $state(false);
	let email = $state('');
	let role = $state<'member' | 'admin'>('member');

	const ROLES = [
		{ value: 'member', label: 'Member' },
		{ value: 'admin', label: 'Administrator' }
	] as const;

	/** The one link box, shared by create and resend: in both cases a fresh
	 *  credential exists, is shown exactly once, and may or may not have been
	 *  emailed. `invite` is what `mailtoInvite` needs to address the message. */
	let issued = $state<{ url: string; delivery: string; invite: Invite } | null>(null);
	let error = $state<string | null>(null);
	let busy = $state(false);

	async function load(append = false) {
		const { data, error: err } = await api.GET('/api/v1/admin/invites', {
			params: { query: (append && cursor ? { cursor } : {}) as never }
		});
		if (err) {
			error = problemMessage(err, 'Could not load invitations.');
			return;
		}
		invites = append ? [...invites, ...data.items] : data.items;
		cursor = data.next_cursor ?? null;
	}

	$effect(() => {
		void load();
	});

	async function create(
		target = email,
		targetRole = role,
		purpose: 'invite' | 'account_recovery' = 'invite'
	) {
		error = null;
		issued = null;
		busy = true;
		// Creating an invite needs recent MFA (§4.9): an invite is a credential.
		const {
			data,
			error: err,
			response
		} = await withRecentMfa(() =>
			api.POST('/api/v1/admin/invites', {
				body: { email: target, role: targetRole, purpose } as never
			})
		);
		busy = false;
		if (err || !data) {
			error =
				rateLimitMessage(response, 'that invitation') ??
				problemMessage(err, 'Could not create that invitation.');
			return;
		}
		email = '';
		await load();
		// After the reload, so the box holds the row the server now has — the
		// delivery state on it is what `deliveryHint` reads.
		const row = invites.find((invite) => invite.id === data.id);
		if (row) issued = { url: data.invite_url, delivery: data.delivery, invite: row };
	}

	async function resend(invite: Invite) {
		error = null;
		issued = null;
		busy = true;
		const {
			data,
			error: err,
			response
		} = await withRecentMfa(() =>
			api.POST('/api/v1/admin/invites/{invite_id}/resend', {
				params: { path: { invite_id: invite.id } }
			})
		);
		busy = false;
		if (err || !data) {
			error =
				rateLimitMessage(response, 'that resend') ??
				problemMessage(err, 'Could not resend that invitation.');
			// A row past the lifetime cap can never be resent, so its action has to
			// change or the administrator retries forever. The state is read from
			// `context`, not the sentence: the client cannot derive it — the
			// lifetime settings are not exposed by any endpoint.
			const state = (err as { context?: { state?: unknown } } | undefined)?.context?.state;
			if (typeof state === 'string')
				beyondExtension[invite.id] = state === 'expired_beyond_extension';
			await load();
			return;
		}
		await load();
		const row = invites.find((current) => current.id === data.id);
		if (row) issued = { url: data.invite_url, delivery: data.delivery, invite: row };
	}

	/** Rows the server has refused to extend. Not derivable from the row itself,
	 *  so it is remembered from the 409 that said so. */
	let beyondExtension = $state<Record<string, boolean>>({});

	async function revoke(invite: Invite) {
		error = null;
		busy = true;
		const { error: err } = await api.DELETE('/api/v1/admin/invites/{invite_id}', {
			params: { path: { invite_id: invite.id } }
		});
		busy = false;
		if (err) {
			error = problemMessage(err, 'Could not revoke that invitation.');
			return;
		}
		await load();
	}

	async function copy(url: string) {
		await navigator.clipboard.writeText(url);
		toast.success('Invite link copied');
	}

	// One row per ADDRESS: the live invite if there is one, else the most recent
	// attempt. The server already guarantees at most one live invite per address
	// (`ux_auth_invite_pending`), so "the current one" is well defined — this is
	// presenting that fact, not inventing it.
	const current = $derived.by(() => {
		// A plain object, not a Map: this is derived state rebuilt whenever
		// `invites` changes and never mutated afterwards, so `SvelteMap`'s
		// reactivity would buy nothing — and the lint rule is right that a
		// mutable Map living in a component is a trap.
		const byEmail: Record<string, Invite> = {};
		for (const invite of invites) {
			const held = byEmail[invite.email];
			// `created_at`, not `expires_at`. The question is which attempt is the
			// most RECENT one, and expiry is only a proxy for that while every
			// invite shares a TTL — change the TTL and an old invite with a long
			// life outranks the one that replaced it.
			if (!held || isLive(invite) || (!isLive(held) && invite.created_at > held.created_at)) {
				byEmail[invite.email] = invite;
			}
		}
		return Object.values(byEmail);
	});
	const visible = $derived(showHistory ? invites : current);
	const superseded = $derived(invites.length - current.length);
</script>

<section class="space-y-4">
	<h2 class="text-lg font-medium">Invitations</h2>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#if issued}
		<div class="space-y-2 rounded-md border p-3">
			<div class="flex items-center gap-2">
				<code class="flex-1 truncate text-xs">{issued.url}</code>
				<Button variant="outline" size="sm" onclick={() => copy(issued!.url)}>Copy</Button>
				{#if issued.delivery !== 'sent'}
					<!-- Opens the administrator's own mail client with the message
					     pre-filled. It is also the preview: what they see is exactly
					     what goes out, and the token never makes a second trip over
					     the wire to get there. -->
					<Button variant="outline" size="sm" href={mailtoInvite(issued.invite, issued.url)}>
						Open in your mail app
					</Button>
				{/if}
			</div>
			<p class="text-muted-foreground text-xs">
				{#if issued.delivery === 'sent'}
					Emailed. This link is shown only once — copy it if you also want to send it yourself.
				{:else if issued.delivery === 'failed'}
					<span class="text-destructive"
						>The invitation was created but the email could not be sent.</span
					>
					Send this link yourself; it works.
				{:else}
					Send this link to the invitee yourself — it is shown only once.
				{/if}
			</p>
		</div>
	{/if}

	<form
		class="flex flex-wrap items-end gap-3"
		onsubmit={(event) => {
			event.preventDefault();
			void create();
		}}
	>
		<div class="space-y-2">
			<Label for="invite-email">Email</Label>
			<Input id="invite-email" type="email" bind:value={email} required />
		</div>
		<SelectField label="Role" bind:value={role} class="w-40" options={ROLES} />
		<Button type="submit" disabled={busy}>Create invite</Button>
	</form>

	{#if invites.length}
		{#if superseded > 0}
			<label class="text-muted-foreground flex items-center gap-2 text-xs">
				<input type="checkbox" bind:checked={showHistory} />
				Show {superseded} superseded {superseded === 1 ? 'invitation' : 'invitations'}
			</label>
		{/if}
		<div class="overflow-x-auto rounded-md border">
			<table class="w-full text-sm">
				<thead class="bg-muted text-muted-foreground">
					<tr>
						<th class="px-3 py-2 text-left font-medium">Email</th>
						<th class="px-3 py-2 text-left font-medium">Role</th>
						<th class="px-3 py-2 text-left font-medium">State</th>
						<th class="px-3 py-2 text-left font-medium">Delivery</th>
						<th class="px-3 py-2 text-left font-medium">Expires</th>
						<th class="px-3 py-2 text-right font-medium">Actions</th>
					</tr>
				</thead>
				<tbody>
					{#each visible as invite (invite.id)}
						{@const state = inviteState(invite)}
						{@const delivery = deliveryLabel(invite)}
						{@const deleted = isDeletedAccount(invite)}
						{@const capped = beyondExtension[invite.id] === true}
						<tr class="border-t">
							<td class="px-3 py-2" class:text-muted-foreground={deleted}>
								{emailLabel(invite)}
							</td>
							<td class="px-3 py-2 capitalize">{invite.role}</td>
							<td class="px-3 py-2">
								<!-- Icon as well as colour: colour alone fails WCAG 1.4.1, and
								     this column is what decides whether anybody acts. -->
								<Badge variant={STATE_VARIANTS[state] ?? 'outline'}>
									{#if state === 'Accepted'}
										<CircleCheck aria-hidden="true" />
									{:else if state === 'Revoked'}
										<CircleSlash aria-hidden="true" />
									{:else if state === 'Expired'}
										<Clock aria-hidden="true" />
									{:else}
										<Hourglass aria-hidden="true" />
									{/if}
									{state}
								</Badge>
							</td>
							<td class="px-3 py-2">
								<Badge
									variant={DELIVERY_VARIANTS[delivery] ?? 'outline'}
									title={deliveryHint(invite)}
								>
									{#if delivery === 'Emailed'}
										<Mail aria-hidden="true" />
									{:else if delivery === 'Not delivered' || delivery === 'Address rejected'}
										<MailX aria-hidden="true" />
									{:else}
										<MailQuestion aria-hidden="true" />
									{/if}
									{delivery}
								</Badge>
							</td>
							<td class="text-muted-foreground px-3 py-2">
								{formatDateTime(invite.expires_at)}
							</td>
							<td class="px-3 py-2">
								<div class="flex justify-end gap-1">
									{#if deleted}
										<!-- The address is a deletion sentinel, not a typo: no
										     retype can fix it, and posting it back would fail
										     validation with a message about email format. -->
										<span class="text-muted-foreground text-xs">No actions</span>
									{:else if isLive(invite) && !capped}
										<Button
											variant="outline"
											size="sm"
											disabled={busy}
											onclick={() => resend(invite)}
										>
											Resend
										</Button>
									{:else}
										<!-- Revoked, accepted, or too old to extend. `create` here
										     carries the row's own role AND purpose: the old
										     client-side reissue silently rewrote an
										     `account_recovery` invite into an ordinary one. -->
										<Button
											variant="outline"
											size="sm"
											disabled={busy}
											onclick={() =>
												create(
													invite.email,
													invite.role as 'member' | 'admin',
													invite.purpose as 'invite' | 'account_recovery'
												)}
										>
											Invite again
										</Button>
									{/if}
									<Button
										variant="ghost"
										size="sm"
										class="text-muted-foreground hover:text-destructive"
										disabled={busy || !isLive(invite) || deleted}
										onclick={() => revoke(invite)}
									>
										Revoke
									</Button>
								</div>
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
		{#if cursor}
			<Button variant="outline" size="sm" onclick={() => load(true)}>Load more</Button>
		{/if}
	{:else}
		<p class="text-muted-foreground rounded-md border border-dashed p-6 text-center text-sm">
			No invitations yet. Invite someone with the form above — they get a one-time link, emailed if
			this deployment has a mail server configured.
		</p>
	{/if}
</section>
