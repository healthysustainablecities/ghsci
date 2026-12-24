<script lang="ts">
	// Preferences has a project's Settings frame. The way out is the open project's
	// Overview, or the projects when none is open.
	import { PREFERENCE_GROUPS } from '#lib/components/preferences/registry.js';
	import SectionShell from '#lib/components/settings/SectionShell.svelte';
	import { projectPath } from '#lib/nav/paths.js';
	import * as m from '#lib/paraglide/messages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();
</script>

<SectionShell
	title={m.preferences_title()}
	back={projectStore.id
		? { href: projectPath(projectStore.id), label: m.settings_breadcrumb_overview() }
		: { href: '/?projects', label: m.preferences_breadcrumb_projects() }}
	sections={PREFERENCE_GROUPS.filter((group) => !group.hidden).map(({ id, label }) => ({
		href: `/preferences/${id}`,
		label
	}))}
	listLabel={m.preferences_sections()}
	{children}
/>
