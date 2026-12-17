import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import FeatureTooltip from './FeatureTooltip.svelte';
import { fmt, type TooltipDescriptor } from './tooltip';

test('renders the title + formatted, non-empty rows (empty fields dropped)', async () => {
	const descriptor: TooltipDescriptor = {
		title: (p) => (p.name as string) ?? 'Open space',
		fields: [
			{ key: 'function', label: 'Type' },
			{ key: 'area_ha', label: 'Area', format: fmt.ha },
			{ key: 'missing', label: 'Missing' }
		]
	};
	const screen = await render(FeatureTooltip, {
		descriptor,
		properties: { name: 'Central Park', function: 'Park', area_ha: 1.23 }
	});
	await expect.element(screen.getByText('Central Park')).toBeInTheDocument();
	await expect.element(screen.getByText('Type')).toBeInTheDocument();
	// `exact` so it doesn't also match the title "Central Park".
	await expect.element(screen.getByText('Park', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('1.2 ha')).toBeInTheDocument();
	// The empty field renders no row at all.
	expect(screen.getByText('Missing').query()).toBeNull();
});

test('resolves dotted keys, and renders no heading when the descriptor has none', async () => {
	const descriptor: TooltipDescriptor = { fields: [{ key: 'addr.full', label: 'Address' }] };
	const screen = await render(FeatureTooltip, {
		descriptor,
		properties: { addr: { full: '12 Main St' } }
	});
	await expect.element(screen.getByText('12 Main St')).toBeInTheDocument();
	expect(screen.container.querySelector('p')).toBeNull();
});

test('the minimal descriptor — { fields: [{ key, label }] } — renders (the easy-add path)', async () => {
	const screen = await render(FeatureTooltip, {
		descriptor: { fields: [{ key: 'pop', label: 'Population' }] },
		properties: { pop: '1,234' }
	});
	await expect.element(screen.getByText('Population')).toBeInTheDocument();
	await expect.element(screen.getByText('1,234')).toBeInTheDocument();
});

test('a card whose value is being updated says so', async () => {
	const props = {
		descriptor: { fields: [{ key: 'pop', label: 'Population' }] },
		properties: { pop: 1 }
	};
	const screen = await render(FeatureTooltip, props);
	expect(screen.getByText('This value is being updated.').query()).toBeNull();
	await screen.rerender({ ...props, updating: true });
	await expect.element(screen.getByText('This value is being updated.')).toBeVisible();
});
