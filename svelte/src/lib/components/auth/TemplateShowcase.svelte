<script lang="ts">
	import { Clock, HardDrive } from '@lucide/svelte';
	import { templateDetailQuery, templatesQuery } from '$lib/api/queries';
	import { rememberTemplateIntent } from '$lib/stores/templateIntent';

	// The catalog, on the logged-out landing page. Both endpoints behind it are
	// PUBLIC and serve packaged definitions, so this renders for a visitor with
	// no session and nothing here can make the server compute.
	//
	// "Run this analysis" does NOT run anything. It remembers which template the
	// visitor was looking at — id, version and content hash — and points them at
	// the sign-in form beside it. After signing in they land on a confirmation
	// showing what they were promised; instantiating is still an explicit act.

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

	const query = templatesQuery();
	const templates = $derived((query.data ?? []) as TemplateSummary[]);
	const featured = $derived(templates[0] ?? null);

	let showSettings = $state(false);
	const detail = templateDetailQuery(() => (showSettings && featured ? featured.id : null));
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
		// The sign-in form is already on this page; move focus to it rather than
		// navigating, so the visitor keeps the context they just read.
		document.getElementById('email')?.focus();
	}
</script>

{#if featured}
	<div class="bg-card space-y-3 rounded-2xl border p-5 shadow-sm">
		<div class="space-y-1">
			<p class="text-muted-foreground text-[0.7rem] font-semibold tracking-[0.18em] uppercase">
				Worked example
			</p>
			<h2 class="text-base font-semibold tracking-tight">{featured.name}</h2>
			<p class="text-muted-foreground max-w-prose text-sm leading-relaxed">
				{featured.description}
			</p>
		</div>

		{#if featured.preview}
			<!-- Capped, not `w-full`: at the column's width a 640x420 asset became
				 the tallest thing on the page and pushed the actions below the fold.
				 It is evidence, not the headline. -->
			<img
				src={featured.preview.image}
				alt={featured.preview.alt}
				width={featured.preview.width}
				height={featured.preview.height}
				class="bg-muted/40 mx-auto max-h-52 w-auto rounded-xl border object-contain p-2"
			/>
		{/if}

		<p class="text-muted-foreground flex flex-wrap gap-x-4 gap-y-1 text-xs">
			<span class="inline-flex items-center gap-1">
				<Clock class="size-3.5" aria-hidden="true" />
				about {featured.estimated_runtime_minutes} minutes to run
			</span>
			<span class="inline-flex items-center gap-1">
				<HardDrive class="size-3.5" aria-hidden="true" />
				about {featured.estimated_storage_gb} GB of storage
			</span>
		</p>

		{#if showSettings}
			<dl class="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
				{#each Object.entries(settings) as [key, value] (key)}
					<div class="space-y-0.5">
						<dt class="text-muted-foreground text-xs tracking-wide uppercase">{key}</dt>
						<dd class="font-medium">{value}</dd>
					</div>
				{/each}
			</dl>
		{/if}

		<div class="flex flex-wrap gap-2">
			<button
				type="button"
				class="text-muted-foreground hover:text-foreground rounded-md border px-3 py-1.5 text-sm"
				onclick={() => (showSettings = !showSettings)}
			>
				{showSettings ? 'Hide settings' : 'Explore settings'}
			</button>
			<button
				type="button"
				class="bg-primary text-primary-foreground rounded-md px-3 py-1.5 text-sm font-medium"
				onclick={runThis}
			>
				Run this analysis
			</button>
		</div>
		<p class="text-muted-foreground text-xs">
			Running it creates your own private copy. You will be asked to confirm after signing in —
			nothing is created before that.
		</p>
	</div>
{/if}
