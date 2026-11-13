import { expect, test } from 'vitest';
import { settingsSections } from './sections.js';

test('custom areas are a choice on the aggregation page, not a section of their own', () => {
	const slugs = settingsSections.map((s) => s.slug);
	expect(slugs).toContain('aggregation');
	expect(slugs).not.toContain('custom-areas');
});
