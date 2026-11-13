// Font sizes are rem so they scale with the user's browser/OS text-size
// setting; a px font-size is fixed regardless of that setting. The smallest
// allowed size is `text-2xs` (0.6875rem, 11px at the default root size) — see
// docs/architecture/18_FRONTEND_ARCHITECTURE.md § Accessibility.

import { classTokenVisitors } from './_classTokens.js';

// Also the `length:` type hint and a `/line-height` modifier: `text-[length:11px]`,
// `text-[11px]/[1.4]`.
const PX_FONT_SIZE_UTILITY = /^text-\[(length:)?\d+(\.\d+)?px\](\/.*)?$/;
// Shared with scripts/css-guards.test.mjs, which applies it to app.css.
export const PX_FONT_SIZE_DECLARATION = /font-size:\s*\d+(\.\d+)?px/;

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
				if (PX_FONT_SIZE_UTILITY.test(utility)) {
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
