// Words written straight into a Svelte template, instead of a message.
//
// Every user-visible string belongs in messages/en.json, so each language can
// translate it (docs/architecture/18_FRONTEND_ARCHITECTURE.md, i18n). This flags
// template text and the attributes a screen reader or tooltip shows. Symbols,
// numbers and single letters (·, —, ×, %, 3) pass: only text with a word in it
// needs translating.
//
// Local rather than @intlify/eslint-plugin-svelte's `no-raw-text`: that plugin
// declares ESLint 9 only and has not been released since March 2025.
//
// The ~1,000 strings that predate the rule are frozen in eslint-suppressions.json
// (ESLint bulk suppressions): new text must be a message, and a file whose strings
// are migrated drops its entries with `npx eslint --prune-suppressions`.

const SHOWN_ATTRIBUTES = new Set([
	'title',
	'aria-label',
	'aria-description',
	'aria-placeholder',
	'aria-roledescription',
	'aria-valuetext',
	'placeholder',
	'alt',
	'label'
]);

const hasWord = (text) => /\p{L}{2,}/u.test(text);

/** @type {import('eslint').Rule.RuleModule} */
export default {
	meta: {
		type: 'problem',
		docs: { description: 'Require user-visible template text to come from a message' },
		messages: { raw: 'Move "{{text}}" into messages/en.json and render it with m.…().' },
		schema: []
	},
	create(context) {
		const report = (node, text) =>
			context.report({
				node,
				messageId: 'raw',
				data: { text: text.trim().replace(/\s+/g, ' ').slice(0, 40) }
			});
		return {
			SvelteText(node) {
				// A <style> block's CSS (comments included) is text to the parser, not copy.
				if (node.parent?.type === 'SvelteStyleElement') return;
				if (hasWord(node.value)) report(node, node.value);
			},
			SvelteAttribute(node) {
				if (!SHOWN_ATTRIBUTES.has(node.key.name)) return;
				for (const part of node.value) {
					if (part.type === 'SvelteLiteral' && hasWord(part.value)) report(part, part.value);
				}
			}
		};
	}
};
