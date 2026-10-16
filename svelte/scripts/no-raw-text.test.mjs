// The template-text lint rule (eslint-rules/no-raw-text.js): run with
// `node --test 'scripts/*.test.mjs'`, as CI does.
import { RuleTester } from 'eslint';
import svelteParser from 'svelte-eslint-parser';
import noRawText from '../eslint-rules/no-raw-text.js';

const tester = new RuleTester({ languageOptions: { parser: svelteParser } });

tester.run('no-raw-text', noRawText, {
	valid: [
		{ code: '<p>{m.city_summary()}</p>' },
		{ code: '<span>·</span><span>—</span><span>%</span><span>3</span><span>×</span>' },
		{ code: '<button aria-label={m.close()}>×</button>' },
		{ code: '<div class="text-sm" data-testid="city-summary"></div>' },
		{ code: '<script>const label = "not template text";</script><p>{label}</p>' },
		{
			code: '<style>/* Not shown: the popup must not eat pointer events. */ p { color: red; }</style>'
		}
	],
	invalid: [
		{ code: '<p>City summary</p>', errors: [{ messageId: 'raw' }] },
		{ code: '<button title="Close the dialog">×</button>', errors: [{ messageId: 'raw' }] },
		{ code: '<input placeholder="Search indicators…" />', errors: [{ messageId: 'raw' }] },
		{ code: '<img alt="Study area" src="a.png" />', errors: [{ messageId: 'raw' }] },
		{
			code: '<span aria-label="Remove {name}">x</span>',
			errors: [{ messageId: 'raw' }]
		}
	]
});
