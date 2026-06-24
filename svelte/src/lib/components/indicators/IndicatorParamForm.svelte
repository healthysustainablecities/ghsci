<script lang="ts">
	// One indicator's editable config: a Compute (enable/disable) switch +
	// a schema-driven parameter form bound to `config.indicators` keyed by the
	// item's slug (its own overrides/disabled entry). Generic over the schema
	// (a new indicator gets its form for free); object-valued params punt to YAML.
	//
	// ponytail: the enum/number/boolean widget switch below is hand-rolled. SJSF
	// (@sjsf/form) is the intended Phase-7 form engine — its deps were uninstalled
	// (they shipped unused); re-add and migrate this form first when Phase 7 lands.
	import { projectStore, type IndicatorsCfg } from '$lib/stores/project.svelte';
	import type { IndicatorListItem } from '$lib/api/indicators';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Switch } from '$lib/components/ui/switch';
	import { paramProps, paramKind } from './indicatorParams';

	let { item }: { item: IndicatorListItem } = $props();

	// Seed the section for drafts created before it existed.
	if (!projectStore.config.indicators) {
		projectStore.config.indicators = { overrides: {}, disabled: [] };
	}
	const cfg = $derived(projectStore.config.indicators as IndicatorsCfg);
	const propEntries = $derived(paramProps(item));

	function override(param: string): unknown {
		return cfg.overrides[item.slug]?.[param];
	}
	function setOverride(param: string, value: unknown): void {
		const cur = { ...(cfg.overrides[item.slug] ?? {}) };
		if (value === '' || value === null || value === undefined) delete cur[param];
		else cur[param] = value;
		const rest = { ...cfg.overrides };
		if (Object.keys(cur).length === 0) delete rest[item.slug];
		else rest[item.slug] = cur;
		cfg.overrides = rest;
	}
</script>

<div class="space-y-4">
	{#if propEntries.length > 0}
		<div class="grid gap-3">
			{#each propEntries as [param, schema] (param)}
				{@const k = paramKind(schema)}
				<div class="space-y-1">
					<Label for={`${item.slug}-${param}`} class="text-xs font-medium">{param}</Label>
					{#if k === 'enum'}
						<Select
							id={`${item.slug}-${param}`}
							value={(override(param) ?? schema.default) as string}
							onchange={(e) => setOverride(param, (e.target as HTMLSelectElement).value)}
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
							min={schema.minimum}
							max={schema.maximum}
							placeholder={schema.default != null ? String(schema.default) : ''}
							value={(override(param) ?? '') as string}
							oninput={(e) => {
								const raw = (e.target as HTMLInputElement).value;
								setOverride(param, raw === '' ? '' : Number(raw));
							}}
						/>
					{:else if k === 'boolean'}
						<Switch
							checked={(override(param) ?? schema.default ?? false) as boolean}
							onCheckedChange={(v) => setOverride(param, v)}
						/>
					{:else}
						<p class="text-muted-foreground text-xs">
							Structured parameter — edit via the Config (YAML) tab.
						</p>
					{/if}
					{#if schema.description}
						<p class="text-muted-foreground text-[11px]">{schema.description}</p>
					{/if}
				</div>
			{/each}
		</div>
	{:else}
		<p class="text-muted-foreground text-xs">This indicator has no adjustable parameters.</p>
	{/if}
</div>
