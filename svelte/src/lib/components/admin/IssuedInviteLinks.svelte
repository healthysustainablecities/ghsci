<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { Eye, EyeOff, Mail, Trash2, X } from '@lucide/svelte';
	import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
	import {
		DELIVERY_VARIANTS,
		OUTCOME_HINT,
		OUTCOME_LABEL,
		mailtoInvite,
		revokeInvite
	} from '#lib/admin/inviteTable.js';
	import { formatDateTime } from '#lib/utils.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';

	// The one place an issued invitation link is shown, rendered at the top of
	// BOTH admin panels off one store. Before this, the two panels disagreed
	// about what had just happened: one showed a naked URL belonging to nobody
	// visible, the other copied it to the clipboard unasked and said so in a
	// toast that then vanished.

	let error = $state<string | null>(null);
	let revealed = $state<Record<string, boolean>>({});
	let busy = $state<string | null>(null);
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
	// Gated on there being anything to expire, so with an empty list there is no
	// timer at all and this can never be a stray interval keeping a page — or a
	// test runner — alive.
	//
	// The gate is a BOOLEAN, not `list.length`: reading the length would re-run
	// the effect on every add and dismiss, tearing the interval down and
	// restarting its sixty seconds each time. This way it re-runs only when the
	// list crosses between empty and not.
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
	 *  No "marker missing" branch. Every invite URL is built by one server
	 *  f-string (`{prefix}/invite#token={raw}`), so the marker is structurally
	 *  always there — and a guard returning the URL untouched would fail OPEN on
	 *  a credential. Without one, a hypothetical missing marker yields
	 *  `indexOf` of -1 and simply masks from an arbitrary earlier offset, which
	 *  is the direction to fail in. */
	function masked(url: string): string {
		const marker = '#token=';
		const keep = url.indexOf(marker) + marker.length + 4;
		return `${url.slice(0, keep)}••••••••`;
	}

	async function copy(entry: { email: string; url: string }) {
		// Reads the store, not the DOM, so copying never requires revealing.
		await navigator.clipboard?.writeText(entry.url);
		toast.success(`Invitation link for ${entry.email} copied.`);
	}

	async function revoke(id: string) {
		error = null;
		busy = id;
		error = await revokeInvite(id);
		busy = null;
		if (!error) issuedInvites.dismiss(id);
	}
</script>

{#if issuedInvites.list.length}
	<section
		bind:this={node}
		class="space-y-3 rounded-md border p-3"
		aria-labelledby="issued-links-heading"
	>
		<div class="space-y-1">
			<h3 id="issued-links-heading" class="text-sm font-medium">Invitation links</h3>
			<p class="text-muted-foreground text-xs">
				Shown once — the server keeps only a hash and cannot show them again. They leave this list
				after an hour or on reload; <span class="whitespace-nowrap">Issue new link</span> replaces one
				that is lost.
			</p>
		</div>

		{#if error}
			<InlineMessage variant="error" title={error} />
		{/if}

		<ul class="divide-y">
			{#each issuedInvites.list as entry (entry.id)}
				{@const label = OUTCOME_LABEL[entry.delivery]}
				<li class="space-y-1.5 py-2 first:pt-0 last:pb-0">
					<div class="flex flex-wrap items-center gap-2 text-sm">
						<span class="font-medium">{entry.email}</span>
						<Badge variant="outline" class="capitalize">{entry.role}</Badge>
						<Badge variant={DELIVERY_VARIANTS[label] ?? 'outline'}>{label}</Badge>
						<span class="text-muted-foreground text-xs">
							Expires {formatDateTime(entry.expiresAt)}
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
							aria-label={revealed[entry.id] ? 'Hide the token' : 'Reveal the token'}
							onclick={() => (revealed[entry.id] = !revealed[entry.id])}
						>
							{#if revealed[entry.id]}
								<EyeOff aria-hidden="true" />
							{:else}
								<Eye aria-hidden="true" />
							{/if}
						</Button>
						<Button variant="outline" size="sm" onclick={() => copy(entry)}>
							Copy invitation link
						</Button>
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
							Open prepared email
						</Button>
						<Button
							variant="ghost"
							size="sm"
							class="text-muted-foreground"
							onclick={() => issuedInvites.dismiss(entry.id)}
						>
							<X aria-hidden="true" />
							Dismiss
						</Button>
						<Button
							variant="ghost"
							size="sm"
							class="text-muted-foreground hover:text-destructive"
							disabled={busy === entry.id}
							onclick={() => revoke(entry.id)}
						>
							<Trash2 aria-hidden="true" />
							Dismiss and revoke
						</Button>
					</div>

					<p class="text-muted-foreground text-xs">{OUTCOME_HINT[entry.delivery]}</p>
				</li>
			{/each}
		</ul>
	</section>
{/if}
