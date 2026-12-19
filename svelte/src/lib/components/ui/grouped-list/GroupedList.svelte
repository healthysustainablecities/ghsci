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
	// and the groups under sticky headings. Built on the app's `command` component,
	// so it matches fuzzily and walks with the arrow keys; "/" focuses its search.
	// What a row shows and what choosing it does belong to the caller (the
	// indicator picker, the downloads), so every list of this shape reads and
	// behaves the same.
	import type { Snippet } from 'svelte';
	import { Command as CommandPrimitive, computeCommandScore } from 'bits-ui';
	import { Search } from '@lucide/svelte';
	import * as Command from '#lib/components/ui/command/index.js';
	import { cn } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		groups,
		itemKey,
		keywords,
		row,
		onSelect,
		checked,
		detail,
		label,
		placeholder = m.grouped_list_search(),
		chips = true,
		footer,
		class: className
	}: {
		groups: ListGroup<T>[];
		itemKey: (item: T) => string;
		/** What the search matches an item by. */
		keywords: (item: T) => string[];
		row: Snippet<[T]>;
		onSelect?: (item: T) => void;
		/** Makes the list a set of tickable rows: announced as aria-checked. */
		checked?: (item: T) => boolean | undefined;
		/** Under a row, outside its option: for controls that cannot sit inside one. */
		detail?: Snippet<[T]>;
		label: string;
		placeholder?: string;
		chips?: boolean;
		/** Pinned under the list, e.g. the downloads' format and button. */
		footer?: Snippet;
		class?: string;
	} = $props();

	let search = $state('');
	let only = $state<string | null>(null);
	const shown = $derived(only ? groups.filter((g) => g.key === only) : groups);
	// The item's filter, the one bits-ui applies to its options: a detail is not an
	// option, so it asks the same question to leave with its row.
	const matches = (group: ListGroup<T>, item: T) =>
		!search || computeCommandScore(`${group.key}:${itemKey(item)}`, search, kw(group, item)) > 0;
	const kw = (group: ListGroup<T>, item: T) => [...keywords(item), group.label];
	let root = $state<HTMLElement | null>(null);

	function onKey(event: KeyboardEvent) {
		if (event.key !== '/') return;
		if ((event.target as HTMLElement).closest('input, textarea, [contenteditable]')) return;
		const input = root?.querySelector<HTMLInputElement>('[data-slot="command-input"]');
		if (!input || !input.offsetParent) return;
		event.preventDefault();
		input.focus();
	}
</script>

<svelte:window onkeydown={onKey} />

<div bind:this={root} class={cn('flex min-h-0 min-w-0 flex-col', className)}>
	<Command.Root {label} class="min-h-0 flex-1 gap-2">
		<label
			class="border-input bg-background focus-within:ring-ring flex h-9 shrink-0 items-center gap-2 rounded-lg border px-2.5 focus-within:ring-2"
		>
			<Search class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
			<Command.Input bind:value={search} {placeholder} class="h-full min-w-0 flex-1 text-sm" />
			<kbd class="text-muted-foreground rounded border px-1.5 text-[0.6875rem]">/</kbd>
		</label>

		{#if chips && groups.length > 1}
			<div class="flex shrink-0 flex-wrap gap-1">
				{#each [{ key: null, label: m.grouped_list_all(), chip: m.grouped_list_all() }, ...groups] as g (g.key ?? 'all')}
					<button
						type="button"
						aria-pressed={only === g.key}
						onclick={() => (only = g.key)}
						class={cn(
							'rounded-full border px-2.5 py-0.5 text-xs transition-colors',
							only === g.key
								? 'bg-primary text-primary-foreground border-primary'
								: 'text-muted-foreground hover:text-foreground'
						)}
					>
						{g.chip ?? g.label}
					</button>
				{/each}
			</div>
		{/if}

		<!-- Outside the list: an empty listbox with a paragraph inside breaks ARIA. -->
		<Command.Empty>{m.grouped_list_empty({ query: search.trim() })}</Command.Empty>
		<Command.List class="-mx-1 max-h-none min-h-0 flex-1">
			<Command.Viewport>
				{#each shown as group (group.key)}
					<CommandPrimitive.Group value={group.key}>
						<CommandPrimitive.GroupHeading
							class="text-muted-foreground bg-card sticky top-0 z-[1] flex items-center gap-1.5 px-2 pt-3 pb-1 text-[0.6875rem] font-medium tracking-wide uppercase"
						>
							{#if group.icon}
								{@const Icon = group.icon}
								<Icon class="size-3.5" aria-hidden="true" />
							{/if}
							{group.label}
						</CommandPrimitive.GroupHeading>
						<CommandPrimitive.GroupItems>
							{#each group.items as item (itemKey(item))}
								<Command.Item
									value={`${group.key}:${itemKey(item)}`}
									keywords={kw(group, item)}
									onSelect={() => onSelect?.(item)}
									aria-checked={checked ? checked(item) : undefined}
									class="mx-1 cursor-pointer rounded-md"
								>
									{@render row(item)}
								</Command.Item>
								{#if matches(group, item)}{@render detail?.(item)}{/if}
							{/each}
						</CommandPrimitive.GroupItems>
					</CommandPrimitive.Group>
				{/each}
			</Command.Viewport>
		</Command.List>
	</Command.Root>
	{#if footer}
		<div class="bg-card shrink-0 border-t pt-3">{@render footer()}</div>
	{/if}
</div>
