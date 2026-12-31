<script lang="ts">
	import { tick, type Snippet } from 'svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Field, type FieldControl } from '#lib/components/ui/field/index.js';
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

	// A setting by its name in the registry, which says what control it gets: it reads and
	// writes the open project's draft. A page gives the control of one that is its own.
	// Under it, once it is changed: the default, what the change means and the way back.
	let {
		id,
		hint,
		error,
		onretry,
		children: own
	}: {
		id: SettingId;
		/** In place of the registry's, where it follows what is chosen. */
		hint?: string;
		error?: string | null;
		/** Reads again what the error is about. */
		onretry?: () => void;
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
	const shownError = $derived(
		problem ? m.setting_not_saved({ problem, value: inWords(value) }) : error
	);

	// A text as it is typed, which may be stored in another form, until the field is left.
	let typed = $state<string | null>(null);
	function write(text: string): void {
		typed = text;
		const said = (control.kind === 'text' && control.check?.(text)) || null;
		say(said);
		if (!said) set(text);
	}
	/** A link that is not in a sentence: a button's size on a touch screen. */
	const ALONE = 'px-0 pointer-coarse:min-h-11 pointer-coarse:min-w-11';

	/** Focus goes on to the setting: the button is gone with the change. */
	async function reset(): Promise<void> {
		resetValue(id, projectStore.config, schema);
		await tick();
		document.getElementById(id)?.focus({ preventScroll: true });
	}
	// What was typed goes with its field.
	$effect(() => () => void problems.delete(id));
</script>

{#snippet notes()}
	{#if onretry}
		<Button variant="link" size="xs" class={ALONE} onclick={onretry}>{m.try_again()}</Button>
	{/if}
	{#if !shownError && needs(projectStore.config).includes(id)}
		<p class="text-attention-foreground text-xs font-medium">{m.setting_needed()}</p>
	{/if}
	{#if changed}
		{const before = $derived(inWords(defaultOf(id, projectStore.config, schema)))}
		<div class="text-muted-foreground text-xs">
			<p class="flex flex-wrap items-center gap-x-2">
				{#if before}{m.setting_default({ value: before })}{/if}
				<Button
					variant="link"
					size="xs"
					class={ALONE}
					aria-label={m.setting_reset_label({ setting: setting.label() })}
					onclick={reset}
				>
					{m.setting_reset()}
				</Button>
			</p>
			{#if setting.affects}
				<p>{m.setting_not_comparable({ results: setting.affects() })}</p>
			{/if}
		</div>
	{/if}
{/snippet}

<Field
	{id}
	{notes}
	class="scroll-mt-20"
	label={setting.label()}
	about={setting.about?.()}
	hint={control.kind === 'file' ? m.setting_from_file() : (hint ?? setting.hint?.())}
	error={shownError}
	inline={control.kind === 'switch'}
	group={control.kind === 'file' || control.kind === 'group'}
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
			{const Control = $derived(control.rows ? Textarea : Input)}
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
</Field>
