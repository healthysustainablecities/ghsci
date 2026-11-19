// How a Condition is painted — the single answer, replacing three hand-rolled
// status-dot implementations (this pill's own table, the workflow model's, and
// the dashboard's). Words and semantics live in #lib/workflow/vocabulary; only
// the classes are here, and they resolve to the --ok/--busy/--attention tokens
// in app.css rather than to Tailwind palette steps.
import type { Condition } from '#lib/workflow/vocabulary.js';

const DOT: Record<Condition, string> = {
	none: 'bg-muted-foreground/35 forced-colors:bg-[GrayText]',
	ok: 'bg-ok forced-colors:bg-[CanvasText]',
	busy: 'bg-busy forced-colors:bg-[CanvasText]',
	attention: 'bg-attention forced-colors:bg-[CanvasText]',
	error: 'bg-destructive forced-colors:bg-[CanvasText]'
};

// Text needs more contrast than a dot, so it uses the lighter -foreground pair.
// The old version hand-patched `text-amber-600 dark:text-amber-400` per colour
// because the palette steps were not equally light; the tokens make one rule do.
const TEXT: Record<Condition, string> = {
	none: 'text-muted-foreground',
	ok: 'text-ok-foreground',
	busy: 'text-busy-foreground',
	attention: 'text-attention-foreground',
	error: 'text-destructive'
};

export function conditionDotClass(condition: Condition): string {
	return DOT[condition];
}

export function conditionTextClass(condition: Condition): string {
	return TEXT[condition];
}
