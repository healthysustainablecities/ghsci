<script lang="ts">
	// Administration shell. Sections are TABS across the top, not a left rail —
	// deliberately diverging from project Settings (`settings/+layout.svelte`):
	// a sidebar would take its width from the widest table in the app.
	import type { Snippet } from 'svelte';
	import { page } from '$app/state';
	import { adminHref, adminSections, isAdminSectionActive } from '#lib/admin/sections.js';
	import RecentMfaDialog from '#lib/components/admin/RecentMfaDialog.svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { cn } from '#lib/utils.js';

	let { children }: { children: Snippet } = $props();
</script>

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-10">
	<div>
		<h1 class="text-muted-foreground mb-3 text-xs font-semibold tracking-wide uppercase">
			{m.account_administration()}
		</h1>
		<!-- `overflow-x-auto`: a tab row that wraps moves the content under it. -->
		<nav class="overflow-x-auto border-b" aria-label={m.admin_sections_label()}>
			<ul class="-mb-px flex items-center gap-1">
				{#each adminSections as section (section.slug)}
					{const href = $derived(adminHref(section.slug))}
					{const active = $derived(isAdminSectionActive(section, page.url.pathname))}
					<li>
						<a
							{href}
							aria-current={active ? 'page' : undefined}
							class={cn(
								'block border-b-2 px-3 pt-2 pb-2.5 text-sm whitespace-nowrap transition-colors',
								active
									? 'border-foreground text-foreground font-medium'
									: 'text-muted-foreground hover:text-foreground border-transparent'
							)}
						>
							{section.label()}
						</a>
					</li>
				{/each}
			</ul>
		</nav>
	</div>

	<div class="min-w-0">
		{#if !authStore.isAdmin}
			<InlineMessage variant="error" title={m.admin_required()} />
		{:else}
			{@render children()}
		{/if}
	</div>
</div>

<!-- Once, for the whole console. The recent-MFA window is a property of the
	 session, not of whichever panel happened to hit the refusal. -->
<RecentMfaDialog />
