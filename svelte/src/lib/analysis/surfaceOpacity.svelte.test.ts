import { beforeEach, expect, test } from 'vitest';
import { SurfaceOpacity } from './surfaceOpacity.svelte';

beforeEach(() => localStorage.removeItem('ghsci-surface-opacity'));

test('defaults to 0.85', () => {
	expect(new SurfaceOpacity().value).toBe(0.85);
});

test('clamps to 0.1–1 and persists', () => {
	const s = new SurfaceOpacity();
	s.set(2);
	expect(s.value).toBe(1);
	expect(localStorage.getItem('ghsci-surface-opacity')).toBe('1');
	s.set(0);
	expect(s.value).toBe(0.1);
	s.set(0.4);
	expect(new SurfaceOpacity().value).toBe(0.4);
});

test('ignores a junk saved value', () => {
	localStorage.setItem('ghsci-surface-opacity', '"abc"');
	expect(new SurfaceOpacity().value).toBe(0.85);
});
