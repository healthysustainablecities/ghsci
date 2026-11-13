<script lang="ts">
	import {
		CircleCheck,
		CircleSlash,
		Clock,
		Hourglass,
		Mail,
		MailX,
		MailQuestion
	} from '@lucide/svelte';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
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
		revokeInvite,
		type Invite
	} from '#lib/admin/inviteTable.js';
	import { formatDateTime } from '#lib/utils.js';
	import { api } from '#lib/api/client.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import IssuedInviteLinks from './IssuedInviteLinks.svelte';

	// Create, issue a new link, revoke.
	//
	// "Issue new link" is a server operation that ROTATES the token on the same
	// row. It replaced a client-side revoke-then-create, which minted a new row,
	// quietly rewrote `purpose` to `invite`, and on half-failure left the address
	// with no working invitation at all — a state the old copy had to apologise
	// for. It is NOT called "Resend": in `manual` mode nothing was ever sent, and
	// the action mints a credential either way.
	//
	// The link itself lives in `IssuedInviteLinks`, shared with the access-request
	// queue, so both screens agree about what was just issued and to whom.

	let invites = $state<Invite[]>([]);
	let pageToken = $state<string | null>(null);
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

	let error = $state<string | null>(null);
	let busy = $state(false);

	async function load(append = false) {
		const { data, error: err } = await api.GET('/api/v1/admin/invites', {
			params: { query: append && pageToken ? { page_token: pageToken } : {} }
		});
		if (err) {
			error = problemMessage(err, 'Could not load invitations.');
			return;
		}
		invites = append ? [...invites, ...data.items] : data.items;
		pageToken = data.next_page_token ?? null;
		// The list is the only thing that knows an invitation has since been
		// accepted or revoked, so this is where a stale link leaves the panel.
		issuedInvites.prune(invites);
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
		busy = true;
		// Creating an invite needs recent MFA (§4.9): an invite is a credential.
		const {
			data,
			error: err,
			response
		} = await withRecentMfa(() =>
			api.POST('/api/v1/admin/invites', {
				body: { email: target, role: targetRole, purpose }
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
		issuedInvites.add({
			id: data.id,
			email: target,
			role: targetRole,
			url: data.invite_url,
			expiresAt: data.expires_at,
			issuedAt: Date.now(),
			delivery: data.delivery,
			purpose
		});
		await load();
	}

	async function issueNewLink(invite: Invite) {
		error = null;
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
				rateLimitMessage(response, 'that new link') ??
				problemMessage(err, 'Could not issue a new link for that invitation.');
			// A row past the lifetime cap can never be rotated, so its action has to
			// change or the administrator retries forever. The state is read from
			// `context`, not the sentence: the client cannot derive it — the
			// lifetime settings are not exposed by any endpoint.
			const state = (err as { context?: { state?: unknown } } | undefined)?.context?.state;
			if (typeof state === 'string')
				beyondExtension[invite.id] = state === 'expired_beyond_extension';
			await load();
			return;
		}
		issuedInvites.add({
			id: data.id,
			email: invite.email,
			role: invite.role as 'member' | 'admin',
			url: data.invite_url,
			expiresAt: data.expires_at,
			issuedAt: Date.now(),
			delivery: data.delivery,
			purpose: invite.purpose
		});
		await load();
	}

	/** Rows the server has refused to extend. Not derivable from the row itself,
	 *  so it is remembered from the 409 that said so. */
	let beyondExtension = $state<Record<string, boolean>>({});

	async function revoke(invite: Invite) {
		error = null;
		busy = true;
		error = await revokeInvite(invite.id);
		busy = false;
		if (!error) await load();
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

	<IssuedInviteLinks />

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
				<Checkbox bind:checked={showHistory} />
				Show {superseded} superseded {superseded === 1 ? 'invitation' : 'invitations'}
			</label>
		{/if}
		<div class="overflow-x-auto rounded-md border">
			<table class="w-full text-sm" aria-label={m.admin_invitations_table_label()}>
				<thead class="bg-muted text-muted-foreground">
					<tr>
						<th scope="col" class="px-3 py-2 text-left font-medium">Email</th>
						<th scope="col" class="px-3 py-2 text-left font-medium">Role</th>
						<th scope="col" class="px-3 py-2 text-left font-medium">State</th>
						<th scope="col" class="px-3 py-2 text-left font-medium">Delivery</th>
						<th scope="col" class="px-3 py-2 text-left font-medium">Expires</th>
						<th scope="col" class="px-3 py-2 text-right font-medium">Actions</th>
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
									<!-- Every branch is the SAME width. The three labels differ in
									     length, and an intrinsically-sized button moved the Revoke
									     column on every row — `button.svelte`'s base recipe carries
									     no width, only `whitespace-nowrap`. -->
									{#if deleted}
										<!-- The address is a deletion sentinel, not a typo: no
										     retype can fix it, and posting it back would fail
										     validation with a message about email format. -->
										<span class="text-muted-foreground inline-flex w-28 justify-center text-xs">
											No actions
										</span>
									{:else if isLive(invite) && !capped}
										<Button
											variant="outline"
											size="sm"
											class="w-28"
											disabled={busy}
											title="Issues a fresh link and shows it above. Submitted to the relay too, if this deployment has one. The previous link stops working."
											onclick={() => issueNewLink(invite)}
										>
											Issue new link
										</Button>
									{:else}
										<!-- Revoked, accepted, or too old to extend. `create` here
										     carries the row's own role AND purpose: the old
										     client-side reissue silently rewrote an
										     `account_recovery` invite into an ordinary one. -->
										<Button
											variant="outline"
											size="sm"
											class="w-28"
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
										class="text-muted-foreground hover:text-destructive w-20"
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
		{#if pageToken}
			<Button variant="outline" size="sm" onclick={() => load(true)}>Load more</Button>
		{/if}
	{:else}
		<p class="text-muted-foreground rounded-md border border-dashed p-6 text-center text-sm">
			No invitations yet. Invite someone with the form above — they get a one-time link, emailed if
			this deployment has a mail server configured.
		</p>
	{/if}
</section>
