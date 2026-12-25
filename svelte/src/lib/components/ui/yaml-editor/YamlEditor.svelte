<script lang="ts" module>
	const loadEditor = () => import('./YamlEditorImplementation.svelte');
</script>

<script lang="ts">
	import { type ComponentProps } from 'svelte';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import type YamlEditorImplementation from './YamlEditorImplementation.svelte';

	type Props = ComponentProps<typeof YamlEditorImplementation>;
	let props: Props = $props();
</script>

<DeferredComponent load={loadEditor} {props} failureTitle="YAML editor failed to load">
	{#snippet pending()}<Skeleton class="h-[420px] w-full rounded-lg" />{/snippet}
</DeferredComponent>
