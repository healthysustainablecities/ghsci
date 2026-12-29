<script lang="ts">
	import GroupedList, { type ListGroup } from './GroupedList.svelte';

	type Item = { id: string; name: string; band?: string };
	const groups: ListGroup<Item>[] = [
		{
			key: 'access',
			label: 'Access',
			items: [
				{ id: 'market', name: 'Market', band: 'Food shops' },
				{ id: 'bar', name: 'Bar', band: 'Eating out' },
				{ id: 'cafe', name: 'Cafe', band: 'Eating out' }
			]
		},
		{ key: 'walk', label: 'Walkability', items: [{ id: 'dense', name: 'Dense' }] }
	];
</script>

<GroupedList
	{groups}
	itemKey={(i) => i.id}
	keywords={(i) => [i.name]}
	band={(i) => i.band ?? null}
	label="Indicators"
>
	{#snippet row(item)}<span>{item.name}</span><button>Open {item.name}</button>{/snippet}
	{#snippet footer()}<button data-testid="foot">Download</button>{/snippet}
</GroupedList>
