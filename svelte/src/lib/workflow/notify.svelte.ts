// "Notify me when it finishes": a wish kept per device, and the one place a
// notification is raised. Desktop only — a phone's browser freezes a background
// tab, so a notification there needs server push, which is a feature of its own.
import { readJson, writeJson } from '#lib/stores/_localStore.js';

const KEY = 'ghsci_run_notify';

class RunNotify {
	wanted = $state(readJson<boolean>(KEY, false));

	/** Whether this browser can raise a notification from the page at all. */
	get supported(): boolean {
		return typeof Notification !== 'undefined';
	}

	get on(): boolean {
		return this.wanted && this.supported && Notification.permission === 'granted';
	}

	/** Permission is asked here, when someone turns it on — never on load. */
	async set(next: boolean): Promise<void> {
		if (next && this.supported && Notification.permission !== 'granted') {
			next = (await Notification.requestPermission()) === 'granted';
		}
		this.wanted = next;
		writeJson(KEY, next);
	}

	show(title: string, body: string): void {
		if (!this.on) return;
		try {
			new Notification(title, { body, tag: 'ghsci-run', icon: '/favicon.svg' });
		} catch {
			// Android's Chrome has the API but refuses page notifications (they
			// need a service worker); the tab title and the return toast remain.
		}
	}
}

export const runNotify = new RunNotify();
