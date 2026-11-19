// Font sizes are rem (see eslint-rules/no-px-font-size.js), so they scale
// with the root font size the way the user's browser/OS text-size setting
// changes it. This is the one test that proves it for real: it imports
// `app.css` so Tailwind's generated `.text-2xs` utility actually applies,
// then checks the computed size tracks a resized root rather than staying
// fixed.
import '../../app.css';
import { afterEach, expect, test } from 'vitest';

const DEFAULT_ROOT_FONT_SIZE = document.documentElement.style.fontSize;
afterEach(() => {
	document.documentElement.style.fontSize = DEFAULT_ROOT_FONT_SIZE;
});

test('text-2xs scales with the root font size', () => {
	const span = document.createElement('span');
	span.className = 'text-2xs';
	span.textContent = 'a';
	document.body.append(span);

	document.documentElement.style.fontSize = '20px';

	expect(getComputedStyle(span).fontSize).toBe('13.75px');

	span.remove();
});
