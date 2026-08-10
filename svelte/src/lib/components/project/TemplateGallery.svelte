<script lang="ts">
	import { ArrowLeft, ArrowRight, Compass, Clock, HardDrive } from '@lucide/svelte';
	import { templateDetailQuery, templatesQuery } from '$lib/api/queries';
	import { takeTemplateIntent } from '$lib/stores/templateIntent';
	import { buttonVariants } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { cn } from '$lib/utils';

	// The template catalog: packaged definitions, never project rows. Selecting one
	// shows what it would produce and MATERIALIZES NOTHING — a project exists only
	// after the explicit confirm below, and running it is a second confirm on the
	// project page. Clone-on-open was considered and rejected: deletion is durable
	// and uncancellable, so a stray click must not leave real cleanup work.

	type TemplatePreview = {
		image: string;
		alt: string;
		width: number;
		height: number;
		headline_indicators: Record<string, string>[];
		basemap_attribution: string | null;
	};

	type TemplateSummary = {
		id: string;
		version: string;
		name: string;
		description: string;
		config_hash: string;
		estimated_runtime_minutes: number;
		estimated_storage_gb: number;
		preview: TemplatePreview | null;
	};

	let {
		pending = false,
		error = null,
		onInstantiate
	}: {
		pending?: boolean;
		error?: string | null;
		/** Confirmed: create a private project from this template. The caller owns
		 *  navigation and cache invalidation. */
		onInstantiate: (input: {
			templateId: string;
			templateVersion: string;
			templateHash: string;
			projectName: string;
			idempotencyKey: string;
		}) => void | Promise<void>;
	} = $props();

	const query = templatesQuery();
	const templates = $derived((query.data ?? []) as TemplateSummary[]);

	let selectedId = $state<string | null>(null);
	const detail = templateDetailQuery(() => selectedId);
	const selected = $derived(templates.find((t) => t.id === selectedId) ?? null);
	const settings = $derived(
		((detail.data as { settings?: Record<string, string> } | undefined)?.settings ?? {}) as Record<
			string,
			string
		>
	);

	let projectName = $state('');
	// Generated once per selection and REUSED across retries, so a double-click or
	// a retry after a timeout resolves to the same project instead of a second one.
	let idempotencyKey = $state('');

	// "I clicked Run before signing in." Restoring the intent re-opens the
	// CONFIRMATION, never the instantiation: the explicit confirm still has to
	// happen. One-shot by construction — `takeTemplateIntent` clears as it reads,
	// so it cannot re-offer the same project on every later visit.
	$effect(() => {
		if (selectedId !== null || templates.length === 0) return;
		const intent = takeTemplateIntent();
		if (!intent) return;
		const remembered = templates.find((t) => t.id === intent.templateId);
		// A template that vanished or moved on while they signed in: drop the
		// intent and show the catalog rather than confirming something stale.
		if (remembered && remembered.version === intent.templateVersion) {
			select(remembered);
		}
	});

	function select(template: TemplateSummary) {
		selectedId = template.id;
		projectName = template.name;
		idempotencyKey = crypto.randomUUID();
	}

	function back() {
		selectedId = null;
	}

	async function confirm() {
		if (!selected || pending || !projectName.trim()) return;
		await onInstantiate({
			templateId: selected.id,
			templateVersion: selected.version,
			templateHash: selected.config_hash,
			projectName: projectName.trim(),
			idempotencyKey
		});
	}
</script>

