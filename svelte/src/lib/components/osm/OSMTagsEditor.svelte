<script lang="ts">
	import { Button, TextInput } from 'carbon-components-svelte';
	import Add from 'carbon-icons-svelte/lib/Add.svelte';
	import TrashCan from 'carbon-icons-svelte/lib/TrashCan.svelte';

	type TagValue = string | boolean | string[];

	interface TagEntry {
		id: string;
		key: string;
		value: TagValue;
		keyError?: string;
		valueError?: string;
	}

	const MAX_KEY_LENGTH = 255;
	const OSM_KEY_PATTERN = /^[a-z0-9_]+$/;

	let {
		value = {},
		onchange,
		disabled = false,
		readonly = false,
		maxTags = 50,
		debounceMs = 150
	}: {
		value?: Record<string, TagValue>;
		onchange?: (tags: Record<string, TagValue>) => void;
		disabled?: boolean;
		readonly?: boolean;
		maxTags?: number;
		debounceMs?: number;
	} = $props();

	let tags = $state<TagEntry[]>([]);
	let debounceTimer: ReturnType<typeof setTimeout>;

	const generateId = () => `tag-${Date.now()}-${Math.random().toString(36).slice(2, 11)}`;

	function sanitizeKey(key: string): string {
		return key.trim().replace(/\s+/g, '_').toLowerCase();
	}

	function validateKey(key: string): string | undefined {
		const trimmed = key.trim();
		if (!trimmed) return 'Key cannot be empty';
		if (trimmed.length > MAX_KEY_LENGTH) return `Key too long (max ${MAX_KEY_LENGTH})`;
		if (!OSM_KEY_PATTERN.test(sanitizeKey(trimmed))) return 'Invalid characters';
		return undefined;
	}

	function validateValue(val: TagValue): string | undefined {
		if (Array.isArray(val)) {
			if (val.length === 0) return 'List cannot be empty';
			if (val.some((item) => !item || typeof item !== 'string')) return 'Invalid list items';
		}
		return undefined;
	}

	function parseValue(strVal: string): TagValue {
		const trimmed = strVal.trim();
		if (!trimmed) return '';

		const lower = trimmed.toLowerCase();
		if (lower === 'true') return true;
		if (lower === 'false') return false;

		if (trimmed.startsWith('[') && trimmed.endsWith(']')) {
			try {
				const parsed = JSON.parse(trimmed);
				if (Array.isArray(parsed)) {
					const items = parsed.map((v) => String(v).trim()).filter((v) => v);
					return items.length > 0 ? items : '';
				}
			} catch {}
		}

		return trimmed;
	}

	function valueToString(val: TagValue): string {
		if (val == null) return '';
		if (typeof val === 'boolean') return String(val);
		if (Array.isArray(val)) return `[${val.join(', ')}]`;
		return String(val);
	}

	function detectType(val: TagValue): 'boolean' | 'list' | 'string' {
		if (typeof val === 'boolean') return 'boolean';
		if (Array.isArray(val)) return 'list';
		return 'string';
	}

	function createEmptyTag(): TagEntry {
		return { id: generateId(), key: '', value: '' };
	}

	// Initialize from value prop
	$effect(() => {
		const hasValue = value && Object.keys(value).length > 0;
		if (hasValue && tags.length === 0) {
			tags = Object.entries(value).map(([key, val]) => ({
				id: generateId(),
				key,
				value: typeof val === 'string' ? val : valueToString(val)
			}));
		} else if (!hasValue && tags.length === 0) {
			tags = [createEmptyTag()];
		}
	});

	// Build output dictionary
	const outputDict = $derived.by(() => {
		const dict: Record<string, TagValue> = {};
		const seen = new Set<string>();

		for (const entry of tags) {
			const key = sanitizeKey(entry.key);
			if (!key || seen.has(key)) continue;
			seen.add(key);

			// Parse value - convert "true"/"false" strings to booleans, handle lists, etc.
			const val = entry.value || '';
			if (typeof val === 'string') {
				const parsed = parseValue(val);
				dict[key] = parsed;
			} else {
				dict[key] = val;
			}
		}

		return dict;
	});

	// Find duplicate keys
	const duplicateKeys = $derived.by(() => {
		const seen = new Set<string>();
		const dupes = new Set<string>();

		for (const entry of tags) {
			const key = sanitizeKey(entry.key);
			if (key) {
				if (seen.has(key)) dupes.add(key);
				seen.add(key);
			}
		}
		return dupes;
	});

	const isMaxReached = $derived(tags.length >= maxTags);

	// Trigger onchange with debounce
	function triggerChange() {
		clearTimeout(debounceTimer);
		debounceTimer = setTimeout(() => {
			onchange?.(outputDict);
		}, debounceMs);
	}

	function addTag() {
		if (disabled || readonly || isMaxReached) return;
		tags = [...tags, createEmptyTag()];
		triggerChange();
	}

	function removeTag(id: string) {
		if (disabled || readonly) return;
		tags = tags.filter((t) => t.id !== id);
		if (tags.length === 0) tags = [createEmptyTag()];
		triggerChange();
	}

	function handleKeyBlur(entry: TagEntry) {
		if (readonly) return;
		entry.key = sanitizeKey(entry.key);
		entry.keyError = validateKey(entry.key);
		triggerChange();
	}

	function handleValueBlur(entry: TagEntry) {
		if (readonly) return;
		entry.value = parseValue(entry.value as string);
		entry.valueError = validateValue(entry.value);
		triggerChange();
	}

	function getKeyError(entry: TagEntry): string {
		const sanitizedKey = sanitizeKey(entry.key);
		const isDuplicate = duplicateKeys.has(sanitizedKey);
		return entry.keyError || (isDuplicate ? 'Duplicate key' : '');
	}
