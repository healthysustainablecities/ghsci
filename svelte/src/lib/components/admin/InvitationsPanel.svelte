<script lang="ts">
	import type { Component } from 'svelte';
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
	import { issuedInvites, type IssuedInvite } from '#lib/admin/issuedInvites.svelte.js';
	import {
		DELIVERY,
		STATES,
		deliveryState,
		emailLabel,
		inviteState,
		isDeletedAccount,
		isLive,
		rateLimitMessage,
		revocation,
		type Invite,
		type InviteState
	} from '#lib/admin/inviteTable.js';
	import { formatDateTime } from '#lib/utils.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import ConfirmedActionDialog from '#lib/components/ui/confirm-dialog/ConfirmedActionDialog.svelte';
	import { ConfirmedAction } from '#lib/components/ui/confirm-dialog/confirmedAction.svelte.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import IssuedInviteLinks from './IssuedInviteLinks.svelte';

	// Create, issue a new link, revoke.
	//
	// "Issue new link" is a server operation that ROTATES the token on the same
	// row. It is NOT called "Resend": in `manual` mode nothing was ever sent, and
	// the action mints a credential either way.
	//
	// The link itself lives in `IssuedInviteLinks`, shared with the access-request
	// queue, so both screens agree about what was just issued and to whom.

	/** `null` until the list has been read. */
	let invites = $state.raw<Invite[] | null>(null);
	let loadFailed = $state<string | null>(null);
	let pageToken = $state<string | null>(null);
	// Off by default. One address can still accumulate rows — a revoked invite
	// plus its replacement — and a list where the same person appears four times
	// hides the one line that says what is true NOW.
	let showHistory = $state(false);
	let email = $state('');
	let role = $state<'member' | 'admin'>('member');

	const ROLES = { member: m.account_role_member, admin: m.admin_role_admin };
	const STATE_ICONS: Record<InviteState, Component> = {
		accepted: CircleCheck,
		revoked: CircleSlash,
		expired: Clock,
		pending: Hourglass
	};
	/** Whether anybody has to act. */
	const DELIVERY_ICONS = {
		ok: Mail,
		destructive: MailX,
		busy: MailQuestion,
		outline: MailQuestion
	};

	/** Its `error` and `busy` are the panel's, for the actions that do not ask first too. */
	const action = new ConfirmedAction();

	async function load(append = false) {
		loadFailed = null;
		const { data, error: err } = await settled(
			api.GET('/api/v1/admin/invites', {
				params: { query: append && pageToken ? { page_token: pageToken } : {} }
			})
		);
		if (err || !data) {
			const message = problemMessage(err, m.admin_invites_load_failed());
			if (invites) action.error = message;
			else loadFailed = message;
			return;
		}
		invites = append && invites ? [...invites, ...data.items] : data.items;
		pageToken = data.next_page_token ?? null;
		// The list is the only thing that knows an invitation has since been
		// accepted or revoked, so this is where a stale link leaves the panel.
		issuedInvites.prune(invites);
	}

	$effect(() => {
		void load();
	});

	type Recipient = {
		email: string;
		role: IssuedInvite['role'];
		purpose: 'invite' | 'account_recovery';
	};
	const asRecipient = ({ email, role, purpose }: Invite) => ({ email, role, purpose }) as Recipient;

	/** Mint a link, which needs recent MFA (§4.9), and hand it to the shared panel.
	 *  Returns the refusal, or null on success. */
	async function mint(
		{ email: address, role, purpose }: Recipient,
		limited: string,
		fallback: string,
		request: () => Promise<{
			data?: components['schemas']['InviteIssued'];
			error?: unknown;
			response: Response;
		}>
	): Promise<unknown> {
		action.error = null;
		action.busy = true;
		const { data, error: err, response } = await withRecentMfa(request);
		action.busy = false;
		if (err || !data) {
			action.error = rateLimitMessage(response, limited) ?? problemMessage(err, fallback);
			return err ?? {};
		}
		issuedInvites.add({
			id: data.id,
			email: address,
			role,
			url: data.invite_url,
			expiresAt: data.expires_at,
			issuedAt: Date.now(),
			delivery: data.delivery,
			purpose
		});
		return null;
	}

	async function create(to: Recipient) {
		const refused = await mint(to, m.admin_invites_limited(), m.admin_invites_create_failed(), () =>
			api.POST('/api/v1/admin/invites', { body: to })
		);
		if (refused) return;
		email = '';
		await load();
	}

	async function issueNewLink(invite: Invite) {
		const refused = await mint(
			asRecipient(invite),
			m.admin_invites_limited_link(),
			m.admin_invites_new_link_failed(),
			() =>
				api.POST('/api/v1/admin/invites/{invite_id}/resend', {
					params: { path: { invite_id: invite.id } }
				})
		);
		// A row past the lifetime cap can never be rotated, so its action has to
		// change or the administrator retries forever. Read from `context`: the
		// lifetime settings are not exposed by any endpoint.
		const state = (refused as { context?: { state?: unknown } } | null)?.context?.state;
		if (typeof state === 'string')
			beyondExtension[invite.id] = state === 'expired_beyond_extension';
		await load();
	}

	/** Rows the server has refused to extend. Not derivable from the row itself,
	 *  so it is remembered from the 409 that said so. */
	let beyondExtension = $state<Record<string, boolean>>({});

	// One row per ADDRESS: the live invite if there is one, else the most recent
	// attempt. The server already guarantees at most one live invite per address
	// (`ux_auth_invite_pending`), so "the current one" is well defined — this is
	// presenting that fact, not inventing it.
	const current = $derived.by(() => {
		const byEmail: Record<string, Invite> = {};
		for (const invite of invites ?? []) {
			const held = byEmail[invite.email];
			// `created_at`, not `expires_at`: change the TTL and an old invite with a
			// long life would outrank the one that replaced it.
			if (!held || isLive(invite) || (!isLive(held) && invite.created_at > held.created_at)) {
				byEmail[invite.email] = invite;
			}
		}
		return Object.values(byEmail);
	});
	const visible = $derived(showHistory ? (invites ?? []) : current);
	const superseded = $derived((invites?.length ?? 0) - current.length);
