<script lang="ts">
	import { NumberField } from '#lib/components/ui/number-field/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import {
		defaultOf,
		isChanged,
		problems,
		resetValue,
		setValue,
		valueOf
	} from '#lib/settings/draft.svelte.js';
	import { settingOf, type SettingId } from '#lib/settings/registry.js';
	import { numberRuleAt, type JsonSchema } from '#lib/settings/schema.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { formatNumber } from '#lib/utils.js';
	import SettingRow from './SettingRow.svelte';

	// A setting by its name in the registry, which says what control it gets. It reads and
	// writes the open project's draft.
	let { id, schema }: { id: SettingId; schema: JsonSchema } = $props();

	const setting = $derived(settingOf(id));
	const control = $derived(setting.control);
	const value = $derived(valueOf(id, projectStore.config, schema));
	const rule = $derived(setting.stored ? { min: 0 } : numberRuleAt(schema, setting.path));
	const changed = $derived(isChanged(id, projectStore.config, schema));

	function inWords(shown: unknown): string {
		if (control.kind === 'choice')
			return control.options.find((option) => option.value === shown)?.label() ?? String(shown);
		if (control.kind === 'switch') return shown ? m.setting_on() : m.setting_off();
		if (control.kind === 'number') {
			if (shown == null) return control.empty?.() ?? m.setting_none();
			const number = formatNumber(Number(shown), { useGrouping: false });
			return control.unit ? `${number} ${control.unit()}` : number;
		}
		return '';
	}

	const set = (next: unknown) => setValue(id, projectStore.config, next);
	const problem = $derived(problems.get(id));
</script>

<SettingRow
	{id}
	label={setting.label()}
	hint={control.kind === 'file' ? m.setting_from_file() : setting.hint?.()}
	error={problem && m.setting_not_saved({ problem, value: inWords(value) })}
	inline={control.kind === 'switch'}
	group={control.kind === 'file'}
	changedFrom={changed ? inWords(defaultOf(id, projectStore.config, schema)) : null}
	affects={setting.affects?.()}
	onreset={() => resetValue(id, projectStore.config, schema)}
>
	{#snippet children(field)}
		{#if control.kind === 'number'}
			<NumberField
				{...field}
				{...rule}
				unit={control.unit?.()}
				placeholder={control.empty?.()}
				value={value as number | null}
				onchange={set}
				onproblem={(said) => (said ? problems.set(id, said) : problems.delete(id))}
			/>
		{:else if control.kind === 'switch'}
			<Switch
				{...field}
				aria-labelledby="{id}-label"
				checked={value === true}
				onCheckedChange={set}
			/>
		{:else if control.kind === 'choice'}
			<Select
				{...field}
				value={value as string}
				onvalue={set}
				options={control.options.map((option) => ({ ...option, label: option.label() }))}
				class="max-w-sm"
			/>
		{/if}
	{/snippet}
</SettingRow>
