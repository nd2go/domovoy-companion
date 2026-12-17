type Fields = Readonly<Record<string, string>> | null | undefined;
export type TextLanguage = 'en' | 'ru';
export type DisplayLanguage = TextLanguage | 'both';

const marker = 'domovoy.text.v1';
export const textKeys = new Set([
	marker,
	'domovoy.name.en',
	'domovoy.name.ru',
	'domovoy.description.en',
	'domovoy.description.ru',
]);

export function translation(
	fields: Fields
): { language: TextLanguage; name?: string; description?: string } | null {
	const language = fields?.[marker];
	if (!fields || (language !== 'en' && language !== 'ru')) return null;
	const name = fields['domovoy.name.' + language];
	const description = fields['domovoy.description.' + language];
	if (!name && !description) return null;
	return { language, name, description };
}

export function hasTextConflict(fields: Fields) {
	if (!fields) return false;
	const active = translation(fields);
	return Object.keys(fields).some((key) => {
		const normalized = key.trim().toLowerCase();
		return (
			textKeys.has(normalized) &&
			(!active || normalized !== key || (key !== marker && !key.endsWith('.' + active.language)))
		);
	});
}

export function editTranslation(
	fields: Fields,
	code: TextLanguage,
	field: 'name' | 'description',
	value: string
) {
	const updated = { ...fields };
	const current = translation(fields);
	if (hasTextConflict(fields) || (current && current.language !== code)) return updated;
	const key = 'domovoy.' + field + '.' + code;
	if (value.trim()) updated[key] = value;
	else delete updated[key];
	if (updated['domovoy.name.' + code] || updated['domovoy.description.' + code])
		updated[marker] = code;
	else delete updated[marker];
	return updated;
}

export function displayText(
	item: { name: string; description?: string | null; custom_fields?: Fields },
	mode: DisplayLanguage,
	preferred: TextLanguage
): {
	name: string;
	description?: string | null;
	otherName?: string;
	otherDescription?: string | null;
} {
	const alternate = translation(item.custom_fields);
	const original = { name: item.name, description: item.description };
	if (!alternate || hasTextConflict(item.custom_fields)) return original;
	const secondFirst = alternate.language === (mode === 'both' ? preferred : mode);
	const first = secondFirst ? alternate : original;
	const second = secondFirst ? original : alternate;
	const name = first.name || second.name || item.name;
	const description = first.description || second.description;
	return {
		name,
		description,
		otherName: mode === 'both' && second.name !== name ? second.name : undefined,
		otherDescription:
			mode === 'both' && second.description !== description ? second.description : undefined,
	};
}

export function isTranslationKey(fields: Fields, key: string) {
	return textKeys.has(key) && !!translation(fields) && !hasTextConflict(fields);
}

function validText(value: unknown, limit: number) {
	return (
		value === undefined ||
		(typeof value === 'string' &&
			value.length <= 2 * limit &&
			!!value.trim() &&
			Array.from(value).length <= limit &&
			!value.includes('\0'))
	);
}

export function validTranslation(fields: Fields) {
	if (!fields || !Object.hasOwn(fields, marker)) return true;
	const value = translation(fields);
	return (
		!!value &&
		!hasTextConflict(fields) &&
		validText(value.name, 255) &&
		validText(value.description, 500)
	);
}
