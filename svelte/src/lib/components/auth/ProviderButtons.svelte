<script lang="ts">
	// Provider sign-in as plain LINKS (21_MULTI_USER.md §4.4). A top-level
	// navigation is governed by no shipping CSP directive, while a form POST
	// would be blocked — Chrome and Firefox both apply `form-action` to the
	// redirect chain — and a provider JS SDK would need script-src/frame-src
	// edits plus third-party JavaScript in a map application.
	//
	// Only fully configured providers are listed; the server treats a
	// half-configured one as absent, so a button that cannot work is never
	// rendered. Icons are inline SVG — no brand SDKs, no web fonts.
	import { onMount } from 'svelte';
	import { api } from '#lib/api/client.js';

	// `divider` is the "or ..." rule between these buttons and the form beside
	// them: below when the buttons lead (login), above when they follow (invite).
	let { next = '/', divider }: { next?: string; divider?: { label: string; above?: boolean } } =
		$props();

	let providers = $state<string[]>([]);

	onMount(async () => {
		const { data } = await api.GET('/api/v1/auth/providers');
		if (data) providers = data.providers;
	});

	const LABELS: Record<string, string> = { google: 'Google', github: 'GitHub' };

	function startUrl(provider: string): string {
		return `/api/v1/auth/oauth/${provider}/start?next=${encodeURIComponent(next)}`;
	}
</script>

{#snippet rule(label: string)}
	<div class="flex items-center gap-3">
		<span class="bg-border h-px flex-1"></span>
		<span class="text-muted-foreground text-xs">{label}</span>
		<span class="bg-border h-px flex-1"></span>
	</div>
{/snippet}

{#if providers.length}
	<div class="space-y-3">
		{#if divider?.above}{@render rule(divider.label)}{/if}
		<div class="grid gap-2">
			{#each providers as provider (provider)}
				<!-- A link, never a form: see the note above. -->
				<a
					href={startUrl(provider)}
					data-testid={`oauth-${provider}`}
					class="border-input hover:bg-accent inline-flex h-9 w-full items-center justify-center gap-2 rounded-md border text-sm font-medium"
				>
					{#if provider === 'google'}
						<svg class="size-4" viewBox="0 0 24 24" aria-hidden="true">
							<path
								fill="currentColor"
								d="M12 11v2.8h6.6c-.3 1.7-2 5-6.6 5-4 0-7.2-3.3-7.2-7.3S8 4.2 12 4.2c2.3 0 3.8.9 4.6 1.7l2-2C17.3 2.6 14.9 1.6 12 1.6 6.6 1.6 2.2 6 2.2 11.5S6.6 21.4 12 21.4c5.7 0 9.5-4 9.5-9.6 0-.6-.1-1.1-.2-1.6H12z"
							/>
						</svg>
					{:else}
						<svg class="size-4" viewBox="0 0 24 24" aria-hidden="true">
							<path
								fill="currentColor"
								d="M12 2C6.5 2 2 6.6 2 12.2c0 4.5 2.9 8.3 6.8 9.7.5.1.7-.2.7-.5v-1.7c-2.8.6-3.4-1.4-3.4-1.4-.4-1.2-1.1-1.5-1.1-1.5-.9-.6.1-.6.1-.6 1 .1 1.5 1 1.5 1 .9 1.6 2.4 1.1 3 .9.1-.7.4-1.1.6-1.4-2.2-.3-4.6-1.1-4.6-5 0-1.1.4-2 1-2.8-.1-.3-.4-1.3.1-2.6 0 0 .8-.3 2.7 1a9.3 9.3 0 0 1 5 0c1.9-1.3 2.7-1 2.7-1 .5 1.3.2 2.3.1 2.6.6.8 1 1.7 1 2.8 0 3.9-2.3 4.7-4.6 5 .4.3.7.9.7 1.9v2.8c0 .3.2.6.7.5A10.2 10.2 0 0 0 22 12.2C22 6.6 17.5 2 12 2z"
							/>
						</svg>
					{/if}
					<span>{LABELS[provider] ?? provider}</span>
				</a>
			{/each}
		</div>
		<p class="text-muted-foreground text-center text-xs">
			Use the email address your invitation was sent to.
		</p>
		{#if divider && !divider.above}{@render rule(divider.label)}{/if}
	</div>
{/if}
