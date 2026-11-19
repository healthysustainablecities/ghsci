// The `ghsci` ESLint plugin: one plugin object shared by every config block
// in eslint.config.js. Later tasks add rules here rather than defining new
// ad hoc plugin objects.

import noRawText from './no-raw-text.js';
import noOutlineNone from './no-outline-none.js';
import mainLandmarkInShellOnly from './main-landmark-in-shell-only.js';
import noPxFontSize from './no-px-font-size.js';
import tableSemantics from './table-semantics.js';

export default {
	rules: {
		'no-raw-text': noRawText,
		'no-outline-none': noOutlineNone,
		'main-landmark-in-shell-only': mainLandmarkInShellOnly,
		'no-px-font-size': noPxFontSize,
		'table-semantics': tableSemantics
	}
};