</script>

<div class="tag-editor" class:disabled class:readonly>
	<div class="header">
		<h3>Tags</h3>
		<div class="header-actions">
			{#if tags.length > 0}
				<span class="tag-count">{tags.length} {tags.length === 1 ? 'tag' : 'tags'}</span>
			{/if}
			<Button
				size="small"
				kind="tertiary"
				on:click={addTag}
				disabled={disabled || readonly || isMaxReached}
			>
				<Add slot="icon" />
				Add Tag
			</Button>
		</div>
	</div>

	{#if isMaxReached}
		<div class="warning-banner">
			Maximum of {maxTags} tags reached
		</div>
	{/if}

	<div class="tags-list">
		{#each tags as entry (entry.id)}
			{@const type = detectType(entry.value)}
			{@const keyErrorText = getKeyError(entry)}
			{@const hasError = !!keyErrorText || !!entry.valueError}

			<div class="tag-row" class:has-error={hasError}>
				<div class="key-input">
					<TextInput
						labelText="Key"
						placeholder="tag_name"
						bind:value={entry.key}
						invalid={!!keyErrorText}
						invalidText={keyErrorText}
						{disabled}
						{readonly}
						size="sm"
						on:blur={() => handleKeyBlur(entry)}
					/>
				</div>

				<div class="value-input">
					<TextInput
						labelText="Value"
						placeholder={'value or value1, value2, value3 or true'}
						bind:value={entry.value as string}
						invalid={!!entry.valueError}
						invalidText={entry.valueError || ''}
						{disabled}
						{readonly}
						size="sm"
						on:blur={() => handleValueBlur(entry)}
					/>
				</div>

				<div class="actions">
					<Button
						kind="ghost"
						size="small"
						iconDescription="Remove"
						disabled={disabled || readonly}
						on:click={() => removeTag(entry.id)}
					>
						<TrashCan slot="icon" />
					</Button>
				</div>
			</div>
		{/each}
	</div>

	<div class="output">
		<div class="output-label">Output:</div>
		<pre style="background-color: black;">{JSON.stringify(outputDict, null, 2)}</pre>
	</div>
</div>

<style>
	.tag-editor {
		width: 100%;
		padding: 1rem;
	}

	.tag-editor.disabled {
		opacity: 0.6;
		pointer-events: none;
	}

	.tag-editor.readonly {
		opacity: 0.8;
	}

	.header {
		display: flex;
		justify-content: space-between;
		align-items: center;
		margin-bottom: 1rem;
		gap: 1rem;
		flex-wrap: wrap;
	}

	.header h3 {
		margin: 0;
		font-size: 0.875rem;
		font-weight: 600;
	}

	.header-actions {
		display: flex;
		align-items: center;
		gap: 0.5rem;
	}

	.tag-count {
		font-size: 0.75rem;
		color: var(--cds-text-secondary);
		padding: 0.125rem 0.5rem;
	}

	.warning-banner {
		padding: 0.5rem;
		margin-bottom: 1rem;
		border-left: 3px solid var(--cds-support-warning);
		font-size: 0.75rem;
	}

	.tags-list {
		display: flex;
		flex-direction: column;
		gap: 0.5rem;
	}

	.tag-row {
		display: grid;
		grid-template-columns: 1fr 1fr auto;
		gap: 0.5rem;
		align-items: center;
		padding: 0.5rem;
		border: 1px solid var(--cds-border-subtle);
		border-radius: 4px;
	}

	.tag-row:hover {
		border-color: var(--cds-border-strong);
	}

	.tag-row.has-error {
		border-color: var(--cds-support-error);
	}

	.actions {
		display: flex;
		align-items: center;
	}

	.output {
		margin-top: 1.5rem;
		padding-top: 1rem;
		border-top: 1px solid var(--cds-border-subtle);
	}

	.output-label {
		font-size: 0.75rem;
		font-weight: 600;
		color: var(--cds-text-secondary);
		margin-bottom: 0.5rem;
	}

	.output pre {
		font-family: 'IBM Plex Mono', monospace;
		font-size: 0.75rem;
		background: var(--cds-field);
		border: 1px solid var(--cds-border-subtle);
		border-radius: 4px;
		padding: 0.75rem;
		margin: 0;
		max-height: 200px;
		overflow-y: auto;
	}
</style>
