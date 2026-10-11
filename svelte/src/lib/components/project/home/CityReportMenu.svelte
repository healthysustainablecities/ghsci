<script lang="ts">
	// The project's report, one PDF per language, from the city summary: the same
	// published files the Analysis Download tool lists. Download only — making or
	// updating the report is a run, and runs start from Analysis. The viewer's
	// own language comes first.
	import { FileText } from '@lucide/svelte';
	import type { WorkspaceReports } from '#lib/api/workspace.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { matchBrowserLanguage } from '#lib/i18n/locale.js';
	import * as m from '#lib/paraglide/messages.js';
	import { getLocale } from '#lib/paraglide/runtime.js';
	import { languageName } from '#lib/utils.js';

	let { reports }: { reports: WorkspaceReports } = $props();

	const items = $derived.by(() => {
		const all = reports.items ?? [];
		const mine = matchBrowserLanguage(
			[getLocale()],
			all.map((report) => report.language)
		);
		return [
			...all.filter((report) => report.language === mine),
			...all.filter((report) => report.language !== mine)
		];
	});

	function download(href: string): void {
		const link = document.createElement('a');
		link.href = href;
		link.download = '';
		link.click();
	}
</script>

<DropdownMenu.Root>
	<DropdownMenu.Trigger variant="outline" size="sm">
		<FileText />
		{m.report_menu()}
	</DropdownMenu.Trigger>
	<DropdownMenu.Content
		align="end"
		sideOffset={6}
		class="bg-popover text-popover-foreground z-50 min-w-[14rem] rounded-lg border p-1 shadow-md outline-none"
	>
		{#if reports.status !== 'available'}
			<p class="text-muted-foreground max-w-[16rem] px-2 py-1.5 text-xs">
				{m.report_menu_stale()}
			</p>
			<DropdownMenu.Separator />
		{/if}
		{#each items as report (report.report_id)}
			<DropdownMenu.Item
				onSelect={() => download(report.download_url)}
				class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
			>
				<span class="flex-1">{languageName(report.language)}</span>
				<span class="text-muted-foreground text-xs">PDF</span>
			</DropdownMenu.Item>
		{/each}
	</DropdownMenu.Content>
</DropdownMenu.Root>
