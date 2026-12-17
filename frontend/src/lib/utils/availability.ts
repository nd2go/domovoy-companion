export const stockStates = {
	available: ['Available', 'Доступно'],
	in_use: ['In use', 'В использовании'],
	stored: ['Stored', 'На хранении'],
	lent: ['Lent', 'Выдано'],
	repair: ['Under repair', 'В ремонте'],
	lost: ['Lost', 'Потеряно'],
	sold: ['Sold', 'Продано'],
	discarded: ['Discarded', 'Выброшено'],
	exhausted: ['Exhausted', 'Израсходовано'],
} as const;
export function stockLabel(key: string | null | undefined, language: string) {
	const label =
		key && Object.hasOwn(stockStates, key)
			? stockStates[key as keyof typeof stockStates]
			: ['Unknown', 'Неизвестно'];
	return label[language === 'ru' ? 1 : 0];
}
