// How opaque the painted indicator surface is, 0.1–1. Device display state, kept
// in localStorage like the map prefs; written through synchronously by `set()`.
import { readJson, writeJson } from '../stores/_localStore';

const KEY = 'ghsci-surface-opacity';
const clamp = (v: number) => Math.min(1, Math.max(0.1, v));

class SurfaceOpacity {
	#value = $state(0.85);
	constructor() {
		const saved = readJson<unknown>(KEY, null);
		if (typeof saved === 'number' && Number.isFinite(saved)) this.#value = clamp(saved);
	}
	get value(): number {
		return this.#value;
	}
	set(v: number): void {
		if (!Number.isFinite(v)) return;
		this.#value = clamp(v);
		writeJson(KEY, this.#value);
	}
}

export const surfaceOpacity = new SurfaceOpacity();
export { SurfaceOpacity };
