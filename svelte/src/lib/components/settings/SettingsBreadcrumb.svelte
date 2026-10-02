<script lang="ts">
	// The way OUT of settings, at the top where every back affordance lives — a
	// breadcrumb, an OS back button, a page header. It used to sit in the footer
	// beside the forward action, which put the two directions in one strip and
	// buried the only exit under a page of form: 316px of scrolling on Region,
	// 1314px on Indicators.
	//
	// PURE — props in, one link out.
	import { ChevronRight } from '@lucide/svelte';
	import { projectPath } from '#lib/nav/paths.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		projectId,
		sectionLabel = ''
	}: {
		projectId: string;
		/** The section being edited, as the trailing crumb. Empty on a settings
		 *  route with no matching section, where the trail is just the project. */
		sectionLabel?: string;
	} = $props();
</script>

<nav aria-label={m.settings_breadcrumb_label()} class="flex h-11 items-center gap-1.5 text-sm">
	<a
		href={projectPath(projectId)}
		data-testid="settings-breadcrumb-back"
		class="text-muted-foreground hover:text-foreground transition-colors"
	>
		{m.settings_breadcrumb_overview()}
	</a>
	<ChevronRight class="text-muted-foreground/60 size-3.5 shrink-0" aria-hidden="true" />
	<span class="text-muted-foreground">{m.settings_breadcrumb_settings()}</span>
	{#if sectionLabel}
		<ChevronRight class="text-muted-foreground/60 size-3.5 shrink-0" aria-hidden="true" />
		<!-- The current page is the last crumb and is NOT a link: aria-current marks
			 it, and a link to where you already stand is a dead control. -->
		<span class="text-foreground font-medium" aria-current="page">{sectionLabel}</span>
	{/if}
</nav>
