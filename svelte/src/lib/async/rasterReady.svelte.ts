/** How long a new raster is waited for: the last one stays on the map until then. */
export const RASTER_WAIT_MS = 2_500;

/** Whether the rasters at `urls` (their TileJSON) can take the map: the tiles of all are
 *  in, or they have had their time, so a switch never paints a blank map nor waits for
 *  ever. With no address there is nothing to wait for. Call during component init. */
export function rasterReady(
	urls: () => readonly string[],
	complete: () => boolean = () => true
): {
	readonly ready: boolean;
	/** The map has the tiles of `url`, one of `urls`. */
	tilesReady(url: string): void;
} {
	// One text, so that the same addresses given again are no change.
	const awaited = $derived(urls().join(' '));
	let loaded = $state.raw<readonly string[]>([]);
	let expired = $state<string | null>(null);
	$effect(() => {
		expired = null;
		loaded = [];
		if (!awaited) return;
		const late = awaited;
		const timer = setTimeout(() => (expired = late), RASTER_WAIT_MS);
		return () => clearTimeout(timer);
	});
	return {
		get ready() {
			if (!awaited || expired === awaited) return true;
			return urls().every((url) => loaded.includes(url)) && complete();
		},
		tilesReady(address) {
			if (urls().includes(address)) loaded = [...loaded, address];
		}
	};
}
