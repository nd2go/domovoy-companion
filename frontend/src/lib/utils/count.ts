type Fields = Record<string, string> | null | undefined;

export const countUnits = [
	['pcs', 'Pieces'],
	['pair', 'Pairs'],
	['kit', 'Kits'],
	['set', 'Sets'],
	['package', 'Packages'],
	['box', 'Boxes'],
	['roll', 'Rolls'],
	['bottle', 'Bottles'],
] as const;

export const contents = [
	['pieces_per_unit', 'Pieces', 'pcs'],
	['length_per_unit_mm', 'Length (mm)', 'mm'],
	['volume_per_unit_ml', 'Volume (ml)', 'ml'],
] as const;

export const countKeys = new Set<string>(['quantity_unit', ...contents.map(([key]) => key)]);

export function unitOf(fields: Fields) {
	const code = fields?.quantity_unit ?? '';
	return code === 'piece' ? 'pcs' : code;
}

export function countError(fields: Fields): string | null {
	for (const [key, label] of contents) {
		const value = fields?.[key];
		if (!value) continue;
		if (!countUnits.some(([code]) => code === unitOf(fields)))
			return 'Select a count unit for these contents.';
		const valid = key === 'pieces_per_unit' ? /^[0-9]{1,12}$/ : /^[0-9]{1,12}(?:[.,][0-9]{1,6})?$/;
		if (!valid.test(value))
			return key === 'pieces_per_unit'
				? 'Use a whole number of pieces per unit.'
				: 'Check ' + label + ' per unit.';
	}
	return null;
}

function product(raw: string, quantity: number, unit: string) {
	const [whole, fraction = ''] = raw.replace(',', '.').split('.');
	const product = BigInt(whole + fraction) * BigInt(quantity);
	const litres = unit === 'ml' && product >= 1000n * 10n ** BigInt(fraction.length);
	const places = fraction.length + (litres ? 3 : 0);
	const digits = product.toString().padStart(places + 1, '0');
	const text = places
		? (digits.slice(0, -places) + '.' + digits.slice(-places)).replace(/\.?0+$/, '')
		: digits;
	return text + ' ' + (litres ? 'L' : unit);
}

export function contentTotal(fields: Fields, quantity: number) {
	if (!Number.isSafeInteger(quantity) || quantity <= 0 || countError(fields)) return '';
	return contents
		.flatMap(([key, , unit]) => (fields?.[key] ? [product(fields[key], quantity, unit)] : []))
		.join(' · ');
}

export function countLabel(fields: Fields, quantity: number) {
	const code = unitOf(fields);
	const title = countUnits.find(([unit]) => unit === code)?.[1];
	if (!title) return code;
	if (code === 'pcs') return 'pcs';
	if (quantity !== 1) return title.toLowerCase();
	return code;
}
