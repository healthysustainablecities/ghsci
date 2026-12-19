<script lang="ts">
	import GroupedList, { type ListGroup } from './GroupedList.svelte';

	type Item = { id: string; name: string };
	let { onSelect }: { onSelect?: (item: Item) => void } = $props();
	const groups: ListGroup<Item>[] = [
		{
			key: 'access',
			label: 'Access',
			items: [
				{ id: 'bar', name: 'Bar' },
				{ id: 'cafe', name: 'Cafe' }
			]
		},
		{ key: 'walk', label: 'Walkability', items: [{ id: 'dense', name: 'Dense' }] }
	];
</script>

<GroupedList
	{groups}
	itemKey={(i) => i.id}
	keywords={(i) => [i.name]}
	{onSelect}
	label="Indicators"
>
	{#snippet row(item)}{item.name}{/snippet}
	{#snippet footer()}<button data-testid="foot">Download</button>{/snippet}
</GroupedList>
