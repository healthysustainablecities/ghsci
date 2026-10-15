// When a source swapped in behind the visible one can be shown without a blank
// frame: every tile in view is loaded (or has failed) for the tiles and paint it
// was given. The results map loads a new tile URL into an idle source this way
// and flips to it only then, the way a double-buffered renderer swaps buffers.
//
// `isSourceLoaded` alone is not the signal. MapLibre reports an UNUSED source
// (no visible layer yet) as loaded, and a source whose tiles were just set has
// added no tiles until the next render decides which ones are in view. So the
// check starts at the first `render` after the swap was set up, then repeats as
// the source's tiles land (`sourcedata`), fail (`error`) or the map settles (`idle`).
import type { Map as MlMap } from 'maplibre-gl';

type SwapMap = Pick<MlMap, 'on' | 'off' | 'getSource' | 'isSourceLoaded'>;

/** Calls `onReady` once source `id` can be shown; the returned function cancels.
 *  Call it right after giving the source its new tiles or paint. */
export function whenSourceReady(map: SwapMap, id: string, onReady: () => void): () => void {
	let rendered = false;
	const check = () => {
		if (!rendered || !map.getSource(id) || !map.isSourceLoaded(id)) return;
		cancel();
		onReady();
	};
	const onRender = () => {
		rendered = true;
		check();
	};
	const onSource = (event: { type: string; sourceId?: string }) => {
		if (event.sourceId === id) check();
	};
	function cancel() {
		map.off('render', onRender);
		map.off('sourcedata', onSource);
		map.off('error', onSource);
		map.off('idle', check);
	}
	map.on('render', onRender);
	map.on('sourcedata', onSource);
	map.on('error', onSource);
	map.on('idle', check);
	return cancel;
}
