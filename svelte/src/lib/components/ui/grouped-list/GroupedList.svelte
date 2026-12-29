<script lang="ts" module>
	import type { Component } from 'svelte';

	export type ListGroup<T> = {
		key: string;
		label: string;
		/** A shorter name for its filter chip. */
		chip?: string;
		icon?: Component;
		items: T[];
	};
</script>

<script lang="ts" generics="T">
	// One searchable, grouped list: a search box, a chip per group to narrow to it,
	// and the groups under sticky headings; "/" focuses its search. Two modes share
	// all of that and one match rule:
	// - `listbox` (default): built on the app's `command` component, rows are
	//   options you choose with a click or the arrow keys and Enter (the indicator
	//   picker). A row holds no controls of its own.
	// - `list`: a plain list whose rows carry their own controls (checkboxes,
	//   links, menus) and are reached with Tab (the layers, the downloads).
	// What a row shows and what it does belong to the caller.
	import type { Snippet } from 'svelte';
	import { Command as CommandPrimitive, computeCommandScore } from 'bits-ui';
	import * as Command from '#lib/components/ui/command/index.js';
	import { SearchField } from '#lib/components/ui/search-field/index.js';
	import { cn } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		as = 'listbox',
		groups,
		itemKey,
		keywords,
		row,
		onSelect,
		checked,
		label,
		placeholder = m.grouped_list_search(),
		footer,
		class: className
	}: {
		as?: 'listbox' | 'list';
		groups: ListGroup<T>[];
		itemKey: (item: T) => string;
		/** What the search matches an item by. */
		keywords: (item: T) => string[];
		row: Snippet<[T]>;
		/** Listbox only: choosing a row. */
		onSelect?: (item: T) => void;
		/** Listbox only: announces the chosen row as aria-checked. */
		checked?: (item: T) => boolean | undefined;
		label: string;
		placeholder?: string;
		/** Pinned under the list, e.g. the downloads' format and button. */
		footer?: Snippet;
		class?: string;
	} = $props();

	const uid = $props.id();
	let search = $state('');
	let only = $state<string | null>(null);
	const shown = $derived(only ? groups.filter((g) => g.key === only) : groups);
	const value = (group: ListGroup<T>, item: T) => `${group.key}:${itemKey(item)}`;
	const kw = (group: ListGroup<T>, item: T) => [...keywords(item), group.label];
	// The list mode's filter: the one bits-ui applies to the listbox's options.
	const matched = $derived(
		shown
			.map((g) => ({
				...g,
				items: search
					? g.items.filter((i) => computeCommandScore(value(g, i), search, kw(g, i)) > 0)
					: g.items
			}))
			.filter((g) => g.items.length > 0)
	);
	let root: HTMLElement;

	// The chip row fades at the right only while it goes on that way.
	let more = $state(false);
	const measure = (row: Element) => (more = row.scrollLeft + row.clientWidth < row.scrollWidth - 1);
	function watchChips(row: HTMLElement) {
		void groups; // other groups, other chips to watch
		const observer = new ResizeObserver(() => measure(row));
		for (const el of [row, ...row.children]) observer.observe(el);
		return () => observer.disconnect();
	}

	function onKey(event: KeyboardEvent) {
		if (event.key !== '/') return;
		if ((event.target as HTMLElement).closest('input, textarea, [contenteditable]')) return;
		const input = root.querySelector<HTMLInputElement>('[data-grouped-search]');
		if (!input || !input.offsetParent) return;
		event.preventDefault();
		input.focus();
	}

	const headingClass =
		'text-muted-foreground bg-card sticky top-0 z-[1] flex items-center gap-1.5 px-2 pt-3 pb-1 text-[0.6875rem] font-medium tracking-wide uppercase';
	const emptyClass = 'text-muted-foreground px-2 py-4 text-center text-xs';
</script>

<svelte:window onkeydown={onKey} />

