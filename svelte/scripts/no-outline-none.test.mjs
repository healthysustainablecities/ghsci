// The outline-none lint rule (eslint-rules/no-outline-none.js): run with
// `node --test 'scripts/*.test.mjs'`, as CI does.
import { RuleTester } from 'eslint';
import svelteParser from 'svelte-eslint-parser';
import noOutlineNone from '../eslint-rules/no-outline-none.js';

const tester = new RuleTester({ languageOptions: { parser: svelteParser } });

tester.run('no-outline-none', noOutlineNone, {
	valid: [
		{ code: '<button class="outline-hidden focus-visible:ring-2">x</button>' },
		{ code: '<script>const c = cn("outline-hidden", "ring-2");</script>' },
		{ code: '<div class="outline-none-ish"></div>' },
		{ code: '<script>const doc = "outline";</script>' }
	],
	invalid: [
		{ code: '<button class="outline-none">x</button>', errors: [{ messageId: 'outline' }] },
		{ code: '<a class="focus:outline-none">x</a>', errors: [{ messageId: 'outline' }] },
		{ code: '<a class="md:focus-visible:!outline-none">x</a>', errors: [{ messageId: 'outline' }] },
		{
			code: '<script>const c = cn("ring-2 outline-none");</script>',
			errors: [{ messageId: 'outline' }]
		},
		{
			code: '<script>const c = `px-2 ${x} focus-visible:outline-none`;</script>',
			errors: [{ messageId: 'outline' }]
		}
	]
});
