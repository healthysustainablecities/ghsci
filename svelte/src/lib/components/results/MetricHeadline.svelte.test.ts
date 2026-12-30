import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get }, apiFetch: vi.fn() }));

import Harness from '#lib/test/MetricHeadlineHarness.svelte';

const metric = (key: string, topic: string, slug: string) => ({
	key,
	topic,
	topic_label: topic,
	group_label: null,
	display: 'shown',
	grains: [{ grain: 'region', slug }]
});

beforeEach(() => {
	get.mockImplementation((path: string) =>
		Promise.resolve({
			data: path.endsWith('/metrics')
				? {
						items: [
							metric('green', 'green_space', 'green_cover_pct'),
							metric('heat', 'urban_heat', 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable'),
							metric('other', 'city_profile', 'region_street_intersections')
						]
					}
				: {
						figures: [
							{ slug: 'green_cover_pct', value: 42, walk: null },
							{ slug: 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable', value: 17, walk: null },
							{ slug: 'region_street_intersections', value: 9000, walk: null }
						]
					},
			error: undefined,
			response: { status: 200 }
		})
	);
});

const show = (metricKey: string) =>
	render(Harness, {
		client: new QueryClient(),
		pill: { projectId: 'p1', metricKey, version: 'v', config: {} as never, outdated: false }
	});
const pill = () => document.querySelector('[data-slot="metric-headline"]');

test.each([
	['green', '42% of the study area is green in satellite images'],
	['heat', '17% of residents live in the most heat-vulnerable areas']
])('says the figure of %s as the Overview does', async (key, sentence) => {
	await show(key);
	await expect.poll(() => pill()?.textContent?.replace(/\s+/g, ' ').trim()).toBe(sentence);
});

test('says nothing of a metric the Overview has no sentence for', async () => {
	await show('other');
	await expect.poll(() => get.mock.calls.length).toBeGreaterThan(1);
	await new Promise((resolve) => setTimeout(resolve, 50));
	expect(pill()).toBeNull();
});