{#if query.isLoading}
	<LoadingState size="inline" message="Loading templates…" />
{:else if templates.length === 0}
	<!-- Nothing to show rather than an error: a deployment may ship no templates. -->
{:else if selected === null}
	<section class="space-y-3" aria-labelledby="templates-heading">
		<h2 id="templates-heading" class="text-sm font-semibold tracking-tight">
			Start from a template
		</h2>
		{#each templates as template (template.id)}
			<button
				type="button"
				class="bg-card hover:border-primary/50 focus-visible:ring-ring w-full rounded-2xl border p-5 text-left shadow-sm transition-colors focus-visible:ring-2 focus-visible:outline-none"
				onclick={() => select(template)}
			>
				<div class="flex items-start gap-3.5">
					<div
						class="bg-foreground/[0.06] ring-border inline-flex size-11 shrink-0 items-center justify-center rounded-xl ring-1"
					>
						<Compass class="size-5" />
					</div>
					<div class="min-w-0 space-y-1">
						<h3 class="text-base font-semibold tracking-tight">{template.name}</h3>
						<p class="text-muted-foreground max-w-prose text-sm leading-relaxed">
							{template.description}
						</p>
						<p class="text-muted-foreground flex flex-wrap gap-x-4 gap-y-1 pt-1 text-xs">
							<span class="inline-flex items-center gap-1">
								<Clock class="size-3.5" aria-hidden="true" />
								about {template.estimated_runtime_minutes} minutes to run
							</span>
							<span class="inline-flex items-center gap-1">
								<HardDrive class="size-3.5" aria-hidden="true" />
								about {template.estimated_storage_gb} GB of storage
							</span>
						</p>
					</div>
				</div>
			</button>
		{/each}
	</section>
{:else}
	<section class="space-y-4" aria-labelledby="template-detail-heading">
		<button
			type="button"
			class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }), 'gap-1.5')}
			onclick={back}
		>
			<ArrowLeft class="size-4" /> All templates
		</button>

		<div class="bg-card space-y-5 rounded-2xl border p-6 shadow-sm">
			<div class="space-y-1">
				<h2 id="template-detail-heading" class="text-base font-semibold tracking-tight">
					{selected.name}
				</h2>
				<p class="text-muted-foreground max-w-prose text-sm leading-relaxed">
					{selected.description}
				</p>
			</div>

			{#if selected.preview}
				<!-- Shipped with the release and served as an immutable asset — it is
					 NOT rendered on request, because an anonymous visitor must never
					 make the server compute. `alt` is required by the manifest. -->
				<figure class="space-y-1">
					<img
						src={selected.preview.image}
						alt={selected.preview.alt}
						width={selected.preview.width}
						height={selected.preview.height}
						loading="lazy"
						class="bg-muted h-auto w-full max-w-full rounded-xl border"
					/>
					{#if selected.preview.headline_indicators.length > 0}
						<dl class="grid grid-cols-2 gap-x-6 gap-y-2 pt-2 text-sm sm:grid-cols-3">
							{#each selected.preview.headline_indicators as indicator (indicator.label)}
								<div class="space-y-0.5">
									<dt class="text-muted-foreground text-xs tracking-wide uppercase">
										{indicator.label}
									</dt>
									<dd class="font-medium">{indicator.value}{indicator.unit ?? ''}</dd>
								</div>
							{/each}
						</dl>
					{/if}
					{#if selected.preview.basemap_attribution}
						<figcaption class="text-muted-foreground text-xs">
							{selected.preview.basemap_attribution}
						</figcaption>
					{/if}
				</figure>
			{/if}

			{#if Object.keys(settings).length > 0}
				<dl class="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
					{#each Object.entries(settings) as [key, value] (key)}
						<div class="space-y-0.5">
							<dt class="text-muted-foreground text-xs tracking-wide uppercase">{key}</dt>
							<dd class="font-medium">{value}</dd>
						</div>
					{/each}
				</dl>
			{:else if detail.isLoading}
				<LoadingState size="inline" message="Loading settings…" />
			{/if}

			<p class="text-muted-foreground text-xs">
				Creating a copy takes a moment and starts nothing. Running the analysis is a separate step,
				and takes about {selected.estimated_runtime_minutes} minutes and {selected.estimated_storage_gb}
				GB.
			</p>

			<div class="space-y-2">
				<Label for="template-project-name">Name your project</Label>
				<Input
					id="template-project-name"
					bind:value={projectName}
					maxlength={200}
					autocomplete="off"
				/>
			</div>

			{#if error}
				<div
					role="alert"
					class="border-destructive/40 bg-destructive/10 text-destructive rounded-lg border px-4 py-3 text-sm"
				>
					{error}
				</div>
			{/if}

			<button
				type="button"
				class={cn(buttonVariants({ size: 'lg' }), 'group/button w-full gap-1.5 sm:w-auto')}
				onclick={confirm}
				disabled={pending || projectName.trim().length === 0}
				aria-busy={pending}
			>
				{pending ? 'Creating…' : 'Create my copy'}
				<ArrowRight class="size-4 transition-transform group-hover/button:translate-x-0.5" />
			</button>
		</div>
	</section>
{/if}
