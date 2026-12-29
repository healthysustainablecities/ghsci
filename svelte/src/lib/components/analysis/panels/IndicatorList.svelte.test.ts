import { render } from 'vitest-browser-svelte';
import { page, userEvent } from 'vitest/browser';
import { beforeEach, expect, test, vi } from 'vitest';
import { expectConsoleOutput } from '#lib/test/consoleGuard.js';
import { placed } from '#lib/test/topics.js';
import IndicatorList from './IndicatorList.svelte';
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';

const catalogue = () => [
	placed('food', 'Food market', 'access', 'food_shops', 'Access to a fresh food market'),
	placed('shop', 'Convenience store', 'access', 'food_shops', 'Access to a convenience store'),
	placed('stop', 'Any stop', 'access', 'public_transport', 'Access to any public transport'),
	placed('pub', 'Pub', 'access', 'eating_out', 'Access to a pub'),
	placed('walk', 'Walkability index', 'walkability', null, 'Walkability'),
	placed('people', 'Population density', 'walkability', 'density')
];

const workspace = (selectedFamilyKey: string | null, selectFamily = (_: string) => {}) =>
	({ metrics: catalogue(), selectedFamilyKey, selectFamily }) as unknown as AnalysisWorkspace;

const topic = (name: string) => page.getByRole('button', { name: new RegExp(`^${name}\\b`) });
const line = (name: string) => page.getByRole('button', { name, exact: true });
const search = () => page.getByRole('searchbox', { name: 'Search indicators' });
const expanded = (name: string, open: boolean) =>
	expect.element(topic(name).first()).toHaveAttribute('aria-expanded', String(open));

beforeEach(() => localStorage.clear());

test('on arrival only the topic of the mapped indicator is open', async () => {
	await render(IndicatorList, { workspace: workspace('walk') });
	await expanded('Walkability', true);
	await expanded('Access', false);
	await expect.element(page.getByText('Food market')).not.toBeInTheDocument();
});

test('a closed topic says how many it holds, or the chosen one', async () => {
	await render(IndicatorList, { workspace: workspace('walk') });
	await expect.element(topic('Access')).toHaveTextContent('Access 4');
	await topic('Walkability').first().click();
	await expect.element(topic('Walkability')).toHaveTextContent('Walkability Walkability index');
});

test('open topics are remembered', async () => {
	const first = await render(IndicatorList, { workspace: workspace('walk') });
	await topic('Access').click();
	await first.unmount();
	await render(IndicatorList, { workspace: workspace('walk') });
	await expanded('Access', true);
	await expanded('Walkability', true);
});

test.each(['["density"]', '{', '{"a":1}'])('a saved %s changes nothing', async (saved) => {
	if (saved === '{') expectConsoleOutput(/Failed to read "ghsci_open_topics_v1"/);
	localStorage.setItem('ghsci_open_topics_v1', saved);
	await render(IndicatorList, { workspace: workspace('walk') });
	await expanded('Walkability', true);
	await expanded('Access', false);
});

test('choosing elsewhere opens its topic; the same choice read again does not', async () => {
	const screen = await render(IndicatorList, { workspace: workspace('walk') });
	await screen.rerender({ workspace: workspace('food') });
	await expanded('Access', true);
	await expect.element(line('Food market')).toHaveAttribute('aria-pressed', 'true');
	await topic('Access').click();
	await screen.rerender({ workspace: workspace('food') });
	await expanded('Access', false);
});

test('a mapped indicator that is not listed opens nothing', async () => {
	await render(IndicatorList, { workspace: workspace('gone') });
	await expanded('Access', false);
	await expanded('Walkability', false);
});

test.each([null, 'hidden'])(
	'chosen again after %s, an indicator opens its topic',
	async (between) => {
		const screen = await render(IndicatorList, { workspace: workspace('walk') });
		await topic('Walkability').first().click();
		await expanded('Walkability', false);
		const other = workspace(between);
		other.metrics.push({ ...other.metrics[0], key: 'hidden', display: 'hidden' });
		await screen.rerender({ workspace: other });
		await expanded('Access', false);
		await screen.rerender({ workspace: workspace('walk') });
		await expanded('Walkability', true);
	}
);

