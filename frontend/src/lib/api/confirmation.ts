import { request } from './client';
import type { ServerDraft } from './drafts';
import { createUuidV4 } from '$lib/utils/uuid';

export interface PhotoReceipt {
	photo_id: string;
	status: 'pending' | 'verified' | 'rejected' | 'uncertain' | 'retry_requested';
	attempt?: string;
	candidates?: string[];
}
export interface SaveRow {
	entity_id: string | null;
	status: 'pending' | 'uncertain' | 'incomplete' | 'saved';
	attempt?: string;
	photos?: PhotoReceipt[];
	primary?: 'pending' | 'checking' | 'verified';
}
export interface Candidate {
	id: string;
	name: string;
	quantity: number;
	created_at?: string;
	fingerprint: string;
}
export interface Confirmation {
	revision: number;
	operation_id: string;
	items: { name: string }[];
	photos?: {
		photo_id: string;
		derived?: string;
		role?: import('$lib/utils/photoRoles').PhotoRole;
		cover?: boolean;
	}[][];
}
export interface Receipt extends Confirmation {
	complete: boolean;
	rows: SaveRow[];
}
export function confirmation(draft: ServerDraft): Confirmation {
	const { confirmedItems, parentItemId, locationId } = draft.state;
	if (!confirmedItems?.length) throw new Error('Save the item details before confirming.');
	if (draft.packing && draft.packing.box_id !== parentItemId)
		throw new Error('Open the draft in its original box.');
	const items = confirmedItems.map((item) => ({
		name: item.name,
		...(item.reviewed ? { reviewed: true } : {}),
		quantity: item.quantity,
		description: item.description,
		tag_ids: item.tag_ids,
		parent_id: parentItemId,
		location_id: draft.packing ? null : locationId,
		manufacturer: item.manufacturer,
		model_number: item.model_number,
		serial_number: item.serial_number,
		purchase_price: item.purchase_price,
		purchase_from: item.purchase_from,
		notes: item.notes,
		asset_id: item.asset_id,
		custom_fields: item.custom_fields,
		schema_revision: item.schema_revision,
		category_id: item.category_id,
	}));
	const photos = confirmedItems.map((item) => {
		// Thumbnails and compressed copies stay in the draft. Homebox receives each original once.
		const result = (item.additionalPhotoIds ?? []).map((photo_id) => ({ photo_id }));
		if (item.originalPhotoId) result.unshift({ photo_id: item.originalPhotoId });
		else if (item.customThumbnail || item.compressedDataUrl)
			throw new Error('Review the primary photo before submitting.');
		if (item.manualCover != null && !result[item.manualCover])
			throw new Error('Review the selected cover.');
		return result.map((entry, i) => ({
			...entry,
			role: item.photoRoles?.[i] ?? 'other',
			...(i === item.manualCover ? { cover: true } : {}),
		}));
	});
	return { revision: draft.revision, operation_id: createUuidV4(), items, photos };
}
export function confirmationData(receipt: Receipt): Confirmation {
	const { revision, operation_id, items, photos } = receipt;
	return { revision, operation_id, items, photos };
}
export const saves = {
	read: (id: string) => request<Receipt>(`/drafts/${id}/save`),
	submit: (id: string, body: Confirmation) =>
		request<Receipt>(`/drafts/${id}/save`, {
			method: 'POST',
			body: JSON.stringify(body),
			timeout: 180000,
		}),
	candidates: (id: string, index: number) =>
		request<Candidate[]>(`/drafts/${id}/save/${index}/candidates`),
	resolve: (id: string, index: number, decision: Record<string, unknown>, photo?: string) =>
		request<Receipt>(`/drafts/${id}/save/${index}${photo ? '/photos/' + photo : ''}/resolve`, {
			method: 'POST',
			body: JSON.stringify(decision),
			timeout: 180000,
		}),
};
