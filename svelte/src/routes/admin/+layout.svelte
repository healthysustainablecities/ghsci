<script lang="ts">
	// Administration shell. Same sidebar-and-sections shape as project Settings
	// (`settings/+layout.svelte`) so the two consoles read as one app rather than
	// two, and an administrator does not learn a second layout to do a second job.
	import type { Snippet } from 'svelte';
	import { page } from '$app/state';
	import { adminHref, adminSections, isAdminSectionActive } from '$lib/admin/sections';
	import RecentMfaDialog from '$lib/components/admin/RecentMfaDialog.svelte';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { authStore } from '$lib/stores/auth.svelte';
	import { cn } from '$lib/utils';

	let { children }: { children: Snippet } = $props();
</script>

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-10 lg:flex-row lg:gap-8">
	<nav class="w-full shrink-0 lg:w-52" aria-label="Administration sections">
		<h1 class="text-muted-foreground mb-3 text-xs font-semibold tracking-wide uppercase">
			Administration
		</h1>
		<ul class="space-y-1">
			{#each adminSections as section (section.slug)}
				{@const href = adminHref(section.slug)}
				{@const active = isAdminSectionActive(section, page.url.pathname)}
				<li>
					<a
						{href}
						aria-current={active ? 'page' : undefined}
						class={cn(
							'block rounded-md px-3 py-2 text-sm transition-colors',
							active
								? 'bg-primary text-primary-foreground font-medium'
								: 'text-muted-foreground hover:bg-muted hover:text-foreground'
						)}
					>
						{section.label}
					</a>
				</li>
			{/each}
		</ul>
	</nav>

	<div class="min-w-0 flex-1">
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