test('search looks in closed topics, by short name, full name, group and topic', async () => {
	await render(IndicatorList, { workspace: workspace('walk') });
	for (const asked of ['market', 'fresh', 'food shops', 'ACCESS']) {
		await search().fill(asked);
		await expect.element(line('Food market')).toBeVisible();
	}
	await search().fill('zzz');
	await expect.element(page.getByText('Nothing matches “zzz”.')).toBeVisible();
	await search().fill('');
	await expanded('Access', false);
	await expanded('Walkability', true);
});

test('a change of indicator keeps the search and opens its topic once cleared', async () => {
	const screen = await render(IndicatorList, { workspace: workspace('walk') });
	await search().fill('pub');
	await screen.rerender({ workspace: workspace('food') });
	await expect.element(search()).toHaveValue('pub');
	await search().fill('');
	await expanded('Access', true);
});

test('Enter maps the row that starts with the text before one that only holds it', async () => {
	const selectFamily = vi.fn();
	await render(IndicatorList, { workspace: workspace('walk', selectFamily) });
	await search().click();
	await userEvent.keyboard('{Enter}');
	expect(selectFamily).not.toHaveBeenCalled();
	// "Any stop" is public transport.
	await search().fill('pub');
	await userEvent.keyboard('{Enter}');
	expect(selectFamily).toHaveBeenLastCalledWith('pub');
	await search().fill('transport');
	await userEvent.keyboard('{Enter}');
	expect(selectFamily).toHaveBeenLastCalledWith('stop');
});

test('slash and the arrows move between the search and the visible lines', async () => {
	await render(IndicatorList, { workspace: workspace('walk') });
	await userEvent.keyboard('/');
	await expect.element(search()).toHaveFocus();
	await userEvent.keyboard('{ArrowDown}');
	await expect.element(topic('Access')).toHaveFocus();
	await userEvent.keyboard('{ArrowDown}{ArrowDown}');
	await expect.element(line('Walkability index')).toHaveFocus();
	await userEvent.keyboard('{ArrowDown}{ArrowDown}');
	await expect.element(line('Population density')).toHaveFocus();
	await userEvent.keyboard('{ArrowUp}{ArrowUp}{ArrowUp}{ArrowUp}');
	await expect.element(search()).toHaveFocus();
});

test('a dot on what needs a look, and on the closed topic that holds it', async () => {
	await render(IndicatorList, {
		workspace: workspace('walk'),
		marks: new Map([
			['food', 'stale'],
			['shop', 'failed'],
			['walk', 'stale']
		] as const)
	});
	await expect.element(topic('Access').getByLabelText("Couldn't compute")).toBeInTheDocument();
	expect(topic('Access').getByRole('img').all()).toHaveLength(1);
	// Open, its rows say it.
	const open = page.getByRole('heading', { name: /^Walkability/ });
	expect(open.getByRole('img').query()).toBeNull();
	await expect
		.element(page.getByRole('button', { name: /^Walkability index/ }).getByLabelText('Out of date'))
		.toBeInTheDocument();
	// Closed over the chosen one: its name and the dot.
	await open.getByRole('button').click();
	await expect.element(open).toHaveTextContent('Walkability Walkability index');
	await expect.element(open.getByLabelText('Out of date')).toBeInTheDocument();
});

test('the chosen row is pressed and has a check; choosing maps it', async () => {
	const selectFamily = vi.fn();
	await render(IndicatorList, { workspace: workspace('walk', selectFamily) });
	await expect.element(line('Walkability index')).toHaveAttribute('aria-pressed', 'true');
	expect(line('Walkability index').element().querySelector('svg')).not.toBeNull();
	await expect.element(line('Population density')).toHaveAttribute('aria-pressed', 'false');
	await line('Population density').click();
	expect(selectFamily).toHaveBeenCalledWith('people');
});

test('muted shows no choice', async () => {
	await render(IndicatorList, { workspace: workspace('walk'), muted: true });
	await expect.element(line('Walkability index')).toHaveAttribute('aria-pressed', 'false');
	expect(line('Walkability index').element().querySelector('svg')).toBeNull();
});

test('a group names its rows; those without one are named by their topic', async () => {
	await render(IndicatorList, { workspace: workspace('walk') });
	const density = page.getByRole('list', { name: 'Density' });
	await expect.element(density.getByText('Population density')).toBeVisible();
	await expect
		.element(
			page.getByRole('list', { name: 'Walkability', exact: true }).getByText('Walkability index')
		)
		.toBeVisible();
});
