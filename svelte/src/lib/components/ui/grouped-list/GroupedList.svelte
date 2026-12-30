<script lang="ts" module>
	import type { Component } from 'svelte';

	export type ListGroup<T> = {
		key: string;
		label: string;
		icon?: Component;
		items: T[];
	};
</script>

<script lang="ts" generics="T">
	// One searchable, grouped list: a search box ("/" focuses it), a chip per group to
	// narrow to it, and the groups under sticky headings. Its rows carry their own
	// controls (checkboxes, links, menus) and are reached with Tab: the layers, the
	// downloads. What a row shows belongs to the caller.
	import type { Snippet } from 'svelte';
	import { BAND } from '#lib/components/indicators/listStyles.js';
	import { SearchField } from '#lib/components/ui/search-field/index.js';
	import { matchesWords } from '#lib/search.js';
	import { cn } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		groups,
		itemKey,
		keywords,
		band = () => null,
		row,
		label,
		placeholder = m.grouped_list_search(),
		footer,
		class: className
	}: {
		groups: ListGroup<T>[];
		itemKey: (item: T) => string;
		/** What the search matches an item by, besides its headings. */
		keywords: (item: T) => string[];
		/** The heading, inside its group, of a run of items. */
		band?: (item: T) => string | null;
		row: Snippet<[T]>;
		label: string;
		placeholder?: string;
		/** Pinned under the list, e.g. the downloads' format and button. */
		footer?: Snippet;
		class?: string;
	} = $props();

	const uid = $props.id();
	let search = $state('');
	let only = $state<string | null>(null);
	const matched = $derived(
		groups
			.filter((group) => !only || group.key === only)
			.map((group) => ({
				...group,
				bands: [
					...Map.groupBy(
						group.items.filter((item) =>
							matchesWords(search, [...keywords(item), band(item), group.label])
						),
						band
					)
				]
			}))
			.filter((group) => group.bands.length > 0)
	);

	// The chip row fades at the right only while it goes on that way.
	let more = $state(false);
	const measure = (row: Element) => (more = row.scrollLeft + row.clientWidth < row.scrollWidth - 1);
	function watchChips(row: HTMLElement) {
		void groups; // other groups, other chips to watch
		const observer = new ResizeObserver(() => measure(row));
		for (const el of [row, ...row.children]) observer.observe(el);
		return () => observer.disconnect();
	}
</script>

<div class={cn('flex min-h-0 min-w-0 flex-col', className)}>
	<div class="flex min-h-0 flex-1 flex-col gap-2 overflow-hidden">
		<SearchField bind:value={search} {label} {placeholder} slash />

		{#if groups.length > 1}
			<!-- One row that scrolls sideways: the groups never push the list down.
				 On touch its padding holds the chips' 44 px touch area, which it would clip.
				 Its scroll padding keeps a focused chip out from under the fade. -->
			<div
				class="flex shrink-0 scroll-pr-8 gap-1 overflow-x-auto pb-1 [scrollbar-width:thin] data-more:[mask-image:linear-gradient(to_right,black_calc(100%-2rem),transparent)] pointer-coarse:-my-2 pointer-coarse:py-2"
				data-more={more || undefined}
				onscroll={(e) => measure(e.currentTarget)}
				{@attach watchChips}
			>
				{#each [{ key: null, label: m.grouped_list_all() }, ...groups] as g (g.key ?? 'all')}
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
						{g.label}
					</button>
				{/each}
			</div>
		{/if}
		{#if matched.length === 0}
			<p class="text-muted-foreground px-2 py-4 text-center text-xs">
				{m.grouped_list_empty({ query: search.trim() })}
			</p>
		{/if}
		<div class="-mx-1 min-h-0 flex-1 overflow-y-auto">
			{#each matched as group (group.key)}
				{const id = $derived(`${uid}-${group.key}`)}
				<section aria-labelledby={id}>
					<!-- Not an <h*>: the list sits in panels with different outlines; it
						 names its section. -->
					<div
						{id}
						class="text-muted-foreground bg-card sticky top-0 z-[1] flex items-center gap-1.5 px-2 pt-3 pb-1 text-[0.6875rem] font-medium tracking-wide uppercase"
					>
						{#if group.icon}
							<group.icon class="size-3.5" aria-hidden="true" />
						{/if}
						{group.label}
					</div>
					{#each group.bands as [name, items], index (name)}
						{#if name}
							<div id={`${id}-${index}`} class={cn(BAND, 'mx-1 my-1 rounded-sm px-2')}>{name}</div>
						{/if}
						<ul aria-labelledby={name ? `${id}-${index}` : undefined}>
							{#each items as item (itemKey(item))}
								<li
									class="hover:bg-accent hover:text-accent-foreground mx-1 flex items-center gap-2 rounded-md px-2 py-1.5 text-sm"
								>
									{@render row(item)}
								</li>
							{/each}
						</ul>
					{/each}
				</section>
			{/each}
		</div>
	</div>
	{#if footer}
		<div class="bg-card shrink-0 border-t pt-3">{@render footer()}</div>
	{/if}
</div>
