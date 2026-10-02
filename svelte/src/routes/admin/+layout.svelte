<script lang="ts">
	// Administration shell. Sections are TABS across the top, not a left rail —
	// deliberately diverging from project Settings (`settings/+layout.svelte`),
	// which keeps its sidebar.
	//
	// Settings has a dozen sections and pages of forms: a vertical list is the
	// right shape, and it costs a narrow page nothing. Administration has a few
	// sections and one very wide table, and a 208px column plus its 32px gap was
	// 240px taken from the widest thing in the app to list a handful of links. Tabs
	// spend a row of vertical space, which the table has, instead of a column of
	// horizontal space, which it does not.
	import type { Snippet } from 'svelte';
	import { page } from '$app/state';
	import { adminHref, adminSections, isAdminSectionActive } from '#lib/admin/sections.js';
	import RecentMfaDialog from '#lib/components/admin/RecentMfaDialog.svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { cn } from '#lib/utils.js';

	let { children }: { children: Snippet } = $props();
</script>

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-10">
	<div>
		<h1 class="text-muted-foreground mb-3 text-xs font-semibold tracking-wide uppercase">
			Administration
		</h1>
		<!-- `overflow-x-auto` so the tabs never wrap to a second row on a narrow
			 window: a wrapped tab row moves the content under it, which is the
			 vertical-space argument for tabs running backwards. -->
		<nav class="overflow-x-auto border-b" aria-label="Administration sections">
			<ul class="-mb-px flex items-center gap-1">
				{#each adminSections as section (section.slug)}
					{@const href = adminHref(section.slug)}
					{@const active = isAdminSectionActive(section, page.url.pathname)}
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
							{section.label}
						</a>
					</li>
				{/each}
			</ul>
		</nav>
	</div>

	<div class="min-w-0">
		{#if !authStore.isAdmin}
			<InlineMessage variant="error" title="Administrator access required." />
		{:else}
			{@render children()}
		{/if}
	</div>
</div>

<!-- Once, for the whole console. The recent-MFA window is a property of the
	 session, not of whichever panel happened to hit the refusal. -->
<RecentMfaDialog />
