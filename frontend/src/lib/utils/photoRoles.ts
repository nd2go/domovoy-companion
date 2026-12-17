import type { ReviewItem } from '$lib/types';

export const roles = {
	overview: ['Overview', 'Общий вид'],
	label: ['Label', 'Бирка'],
	nameplate: ['Nameplate', 'Шильдик'],
	serial: ['Serial number', 'Серийный номер'],
	detail: ['Detail', 'Деталь'],
	other: ['Other', 'Другое'],
} as const;
export type PhotoRole = keyof typeof roles;
export function coverIndex(item: Pick<ReviewItem, 'manualCover' | 'photoRoles'>) {
	return item.manualCover ?? Math.max(0, item.photoRoles?.indexOf('overview') ?? -1);
}

export function remapViews(item: ReviewItem, images: readonly File[]) {
	const before = [
		...(item.originalFile ? [item.originalFile] : []),
		...(item.additionalImages ?? []),
	];
	function index(previous: number | undefined) {
		if (previous == null || !before[previous]) return undefined;
		const next = images.indexOf(before[previous]);
		return next < 0 ? undefined : next;
	}
	const source = index(item.thumbnailTransform?.sourceImageIndex ?? 0);
	return {
		photoRoles: images.map((file) => item.photoRoles?.[before.indexOf(file)] ?? 'other'),
		manualCover: index(item.manualCover),
		customThumbnail: source === undefined ? undefined : item.customThumbnail,
		thumbnailTransform:
			source === undefined || !item.thumbnailTransform
				? undefined
				: { ...item.thumbnailTransform, sourceImageIndex: source },
	};
}
