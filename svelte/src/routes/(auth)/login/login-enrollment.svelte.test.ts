// Real styles (app.css): the layout under test is Tailwind's, which an unstyled
// component test cannot see.
import '../../../app.css';
import { page as browser, userEvent } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { afterAll, beforeEach, expect, test, vi } from 'vitest';

import { authStore } from '#lib/stores/auth.svelte.js';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/login') } }));
vi.mock('$app/paths', () => ({ match: async () => null }));

// 128-bit codes, as the server issues them since SEC-8.
const CODES = Array.from({ length: 10 }, (_, i) => `${i}f9a-0c2e-77d1-b4e0-19aa-c3f2-5e6b-d08${i}`);

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: { providers: [] } }),
		POST: vi.fn(async (path: string) =>
			path === '/api/v1/auth/totp/enroll'
				? {
						response: { status: 200 },
						data: {
							provisioning_uri: 'otpauth://totp/GHSCI:a%40b.c?secret=JBSWY3DPEHPK3PXP&issuer=GHSCI',
							recovery_codes: CODES
						}
					}
				: { data: { email: 'a@b.c', mfa_required: true } }
		)
	}
}));

import LoginPage from './+page.svelte';

// One browser context serves every test file: put the viewport back.
const DEFAULT_VIEWPORT = [window.innerWidth, window.innerHeight] as const;
afterAll(async () => {
	await browser.viewport(DEFAULT_VIEWPORT[0], DEFAULT_VIEWPORT[1]);
});

// A sign-in leaves the store mid-challenge, which opens the next render on the
// code step.
beforeEach(() => authStore.clear());

async function enroll() {
	const screen = await render(LoginPage);
	await screen.getByLabelText('Email').fill('a@b.c');
	await screen.getByLabelText('Password', { exact: true }).fill('correct horse');
	await userEvent.keyboard('{Enter}');
	const list = screen.getByRole('list', { name: /recovery codes/i });
	await expect.element(list).toBeVisible();
	return list.getByRole('listitem').elements();
}

/** The distinct line tops of a code's groups: one per line it takes. */
function lines(item: Element): number {
	const tops = [...item.querySelectorAll('span')].map((s) => s.getBoundingClientRect().top);
	return new Set(tops.map(Math.round)).size;
}

test('each recovery code is one numbered line, copied as issued', async () => {
	await browser.viewport(1280, 800);
	const items = await enroll();
	expect(items.map((li) => li.textContent?.replace(/\s/g, ''))).toEqual(CODES);
	for (const li of items) expect(lines(li)).toBe(1);
	expect(getComputedStyle(items[0].parentElement!).listStyleType).toBe('decimal');
});

test('the setup QR keeps its own colours in forced colours', async () => {
	await enroll();
	const qr = document.querySelector('svg[aria-label="Authenticator setup QR code"]')!;
	const style = getComputedStyle(qr);
	expect(style.forcedColorAdjust).toBe('none');
	expect(style.backgroundColor).toBe('rgb(255, 255, 255)');
});

test('on a narrow phone a code wraps between groups, and the page never scrolls sideways', async () => {
	await browser.viewport(320, 640);
	const items = await enroll();
	expect(items.map((li) => li.textContent?.replace(/\s/g, ''))).toEqual(CODES);
	for (const li of items) {
		expect(lines(li)).toBeLessThanOrEqual(2);
		// Every group is whole on its line: four digits and its hyphen.
		for (const span of li.querySelectorAll('span')) {
			expect(span.getClientRects()).toHaveLength(1);
			expect(span.textContent).toMatch(/^[0-9a-f]{4}-?$/);
		}
	}
	expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(window.innerWidth);
});