{#snippet optionSearch()}
	<Command.Input
		bind:value={search}
		{placeholder}
		data-grouped-search
		class="h-full min-w-0 flex-1 text-sm"
	/>
{/snippet}

{#snippet slashHint()}
	<kbd class="text-muted-foreground rounded border px-1.5 text-[0.6875rem]" aria-hidden="true">
		/
	</kbd>
{/snippet}

{#snippet top()}
	<SearchField
		bind:value={search}
		{label}
		{placeholder}
		data-grouped-search
		input={as === 'listbox' ? optionSearch : undefined}
		trailing={slashHint}
	/>

	{#if groups.length > 1}
		<!-- One row that scrolls sideways: the groups never push the list down.
			 On touch its padding holds the chips' 44 px touch area, which it would clip. -->
		<div
			class="flex shrink-0 gap-1 overflow-x-auto pb-1 [scrollbar-width:thin] data-more:[mask-image:linear-gradient(to_right,black_calc(100%-2rem),transparent)] pointer-coarse:-my-2 pointer-coarse:py-2"
			data-more={more || undefined}
			onscroll={(e) => measure(e.currentTarget)}
			{@attach watchChips}
		>
			{#each [{ key: null, label: m.grouped_list_all(), chip: m.grouped_list_all() }, ...groups] as g (g.key ?? 'all')}
				<button
					type="button"
					aria-pressed={only === g.key}
					onclick={() => (only = g.key)}
					class={cn(
						'touch-area pointer-coarse:after:-inset-x-px pointer-coarse:after:-inset-y-2.25 h-7 shrink-0 rounded-full border px-3 text-xs whitespace-nowrap transition-colors pointer-coarse:min-w-11',
						only === g.key
							? 'bg-accent text-foreground border-accent font-medium'
							: 'text-muted-foreground hover:text-foreground'
					)}
				>
					{g.chip ?? g.label}
				</button>
			{/each}
		</div>
	{/if}
{/snippet}

{#snippet heading(group: ListGroup<unknown>)}
	{#if group.icon}
		{@const Icon = group.icon}
		<Icon class="size-3.5" aria-hidden="true" />
	{/if}
	{group.label}
{/snippet}

<div bind:this={root} class={cn('flex min-h-0 min-w-0 flex-col', className)}>
	{#if as === 'list'}
		<div class="flex min-h-0 flex-1 flex-col gap-2 overflow-hidden">
			{@render top()}
			{#if matched.length === 0}
				<p class={emptyClass}>{m.grouped_list_empty({ query: search.trim() })}</p>
			{/if}
			<div class="-mx-1 min-h-0 flex-1 overflow-y-auto">
				{#each matched as group (group.key)}
					<section aria-labelledby={`${uid}-${group.key}`}>
						<!-- Not an <h*>: the list sits in panels with different outlines; it
							 names its section, as the listbox's group heading names its group. -->
						<div id={`${uid}-${group.key}`} class={headingClass}>{@render heading(group)}</div>
						<ul>
							{#each group.items as item (itemKey(item))}
								<li
									class="hover:bg-accent hover:text-accent-foreground mx-1 flex items-center gap-2 rounded-md px-2 py-1.5 text-sm"
								>
									{@render row(item)}
								</li>
							{/each}
						</ul>
					</section>
				{/each}
			</div>
		</div>
	{:else}
		<!-- No scroll on arrival: the first row is in view already, and the scroll would
			 make the browser start Tab from it, past the skip link and the top bar. -->
		<Command.Root {label} disableInitialScroll class="min-h-0 flex-1 gap-2">
			{@render top()}
			<!-- Outside the list: an empty listbox with a paragraph inside breaks ARIA. -->
			<Command.Empty>{m.grouped_list_empty({ query: search.trim() })}</Command.Empty>
			<Command.List class="-mx-1 max-h-none min-h-0 flex-1">
				<Command.Viewport>
					{#each shown as group (group.key)}
						<CommandPrimitive.Group value={group.key}>
							<CommandPrimitive.GroupHeading class={headingClass}>
								{@render heading(group)}
							</CommandPrimitive.GroupHeading>
							<CommandPrimitive.GroupItems>
								{#each group.items as item (itemKey(item))}
									<Command.Item
										value={value(group, item)}
										keywords={kw(group, item)}
										onSelect={() => onSelect?.(item)}
										aria-checked={checked ? checked(item) : undefined}
										class="mx-1 cursor-pointer rounded-md"
									>
										{@render row(item)}
									</Command.Item>
								{/each}
							</CommandPrimitive.GroupItems>
						</CommandPrimitive.Group>
					{/each}
				</Command.Viewport>
			</Command.List>
		</Command.Root>
	{/if}
	{#if footer}
		<div class="bg-card shrink-0 border-t pt-3">{@render footer()}</div>
	{/if}
</div>