</script>

<section class="space-y-4">
	<h2 class="text-lg font-medium">{m.admin_invitations()}</h2>

	{#if action.error}
		<InlineMessage variant="error" title={action.error} />
	{/if}

	<IssuedInviteLinks />

	<form
		class="flex flex-wrap items-end gap-3"
		onsubmit={(event) => {
			event.preventDefault();
			void create({ email, role, purpose: 'invite' });
		}}
	>
		<div class="space-y-2">
			<Label for="invite-email">{m.admin_email()}</Label>
			<Input id="invite-email" type="email" bind:value={email} required />
		</div>
		<SelectField
			label={m.admin_role()}
			bind:value={role}
			class="w-40"
			options={(['member', 'admin'] as const).map((value) => ({ value, label: ROLES[value]() }))}
		/>
		<Button type="submit" disabled={action.busy}>{m.admin_invites_create()}</Button>
	</form>

	<QueryState
		loading={!invites}
		loadingMessage={m.admin_invites_loading()}
		failed={loadFailed}
		onretry={() => void load()}
		empty={invites?.length === 0}
	>
		{#snippet emptyState()}
			<p class="text-muted-foreground rounded-lg border border-dashed p-6 text-center text-sm">
				{m.admin_invites_none()}
			</p>
		{/snippet}
		<div class="flex flex-wrap items-center gap-2 text-xs">
			{#if superseded > 0}
				<label class="text-muted-foreground flex items-center gap-2">
					<Checkbox bind:checked={showHistory} />
					{superseded === 1
						? m.admin_invites_superseded_one({ count: superseded })
						: m.admin_invites_superseded_many({ count: superseded })}
				</label>
			{/if}
			<span class="text-muted-foreground ms-auto">
				{m.admin_shown({ count: visible.length })}
			</span>
		</div>
		<div class="overflow-x-auto rounded-lg border">
			<table class="w-full text-sm" aria-label={m.admin_invitations()}>
				<thead class="bg-muted/50 text-muted-foreground border-b">
					<tr>
						{#each [m.admin_email(), m.admin_role(), m.admin_state(), m.admin_invites_delivery(), m.admin_invites_expires()] as column, index (index)}
							<th scope="col" class="px-2.5 py-2 text-left text-2xs font-medium whitespace-nowrap">
								{column}
							</th>
						{/each}
						<th scope="col" class="px-2.5 py-2 text-right text-2xs font-medium">
							{m.admin_actions()}
						</th>
					</tr>
				</thead>
				<tbody>
					{#each visible as invite (invite.id)}
						{const state = $derived(inviteState(invite))}
						{const delivery = $derived(DELIVERY[deliveryState(invite)])}
						{const StateIcon = $derived(STATE_ICONS[state])}
						{const DeliveryIcon = $derived(DELIVERY_ICONS[delivery.variant])}
						{const deleted = $derived(isDeletedAccount(invite))}
						{const capped = $derived(beyondExtension[invite.id] === true)}
						<tr class="hover:bg-accent border-t transition-colors">
							<td class={['px-2.5 py-2', deleted && 'text-muted-foreground']}>
								{emailLabel(invite)}
							</td>
							<td class="px-2.5 py-2">{ROLES[invite.role as keyof typeof ROLES]()}</td>
							<td class="px-2.5 py-2">
								<!-- Icon as well as colour: colour alone fails WCAG 1.4.1, and
								     this column is what decides whether anybody acts. -->
								<Badge variant={STATES[state].variant}>
									<StateIcon aria-hidden="true" />
									{STATES[state].label()}
								</Badge>
							</td>
							<td class="px-2.5 py-2">
								<Badge variant={delivery.variant} title={delivery.hint()}>
									<DeliveryIcon aria-hidden="true" />
									{delivery.label()}
								</Badge>
							</td>
							<td class="text-muted-foreground px-2.5 py-2">
								{formatDateTime(invite.expires_at)}
							</td>
							<td class="px-2.5 py-2">
								<div class="flex justify-end gap-1">
									<!-- Every branch is the SAME width, or Revoke would stand at a
									     different place in every row. -->
									{#if deleted}
										<!-- The address is a deletion sentinel, not a typo: no
										     retype can fix it, and posting it back would fail
										     validation with a message about email format. -->
										<span class="text-muted-foreground inline-flex min-w-32 justify-center text-xs">
											{m.admin_invites_no_actions()}
										</span>
									{:else if isLive(invite) && !capped}
										<Button
											variant="outline"
											size="sm"
											class="min-w-32"
											disabled={action.busy}
											title={m.admin_invites_new_link_hint()}
											onclick={() => issueNewLink(invite)}
										>
											{m.admin_invites_new_link()}
										</Button>
									{:else}
										<!-- Revoked, accepted, or too old to extend. Carries the row's
										     own role AND purpose. -->
										<Button
											variant="outline"
											size="sm"
											class="min-w-32"
											disabled={action.busy}
											onclick={() => create(asRecipient(invite))}
										>
											{m.admin_invites_again()}
										</Button>
									{/if}
									<Button
										variant="ghost"
										size="sm"
										class="text-muted-foreground hover:text-destructive w-20"
										disabled={action.busy || !isLive(invite) || deleted}
										onclick={() => action.ask(revocation(invite, load))}
									>
										{m.tokens_revoke()}
									</Button>
								</div>
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
		{#if pageToken}
			<Button variant="outline" size="sm" onclick={() => load(true)}>{m.admin_load_more()}</Button>
		{/if}
	</QueryState>
</section>

<ConfirmedActionDialog {action} />
