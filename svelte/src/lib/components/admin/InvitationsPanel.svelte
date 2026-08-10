<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { InlineMessage } from '$lib/components/ui/inline-message';

	// Create, revoke, reissue.
	//
	// Reissue is explicitly REVOKE-AND-CREATE, not an edit: the token is the
	// credential, and a new one must invalidate the old. Doing it as two visible
	// steps is also what makes it obvious that the previous link stops working.

	type Invite = {
		id: string;
		email: string;
		role: string;
		purpose: string;
		expires_at: string;
		accepted_at: string | null;
		revoked_at: string | null;
	};

	let invites = $state<Invite[]>([]);
	let email = $state('');
	let role = $state<'member' | 'admin'>('member');
	let created = $state<{ url: string; delivery: string } | null>(null);
	let error = $state<string | null>(null);
	let busy = $state(false);

	async function load() {
		const { data, error: err } = await api.GET('/api/v1/admin/invites');
		if (err) {
			error = problemMessage(err, 'Could not load invitations.');
			return;
		}
		invites = (data ?? []) as Invite[];
	}

	$effect(() => {
		void load();
	});

	async function create(target = email, targetRole = role) {
		error = null;
		created = null;
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/admin/invites', {
			body: { email: target, role: targetRole, purpose: 'invite' } as never
		});
		busy = false;
		if (err || !data) {
			error = problemMessage(err, 'Could not create that invitation.');
			return;
		}
		// `invite_url` comes back whatever delivery did — including `failed`,
		// where the invite exists and only the email did not arrive.
		created = { url: data.invite_url, delivery: data.delivery };
		email = '';
		await load();
	}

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

	async function reissue(invite: Invite) {
		// Revoke first: two live invites for one address is a second usable
		// credential, and the pending-invite index would refuse the create anyway.
		await revoke(invite);
		await create(invite.email, invite.role as 'member' | 'admin');
	}

	async function copy(url: string) {
		await navigator.clipboard.writeText(url);
		toast.success('Invite link copied');
	}

	// NOT `state`: that name shadows the `$state` rune, and every `$state(...)`
	// in this file silently becomes a store subscription instead — the whole
	// panel stops re-rendering. svelte-check catches it; the name avoids it.
	function inviteState(invite: Invite): string {
		if (invite.accepted_at) return 'Accepted';
		if (invite.revoked_at) return 'Revoked';
		return new Date(invite.expires_at) < new Date() ? 'Expired' : 'Pending';
	}
</script>

<section class="space-y-4">
	<h2 class="text-lg font-medium">Invitations</h2>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#if created}
		<div class="space-y-2 rounded-md border p-3">
			<div class="flex items-center gap-2">
				<code class="flex-1 truncate text-xs">{created.url}</code>
				<Button variant="outline" size="sm" onclick={() => copy(created!.url)}>Copy</Button>
			</div>
			<p class="text-muted-foreground text-xs">
				{#if created.delivery === 'sent'}
					Emailed. This link is shown only once — copy it if you also want to send it yourself.
				{:else if created.delivery === 'failed'}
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
		<div class="space-y-2">
			<Label for="invite-role">Role</Label>
			<select
				id="invite-role"
				bind:value={role}
				class="border-input bg-background h-9 rounded-md border px-3 text-sm"
			>
				<option value="member">Member</option>
				<option value="admin">Administrator</option>
			</select>
		</div>
		<Button type="submit" disabled={busy}>Create invite</Button>
	</form>

	{#if invites.length}
		<div class="overflow-x-auto rounded-md border">
			<table class="w-full text-sm">
				<thead class="bg-muted text-muted-foreground">
					<tr>
						<th class="px-3 py-2 text-left font-medium">Email</th>
						<th class="px-3 py-2 text-left font-medium">Role</th>
						<th class="px-3 py-2 text-left font-medium">State</th>
						<th class="px-3 py-2 text-left font-medium">Expires</th>
						<th class="px-3 py-2 text-right font-medium">Actions</th>
					</tr>
				</thead>
				<tbody>
					{#each invites as invite (invite.id)}
						{@const live = !invite.accepted_at && !invite.revoked_at}
						<tr class="border-t">
							<td class="px-3 py-2">{invite.email}</td>
							<td class="px-3 py-2 capitalize">{invite.role}</td>
							<td class="px-3 py-2">{inviteState(invite)}</td>
							<td class="text-muted-foreground px-3 py-2">
								{new Date(invite.expires_at).toLocaleDateString()}
							</td>
							<td class="px-3 py-2">
								<div class="flex justify-end gap-1">
									<Button
										variant="outline"
										size="sm"
										disabled={busy || invite.accepted_at !== null}
										onclick={() => reissue(invite)}
									>
										Reissue
									</Button>
									<Button
										variant="ghost"
										size="sm"
										class="text-muted-foreground hover:text-destructive"
										disabled={busy || !live}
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
	{/if}
</section>
