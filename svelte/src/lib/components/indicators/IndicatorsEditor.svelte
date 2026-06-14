<script lang="ts">
	// Per-indicator method/parameter editor. Renders, per configurable indicator,
	// a schema-driven form from the catalog's ``parameters_schema`` bound to
	// ``config.indicators.overrides[slug]``, plus a "Compute" switch (variant
	// selection → ``config.indicators.disabled``). Generic over the schema, so a
	// new indicator gets its form for free. Object-valued params (e.g. weights)
	// are flagged as YAML-only — out of scope for the generic widget set.
	import { projectStore, type IndicatorsCfg } from '$lib/stores/project.svelte';
	import type { IndicatorListItem } from '$lib/api/indicators';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Switch } from '$lib/components/ui/switch';

	let { items }: { items: IndicatorListItem[] } = $props();

	// Seed the section for drafts created before it existed.
	if (!projectStore.config.indicators) {
		projectStore.config.indicators = { overrides: {}, disabled: [] };
	}
	const cfg = $derived(projectStore.config.indicators as IndicatorsCfg);

	type PropSchema = {
		type?: string;
		enum?: string[];
		default?: unknown;
		description?: string;
		anyOf?: { type?: string }[];
	};

	function paramProps(item: IndicatorListItem): [string, PropSchema][] {
		const schema = (item.parameters_schema ?? {}) as { properties?: Record<string, PropSchema> };
		return Object.entries(schema.properties ?? {});
	}

	function kind(p: PropSchema): 'enum' | 'number' | 'boolean' | 'unsupported' {
		if (p.enum) return 'enum';
		if (p.type === 'boolean') return 'boolean';
		const types = [p.type, ...(p.anyOf ?? []).map((a) => a.type)];
		if (types.includes('number') || types.includes('integer')) return 'number';
		return 'unsupported';
	}

	// Only show indicators the user can actually configure (have params) or pick a
	// variant for. Pure aggregations (no params, no twin) need no UI.
	const configurable = $derived(items.filter((it) => paramProps(it).length > 0 || it.variant_slug));
	const byCategory = $derived.by(() => {
		const groups: Record<string, IndicatorListItem[]> = {};
		for (const it of configurable) {
			const cat = it.category ?? 'other';
			(groups[cat] ??= []).push(it);
		}
		return Object.entries(groups).sort(([a], [b]) => a.localeCompare(b));
	});

	function override(slug: string, param: string): unknown {
		return cfg.overrides[slug]?.[param];
	}
	function setOverride(slug: string, param: string, value: unknown): void {
		const cur = { ...(cfg.overrides[slug] ?? {}) };
		if (value === '' || value === null || value === undefined) delete cur[param];
		else cur[param] = value;
		const rest = { ...cfg.overrides };
		if (Object.keys(cur).length === 0) delete rest[slug];
		else rest[slug] = cur;
		cfg.overrides = rest;
	}

	function enabled(slug: string): boolean {
		return !cfg.disabled.includes(slug);
	}
	function setEnabled(slug: string, on: boolean): void {
		cfg.disabled = on
			? cfg.disabled.filter((s) => s !== slug)
			: cfg.disabled.includes(slug)
				? cfg.disabled
				: [...cfg.disabled, slug];
	}
</script>

<div class="space-y-8 max-w-2xl">
	{#each byCategory as [category, group] (category)}
		<section class="space-y-3">
			<h2 class="text-sm font-semibold uppercase tracking-wide text-muted-foreground">
				{category}
			</h2>
			{#each group as item (item.slug)}
				<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-5 space-y-4">
					<div class="flex items-start justify-between gap-4">
						<div>
							<div class="flex items-center gap-2">
								<span class="font-semibold">{item.name}</span>
								{#if item.is_legacy}
									<span
										class="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-800"
										>legacy v0</span
									>
								{/if}
							</div>
							<code class="text-xs text-muted-foreground">{item.slug}</code>
							{#if item.description}
								<p class="mt-1 text-xs text-muted-foreground">{item.description}</p>
							{/if}
							{#if item.variant_slug}
								<p class="mt-1 text-xs text-muted-foreground">
									{item.is_legacy ? 'Modern variant' : 'Legacy variant'}:
									<code>{item.variant_slug}</code>
								</p>
							{/if}
						</div>
						<label class="flex shrink-0 items-center gap-2 text-xs">
							<span class="text-muted-foreground">Compute</span>
							<Switch
								checked={enabled(item.slug)}
								onCheckedChange={(v) => setEnabled(item.slug, v)}
							/>
						</label>
					</div>

					{#if paramProps(item).length > 0}
						<div class="grid gap-3 border-t pt-3">
							{#each paramProps(item) as [param, schema] (param)}
								{@const k = kind(schema)}
								<div class="space-y-1">
									<Label for={`${item.slug}-${param}`} class="text-xs font-medium">{param}</Label>
									{#if k === 'enum'}
										<Select
											id={`${item.slug}-${param}`}
											value={(override(item.slug, param) ?? schema.default) as string}
											onchange={(e) =>
												setOverride(item.slug, param, (e.target as HTMLSelectElement).value)}
										>
											{#each schema.enum ?? [] as opt (opt)}
												<option value={opt}>{opt}</option>
											{/each}
										</Select>
									{:else if k === 'number'}
										<Input
											id={`${item.slug}-${param}`}
											type="number"
											step="any"
											placeholder={schema.default != null ? String(schema.default) : ''}
											value={(override(item.slug, param) ?? '') as string}
											oninput={(e) => {
												const raw = (e.target as HTMLInputElement).value;
												setOverride(item.slug, param, raw === '' ? '' : Number(raw));
											}}
										/>
									{:else if k === 'boolean'}
										<Switch
											checked={(override(item.slug, param) ?? schema.default ?? false) as boolean}
											onCheckedChange={(v) => setOverride(item.slug, param, v)}
										/>
									{:else}
										<p class="text-xs text-muted-foreground">
											Structured parameter — edit via the Config (YAML) tab.
										</p>
									{/if}
									{#if schema.description}
										<p class="text-[11px] text-muted-foreground">{schema.description}</p>
									{/if}
								</div>
							{/each}
						</div>
					{/if}
				</div>
			{/each}
		</section>
	{/each}
	{#if configurable.length === 0}
		<p class="text-muted-foreground text-sm">No configurable indicators in the catalog.</p>
	{/if}
</div>
