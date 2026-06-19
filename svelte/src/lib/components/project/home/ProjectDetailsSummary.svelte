<script lang="ts">
	import { ArrowRight } from '@lucide/svelte';

	export type ProjectDetailItem = {
		label: string;
		value: string;
		mono?: boolean;
	};

	let {
		items = [],
		editHref = '/settings/general'
	}: {
		items: ProjectDetailItem[];
		editHref?: string;
	} = $props();
</script>

<section class="space-y-3 border-t pt-5">
	<div class="flex items-center justify-between">
		<h2 class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">
			Project details
		</h2>
		<a
			href={editHref}
			class="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-xs"
		>
			Edit
			<ArrowRight class="size-3.5" />
		</a>
	</div>
	<dl class="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2 lg:grid-cols-5">
		{#each items as item (item.label)}
			<div class="min-w-0">
				<dt class="text-muted-foreground text-xs">{item.label}</dt>
				<dd
					class="text-foreground mt-0.5 truncate font-medium"
					class:font-mono={item.mono}
					class:uppercase={item.mono}
				>
					{item.value}
				</dd>
			</div>
		{/each}
	</dl>
</section>
