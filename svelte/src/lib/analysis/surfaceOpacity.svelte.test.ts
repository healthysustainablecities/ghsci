import { beforeEach, expect, test } from 'vitest';
import { MAP_DEFAULTS } from '#lib/components/map/mapDefaults.js';
import { SurfaceOpacity } from './surfaceOpacity.svelte';

beforeEach(() => localStorage.removeItem('ghsci_surface_opacity'));

test('opens at the map default', () => {
	expect(new SurfaceOpacity().value).toBe(MAP_DEFAULTS.surfaceOpacity);
});

test('clamps to 0.1–1 and persists', () => {
	const s = new SurfaceOpacity();
	s.set(2);
	expect(s.value).toBe(1);
	expect(localStorage.getItem('ghsci_surface_opacity')).toBe('1');
	s.set(0);
	expect(s.value).toBe(0.1);
	s.set(0.4);
	expect(new SurfaceOpacity().value).toBe(0.4);
});

test('ignores a junk saved value', () => {
	localStorage.setItem('ghsci_surface_opacity', '"abc"');
	expect(new SurfaceOpacity().value).toBe(MAP_DEFAULTS.surfaceOpacity);
});
