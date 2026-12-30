<script lang="ts">
	import { Eye, EyeOff, Mail, Trash2, X } from '@lucide/svelte';
	import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
	import { DELIVERY, mailtoInvite, revocation } from '#lib/admin/inviteTable.js';
	import { formatDateTime } from '#lib/utils.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import ConfirmedActionDialog from '#lib/components/ui/confirm-dialog/ConfirmedActionDialog.svelte';
	import { ConfirmedAction } from '#lib/components/ui/confirm-dialog/confirmedAction.svelte.js';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// The one place an issued invitation link is shown, rendered at the top of
	// BOTH admin panels off one store.

	const action = new ConfirmedAction();
	let revealed = $state<Record<string, boolean>>({});
	let node = $state<HTMLElement | null>(null);

	// A link minted from the bottom of a long access-request queue is otherwise
	// issued off-screen. `block: 'nearest'` scrolls the minimum, and the default
	// instant behaviour sidesteps the reduced-motion rules in app.css entirely.
	let seen = 0;
	$effect(() => {
		const count = issuedInvites.list.length;
		if (count > seen) node?.scrollIntoView({ block: 'nearest' });
		seen = count;
	});

	// Time is not reactive, so the one-hour lifetime needs something to notice it
	// passing — otherwise a link stays on an unattended screen until somebody
	// interacts. A minute's granularity on an hour-long window is plenty.
	//
	// No timer for an empty list. The gate is a BOOLEAN, not `list.length`, which
	// would restart the sixty seconds on every add and dismiss.
	const hasLinks = $derived(issuedInvites.list.length > 0);
	$effect(() => {
		if (!hasLinks) return;
		const timer = setInterval(() => issuedInvites.prune(), 60_000);
		return () => clearInterval(timer);
	});

	// A second administrator arriving in this page session must not inherit the
	// first one's credentials. Logout clears explicitly; this covers a re-login
	// that never reloaded.
	$effect(() => {
		issuedInvites.forIdentity(authStore.user?.id);
	});

	/** The token, hidden. Masking is not decoration: this panel is open on a
	 *  screen that gets shared and screenshotted, and the token in a fragment is
	 *  a complete credential to anyone who can read it.
	 *
	 *  No "marker missing" branch: the server always writes it, and a guard
	 *  returning the URL untouched would fail OPEN on a credential. */
	function masked(url: string): string {
		const marker = '#token=';
		const keep = url.indexOf(marker) + marker.length + 4;
		return `${url.slice(0, keep)}••••••••`;
	}
</script>

{#if issuedInvites.list.length}
	<div bind:this={node}>
		<Card class="p-4" aria-labelledby="issued-links-heading">
			<div class="space-y-1">
				<h3 id="issued-links-heading" class="text-sm font-medium">{m.admin_links_title()}</h3>
				<p class="text-muted-foreground text-xs">
					{m.admin_links_intro({ action: m.admin_invites_new_link() })}
				</p>
			</div>

			{#if action.error}
				<InlineMessage variant="error" title={action.error} />
			{/if}

			<ul class="divide-y">
				{#each issuedInvites.list as entry (entry.id)}
					{const delivery = $derived(DELIVERY[entry.delivery])}
					<li class="space-y-1.5 py-2 first:pt-0 last:pb-0">
						<div class="flex flex-wrap items-center gap-2 text-sm">
							<span class="font-medium">{entry.email}</span>
							<Badge>
								{entry.role === 'admin' ? m.admin_role_admin() : m.account_role_member()}
							</Badge>
							<Badge variant={delivery.variant}>{delivery.label()}</Badge>
							<span class="text-muted-foreground text-xs">
								{m.admin_links_expires({ date: formatDateTime(entry.expiresAt) })}
							</span>
						</div>

						<div class="flex flex-wrap items-center gap-2">
							<code class="min-w-0 flex-1 truncate text-xs">
								{revealed[entry.id] ? entry.url : masked(entry.url)}
							</code>
							<Button
								variant="ghost"
								size="icon-sm"
								class="text-muted-foreground"
								aria-label={revealed[entry.id] ? m.admin_links_hide() : m.admin_links_reveal()}
								onclick={() => (revealed[entry.id] = !revealed[entry.id])}
							>
								{#if revealed[entry.id]}
									<EyeOff aria-hidden="true" />
								{:else}
									<Eye aria-hidden="true" />
								{/if}
							</Button>
							<!-- Reads the store, not the page, so copying never reveals. -->
							<CopyButton text={() => entry.url}>{m.admin_links_copy()}</CopyButton>
							<!-- An explicit button, never a scripted window.open: popup
						     blockers eat the latter, and this doubles as the preview —
						     what the administrator sees is exactly what goes out, and
						     the token never makes a second trip over the wire.

						     `target="_blank"` is load-bearing rather than a nicety. A
						     `mailto:` usually hands off to an external client without
						     touching the page, but not always: with a webmail handler
						     registered, or none at all, the browser navigates THIS tab.
						     This list is memory-only by design, so that navigation
						     discards every issued link on screen — including the ones
						     not yet passed on, which cannot be shown again. -->
							<Button
								variant="outline"
								size="sm"
								href={mailtoInvite(entry, entry.url)}
								target="_blank"
								data-icon="inline-start"
							>
								<Mail aria-hidden="true" />
								{m.admin_links_mail()}
							</Button>
							<Button
								variant="ghost"
								size="sm"
								class="text-muted-foreground"
								onclick={() => issuedInvites.dismiss(entry.id)}
							>
								<X aria-hidden="true" />
								{m.message_dismiss()}
							</Button>
							<Button
								variant="ghost"
								size="sm"
								class="text-muted-foreground hover:text-destructive"
								disabled={action.busy}
								onclick={() => action.ask(revocation(entry, () => issuedInvites.dismiss(entry.id)))}
							>
								<Trash2 aria-hidden="true" />
								{m.admin_links_revoke()}
							</Button>
						</div>

						<p class="text-muted-foreground text-xs">{delivery.hint()}</p>
					</li>
				{/each}
			</ul>
		</Card>
	</div>
{/if}

<ConfirmedActionDialog {action} />
