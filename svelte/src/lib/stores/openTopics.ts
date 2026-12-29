// Which topics of the indicator list are open, in this browser: the topics are the same
// in every city, so it is one choice for all projects.
import { readJson, writeJson } from './_localStore';

const KEY = 'ghsci_open_topics_v1';

export function loadOpenTopics(): string[] {
	const saved = readJson<unknown>(KEY, []);
	return Array.isArray(saved) ? saved.filter((topic) => typeof topic === 'string') : [];
}

export const saveOpenTopics = (topics: readonly string[]): void => writeJson(KEY, topics);
