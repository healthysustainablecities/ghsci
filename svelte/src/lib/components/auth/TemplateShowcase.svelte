<script lang="ts">
	import { ArrowLeft, Clock, HardDrive } from '@lucide/svelte';
	import { templateDetailQuery, templatesQuery } from '$lib/api/queries';
	import { rememberTemplateIntent } from '$lib/stores/templateIntent';

	// The "what does this produce?" panel, inside the same card the sign-in form
	// uses. Both endpoints behind it are PUBLIC and serve packaged definitions,
	// so it renders with no session and nothing here makes the server compute.
	//
	// "Run this" runs nothing: it remembers the template and returns to the form.
	// Instantiating is an explicit confirm on the other side of signing in.

	type TemplateSummary = {
		id: string;
		version: string;
		name: string;
		description: string;
		config_hash: string;
		estimated_runtime_minutes: number;
		estimated_storage_gb: number;
		preview: { image: string; alt: string; width: number; height: number } | null;
	};

	let { onBack }: { onBack: () => void } = $props();

	const query = templatesQuery();
	const templates = $derived((query.data ?? []) as TemplateSummary[]);
	const featured = $derived(templates[0] ?? null);

	const detail = templateDetailQuery(() => featured?.id ?? null);
	const settings = $derived(
		((detail.data as { settings?: Record<string, string> } | undefined)?.settings ?? {}) as Record<
			string,
			string
		>
	);

	function runThis() {
		if (!featured) return;
		rememberTemplateIntent({
			templateId: featured.id,
			templateVersion: featured.version,
			templateHash: featured.config_hash,
			returnTo: '/'
		});
		onBack();
	}
</script>

<div class="space-y-4">
	<button
		type="button"
		class="text-muted-foreground hover:text-foreground -ml-1 inline-flex items-center gap-1 text-sm"
		onclick={onBack}
	>
		<ArrowLeft class="size-4" /> Back
	</button>

	{#if featured}
		{#if featured.preview}
			<img
				src={featured.preview.image}
				alt={featured.preview.alt}
				width={featured.preview.width}
				height={featured.preview.height}
				class="bg-muted/30 mx-auto max-h-44 w-full rounded-lg border object-contain p-3"
			/>
		{/if}

		<div class="space-y-1">
			<h2 class="font-semibold tracking-tight">{featured.name}</h2>
			<p class="text-muted-foreground text-sm leading-relaxed">{featured.description}</p>
		</div>

		{#if Object.keys(settings).length > 0}
			<dl class="grid grid-cols-3 gap-2 text-sm">
				{#each Object.entries(settings) as [key, value] (key)}
					<div>
						<dt class="text-muted-foreground text-[0.7rem] tracking-wide uppercase">{key}</dt>
						<dd class="font-medium">{value}</dd>
					</div>
				{/each}
			</dl>
		{/if}

		<div class="text-muted-foreground flex gap-4 border-t pt-3 text-xs">
			<span class="inline-flex items-center gap-1">
				<Clock class="size-3.5" aria-hidden="true" />
				~{featured.estimated_runtime_minutes} min
			</span>
			<span class="inline-flex items-center gap-1">
				<HardDrive class="size-3.5" aria-hidden="true" />
				~{featured.estimated_storage_gb} GB
			</span>
		</div>

		<button
			type="button"
			class="bg-primary text-primary-foreground h-10 w-full rounded-md text-sm font-medium"
			onclick={runThis}
		>
			Run this — sign in to continue
		</button>
	{/if}
</div>
