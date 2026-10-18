// One wall clock for everything that shows a running time.
//
// The run's start instants come with the 1.5 s poll, but a duration that moved
// in 1.5 s jumps reads as a stuttering timer, so readers tick locally. They used
// to keep an interval each; this is one interval, alive only while something
// reads `clock.now` inside an effect or template, and gone when nothing does.
import { createSubscriber } from 'svelte/reactivity';

let now = Date.now();
let ticking = false;

const subscribe = createSubscriber((update) => {
	ticking = true;
	now = Date.now();
	const tick = setInterval(() => {
		now = Date.now();
		update();
	}, 1000);
	return () => {
		ticking = false;
		clearInterval(tick);
	};
});

export const clock = {
	/** Milliseconds since the epoch, to the second while read reactively. */
	get now(): number {
		subscribe();
		// A read outside any effect has no subscription to keep `now` fresh.
		return ticking ? now : Date.now();
	}
};
