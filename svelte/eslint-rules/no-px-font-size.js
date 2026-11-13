// Font sizes are rem so they scale with the user's browser/OS text-size
// setting; a px font-size is fixed regardless of that setting. The smallest
// allowed size is `text-2xs` (0.6875rem, 11px at the default root size) — see
// docs/architecture/18_FRONTEND_ARCHITECTURE.md § Accessibility.

import { classTokenVisitors } from './_classTokens.js';

// A px size has an optional leading digit (`.5px` is as fixed as `0.5px`).
const PX_SIZE = '\\d*\\.?\\d+px';

// Also the `length:` type hint and a `/line-height` modifier: `text-[length:11px]`,
// `text-[11px]/[1.4]`.
const PX_FONT_SIZE_UTILITY = new RegExp(`^text-\\[(length:)?${PX_SIZE}\\](/.*)?$`);
// The arbitrary-property class token, e.g. `[font-size:12px]` (`md:[font-size:12px]`
// once `utilityOf` has stripped the variant prefix — see _classTokens.js).
const PX_FONT_SIZE_ARBITRARY_PROPERTY = new RegExp(`^\\[font-size:${PX_SIZE}\\]$`);
// Shared with scripts/css-guards.test.mjs, which applies it to every src/**/*.css
// file. Matches `font-size:` and the `font` shorthand (`font: 12px/1.2 sans-serif`,
// where the size can sit after style/variant/weight keywords) but not
// `font-family:`, whose `-family` doesn't match the optional `-size`.
export const PX_FONT_SIZE_DECLARATION = new RegExp(`font(-size)?:\\s*[^;]*${PX_SIZE}`);

/** @type {import('eslint').Rule.RuleModule} */
export default {
	meta: {
		type: 'problem',
		docs: { description: "Disallow px font sizes; use rem so text follows the user's setting" },
		messages: {
			px: "Font sizes are rem so they follow the user's setting: use text-2xs/text-xs/… or text-[<n>rem]."
		},
		schema: []
	},
	create(context) {
		return {
			...classTokenVisitors((node, token, utility) => {
				if (PX_FONT_SIZE_UTILITY.test(utility) || PX_FONT_SIZE_ARBITRARY_PROPERTY.test(utility)) {
					context.report({ node, messageId: 'px' });
				}
			}),
			SvelteStyleElement(node) {
				const text = node.children[0]?.value ?? '';
				if (PX_FONT_SIZE_DECLARATION.test(text)) {
					context.report({ node, messageId: 'px' });
				}
			}
		};
	}
};
