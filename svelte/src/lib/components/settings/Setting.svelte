<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { FieldControl } from '#lib/components/ui/field/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { NumberField } from '#lib/components/ui/number-field/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { settingsSchema } from '#lib/settings/context.js';
	import {
		defaultOf,
		isChanged,
		problems,
		resetValue,
		setValue,
		valueOf
	} from '#lib/settings/draft.svelte.js';
	import { needs } from '#lib/settings/readiness.js';
	import { settingOf, type SettingId } from '#lib/settings/registry.js';
	import { numberRuleAt } from '#lib/settings/schema.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { formatNumber } from '#lib/utils.js';
	import SettingRow from './SettingRow.svelte';

	// A setting by its name in the registry, which says what control it gets: it reads and
	// writes the open project's draft. A page gives the control of one that is its own.
	let {
		id,
		hint,
		error,
		children: own
	}: {
		id: SettingId;
		/** In place of the registry's, where it follows what is chosen. */
		hint?: string;
		error?: string | null;
		children?: Snippet<[FieldControl]>;
	} = $props();

	const readSchema = settingsSchema();
	const schema = $derived(readSchema());
	const setting = $derived(settingOf(id));
	const control = $derived(setting.control);
	const value = $derived(valueOf(id, projectStore.config, schema));
	const rule = $derived(setting.stored ? { min: 0 } : numberRuleAt(schema, setting.path));
	const changed = $derived(isChanged(id, projectStore.config, schema));

	function inWords(shown: unknown): string {
		if (control.kind === 'choice')
			return control.options.find((option) => option.value === shown)?.label() ?? String(shown);
		if (control.kind === 'switch') return shown ? m.setting_on() : m.setting_off();
		if (control.kind === 'text') return String(shown || control.empty?.() || '');
		if (control.kind === 'number') {
			if (shown == null) return control.empty?.() ?? m.setting_none();
			const number = formatNumber(Number(shown), { useGrouping: false });
			return control.unit ? `${number} ${control.unit()}` : number;
		}
		return '';
	}

	const set = (next: unknown) => setValue(id, projectStore.config, next);
	const say = (said: string | null) => (said ? problems.set(id, said) : problems.delete(id));
	const problem = $derived(problems.get(id));

	// A text as it is typed, which may be stored in another form, until the field is left.
	let typed = $state<string | null>(null);
	function write(text: string): void {
		typed = text;
		const said = (control.kind === 'text' && control.check?.(text)) || null;
		say(said);
		if (!said) set(text);
	}
	// What was typed goes with its field.
	$effect(() => () => void problems.delete(id));
</script>

<SettingRow
	{id}
	label={setting.label()}
	hint={control.kind === 'file' ? m.setting_from_file() : (hint ?? setting.hint?.())}
	error={problem ? m.setting_not_saved({ problem, value: inWords(value) }) : error}
	inline={control.kind === 'switch'}
	group={control.kind === 'file' || control.kind === 'group'}
	needed={needs(projectStore.config).includes(id)}
	changedFrom={changed ? inWords(defaultOf(id, projectStore.config, schema)) : null}
	affects={setting.affects?.()}
	onreset={() => resetValue(id, projectStore.config, schema)}
>
	{#snippet children(field)}
		{#if own}
			{@render own(field)}
		{:else if control.kind === 'number'}
			<NumberField
				{...field}
				{...rule}
				unit={control.unit?.()}
				placeholder={control.empty?.()}
				value={value as number | null}
				onchange={set}
				onproblem={say}
			/>
		{:else if control.kind === 'text'}
			{@const Control = control.rows ? Textarea : Input}
			<Control
				{...field}
				rows={control.rows}
				placeholder={control.empty?.()}
				value={typed ?? (value as string | null) ?? ''}
				oninput={(event: Event) => write((event.currentTarget as HTMLInputElement).value)}
				onblur={() => {
					if (!problem) typed = null;
				}}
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
