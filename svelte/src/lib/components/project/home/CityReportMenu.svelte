<script lang="ts">
	// The project's report, one PDF per language, from the city profile: the same
	// published files the Analysis Download tool lists, to view in the browser's
	// own PDF viewer (a new tab) or to save. Making or updating the report is a
	// run, and runs start from Analysis. The viewer's own language comes first.
	import { FileText } from '@lucide/svelte';
	import type { WorkspaceReports } from '#lib/api/workspace.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { matchBrowserLanguage } from '#lib/i18n/locale.js';
	import * as m from '#lib/paraglide/messages.js';
	import { getLocale } from '#lib/paraglide/runtime.js';
	import { languageName } from '#lib/utils.js';

	let {
		reports,
		short = false
	}: {
		reports: WorkspaceReports;
		/** One word on the button, where room is short. */
		short?: boolean;
	} = $props();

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

	function open(href: string, view: boolean): void {
		const link = document.createElement('a');
		link.href = href;
		if (view) {
			link.target = '_blank';
			link.rel = 'noopener';
		} else link.download = '';
		link.click();
	}
</script>

<DropdownMenu.Root>
	<DropdownMenu.Trigger
		variant="outline"
		size="sm"
		aria-label={short ? m.report_menu() : undefined}
	>
		<FileText />
		{short ? m.card_report_short() : m.report_menu()}
	</DropdownMenu.Trigger>
	<DropdownMenu.Content
		align="end"
		sideOffset={6}
		class="bg-popover text-popover-foreground z-50 min-w-[14rem] rounded-lg border p-1 shadow-md outline-hidden"
	>
		{#if reports.status !== 'available'}
			<p class="text-muted-foreground max-w-[16rem] px-2 py-1.5 text-xs">
				{m.report_menu_stale()}
			</p>
			<DropdownMenu.Separator />
		{/if}
		{#each [true, false] as view (view)}
			{#if !view}<DropdownMenu.Separator />{/if}
			<DropdownMenu.Group>
				<DropdownMenu.GroupHeading class="text-muted-foreground px-2 py-1 text-xs font-medium">
					{view ? m.report_view() : m.report_download()}
				</DropdownMenu.GroupHeading>
				{#each items as report (report.report_id)}
					{@const language = languageName(report.language)}
					<DropdownMenu.Item
						onSelect={() => open(view ? report.view_url : report.download_url, view)}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
					>
						<span class="flex-1">{language}</span>
					</DropdownMenu.Item>
				{/each}
			</DropdownMenu.Group>
		{/each}
	</DropdownMenu.Content>
</DropdownMenu.Root>
